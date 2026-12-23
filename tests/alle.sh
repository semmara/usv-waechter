#!/usr/bin/env bash
# Baut das Image und spielt alle Ereignisse in 6 abgeschotteten Containern gleichzeitig durch, ohne Server und USV.
set -e
cd "$(dirname "$0")/.."
docker build -q -t usv-waechter:test . >/dev/null
TESTS=$(grep -o 'def test_[a-z0-9_]*' tests/test_waechter.py | sed 's/def /Ereignisse./')
PIDS=""
for g in 0 1 2 3 4 5; do
  # xargs statt Wortzerlegung: verhält sich in bash und zsh gleich
  printf '%s\n' "$TESTS" | awk -v g=$g 'NR % 6 == g' | xargs \
    docker run --rm --user 1000:1000 --read-only --cap-drop ALL --security-opt no-new-privileges --memory 256m \
      --tmpfs /tmp:size=8m -e WAECHTER=/app/waechter.py -v "$PWD/tests:/tests:ro" \
      usv-waechter:test python -B /tests/test_waechter.py &
  PIDS="$PIDS $!"
done
rc=0; for p in $(echo $PIDS); do wait "$p" || rc=1; done
ANZAHL=$(printf '%s\n' "$TESTS" | wc -l | tr -d ' ')
[ $rc = 0 ] && echo "$ANZAHL Tests, alle bestanden" || echo "$ANZAHL Tests, FEHLER"
exit $rc
