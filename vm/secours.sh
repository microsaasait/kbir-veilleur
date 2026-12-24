#!/usr/bin/env bash
# Lance secours.mjs dans l'image du worker (Node et Baileys y sont déjà). Usage : secours.sh jumeler|envoyer|verifier
set -euo pipefail
IMAGE=$(docker images kchat-worker --format '{{.Repository}}:{{.Tag}}' | head -1)
exec flock -w 60 /run/kbir-secours.lock docker run --rm -i --memory 300m --env-file /opt/kbir-veilleur/secours.env \
  -v /opt/kbir-veilleur/auth:/auth -v /opt/kbir-veilleur/secours.mjs:/app/apps/worker/secours.mjs:ro \
  -w /app/apps/worker "$IMAGE" node secours.mjs "$1"
