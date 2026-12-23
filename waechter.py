#!/usr/bin/env python3
"""USV-Wächter: liest den USV-Status vom NUT-Server und meldet Änderungen über ntfy.

Nur Standardbibliothek. Es wird ausschließlich gelesen (LIST VAR), nie ein Befehl an die USV geschickt.
"""
import http.client
import json
import math
import os
import re
import signal
import socket
import sys
import threading
import time
from urllib.parse import urlsplit

NUT_HOST = os.environ.get("NUT_HOST", "127.0.0.1")
NUT_PORT = int(os.environ.get("NUT_PORT", "3493"))
NUT_USV = os.environ.get("NUT_USV", "ups")
NTFY_URL = os.environ.get("NTFY_URL", "").strip()
NTFY_THEMA = os.environ.get("NTFY_THEMA", "usv")
NTFY_ZWEIT_URL = os.environ.get("NTFY_ZWEIT_URL", "").strip()     # zweiter eigener Server, leer = keiner
NTFY_ZWEIT_THEMA = os.environ.get("NTFY_ZWEIT_THEMA", "").strip() # leer = wie NTFY_THEMA
NTFY_ERSATZ_URL = os.environ.get("NTFY_ERSATZ_URL", "").strip()   # leer = kein Ersatz-Server
TOKEN_DATEI = os.environ.get("TOKEN_DATEI", "/run/secrets/usv.env")
DATEN = os.environ.get("DATEN", "/data")



def intervall_lesen():
    """Sekunden zwischen zwei Abfragen, 1 bis 30: darunter würden Server überlastet, darüber gälte der Wächter als tot."""
    try:
        wert = float(os.environ.get("INTERVALL", "10"))
    except ValueError:
        return 10.0
    return min(30.0, max(INTERVALL_MIN, wert)) if math.isfinite(wert) else 10.0


INTERVALL_MIN = float(os.environ.get("INTERVALL_MIN", "1"))     # kleiner nur für die Tests
INTERVALL = intervall_lesen()
BESTAETIGEN = int(os.environ.get("BESTAETIGEN", "3"))           # so oft hintereinander LB/RB im Netzbetrieb
RB_ENTWARNEN = int(os.environ.get("RB_ENTWARNEN", "30"))        # so oft ohne RB bis zur Entwarnung
FEHLVERSUCHE = int(os.environ.get("FEHLVERSUCHE", "6"))         # so viele Fehlversuche bis "nicht erreichbar"
ERINNERUNG = float(os.environ.get("ERINNERUNG", str(7 * 86400)))  # Abstand der Erinnerung "Akku ersetzen"
STAU_MAX = float(os.environ.get("STAU_MAX", "900"))             # so lange darf Unzugestelltes liegen (Healthcheck)

ERSATZ_NACH = float(os.environ.get("ERSATZ_NACH", "120"))        # so lange warten Meldungen normaler Priorität

BOOT_ID_DATEI = os.environ.get("BOOT_ID_DATEI", "/proc/sys/kernel/random/boot_id")
PROC_STAT = os.environ.get("PROC_STAT", "/proc/stat")
PULS_DATEI = os.environ.get("PULS_DATEI", "/run/usv/puls.json")

HAUPT_PRUEFEN = float(os.environ.get("HAUPT_PRUEFEN", "300"))    # so oft den Hauptserver prüfen, gestört öfter
SENDEFEHLER_RUHE = float(os.environ.get("SENDEFEHLER_RUHE", "600"))  # so lange bleibt ein Fehler beim Senden sichtbar

ZEITLIMIT = 4            # Sekunden je Verbindung
ANTWORTLIMIT = 10        # Sekunden auf die Antwort von ntfy, großzügig: ein Abbruch führt zu doppelten Meldungen
WARTESCHLANGE_MAX = 500
EREIGNISSE_MAX = 50      # für die Statusansicht
NORMAL, HOCH, HOECHSTE = 3, 4, 5
ZIEL_NAMEN = {"haupt": "ntfy", "zweit": "Zweitserver", "ersatz": "Ersatz-Server"}
ANZEIGEN = ("ups.status", "ups.alarm", "ups.mfr", "ups.model", "ups.load", "battery.charge", "battery.runtime",
            "battery.date", "input.voltage")


# Kürzel von NUT in Klartext, in der Reihenfolge der Anzeige. ALARM steht nur da, wenn sonst nichts den Grund nennt.
STATUS_TEXTE = {
    "OL": "Strom ist da", "OB": "Stromausfall, läuft auf Akku", "LB": "Akku fast leer", "HB": "Akkustand hoch",
    "RB": "Akku muss ersetzt werden", "CHRG": "Akku lädt", "DISCHRG": "Akku entlädt sich",
    "OVER": "USV überlastet", "TRIM": "senkt zu hohe Netzspannung", "BOOST": "hebt zu niedrige Netzspannung an",
    "BYPASS": "Umgehung aktiv, kein Schutz durch den Akku", "CAL": "Akku-Test läuft", "OFF": "USV-Ausgang ist aus",
    "FSD": "USV wird gleich abgeschaltet", "WAIT": "wartet noch auf Daten der USV",
}
ALARM_TEXTE = {"replace battery!": "Akku ersetzen!", "no battery installed!": "Kein Akku eingebaut!",
               "low battery!": "Akku fast leer!", "output overload!": "USV überlastet!"}
