#!/usr/bin/env bash
# Erzeugt das geheime Thema für den öffentlichen Ersatz-Server (z. B. ntfy.sh) und schreibt es in die .env.
# Der Name wirkt wie ein Passwort: Wer ihn kennt, kann mitlesen. Er wird deshalb nicht angezeigt,
# sondern in die Zwischenablage gelegt, zum Einfügen in der ntfy-App.
#
# Erneut ausführen = dasselbe Thema noch einmal in die Zwischenablage legen.
set -e
HIER=$(cd "$(dirname "$0")" && pwd); . "$HIER/nas.sh"
if command -v pbcopy >/dev/null; then ablage() { pbcopy; }
elif command -v wl-copy >/dev/null; then ablage() { wl-copy; }
elif command -v xclip >/dev/null; then ablage() { xclip -selection clipboard; }
else echo "Keine Zwischenablage gefunden (pbcopy, wl-copy oder xclip)." >&2; exit 1; fi

THEMA=$({ printf '%s\n' "$WERT"; cat <<'NAS'
set -eu
umask 077
ENVDATEI=$1/.env
[ -f "$ENVDATEI" ] || { echo "Fehler: .env fehlt auf dem Server." >&2; exit 1; }
THEMA=$(wert NTFY_ERSATZ_THEMA "$ENVDATEI")
if [ -z "$THEMA" ]; then
  THEMA="usv-$(head -c 20 /dev/urandom | od -An -tx1 | tr -d ' \n')"
  REST=$(grep -v '^NTFY_ERSATZ_THEMA=' "$ENVDATEI" || true)
  printf '%s\nNTFY_ERSATZ_THEMA=%s\n' "$REST" "$THEMA" > "$ENVDATEI"
fi
if [ -z "$(wert NTFY_ERSATZ_URL "$ENVDATEI")" ]; then      # ohne Adresse bliebe der Ersatz ausgeschaltet
  REST=$(grep -v '^NTFY_ERSATZ_URL=' "$ENVDATEI")
  printf '%s\nNTFY_ERSATZ_URL=https://ntfy.sh\n' "$REST" > "$ENVDATEI"
  echo "NTFY_ERSATZ_URL=https://ntfy.sh eingetragen. Wirksam wird das mit deploy.sh oder \"docker compose up -d\"." >&2
fi
printf '%s' "$THEMA"
NAS
} | nas "sh -s -- '$NAS_ORDNER'")
[ "${#THEMA}" -ge 24 ] || { echo "Fehler: kein ausreichend langes Thema erhalten." >&2; exit 1; }
printf '%s' "$THEMA" | ablage
unset THEMA
echo "Fertig: Das geheime Thema steht in der .env auf dem Server und liegt in der Zwischenablage."
echo "Jetzt in der ntfy-App abonnieren: Thema einfügen, \"Use another server\" einschalten, die Adresse aus NTFY_ERSATZ_URL eintragen (meist https://ntfy.sh)."
