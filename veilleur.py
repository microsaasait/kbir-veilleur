#!/usr/bin/env python3
"""Veilleur K-BIR : vérifie toutes les 5 minutes que les services d'Adam tiennent debout.

Tourne sur GitHub Actions, donc HORS de Google Cloud : si la facturation Google tombe, le veilleur
reste debout et prévient. Aucune dépendance externe (bibliothèque standard uniquement).

Ce qui est vérifié (liste dans le secret VEILLEUR_CONFIG, jamais dans le dépôt) :
  - comptes de facturation Google Cloud ouverts (API Cloud Billing, lecture seule) ;
  - sites et fonctions : une réponse HTTP dans la plage attendue ;
  - projets Supabase : la passerelle répond (401 sans clé = vivant) ;
  - K-Chat : les sessions WhatsApp connectées, et le worker qui bat (fonction whatsai.veilleur_etat).

Alertes : ntfy (priorité urgente, sujet dédié) + WhatsApp via K-Chat (whatsai.veilleur_alerte).
Une seule alerte par panne, un rappel toutes les 3 h tant que ça dure, un message quand ça revient.

Le dépôt est public (minutes GitHub Actions illimitées) : le journal n'affiche que des compteurs,
jamais un nom de client, une URL ou un secret.
"""
from __future__ import annotations

import gzip
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
import zlib
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

ETAT_FICHIER = os.environ.get("VEILLEUR_ETAT", ".etat/etat.json")
RAPPEL_S = 3 * 3600          # rappel tant qu'une panne dure
# Mode rafale (veilleur de la VM, bases et K-Chat) : demandé par Adam le 24/12/2026.
RAFALE = os.environ.get("VEILLEUR_RAFALE") == "1"
RAFALE_DEBUT_S = 30 * 60     # à chaque passage (environ 2 min) pendant la première demi-heure
RAFALE_SUITE_S = 10 * 60     # puis toutes les 10 min jusqu'au retour
PAUSE_FICHIER = os.environ.get("VEILLEUR_PAUSE", "")   # contient l'heure (epoch) de reprise des rappels
SECOURS = os.environ.get("VEILLEUR_SECOURS", "")       # commande qui envoie un WhatsApp sans K-Chat
NOUVEL_ESSAI_S = 20          # une panne n'est retenue qu'après un second échec, 20 s plus tard
KCHAT_SILENCE_MAX_S = 10 * 60
UA = "kbir-veilleur/1.0 (+surveillance de disponibilite)"
PARIS = ZoneInfo("Europe/Amsterdam")


# ------------------------------------------------------------------------------------------ outils
def _texte(flux, limite):
    """Lit au plus `limite` octets ; décompresse si le serveur a répondu en gzip."""
    brut = flux.read(limite)
    if (flux.headers.get("Content-Encoding") or "").lower() == "gzip":
        try:
            brut = gzip.decompress(brut)
        except Exception:  # noqa: BLE001 - lecture tronquée : on garde ce qui est lisible
            brut = zlib.decompressobj(16 + zlib.MAX_WBITS).decompress(brut)
    return brut.decode("utf-8", "replace")


def requete(url, methode="GET", corps=None, entetes=None, delai=25, lire=True):
    """Renvoie (code HTTP, texte). Code 0 = pas de réponse (DNS, délai, connexion refusée).

    Pages demandées compressées, et `lire=False` coupe la connexion dès le code reçu : une
    vérification de site ne télécharge presque rien (pas d'images, pas de page entière).
    """
    donnees = corps.encode() if isinstance(corps, str) else corps
    req = urllib.request.Request(url, data=donnees, method=methode)
    req.add_header("User-Agent", UA)
    req.add_header("Accept-Encoding", "gzip")
    for k, v in (entetes or {}).items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=delai) as r:
            return r.status, (_texte(r, 200_000) if lire else "")
    except urllib.error.HTTPError as e:
        try:
            texte = _texte(e, 20_000)
        except Exception:
            texte = ""
        return e.code, texte
    except Exception as e:  # noqa: BLE001 - toute absence de réponse est une panne
        return 0, f"{type(e).__name__}: {e}"