FEHLER_TEXTE = {
    "DATA-STALE": "keine aktuellen Daten von der USV", "DRIVER-NOT-CONNECTED": "keine Verbindung zur USV",
    "UNKNOWN-UPS": "USV-Name unbekannt", "ACCESS-DENIED": "Zugriff verweigert",
}


class NutFehler(Exception):
    """NUT-Server antwortet, liefert aber keinen brauchbaren USV-Status."""


def log(text):
    print(time.strftime("%Y-%m-%d %H:%M:%S"), text, flush=True)


# ---------------------------------------------------------------- Formatierung

def uhrzeit(ts):
    return time.strftime("%d.%m.%Y, %H:%M:%S Uhr", time.localtime(ts))


def dauer(sekunden):
    s = max(0, int(round(sekunden)))
    if s < 60:
        return f"{s} Sek."
    if s < 3600:
        return f"{s // 60} Min. {s % 60} Sek." if s < 600 and s % 60 else f"{s // 60} Min."
    if s < 86400:
        return f"{s // 3600} Std. {s % 3600 // 60} Min."
    return f"{s // 86400} Tg. {s % 86400 // 3600} Std."


def zahl(werte, name):
    try:
        wert = float(werte[name])
    except (KeyError, ValueError):
        return None
    return wert if math.isfinite(wert) else None    # "inf" und "nan" sind für Python gültige Zahlen


def akku_text(werte):
    """Akkustand und Restlaufzeit; was die USV nicht liefert, steht als unbekannt da."""
    stand, rest = zahl(werte, "battery.charge"), zahl(werte, "battery.runtime")
    return (f"Akkustand: {f'{stand:.0f} %' if stand is not None else 'unbekannt'}\n"
            f"Restlaufzeit: {'ca. ' + dauer(rest) if rest is not None and rest >= 0 else 'unbekannt'}")


def status_text(status):
    """'ALARM OL RB' -> 'Strom ist da, Akku muss ersetzt werden'. Unbekannte Kürzel bleiben sichtbar."""
    kuerzel = status.split()
    teile = [text for k, text in STATUS_TEXTE.items() if k in kuerzel]
    teile += [f"unbekannter Status „{k}“" for k in kuerzel if k not in STATUS_TEXTE and k != "ALARM"]
    if "ALARM" in kuerzel and not {"RB", "LB", "OB", "OVER"} & set(kuerzel):
        teile.append("USV meldet eine Störung")
    return ", ".join(teile) or "unbekannt"


def alarm_text(alarm):
    return ALARM_TEXTE.get(alarm.strip().lower(), alarm.strip())


# ---------------------------------------------------------------- NUT (nur lesen)

VAR_ZEILE = re.compile(r'^VAR \S+ (\S+) "((?:[^"\\]|\\.)*)"$')


def usv_lesen():
    """Alle Variablen der USV als dict. OSError: Server weg. NutFehler: USV weg."""
    ende = time.monotonic() + 2 * ZEITLIMIT
    werte = {}
    with socket.create_connection((NUT_HOST, NUT_PORT), ZEITLIMIT) as s:
        s.settimeout(ZEITLIMIT)
        s.sendall(f"LIST VAR {NUT_USV}\n".encode())
        puffer = b""
        fertig = False
        while not fertig:
            block = s.recv(4096)
            if not block:
                raise OSError("Verbindung vorzeitig beendet")
            puffer += block
            if time.monotonic() > ende or len(puffer) > 262144:
                raise OSError("Antwort unvollständig")
            *zeilen, puffer = puffer.split(b"\n")
            for roh in zeilen:
                zeile = roh.decode("utf-8", "replace").strip()
                if zeile.startswith("ERR"):
                    code = zeile[4:].split(" ")[0][:40]
                    raise NutFehler(f"{FEHLER_TEXTE.get(code, 'Fehlermeldung')}, Code {code}")
                treffer = VAR_ZEILE.match(zeile)
                if treffer:
                    werte[treffer[1]] = re.sub(r"\\(.)", r"\1", treffer[2])
                elif zeile.startswith("END LIST"):
                    fertig = True
        try:
            s.sendall(b"LOGOUT\n")
        except OSError:
            pass
    status = werte.get("ups.status", "").split()
    if "OL" not in status and "OB" not in status:
        raise NutFehler(status_text(" ".join(status))[:120] if status else "kein Status")
    return werte


# ---------------------------------------------------------------- ntfy

