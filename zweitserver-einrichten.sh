#!/usr/bin/env bash
# Fragt den Token für den zweiten eigenen ntfy-Server verdeckt ab und schreibt ihn in die .env auf dem Server.
# Der Token wird nicht angezeigt und nicht lokal gespeichert. Er braucht nur Schreibrecht auf das Thema.
set -e
HIER=$(cd "$(dirname "$0")" && pwd); . "$HIER/nas.sh"
printf 'Token des zweiten ntfy-Servers (Eingabe bleibt unsichtbar): '
trap 'stty echo 2>/dev/null || true' EXIT
stty -echo 2>/dev/null || true
IFS= read -r TOKEN
stty echo 2>/dev/null || true; echo
printf '%s\n' "$TOKEN" | grep -Eq '^tk_[A-Za-z0-9]{20,}$' \
  || { echo "Fehler: Das ist kein ntfy-Token (beginnt mit tk_). Nichts geändert."; exit 1; }
printf '%s\n' "$TOKEN" | nas "ENVDATEI='$NAS_ORDNER/.env'"'
set -eu
umask 077
[ -f "$ENVDATEI" ] || { echo "Fehler: .env fehlt auf dem Server."; exit 1; }
IFS= read -r TOKEN
REST=$(grep -v "^NTFY_ZWEIT_TOKEN=" "$ENVDATEI" || true)
printf "%s\nNTFY_ZWEIT_TOKEN=%s\n" "$REST" "$TOKEN" > "$ENVDATEI"
echo "Fertig: Token für den zweiten Server liegt in $ENVDATEI"
grep -Eq "^[[:space:]]*NTFY_ZWEIT_URL[[:space:]]*=[[:space:]]*[^[:space:]#]" "$ENVDATEI" \
  || echo "Achtung: NTFY_ZWEIT_URL fehlt noch in der .env, bis dahin wird der zweite Server nicht benutzt."'
unset TOKEN
