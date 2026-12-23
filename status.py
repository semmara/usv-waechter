#!/usr/bin/env python3
"""Statusansicht des USV-Wächters: eine Seite, nur lesen. Kennt weder Token noch USV, nur die Datei puls.json."""
import http.client
import http.server
import json
import math
import os
import signal
import sys
import threading
import time
from html import escape

PULS_DATEI = os.environ.get("PULS_DATEI", "/run/usv/puls.json")
ADRESSE = os.environ.get("STATUS_ADRESSE", "0.0.0.0")
PORT = int(os.environ.get("STATUS_PORT", "2587"))
VERALTET = 60            # Sekunden ohne Lebenszeichen des Wächters

SEITE = """<!DOCTYPE html>
<html lang="de"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="refresh" content="10">
<title>USV: {titel}</title>
<style>
:root {{ color-scheme: light dark; --bg:#f4f5f7; --karte:#fff; --text:#1c1f24; --leise:#5c6470; --linie:#dfe2e7;
  --gut:#1a7f43; --warn:#9a5b00; --schlecht:#b3261e; }}
@media (prefers-color-scheme: dark) {{ :root {{ --bg:#15171a; --karte:#1f2226; --text:#eceef1; --leise:#a3abb6;
  --linie:#343940; --gut:#5fd08a; --warn:#f0b04a; --schlecht:#ff8a80; }} }}
* {{ box-sizing: border-box; }}
body {{ margin:0; padding:1.25rem 1rem; background:var(--bg); color:var(--text);
  font:16px/1.5 system-ui, -apple-system, "Segoe UI", sans-serif; }}
main {{ max-width:36rem; margin:0 auto; display:grid; gap:1rem; }}
section {{ background:var(--karte); border:1px solid var(--linie); border-radius:.75rem; padding:1rem 1.25rem; }}
h1 {{ margin:0; font-size:1.75rem; line-height:1.25; }}
h2 {{ margin:0 0 .5rem; font-size:1rem; }}
p {{ margin:.35rem 0 0; }}
.gut {{ color:var(--gut); }} .warn {{ color:var(--warn); }} .schlecht {{ color:var(--schlecht); }}
.leise {{ color:var(--leise); font-size:.875rem; }}
dl {{ margin:0; display:grid; grid-template-columns:auto 1fr; gap:.4rem 1rem; }}
dt {{ color:var(--leise); }} dd {{ margin:0; text-align:right; font-variant-numeric:tabular-nums; overflow-wrap:anywhere; }}
ol {{ list-style:none; margin:0; padding:0; }}
li {{ padding:.5rem 0; border-top:1px solid var(--linie); }} li:first-child {{ border-top:0; }}
li time, dd small {{ display:block; }}
</style></head><body><main>
<section><h1 class="{farbe}">{titel}</h1>{hinweise}<p class="leise">{stand}</p></section>
{werte}<section><h2>Letzte Ereignisse</h2>{ereignisse}</section>
</main></body></html>
"""


def uhrzeit(ts):
    return time.strftime("%d.%m.%Y, %H:%M:%S Uhr", time.localtime(ts))


def einheit(werte, name, form, teiler=1):
    try:
        wert = float(werte[name])
    except (KeyError, ValueError):
        return "unbekannt"
    return form.format(wert / teiler) if math.isfinite(wert) else "unbekannt"


def datum(text):
    """2021/09/19 -> 19.09.2021, andere Schreibweisen bleiben."""
    t = text.replace("-", "/").split("/")
    return f"{t[2]}.{t[1]}.{t[0]}" if len(t) == 3 and len(t[0]) == 4 else text


