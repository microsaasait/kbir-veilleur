# Veilleur K-BIR

Toutes les 5 minutes, depuis GitHub Actions (donc **hors de Google Cloud**), vérifie que les
services tiennent debout et prévient sur le téléphone en cas de panne :

- **ntfy** : notification urgente sur un sujet dédié aux pannes ;
- **WhatsApp** : message dans la conversation « Moi (alertes) », envoyé par K-Chat.

Une alerte par panne, un rappel toutes les 3 h tant qu'elle dure, un message quand c'est rétabli,
et un « toujours en service » le lundi matin.

## Ce qui est surveillé

La liste vit dans le secret `VEILLEUR_CONFIG` (jamais dans ce dépôt public) :

| Type | Vérification |
|---|---|
| `facturation` | compte de facturation Google ouvert (API Cloud Billing, compte de service en lecture seule, sans clé : fédération d'identité GitHub → GCP) |
| `http` | sites et fonctions : code HTTP dans la plage `ok` (`<400` par défaut, `<500` pour une API qui répond 401/405 à vide) |
| `supabase` | la passerelle du projet répond |
| `kchat` | sessions WhatsApp connectées et worker qui bat (`whatsai.veilleur_etat`) |

## Deux veilleurs

GitHub ne lance un cron « toutes les 5 min » que toutes les 3 à 5 h (constaté le 24/12/2026). Le même
`veilleur.py` tourne donc aussi sur la VM `kchat-worker` : bases et K-Chat toutes les 2 min, sites toutes
les 10 min. GitHub reste le filet hors de Google et le seul à lire la facturation. Une panne peut donc
être signalée deux fois. Installer ou mettre à jour (après tout changement de `config.json`) :
`./vm/installer.sh`

## Rafale et ligne de secours K-BOT

Bases et K-Chat en panne : un message toutes les 2 min environ pendant 30 min, puis toutes les 10 min.
Il part sur ntfy et par la ligne de secours (`vm/secours.mjs`), un second appareil lié au numéro K-BOT qui
n'utilise ni Supabase ni le worker K-Chat. Jumeler : `sudo /opt/kbir-veilleur/secours.sh jumeler` sur la VM.
Taire les rappels une heure : `date -d '+1 hour' +%s | sudo tee /var/lib/kbir-veilleur/pause`.

## Secrets

| Secret | Contenu |
|---|---|
| `VEILLEUR_CONFIG` | la liste ci-dessus (JSON) |
| `NTFY_TOPIC` | sujet ntfy des pannes |
| `KCHAT_SECRET` | secret des fonctions `whatsai.veilleur_alerte` / `veilleur_etat` (la base n'en garde que l'empreinte) |

Copie locale de la configuration : `~/.config/kbir-veilleur/` (hors dépôt).
Mettre à jour la liste : modifier `config.json` dans ce dossier, puis
`gh secret set VEILLEUR_CONFIG -R microsaasait/kbir-veilleur < ~/.config/kbir-veilleur/config.json`.

## À la main

- Test des deux canaux : Actions → veilleur → Run workflow → mode `test`.
- En local : `VEILLEUR_CONFIG="$(cat ~/.config/kbir-veilleur/config.json)" NTFY_TOPIC=… KCHAT_SECRET=… python3 veilleur.py tour`.

Le journal public n'affiche que des compteurs.
