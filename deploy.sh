#!/usr/bin/env bash
# Kopiert den Wächter auf den Server, baut das Image dort und startet ihn. Zugang: deploy.env
# Die .env auf dem Server wird nie überschrieben, eine lokale .env nie kopiert.
set -eo pipefail     # pipefail: fehlt lokal eine Datei, wird nichts gestartet
HIER=$(cd "$(dirname "$0")" && pwd); . "$HIER/nas.sh"

docker_pruefen
nas "$WERT
E='$NAS_ORDNER/.env'
[ -f \"\$E\" ] || { echo \"Auf dem Server fehlt \$E (Vorlage: .env.example).\" >&2; exit 1; }
[ -r \"\$E\" ] || { echo \"\$E ist für den SSH-Benutzer nicht lesbar.\" >&2; exit 1; }
P=\$(wert PUID \"\$E\"); P=\${P:-1000}
[ \"\$P\" = \"\$(id -u)\" ] || {
  echo \"PUID in der .env ist \$P, der SSH-Benutzer hat aber die Kennung \$(id -u). Beide müssen gleich sein.\" >&2; exit 1; }"
# Einzelne Dateien statt ".": sonst setzt tar auf Synology die ACL des Ordners zurück
( cd "$HIER" && COPYFILE_DISABLE=1 tar -cf - .dockerignore Dockerfile compose.yaml waechter.py status.py data/.keep ) \
  | nas "cd '$NAS_ORDNER' && tar --no-same-permissions -xf - && chmod 700 data"
nas "cd '$NAS_ORDNER' && docker compose up -d --build --remove-orphans && docker ps --filter name=usv- --format '{{.Names}}: {{.Status}}'"