def puls_lesen():
    try:
        with open(PULS_DATEI, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def seite():
    p = puls_lesen()
    if not p:
        return SEITE.format(titel="Keine Daten", farbe="schlecht", hinweise="<p>Der Wächter läuft nicht oder startet gerade.</p>",
                            stand="Aktualisiert sich alle 10 Sekunden", werte="", ereignisse="<p>Keine</p>")
    w, status = p["werte"], p["werte"].get("ups.status", "").split()
    hinweise = []
    if time.time() - p["zeit"] > VERALTET:
        titel, farbe = "Wächter antwortet nicht", "schlecht"
        hinweise.append("Die Anzeige ist veraltet, Änderungen werden gerade nicht gemeldet.")
    elif p["weg_seit"]:
        titel, farbe = "USV nicht erreichbar", "schlecht"
        hinweise.append(f"Seit {uhrzeit(p['weg_seit'])}. Die Werte unten sind die zuletzt gelesenen.")
    elif not status:
        titel, farbe = "Noch keine USV-Daten", "warn"
    elif "OB" in status:
        titel, farbe = "Stromausfall, USV läuft auf Akku", "schlecht"
        if p["ausfall_seit"]:
            hinweise.append(f"Seit {uhrzeit(p['ausfall_seit'])}")
    else:
        titel, farbe = "Netzbetrieb", "gut"
    if "LB" in status:
        hinweise.append("Akku fast leer")
    if p["rb_seit"]:
        hinweise.append("Akku ersetzen: Akkustand und Restlaufzeit sind nicht verlässlich.")
        farbe = "warn" if farbe == "gut" else farbe
    if p["wartend"]:
        hinweise.append(f"{p['wartend']} Nachricht(en) warten auf Zustellung an ntfy.")
    if p.get("haupt_weg_seit"):
        hinweise.append(f"Dein Haupt-ntfy ist seit {uhrzeit(p['haupt_weg_seit'])} gestört ({p['haupt_fehler']}). "
                        "Meldungen gehen über einen Ausweichserver, falls eingetragen.")
        farbe = "warn" if farbe == "gut" else farbe
    for fehler in p.get("konfig_fehler", ()):
        hinweise.append(f"Falsche Einstellung in der .env: {fehler}")
        farbe = "warn" if farbe == "gut" else farbe
    if p.get("speicher_fehler"):
        hinweise.append("Der Ordner data ist nicht beschreibbar: Nach einem Neustart können Meldungen fehlen oder doppelt kommen.")
        farbe = "warn" if farbe == "gut" else farbe
    if not p["abfrage_ok"] and not p["weg_seit"]:
        hinweise.append("Die letzte Abfrage der USV ist fehlgeschlagen.")
    zeilen = [
        ("Akkustand", einheit(w, "battery.charge", "{:.0f} %")),
        ("Restlaufzeit", einheit(w, "battery.runtime", "ca. {:.0f} Min.", 60)),
        ("Auslastung", einheit(w, "ups.load", "{:.0f} %")),
        ("Netzspannung", einheit(w, "input.voltage", "{:.0f} V")),
        ("Status der USV", p.get("status_text", "unbekannt"), w.get("ups.status")),
        ("Hinweis der USV", p.get("alarm_text") or "keiner", w.get("ups.alarm")),
        ("Akku-Datum laut USV", datum(w.get("battery.date", "unbekannt"))),
        ("Modell", " ".join(x for x in (w.get("ups.mfr"), w.get("ups.model")) if x) or "unbekannt"),
    ]
    liste = "".join(f'<li>{escape(e["titel"])}<time class="leise">{uhrzeit(e["zeit"])}</time></li>'
                    for e in reversed(p["ereignisse"][-20:]))
    return SEITE.format(
        titel=titel, farbe=farbe, hinweise="".join(f"<p>{escape(h)}</p>" for h in hinweise),
        stand="Werte von: " + (uhrzeit(p["werte_zeit"]) if p["werte_zeit"] else "noch nie gelesen"),
        werte="<section><dl>" + "".join(
            f"<dt>{k}</dt><dd>{escape(v)}"
            + (f'<small class="leise">Original: {escape(original[0])}</small>' if original and original[0] else "")
            + "</dd>" for k, v, *original in zeilen) + "</dl></section>\n",
        ereignisse=f"<ol>{liste}</ol>" if liste else "<p>Keine</p>")


class Anfrage(http.server.BaseHTTPRequestHandler):
    timeout = 10
    server_version, sys_version = "usv-status", ""

    def do_GET(self):
        if self.path != "/":
            self.send_error(404)
            return
        inhalt = seite().encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(inhalt)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy",
                         "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(inhalt)

    def log_message(self, *_):
        pass


def gesund():
    try:
        c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=5)
        c.request("GET", "/")
        return 0 if c.getresponse().status == 200 else 1
    except OSError:
        return 1


if __name__ == "__main__":
    if sys.argv[1:] == ["--gesund"]:
        sys.exit(gesund())
    server = http.server.ThreadingHTTPServer((ADRESSE, PORT), Anfrage)
    server.daemon_threads = True
    signal.signal(signal.SIGTERM, lambda *_: threading.Thread(target=server.shutdown).start())
    print(f"Statusansicht auf Port {PORT}", flush=True)
    server.serve_forever()