def geheim_lesen(name):
    """Wert aus der .env oder None. Schreibweise wie bei Compose: Anführungszeichen, Kommentar, letzter Eintrag gilt."""
    gefunden = None
    try:
        with open(TOKEN_DATEI, encoding="utf-8") as f:
            for zeile in f:
                treffer = re.match(rf"\s*(?:export\s+)?{name}\s*=\s*(.*)", zeile)
                if not treffer:
                    continue
                wert = treffer[1].strip()
                if wert[:1] in ('"', "'"):
                    wert = wert[1:].split(wert[0], 1)[0]
                else:
                    wert = re.split(r"\s#", wert)[0].strip()
                if re.fullmatch(r"[A-Za-z0-9_-]+", wert):
                    gefunden = wert
    except OSError as e:
        raise ValueError(f".env nicht lesbar ({e.strerror}), Besitzer und PUID/PGID prüfen") from None
    return gefunden


def adresse_fehler(url):
    """Was an einer ntfy-Adresse nicht stimmt, sonst None."""
    try:
        a = urlsplit(url)
        a.port      # löst bei ungültigem Port ValueError aus
    except ValueError:
        return "ungültige Adresse"
    if a.scheme not in ("http", "https") or not a.hostname:
        return "die Adresse muss mit https:// oder http:// beginnen"
    if a.path not in ("", "/") or a.query or a.fragment or a.username:
        return "nur Server und Port angeben, ohne Pfad oder Zugangsdaten"
    return None


def konfig_fehler():
    """Falsch eingetragene ntfy-Adressen, für Log, Statusansicht und Healthcheck."""
    adressen = (("NTFY_URL", NTFY_URL, True), ("NTFY_ZWEIT_URL", NTFY_ZWEIT_URL, False),
                ("NTFY_ERSATZ_URL", NTFY_ERSATZ_URL, False))
    return [f"{name}: {adresse_fehler(url)}" for name, url, pflicht in adressen
            if (url or pflicht) and adresse_fehler(url)]


def ntfy_ziel(ziel):
    """(Adresse, Thema, Token). Jeder Server bekommt nur seine eigenen Zugangsdaten."""
    if ziel == "haupt":
        url, thema, token = NTFY_URL, NTFY_THEMA, geheim_lesen("NTFY_TOKEN")
    elif ziel == "zweit":
        url, thema, token = NTFY_ZWEIT_URL, NTFY_ZWEIT_THEMA or NTFY_THEMA, geheim_lesen("NTFY_ZWEIT_TOKEN")
    else:
        url, thema, token = NTFY_ERSATZ_URL, geheim_lesen("NTFY_ERSATZ_THEMA"), geheim_lesen("NTFY_ERSATZ_TOKEN")
    if adresse_fehler(url):
        raise ValueError(adresse_fehler(url))
    if ziel == "ersatz":    # öffentlicher Server: geheimes Thema Pflicht, nie auf das erratbare Hauptthema ausweichen
        if not thema:
            raise ValueError("kein NTFY_ERSATZ_THEMA in der .env")
    elif not token:
        raise ValueError(f"kein gültiger {'NTFY_TOKEN' if ziel == 'haupt' else 'NTFY_ZWEIT_TOKEN'} in der .env")
    return url, thema, token


def ntfy_anfrage(url, token, methode, pfad, daten=None):
    """HTTP-Status. http.client folgt keinen Weiterleitungen, der Token bleibt beim Ziel."""
    adresse = urlsplit(url)
    klasse = http.client.HTTPSConnection if adresse.scheme == "https" else http.client.HTTPConnection
    # Port immer angeben: sonst hält http.client das Ende einer IPv6-Adresse für den Port
    port = adresse.port or (443 if adresse.scheme == "https" else 80)
    verbindung = klasse(adresse.hostname, port, timeout=ZEITLIMIT)
    kopf = {"Authorization": "Bearer " + token} if token else {}
    if daten is not None:
        kopf["Content-Type"] = "application/json"
    try:
        verbindung.connect()
        verbindung.sock.settimeout(ANTWORTLIMIT)
        verbindung.request(methode, pfad, None if daten is None else json.dumps(daten).encode(), kopf)
        return verbindung.getresponse().status      # mit dem Status ist entschieden, ob ntfy angenommen hat
    finally:
        verbindung.close()


def ntfy_senden(nachricht, ziel="haupt"):
    url, thema, token = ntfy_ziel(ziel)
    text = f"{nachricht['text']}\nZeit: {uhrzeit(nachricht['zeit'])}"
    if time.time() - nachricht["zeit"] > 120:
        text += " (verspätet zugestellt)"
    if ziel != "haupt":
        text += f"\nÜber den {ZIEL_NAMEN[ziel]} gesendet, dein Haupt-ntfy ist gerade nicht erreichbar."
    daten = {"topic": thema, "title": nachricht["titel"], "message": text,
             "priority": nachricht["prio"], "tags": [nachricht["symbol"]]}
    if nachricht.get("id"):     # gleiche Kennung bei Wiederholung: die App ersetzt die Meldung, statt sie zu doppeln
        daten["sequence_id"] = nachricht["id"]
    return ntfy_anfrage(url, token, "POST", "/", daten)