def code_accepte(code, regle):
    """Règle : "<400" (défaut), "<500", ou une liste de codes."""
    if code == 0:
        return False
    if isinstance(regle, list):
        return code in regle
    regle = regle or "<400"
    if regle.startswith("<"):
        return code < int(regle[1:])
    return code == int(regle)


def delai_rappel(depuis, maintenant):
    if not RAFALE:
        return RAPPEL_S
    return 60 if maintenant - depuis < RAFALE_DEBUT_S else RAFALE_SUITE_S - 60


def en_pause(maintenant):
    try:
        with open(PAUSE_FICHIER, encoding="utf-8") as f:
            return maintenant < float(f.read().strip())
    except (OSError, ValueError):
        return False


def heure(ts):
    return datetime.fromtimestamp(ts, PARIS).strftime("%d/%m %H:%M")


def duree(s):
    s = int(s)
    if s < 3600:
        return f"{max(1, s // 60)} min"
    h, m = divmod(s // 60, 60)
    return f"{h} h {m:02d}" if h < 48 else f"{h // 24} j {h % 24} h"


# ------------------------------------------------------------------------------------- vérifications
def verifier_http(c):
    code, texte = requete(c["url"], c.get("methode", "GET"), c.get("corps"),
                          {"Content-Type": "application/json"} if c.get("corps") else None, lire=False)
    if code_accepte(code, c.get("ok")):
        return None
    if code == 0:
        return "ne répond plus"
    if "billing" in texte.lower():
        return f"erreur {code} (facturation Google coupée)"
    return f"erreur {code}"


def verifier_supabase(c):
    code, _ = requete(f"https://{c['ref']}.supabase.co/auth/v1/health", lire=False)
    if code in (200, 401):
        return None
    return "ne répond plus (projet en pause ou facturation ?)" if code == 0 else f"erreur {code}"


def jeton_google():
    return os.environ.get("GCP_TOKEN", "").strip()


def verifier_facturation(compte_id, nom, jeton):
    if not jeton:
        return "lecture impossible (connexion Google du veilleur)"
    code, texte = requete(f"https://cloudbilling.googleapis.com/v1/billingAccounts/{compte_id}",
                          entetes={"Authorization": f"Bearer {jeton}"})
    if code != 200:
        return f"lecture impossible (erreur {code})"
    try:
        ouvert = json.loads(texte).get("open")
    except ValueError:
        return "réponse illisible"
    return None if ouvert else "FERMÉ : paiement refusé ou compte suspendu"


def verifier_kchat(kc):
    code, texte = requete(f"{kc['url']}/rest/v1/rpc/veilleur_etat", "POST",
                          json.dumps({"p_secret": os.environ.get("KCHAT_SECRET", "")}),
                          {"apikey": kc["anon"], "Content-Type": "application/json",
                           "Content-Profile": "whatsai"})
    if code == 0 or code >= 500:
        # La passerelle Supabase peut répondre alors que Postgres est figé (24/12/2026) : seule une
        # vraie lecture en base, comme celle-ci, prouve qu'elle est vivante.
        return {"kchat:base": (kc.get("base", "Base de données K-Chat"), f"ne répond plus (erreur {code})")}
    if code != 200:
        return {"kchat:lecture": ("K-Chat", f"état illisible (erreur {code})")}
    pannes = {}
    for s in json.loads(texte):
        if s.get("voulu") != "connected":
            continue
        qui = s.get("qui") or "compte"
        silence = s.get("silence_s")
        if silence is not None and silence > KCHAT_SILENCE_MAX_S:
            pannes[f"kchat:{qui}"] = (f"K-Chat ({qui})", f"worker muet depuis {duree(silence)} (VM kchat-worker)")
        # Une reconnexion de moins de 3 min (redéploiement, coupure brève) n'est pas une panne.
        elif s.get("statut") != "connected" and (silence is None or silence > 180):
            pannes[f"kchat:{qui}"] = (f"K-Chat ({qui})", f"WhatsApp {s.get('statut')}")
    return pannes


def tour(cfg):
    """Un passage complet. Renvoie {id: (nom, problème)} pour ce qui est en panne."""
    pannes = {}
    jeton = jeton_google()
    for cid, nom in cfg.get("facturation", {}).items():
        p = verifier_facturation(cid, nom, jeton)
        if p:
            pannes[f"billing:{cid}"] = (f"Facturation Google « {nom} »", p)
    for c in cfg.get("http", []):
        p = verifier_http(c)
        if p:
            pannes[f"http:{c['url']}:{c.get('methode', 'GET')}"] = (c["nom"], p)
    for c in cfg.get("supabase", []):
        p = verifier_supabase(c)
        if p:
            pannes[f"supabase:{c['ref']}"] = (c["nom"], p)
    if cfg.get("kchat"):
        try:
            pannes.update(verifier_kchat(cfg["kchat"]))
        except Exception as e:  # noqa: BLE001
            pannes["kchat:lecture"] = ("K-Chat", f"état illisible ({type(e).__name__})")
    return pannes


def total_verifs(cfg):
    return len(cfg.get("facturation", {})) + len(cfg.get("http", [])) + len(cfg.get("supabase", [])) + (1 if cfg.get("kchat") else 0)


# ------------------------------------------------------------------------------------------ alertes
def ntfy(titre, message, priorite=5, tags=("rotating_light",), lien=None):
    sujet = os.environ.get("NTFY_TOPIC", "").strip()
    if not sujet:
        return False
    corps = {"topic": sujet, "title": titre, "message": message, "priority": priorite, "tags": list(tags)}
    if lien:
        corps["click"] = lien
    code, _ = requete("https://ntfy.sh/", "POST", json.dumps(corps), {"Content-Type": "application/json"})
    return code == 200


def whatsapp(cfg, texte):
    kc = cfg.get("kchat")
    if not kc or not os.environ.get("KCHAT_SECRET"):
        return False
    code, rep = requete(f"{kc['url']}/rest/v1/rpc/veilleur_alerte", "POST",
                        json.dumps({"p_secret": os.environ["KCHAT_SECRET"], "p_text": texte}),
                        {"apikey": kc["anon"], "Content-Type": "application/json", "Content-Profile": "whatsai"})
    return code == 200 and "ok" in rep


def whatsapp_secours(texte):
    """Par la ligne de secours de K-BOT : marche même si Supabase ou K-Chat sont en panne."""
    if not SECOURS:
        return False
    try:
        return subprocess.run([SECOURS, "envoyer"], input=texte.encode(), stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, timeout=110).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def conseil(pannes_ids):
    if any(i.startswith("billing:") for i in pannes_ids):
        return ("👉 Cause probable : un compte de facturation Google est fermé. "
                "Régler le paiement puis « Réactiver » sur console.cloud.google.com/billing.",
                "https://console.cloud.google.com/billing")
    if "kchat:base" in pannes_ids:
        return ("👉 Redémarrer la base : Supabase → Settings → General → Restart project. "
                "NE PAS relancer ni redéployer le worker K-Chat tant que la base est en panne.",
                "https://supabase.com/dashboard/projects")
    if any(i.startswith("kchat:") for i in pannes_ids):
        return ("👉 K-Chat : la base répond, regarder le worker "
                "(./scripts/deploy-gcp.sh --logs dans whatsai) avant de le relancer.", None)
    return ("", None)


def envoyer(cfg, titre, lignes, priorite, tags, ids_pour_conseil=()):
    texte_conseil, lien = conseil(ids_pour_conseil)
    corps = "\n".join(lignes) + (f"\n\n{texte_conseil}" if texte_conseil else "")
    ok_ntfy = ntfy(titre, corps, priorite, tags, lien)
    message = f"*{titre}*\n\n{corps}"
    # Rafale : jamais par K-Chat, les rappels s'empileraient dans sa file et partiraient tous au retour.
    ok_wa = whatsapp_secours(message) or (not RAFALE and whatsapp(cfg, message))
    return ok_ntfy, ok_wa


# ------------------------------------------------------------------------------------------- état
def lire_etat():
    try:
        with open(ETAT_FICHIER, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {"pannes": {}}


def ecrire_etat(etat):
    os.makedirs(os.path.dirname(ETAT_FICHIER) or ".", exist_ok=True)
    with open(ETAT_FICHIER, "w", encoding="utf-8") as f:
        json.dump(etat, f, ensure_ascii=False, indent=1)


# -------------------------------------------------------------------------------------------- main
def main():
    cfg = json.loads(os.environ["VEILLEUR_CONFIG"])
    mode = sys.argv[1] if len(sys.argv) > 1 else "tour"
    maintenant = time.time()

    if mode == "test":
        ok = envoyer(cfg, "🧪 Veilleur K-BIR : test", [
            "Ceci est un test : les alertes de panne arriveront comme ça.",
            f"{total_verifs(cfg)} vérifications toutes les 5 minutes."], 5, ("test_tube",))
        print(f"test : ntfy={'ok' if ok[0] else 'ÉCHEC'} whatsapp={'ok' if ok[1] else 'ÉCHEC'}")
        return 0 if all(ok) else 1

    if mode == "hebdo":
        etat = lire_etat()
        n = len(etat.get("pannes", {}))
        ntfy("✅ Veilleur K-BIR en service",
             f"{total_verifs(cfg)} vérifications toutes les 5 min. "
             + ("Rien en panne." if n == 0 else f"{n} panne(s) en cours."), 2, ("white_check_mark",))
        print("hebdo envoyé")
        return 0

    # Premier passage, puis on revérifie seulement ce qui a échoué (évite les fausses alertes).
    premieres = tour(cfg)
    if premieres:
        time.sleep(NOUVEL_ESSAI_S)
        secondes = tour(cfg)
        pannes = {k: v for k, v in secondes.items() if k in premieres}
    else:
        pannes = {}

    etat = lire_etat()
    connues = etat.setdefault("pannes", {})
    # Un service retiré de la liste est oublié en silence (pas de faux « Rétabli »).
    suivis = ({f"http:{c['url']}:{c.get('methode', 'GET')}" for c in cfg.get("http", [])}
              | {f"supabase:{c['ref']}" for c in cfg.get("supabase", [])}
              | {f"billing:{cid}" for cid in cfg.get("facturation", {})})
    for k in [k for k in connues if k.split(":", 1)[0] in ("http", "supabase", "billing") and k not in suivis]:
        connues.pop(k)

    nouvelles = {k: v for k, v in pannes.items() if k not in connues}
    retablies = {k: v for k, v in connues.items() if k not in pannes}
    a_rappeler = {k: v for k, v in connues.items()
                  if k in pannes and maintenant - v.get("rappel", v["depuis"]) >= delai_rappel(v["depuis"], maintenant)}
    if en_pause(maintenant):
        a_rappeler = {}

    if nouvelles:
        lignes = [f"🔴 {nom} : {pb}" for nom, pb in nouvelles.values()]
        autres = len(pannes) - len(nouvelles)
        if autres:
            lignes.append(f"(+ {autres} panne(s) déjà signalée(s) toujours en cours)")
        envoyer(cfg, f"🚨 Panne : {len(nouvelles)} service(s) touché(s)", lignes, 5,
                ("rotating_light",), pannes.keys())
        for k, (nom, pb) in nouvelles.items():
            connues[k] = {"nom": nom, "pb": pb, "depuis": maintenant, "rappel": maintenant}

    if a_rappeler and not nouvelles:
        lignes = [f"🔴 {v['nom']} : {pannes[k][1]} (depuis {heure(v['depuis'])}, {duree(maintenant - v['depuis'])})"
                  for k, v in a_rappeler.items()]
        envoyer(cfg, f"⏰ Toujours en panne : {len(a_rappeler)} service(s)", lignes, 5 if RAFALE else 4,
                ("warning",), a_rappeler.keys())
    for k in a_rappeler:
        connues[k]["rappel"] = maintenant
        connues[k]["pb"] = pannes[k][1]

    if retablies:
        lignes = [f"🟢 {v['nom']} : rétabli après {duree(maintenant - v['depuis'])}" for v in retablies.values()]
        if pannes:
            lignes.append(f"({len(pannes)} panne(s) toujours en cours)")
        envoyer(cfg, f"✅ Rétabli : {len(retablies)} service(s)", lignes, 3, ("white_check_mark",))
        for k in retablies:
            connues.pop(k, None)

    etat["dernier_tour"] = maintenant
    ecrire_etat(etat)
    # Journal public : des compteurs, rien d'autre.
    print(f"{total_verifs(cfg)} vérifications · {len(pannes)} en panne · "
          f"{len(nouvelles)} nouvelle(s) · {len(retablies)} rétablie(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
