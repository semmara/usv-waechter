#!/usr/bin/env bash
# Legt auf dem eigenen ntfy-Server (Container auf demselben Host) das Konto "usv" an, das nur in das Thema
# aus der .env schreiben darf, und trägt einen neuen Token direkt in die .env ein (Modus 600). Der Token wird
# nicht angezeigt und verlässt den Server nicht. Das Passwort ist zufällig und niemandem bekannt.
#
# Erneut ausführen = zusätzlicher neuer Token (den alten danach entfernen, siehe README).
set -e
HIER=$(cd "$(dirname "$0")" && pwd); . "$HIER/nas.sh"
docker_pruefen
{ printf '%s\n' "$WERT"; cat <<'NAS'
set -eu
ORDNER=$1; NTFY=$2
mkdir -p "$ORDNER"    # vor umask: der Ordner behält auf Synology die Rechte (ACL) für den Container Manager
umask 077
touch "$ORDNER/.env"
chmod 600 "$ORDNER/.env"
THEMA=$(wert NTFY_THEMA "$ORDNER/.env"); THEMA=${THEMA:-usv}
printf '%s\n' "$THEMA" | grep -Eq '^[A-Za-z0-9_-]{1,64}$' || { echo "Fehler: NTFY_THEMA in der .env ist kein gültiger Themenname."; exit 1; }

docker exec "$NTFY" sh -c \
  'NTFY_PASSWORD="$(head -c 32 /dev/urandom | base64)" ntfy user add --ignore-exists usv' >/dev/null 2>&1 \
  || { echo "Fehler: Konto usv konnte nicht angelegt werden."; exit 1; }
docker exec "$NTFY" ntfy access usv "$THEMA" write-only >/dev/null 2>&1 \
  || { echo "Fehler: Rechte konnten nicht gesetzt werden."; exit 1; }

AUSGABE=$(docker exec "$NTFY" ntfy token add --label=usv-waechter usv 2>&1) \
  || { echo "Fehler: Token konnte nicht erzeugt werden."; exit 1; }
TOKEN=$(printf '%s\n' "$AUSGABE" | grep -o 'tk_[A-Za-z0-9]*' | head -n 1)
unset AUSGABE
[ "${#TOKEN}" -ge 20 ] || { echo "Fehler: In der Antwort von ntfy war kein Token."; exit 1; }

REST=$(grep -v '^NTFY_TOKEN=' "$ORDNER/.env" || true)    # übrige Einstellungen behalten
{ [ -z "$REST" ] || printf '%s\n' "$REST"; printf 'NTFY_TOKEN=%s\n' "$TOKEN"; } > "$ORDNER/.env"
unset REST TOKEN
echo "Fertig: Token liegt in $ORDNER/.env"
NAS
} | nas "sh -s -- '$NAS_ORDNER' '$NTFY_CONTAINER'"