def fehler_text(e):
    """Nur die Fehlerart, nie Kopfzeilen oder Token. ValueError stammt aus ntfy_ziel und ist unbedenklich."""
    return getattr(e, "strerror", None) or (str(e) if type(e) is ValueError else type(e).__name__)


def versuchen(nachricht, ziel="haupt"):
    """(HTTP-Status oder None, Fehlertext oder None). Ein Fehler darf den Wächter nie beenden."""
    try:
        status = ntfy_senden(nachricht, ziel)
        return status, None if status == 200 else f"HTTP {status}"
    except Exception as e:
        return None, fehler_text(e)


# ---------------------------------------------------------------- Zustand

LEER = {
    "boot_id": None,           # Kennung des letzten NAS-Starts
    "ausfall_seit": None,      # Stromausfall gemeldet, Beginn
    "ausfall_ungenau": False,  # Beobachtung war unterbrochen, Dauer ist nur eine Obergrenze
    "lb_gemeldet": False,
    "rb_seit": None,
    "rb_zuletzt": None,        # letzte Meldung oder Erinnerung
    "weg_seit": None,          # USV/NUT als nicht erreichbar gemeldet, Beginn
    "warteschlange": [],
    "ereignisse": [],          # die letzten Meldungen für die Statusansicht
}


