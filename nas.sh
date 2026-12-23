# Gemeinsamer Teil der Skripte (bash und zsh): liest deploy.env und stellt nas() bereit.
# NAS_HOST beim Aufruf geht vor:  NAS_HOST=192.168.1.10 ./deploy.sh
_host=${NAS_HOST:-}
[ ! -f "$HIER/deploy.env" ] || . "$HIER/deploy.env"
NAS_HOST=${_host:-${NAS_HOST:-}}
if [ -z "$NAS_HOST" ] || [ -z "${NAS_USER:-}" ]; then
  echo "Zuerst deploy.env.example nach deploy.env kopieren und anpassen." >&2; exit 1
fi
NAS_ORDNER=${NAS_ORDNER:-/volume1/docker/usv-waechter}
NTFY_CONTAINER=${NTFY_CONTAINER:-ntfy}
nas() { ssh -p "${NAS_PORT:-22}" -o BatchMode=yes "$NAS_USER@$NAS_HOST" "$@"; }

# Bricht ab, wenn der Server nicht erreichbar ist oder der SSH-Benutzer Docker dort nicht benutzen darf
docker_pruefen() {
  nas true || { echo "Der Server ist per SSH nicht erreichbar (Zugang: deploy.env)." >&2; exit 1; }
  nas 'docker info >/dev/null 2>&1' || {
    echo "Der Benutzer $NAS_USER kann Docker auf dem Server nicht benutzen. Er braucht das Recht ohne sudo, siehe README." >&2; exit 1; }
}

# Shell-Funktion für den Server: wert NAME DATEI liest aus der .env wie Compose (Anführungszeichen, Kommentar, letzter gilt)
WERT=$(cat <<'FN'
wert() {
  sed -n "s/^[[:space:]]*\(export[[:space:]][[:space:]]*\)\{0,1\}$1[[:space:]]*=[[:space:]]*//p" "$2" | tail -n 1 | tr -d '\r' \
    | sed -e 's/^"\([^"]*\)".*/\1/;t' -e "s/^'\([^']*\)'.*/\1/;t" -e 's/^#.*//' -e 's/[[:space:]]#.*//' -e 's/[[:space:]]*$//'
}
FN
)
