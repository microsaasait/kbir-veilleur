#!/usr/bin/env bash
# Installe le veilleur sur la VM kchat-worker, en plus de GitHub Actions.
# Pourquoi : GitHub ne lance un cron « toutes les 5 min » que toutes les 3 à 5 h (constaté le 24/12/2026).
# Ici : bases et K-Chat toutes les 2 min, sites toutes les 10 min. GitHub reste le filet hors de Google
# et le seul à lire la facturation. Secrets lus dans ~/.config/kbir-veilleur, jamais dans le dépôt.
set -euo pipefail
cd "$(dirname "$0")/.."
SRC=~/.config/kbir-veilleur
CIBLE=(kchat-worker --project k-bir-website --zone us-central1-a --quiet)
TMP=$(mktemp -d); trap 'rm -rf "$TMP"' EXIT; chmod 700 "$TMP"
python3 - "$SRC" "$TMP" <<'PY'
import json, sys
src, tmp = sys.argv[1:]
c = json.load(open(f"{src}/config.json"))
lire = lambda n: open(f"{src}/{n}").read().strip()
for nom, cles in (("bases", ("supabase", "kchat")), ("sites", ("http",))):
    conf = {k: c[k] for k in cles if k in c}
    with open(f"{tmp}/{nom}.env", "w") as f:
        f.write(f"VEILLEUR_CONFIG='{json.dumps(conf, ensure_ascii=True).replace(chr(39), chr(92)+'u0027')}'\n")
        f.write(f"NTFY_TOPIC={lire('ntfy_topic')}\nKCHAT_SECRET={lire('kchat_secret')}\n")
        f.write("VEILLEUR_SECOURS=/opt/kbir-veilleur/secours.sh\n")
        if nom == "bases":
            f.write("VEILLEUR_RAFALE=1\nVEILLEUR_PAUSE=/var/lib/kbir-veilleur/pause\n")
        f.write(f"VEILLEUR_ETAT=/var/lib/kbir-veilleur/{nom}.json\n")
PY
cp "$SRC/secours.env" veilleur.py vm/secours.mjs vm/secours.sh vm/secours-verif.service vm/secours-verif.timer vm/veilleur@.service vm/veilleur-bases.timer vm/veilleur-sites.timer "$TMP/"
tar czf "$TMP/v.tgz" -C "$TMP" bases.env sites.env secours.env secours.mjs secours.sh secours-verif.service secours-verif.timer veilleur.py veilleur@.service veilleur-bases.timer veilleur-sites.timer
gcloud compute ssh "${CIBLE[@]}" --command 'set -e; umask 077; D=$(mktemp -d); tar xzf - -C "$D"
  sudo install -d -m 755 /opt/kbir-veilleur; sudo install -d -m 700 /var/lib/kbir-veilleur
  sudo install -m 600 "$D/bases.env" "$D/sites.env" "$D/secours.env" /opt/kbir-veilleur/
  sudo install -m 644 "$D/veilleur.py" "$D/secours.mjs" /opt/kbir-veilleur/
  sudo install -m 755 "$D/secours.sh" /opt/kbir-veilleur/
  sudo install -d -m 700 -o 1000 -g 1000 /opt/kbir-veilleur/auth
  sudo install -m 644 "$D"/*.service "$D"/*.timer /etc/systemd/system/
  rm -rf "$D"; sudo systemctl daemon-reload
  sudo systemctl enable --now veilleur-bases.timer veilleur-sites.timer secours-verif.timer
  systemctl list-timers "veilleur*" --no-pager' < "$TMP/v.tgz"