class Waechter:
    def __init__(self):
        self.pfad = os.path.join(DATEN, "zustand.json")
        self.ende_pfad = os.path.join(DATEN, "beendet")     # Vermerk über das geordnete Ende, solange gestoppt
        self.sperre = threading.RLock()     # schützt den Zustand: Abfrage und Versand laufen getrennt
        self.ende = False   # einfacher Schalter: ein Event darf der Signal-Handler nicht setzen (Deadlock möglich)
        self.wecker = threading.Event()     # weckt den Versand
        self.z = self.laden()
        self.gesichert = json.dumps(self.z)
        self.lb_an = self.lb_aus = self.rb_an = self.rb_aus = 0
        self.fehler = 0
        self.fehler_seit = None
        self.erste_abfrage_nach_neustart = False
        self.sende_pause = 0        # Backoff in Sekunden
        self.sende_ab = 0           # monotonic, frühester nächster Versuch
        self.gemeldet = 0           # zählt Meldungen, damit der Versand neue während eines Versuchs bemerkt
        self.ziel_fehler = {}       # letzter Fehler je Server, damit er nur einmal im Log steht
        self.haupt_weg_seit = None  # Hauptserver gestört, auch wenn ein Ausweichserver einspringt
        self.haupt_nur_senden = False   # Störung zeigt sich nur beim Senden (z. B. fehlendes Recht)
        self.sendefehler_bis = 0        # monotonic, bis dahin hebt eine geglückte Prüfung die Störung nicht auf
        self.konfig = konfig_fehler()
        self.speicher_fehler = self.puls_fehler = False
        self.werte = {}             # letzte gelesene USV-Werte, für die Statusansicht
        self.werte_zeit = None
        self.abfrage_zeit = time.time()     # letzte Runde der Abfrage, für den Healthcheck

    def laden(self):
        zustand = json.loads(json.dumps(LEER))
        try:
            with open(self.pfad, encoding="utf-8") as f:
                zustand.update({k: v for k, v in json.load(f).items() if k in LEER})
        except FileNotFoundError:
            log("Kein gespeicherter Zustand, erster Start")
        except OSError as e:        # weiterlaufen: Meldungen sind wichtiger als das Gedächtnis
            log(f"Ordner data nicht lesbar ({e.strerror}): Er muss dem Benutzer aus PUID/PGID gehören")
        except (ValueError, AttributeError) as e:
            log(f"Zustand unlesbar, beginne neu: {type(e).__name__}")
            try:
                os.replace(self.pfad, self.pfad + ".defekt")
            except OSError:
                pass
        return zustand

    def sichern(self):
        """Nur bei Änderungen schreiben, atomar. Ohne Schreibzugriff läuft der Wächter weiter."""
        inhalt = json.dumps(self.z, ensure_ascii=False)
        if inhalt == self.gesichert:
            return
        try:
            with open(self.pfad + ".neu", "w", encoding="utf-8") as f:
                f.write(inhalt)
                f.flush()
                os.fsync(f.fileno())
            os.replace(self.pfad + ".neu", self.pfad)
            self.gesichert = inhalt
            self.speicher_fehler = False
        except OSError as e:
            if not self.speicher_fehler:
                log(f"Zustand nicht speicherbar: {e.strerror}")
            self.speicher_fehler = True

    def melden(self, titel, text, prio, symbol):
        log(f"Meldung (Priorität {prio}): {titel}")
        self.z["warteschlange"].append(
            {"titel": titel, "text": text, "prio": prio, "symbol": symbol, "zeit": time.time(),
             "id": os.urandom(8).hex()})
        del self.z["warteschlange"][:-WARTESCHLANGE_MAX]
        self.z["ereignisse"].append({"titel": titel, "prio": prio, "zeit": time.time()})
        del self.z["ereignisse"][:-EREIGNISSE_MAX]
        self.sende_pause = self.sende_ab = 0    # Neues sofort versuchen
        self.gemeldet += 1

    # ------------------------------------------------------------ Geordnetes Ende

    def ende_vermerken(self):
        """Eigene Datei und sofort beim Stoppsignal: gilt auch, wenn Docker den Prozess danach hart beendet."""
        if os.path.exists(self.ende_pfad):
            return
        try:
            with open(self.ende_pfad, "w", encoding="ascii") as f:
                f.write(str(time.time()))
                f.flush()
                os.fsync(f.fileno())
        except OSError:
            pass

    def ende_lesen(self):
        try:
            with open(self.ende_pfad, encoding="ascii") as f:
                return float(f.read())
        except (OSError, ValueError):
            return None

    def ende_loeschen(self):
        try:
            os.remove(self.ende_pfad)
        except FileNotFoundError:
            pass
        except OSError as e:
            log(f"Vermerk über das Ende nicht löschbar: {e.strerror}")

    # ------------------------------------------------------------ NAS-Start

    def start_pruefen(self):
        z = self.z
        beendet = self.ende_lesen()
        if z["ausfall_seit"]:
            z["ausfall_ungenau"] = True
        try:
            with open(BOOT_ID_DATEI, encoding="ascii") as f:
                boot_id = f.read().strip()
        except OSError:
            log("Boot-Kennung nicht lesbar, NAS-Neustarts werden nicht erkannt")
            return
        vorher, z["boot_id"] = z["boot_id"], boot_id
        if vorher is None or vorher == boot_id:
            return
        self.erste_abfrage_nach_neustart = True
        gestartet = self.boot_zeit()
        if beendet and z["ausfall_seit"]:
            titel = "NAS neu gestartet (nach Stromausfall)"
            text = (f"Der Wächter wurde während des Akkubetriebs geordnet beendet ({uhrzeit(beendet)}), "
                    "vermutlich durch den sicheren Modus von DSM.")
        elif beendet and gestartet and gestartet - beendet > 1800:
            titel = "NAS neu gestartet (Ursache unklar)"
            text = (f"Der Wächter war schon seit {uhrzeit(beendet)} geordnet beendet. "
                    "Ob das NAS sauber neu gestartet wurde oder ausgefallen ist, lässt sich nicht sagen.")
        elif beendet:
            titel = "NAS neu gestartet (sauber)"
            text = f"Das NAS wurde geordnet heruntergefahren, der Wächter endete {uhrzeit(beendet)}."
        else:
            titel = "NAS neu gestartet (vermutlich harter Ausfall)"
            text = "Der Wächter wurde vorher nicht geordnet beendet. Das spricht für Stromverlust oder Absturz."
            if z["ausfall_seit"]:
                text += f" Zuvor lief die USV auf Akku, seit {uhrzeit(z['ausfall_seit'])}."
        if gestartet:
            text += f"\nNAS gestartet: {uhrzeit(gestartet)}"
        self.melden(titel, text, NORMAL, "arrows_counterclockwise")

    @staticmethod
    def boot_zeit():
        try:
            with open(PROC_STAT, encoding="ascii") as f:
                for zeile in f:
                    if zeile.startswith("btime "):
                        return int(zeile.split()[1])
        except (OSError, ValueError):
            pass
        return None

    # ------------------------------------------------------------ USV auswerten

    def abfragen(self):
        """Liest die USV und merkt sich das Ergebnis dauerhaft, bevor der Versand es zu sehen bekommt."""
        try:
            werte, stoerung = usv_lesen(), None
        except NutFehler as e:
            stoerung = ("USV nicht erreichbar",
                        f"Der NUT-Server läuft, liefert aber keinen gültigen USV-Status ({e}). "
                        "USB-Kabel und USV prüfen.")
        except OSError as e:
            stoerung = ("NUT-Server nicht erreichbar",
                        f"Der USV-Dienst des NAS antwortet nicht ({e.strerror or e}).")
        with self.sperre:
            if stoerung:
                self.nicht_erreichbar(*stoerung)
            else:
                self.werte, self.werte_zeit = werte, time.time()
                self.auswerten(werte)
            self.abfrage_zeit = time.time()
            self.sichern()

    def nicht_erreichbar(self, titel, text):
        z, jetzt = self.z, time.time()
        self.fehler += 1
        self.lb_an = self.lb_aus = self.rb_an = self.rb_aus = 0
        if self.fehler == 1:
            self.fehler_seit = jetzt
            log(f"Abfrage fehlgeschlagen: {titel}")
        if self.fehler >= FEHLVERSUCHE and not z["weg_seit"]:
            z["weg_seit"] = self.fehler_seit
            if z["ausfall_seit"]:
                z["ausfall_ungenau"] = True
                text += "\nAchtung: Die USV lief zuletzt auf Akku."
            self.melden(titel, text + "\nStromausfälle werden solange nicht erkannt.", HOCH, "warning")

    def auswerten(self, werte):
        z, jetzt = self.z, time.time()
        status = werte["ups.status"].split()
        auf_akku, lb, rb = "OB" in status, "LB" in status, "RB" in status

        if self.fehler and not z["weg_seit"]:
            log(f"Abfrage klappt wieder nach {self.fehler} Fehlversuch(en)")
        self.fehler = 0
        if z["weg_seit"]:
            self.melden("USV wieder erreichbar",
                        f"Unterbrechung: {dauer(jetzt - z['weg_seit'])}\nStatus: "
                        + ("Akkubetrieb" if auf_akku else "Netzbetrieb"), HOCH, "white_check_mark")
            z["weg_seit"] = None

        # Strom: ohne Verzögerung
        if auf_akku and (not z["ausfall_seit"] or self.erste_abfrage_nach_neustart):
            z["ausfall_seit"], z["ausfall_ungenau"], z["lb_gemeldet"] = jetzt, False, False
            text = "Die USV läuft auf Akku.\n" + akku_text(werte)
            if z["rb_seit"] or rb:
                text += "\nDer Akku ist als defekt gemeldet, die Werte sind nicht verlässlich."
            self.melden("Stromausfall", text, HOCH, "zap")
        elif not auf_akku and z["ausfall_seit"]:
            genau = "höchstens " if z["ausfall_ungenau"] else ""
            self.melden("Strom wieder da",
                        f"Dauer des Ausfalls: {genau}{dauer(jetzt - z['ausfall_seit'])}\n" + akku_text(werte),
                        NORMAL, "electric_plug")
            z["ausfall_seit"], z["ausfall_ungenau"] = None, False
        self.erste_abfrage_nach_neustart = False

        # Akku fast leer: im Akkubetrieb sofort, im Netzbetrieb erst nach Bestätigung
        if lb:
            self.lb_an, self.lb_aus = self.lb_an + 1, 0
            if not z["lb_gemeldet"] and (auf_akku or self.lb_an >= BESTAETIGEN):
                z["lb_gemeldet"] = True
                folge = ("Das NAS kann jeden Moment ausgehen." if auf_akku
                         else "Der Strom ist da, aber der Akku könnte einen Ausfall kaum überbrücken.")
                self.melden("USV-Akku fast leer", f"{folge}\n{akku_text(werte)}", HOECHSTE, "rotating_light")
        else:
            self.lb_an, self.lb_aus = 0, self.lb_aus + 1
            if self.lb_aus >= BESTAETIGEN:
                z["lb_gemeldet"] = False

        # Akku ersetzen
        if rb:
            self.rb_an, self.rb_aus = self.rb_an + 1, 0
            # Freitext der USV nie wörtlich senden, er könnte Gerätedaten enthalten
            hinweis = werte.get("ups.alarm", "").strip().lower()
            hinweis = ALARM_TEXTE.get(hinweis, "siehe Statusseite") if hinweis else ""
            zusatz = f"\nHinweis der USV: {hinweis}" if hinweis else ""
            if not z["rb_seit"]:
                if self.rb_an >= BESTAETIGEN:
                    z["rb_seit"] = z["rb_zuletzt"] = jetzt
                    self.melden("USV-Akku ersetzen",
                                "Die USV meldet, dass der Akku getauscht werden muss. Bei einem Stromausfall "
                                "kann das NAS sofort ausgehen." + zusatz, HOCH, "battery")
            elif jetzt < z["rb_zuletzt"]:       # Uhr wurde zurückgestellt
                z["rb_zuletzt"] = jetzt
            elif jetzt - z["rb_zuletzt"] >= ERINNERUNG:
                z["rb_zuletzt"] = jetzt
                self.melden("Erinnerung: USV-Akku ersetzen",
                            f"Der Akku ist noch nicht getauscht, gemeldet seit {uhrzeit(z['rb_seit'])}." + zusatz,
                            HOCH, "battery")
        else:
            self.rb_an = 0
            if "ALARM" in status:               # z. B. "No battery installed!": noch nichts in Ordnung
                self.rb_aus = 0
            elif not auf_akku:                  # im Akkubetrieb lassen manche USV die Meldung weg
                self.rb_aus += 1
            if z["rb_seit"] and self.rb_aus >= RB_ENTWARNEN:
                z["rb_seit"] = z["rb_zuletzt"] = None
                self.melden("USV-Akku wieder in Ordnung",
                            "Die USV meldet nicht mehr, dass der Akku ersetzt werden muss.\n" + akku_text(werte),
                            HOCH, "white_check_mark")

    # ------------------------------------------------------------ Zustellen

    def zustellen(self):
        schlange, weg = self.z["warteschlange"], set()      # weg: in dieser Runde schon gescheitert
        while not self.ende:
            with self.sperre:
                if not schlange or time.monotonic() < self.sende_ab:
                    return
                nachricht, stand = schlange[0], self.gemeldet
                ziele = ["haupt"] + (self.ersatz_ziele() if self.ersatz_noetig() else [])
            angenommen = None
            for ziel in ziele:
                if ziel in weg:
                    continue
                if self.ende:
                    return
                status, fehler = versuchen(nachricht, ziel)     # ohne Sperre: die Abfrage läuft weiter
                self.ergebnis(ziel, fehler)
                if ziel == "haupt":     # Ablehnung beim Senden: die regelmäßige Prüfung sieht sie nicht unbedingt
                    # 400, 403, 413: falsches Thema oder fehlendes Recht, das bleibt. Anderes kann einmalig sein.
                    self.haupt_nur_senden = status in (400, 403, 413)
                    einmalig = status and status not in (200, 400, 401, 403, 413, 429, 502, 503, 504)
                    self.sendefehler_bis = time.monotonic() + SENDEFEHLER_RUHE if einmalig else 0
                if not fehler:
                    angenommen = ziel
                    break
                weg.add(ziel)
            with self.sperre:
                if angenommen:
                    log("Zugestellt" + (f" ({ZIEL_NAMEN[angenommen]})" if angenommen != "haupt" else "")
                        + f": {nachricht['titel']}")
                    self.sende_pause = 0
                    if schlange and schlange[0] is nachricht:
                        schlange.pop(0)
                    self.sichern()
                elif self.gemeldet == stand:    # sonst kam gerade Neues dazu, gleich noch einmal ansehen
                    self.sende_pause = min(60, max(INTERVALL, self.sende_pause * 2))
                    self.sende_ab = time.monotonic() + self.sende_pause * 0.95
                    return

    def ergebnis(self, ziel, fehler):
        """Merkt sich Störung und Erholung eines Servers und schreibt nur Änderungen ins Log."""
        if fehler and fehler != self.ziel_fehler.get(ziel):
            log(f"{ZIEL_NAMEN[ziel]} nicht erreichbar oder abgelehnt ({fehler})")
        elif not fehler and self.ziel_fehler.get(ziel):
            log(f"{ZIEL_NAMEN[ziel]} nimmt wieder Meldungen an")
        self.ziel_fehler[ziel] = fehler
        if ziel == "haupt":
            self.haupt_weg_seit = (self.haupt_weg_seit or time.time()) if fehler else None

    def haupt_pruefen(self):
        """Prüft Erreichbarkeit und Token des Hauptservers, ohne etwas zu senden."""
        if self.haupt_nur_senden:
            return
        try:
            url, _, token = ntfy_ziel("haupt")
            status = ntfy_anfrage(url, token, "GET", "/v1/account")
            if status == 429:       # zu viele Anfragen: sagt nichts über den Server aus
                return
            fehler = None if status == 200 else f"HTTP {status}"
            if not fehler and time.monotonic() < self.sendefehler_bis:
                return
        except Exception as e:
            fehler = fehler_text(e)
        self.ergebnis("haupt", fehler)

    def versand(self):
        """Eigener Thread: ein hängender Server hält weder die Abfrage noch das Beenden auf."""
        pruefen_ab = 0
        while not self.ende:
            self.wecker.clear()
            try:
                self.zustellen()
                if time.monotonic() >= pruefen_ab and not self.ende:
                    self.haupt_pruefen()
                    pruefen_ab = time.monotonic() + min(HAUPT_PRUEFEN, 60 if self.haupt_weg_seit else HAUPT_PRUEFEN)
                self.puls()
            except Exception as e:      # der Versand muss weiterlaufen, Einzelheiten könnten Geheimes enthalten
                log(f"Unerwarteter Fehler im Versand: {type(e).__name__}")
                self.warten(INTERVALL)
            with self.sperre:
                ab = min(pruefen_ab, self.sende_ab) if self.z["warteschlange"] else pruefen_ab
            self.wecker.wait(max(0.05, ab - time.monotonic()))

    @staticmethod
    def ersatz_ziele():
        """Eingetragene Ausweichserver in Reihenfolge: erst der eigene zweite, dann der öffentliche."""
        return [z for z, url in (("zweit", NTFY_ZWEIT_URL), ("ersatz", NTFY_ERSATZ_URL)) if url]

    def ersatz_noetig(self):
        """Wichtiges geht sofort über den Ersatz, Normales erst, wenn ntfy länger als ERSATZ_NACH weg ist."""
        schlange = self.z["warteschlange"]
        return bool(self.ersatz_ziele()) and (
            any(n["prio"] >= HOCH for n in schlange) or time.time() - schlange[0]["zeit"] >= ERSATZ_NACH)

    def puls(self):
        """Lebenszeichen für Healthcheck und Statusansicht, liegt nur im Arbeitsspeicher (tmpfs)."""
        with self.sperre:
            z, schlange = self.z, self.z["warteschlange"]
            daten = {
                "zeit": self.abfrage_zeit,      # nicht "jetzt": sonst verdeckt der Versand eine hängende Abfrage
                "aelteste": schlange[0]["zeit"] if schlange else None,
                "wartend": len(schlange),
                "haupt_weg_seit": self.haupt_weg_seit,
                "haupt_fehler": self.ziel_fehler.get("haupt"),
                "konfig_fehler": self.konfig,
                "speicher_fehler": self.speicher_fehler,
                "abfrage_ok": self.fehler == 0,
                "werte_zeit": self.werte_zeit,
                "status_text": status_text(self.werte.get("ups.status", "")),
                "alarm_text": alarm_text(self.werte.get("ups.alarm", "")),
                "werte": {k: self.werte[k] for k in ANZEIGEN if k in self.werte},
                **{k: z[k] for k in ("ausfall_seit", "rb_seit", "weg_seit", "ereignisse")},
            }
            try:
                with open(PULS_DATEI + ".neu", "w", encoding="utf-8") as f:
                    json.dump(daten, f, ensure_ascii=False)
                os.replace(PULS_DATEI + ".neu", PULS_DATEI)
                self.puls_fehler = False
            except OSError as e:
                if not self.puls_fehler:
                    log(f"Lebenszeichen nicht schreibbar ({e.strerror}), Statusseite und Healthcheck bleiben ohne Daten")
                self.puls_fehler = True

    def stoppsignal(self, *_):
        self.ende_vermerken()
        self.ende = True

    def warten(self, sekunden):
        bis = time.monotonic() + sekunden
        while not self.ende and time.monotonic() < bis:
            time.sleep(max(0, min(0.5, bis - time.monotonic())))

    def laufen(self):
        for s in (signal.SIGTERM, signal.SIGINT):
            signal.signal(s, self.stoppsignal)
        def server(url):        # ungeprüfte Adressen nicht ins Log, sie könnten Zugangsdaten enthalten
            return "ungültig" if adresse_fehler(url) else urlsplit(url).hostname
        log(f"USV-Wächter gestartet: {NUT_USV}@{NUT_HOST}:{NUT_PORT} -> ntfy: {server(NTFY_URL)}, Thema {NTFY_THEMA}"
            + "".join(f", {name}: {server(url)}" for name, url in
                      (("Zweitserver", NTFY_ZWEIT_URL), ("Ersatz-Server", NTFY_ERSATZ_URL)) if url))
        if os.environ.get("INTERVALL", "10") not in (f"{INTERVALL:g}", str(INTERVALL)):
            log(f"INTERVALL muss zwischen 1 und 30 liegen, benutzt werden {INTERVALL:g} Sekunden")
        for fehler in self.konfig:
            log(f"Falsche Einstellung in der .env, dieser Server wird nicht benutzt: {fehler}")
        self.start_pruefen()
        self.sichern()
        self.ende_loeschen()            # erst nach dem Sichern, sonst ginge die Meldung bei einem Abbruch verloren
        versand = threading.Thread(target=self.versand, daemon=True)
        versand.start()
        while not self.ende:
            beginn = time.monotonic()
            self.abfragen()             # speichert zuerst: nach einem Neustart kommt nichts doppelt
            self.wecker.set()
            self.puls()
            self.warten(max(0.05, INTERVALL - (time.monotonic() - beginn)))
        self.ende_vermerken()           # falls das Signal schon vor dem Löschen kam
        self.wecker.set()
        versand.join(2)                 # laufende Zustellung noch abschließen lassen, aber nicht darauf bestehen
        with self.sperre:
            self.sichern()
        log("Geordnet beendet")


def gesund():
    try:
        with open(PULS_DATEI, encoding="utf-8") as f:
            p = json.load(f)
    except (OSError, ValueError):
        print("kein Lebenszeichen")
        return 1
    if time.time() - p["zeit"] > max(60, 4 * INTERVALL):
        print("Abfrage hängt")
        return 1
    if p["konfig_fehler"]:
        print("Falsche Einstellung in der .env:", *p["konfig_fehler"])
        return 1
    if p["speicher_fehler"]:
        print("Ordner data nicht beschreibbar, PUID/PGID prüfen")
        return 1
    if p["haupt_weg_seit"] and time.time() - p["haupt_weg_seit"] > STAU_MAX:
        print("Haupt-ntfy gestört:", p["haupt_fehler"])
        return 1
    if p["aelteste"] and time.time() - p["aelteste"] > STAU_MAX:
        print("Nachrichten lassen sich nicht zustellen")
        return 1
    print("ok")
    return 0


if __name__ == "__main__":
    if sys.argv[1:] == ["--gesund"]:
        sys.exit(gesund())
    Waechter().laufen()
