"""Spielt alle Ereignisse mit nachgestelltem NUT- und ntfy-Server durch.

Der echte waechter.py läuft als eigener Prozess, nur mit kurzen Zeiten. Aufruf: siehe README.
"""
import http.client
import http.server
import json
import os
import signal
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import unittest

SKRIPT = os.environ.get("WAECHTER", os.path.join(os.path.dirname(__file__), "..", "waechter.py"))
TOKEN = "tk_testtokentesttokentesttoken"
TAKT = 0.1


class NutServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = daemon_threads = True

    def __init__(self, port=0):
        self.werte, self.fehler, self.abbruch, self.befehle, self.abfragen = {}, None, False, [], 0
        super().__init__(("127.0.0.1", port), NutAnfrage)
        threading.Thread(target=self.serve_forever, args=(0.02,), daemon=True).start()


class NutAnfrage(socketserver.StreamRequestHandler):
    def handle(self):
        srv = self.server
        for roh in self.rfile:
            befehl = roh.decode().strip()
            srv.befehle.append(befehl)
            if befehl == "LOGOUT":
                self.wfile.write(b"OK Goodbye\n")
                return
            srv.abfragen += 1
            if srv.fehler:
                self.wfile.write(srv.fehler.encode() + b"\n")
                continue
            zeilen = ["BEGIN LIST VAR ups"] + [f'VAR ups {k} "{v}"' for k, v in srv.werte.items()]
            if srv.abbruch:
                self.wfile.write("\n".join(zeilen).encode())
                return
            self.wfile.write("\n".join(zeilen + ["END LIST VAR ups", ""]).encode())


class NtfyServer(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, port=0):
        self.status, self.post, self.token, self.koepfe = 200, [], TOKEN, []
        self.pause, self.haengt = 0, False
        super().__init__(("127.0.0.1", port), NtfyAnfrage)
        threading.Thread(target=self.serve_forever, args=(0.02,), daemon=True).start()


class NtfyAnfrage(http.server.BaseHTTPRequestHandler):
    def do_GET(self):       # /v1/account: Prüfung des Hauptservers
        passt = self.headers["Authorization"] == (self.server.token and "Bearer " + self.server.token)
        status = self.server.status
        self.send_response(status if status >= 500 or 300 <= status < 400 else 200 if passt else 401)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_POST(self):
        while self.server.haengt:
            time.sleep(0.05)
        daten = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        status = self.server.status
        self.server.koepfe.append(self.headers["Authorization"])
        if self.headers["Authorization"] != (self.server.token and "Bearer " + self.server.token):
            status = 401
        if status == 200:
            self.server.post.append(daten)
            time.sleep(self.server.pause)
        self.send_response(status)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *_):
        pass


class Ereignisse(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ordner = self.tmp.name
        self.nut, self.ntfy, self.prozess = NutServer(), NtfyServer(), None
        self.nut_port, self.ntfy_port = self.nut.server_address[1], self.ntfy.server_address[1]
        self.schreiben("token.env", f"NTFY_TOKEN={TOKEN}\n")
        self.boot("boot-1")
        self.extra = {}
        self.usv("OL")

    def tearDown(self):
        if self.prozess and self.prozess.poll() is None:
            self.stop()
        for s in (self.nut, self.ntfy):
            s.shutdown()
            s.server_close()
        # Gilt für jeden Test: nur gelesen, Token nie im Log
        self.assertLessEqual(set(self.nut.befehle), {"LIST VAR ups", "LOGOUT"})
        self.assertNotIn(TOKEN, self.protokoll())
        self.assertNotIn("Traceback", self.protokoll())
        self.tmp.cleanup()

    # -- Hilfen
    def pfad(self, name):
        return os.path.join(self.ordner, name)

    def schreiben(self, name, inhalt):
        with open(self.pfad(name), "w") as f:
            f.write(inhalt)

    def protokoll(self):
        try:
            with open(self.pfad("log")) as f:
                return f.read()
        except FileNotFoundError:
            return ""

    def boot(self, kennung, btime=None):
        self.schreiben("boot_id", kennung + "\n")
        self.schreiben("stat", f"cpu 1 2 3\nbtime {int(btime or time.time())}\n")

    def usv(self, status, **werte):
        neu = {"battery.charge": "87", "battery.runtime": "1500", "ups.status": status}
        neu.update({k.replace("_", "."): v for k, v in werte.items()})
        self.nut.werte = {k: v for k, v in neu.items() if v is not None}

    def umgebung(self):
        return {**dict(os.environ, NUT_PORT=str(self.nut_port), NTFY_URL=f"http://127.0.0.1:{self.ntfy_port}",
                    TOKEN_DATEI=self.pfad("token.env"), DATEN=self.ordner, INTERVALL=str(TAKT), INTERVALL_MIN="0.05",
                    RB_ENTWARNEN="6", BOOT_ID_DATEI=self.pfad("boot_id"), PROC_STAT=self.pfad("stat"),
                    PULS_DATEI=self.pfad("puls"), TZ="Europe/Berlin", PYTHONIOENCODING="utf-8"),
                **self.extra}

    def start(self):
        with open(self.pfad("log"), "a") as f:
            self.prozess = subprocess.Popen([sys.executable, "-B", SKRIPT], env=self.umgebung(),
                                            stdout=f, stderr=subprocess.STDOUT)
        self.abfragen(2)

    def stop(self, hart=False):
        self.prozess.send_signal(signal.SIGKILL if hart else signal.SIGTERM)
        code = self.prozess.wait(10)
        if not hart:
            self.assertEqual(code, 0)

    def abfragen(self, n):
        ziel, frist = self.nut.abfragen + n, time.time() + 15
        while self.nut.abfragen < ziel:
            self.assertLess(time.time(), frist, "Wächter fragt nicht mehr ab\n" + self.protokoll())
            time.sleep(0.005)
        time.sleep(TAKT / 3)

    def gesund(self, **extra):
        return subprocess.run([sys.executable, SKRIPT, "--gesund"], env={**self.umgebung(), **extra},
                              capture_output=True).returncode

    def titel(self):
        return [p["title"] for p in self.ntfy.post]

    def warte(self, *titel):
        """Genau diese Meldungen in dieser Reihenfolge, danach keine weitere."""
        frist = time.time() + 15
        while len(self.ntfy.post) < len(titel) and time.time() < frist:
            time.sleep(0.02)
        time.sleep(TAKT * 5)
        self.assertEqual(self.titel(), list(titel), self.protokoll())

    # -- Netz und Akku
    def test_ruhe_im_netzbetrieb(self):
        self.start()
        self.abfragen(15)
        self.warte()

    def test_stromausfall_akku_leer_und_zurueck(self):
        self.start()
        self.usv("OB DISCHRG")
        self.warte("Stromausfall")
        self.usv("OB DISCHRG LB", battery_charge="9", battery_runtime="60")
        self.warte("Stromausfall", "USV-Akku fast leer")
        self.usv("OL CHRG LB")
        self.warte("Stromausfall", "USV-Akku fast leer", "Strom wieder da")
        self.assertEqual([p["priority"] for p in self.ntfy.post], [4, 5, 3])
        self.assertEqual({p["topic"] for p in self.ntfy.post}, {"usv"})
        self.assertIn("87 %", self.ntfy.post[0]["message"])
        self.assertIn("ca. 25 Min.", self.ntfy.post[0]["message"])
        self.assertIn("Dauer des Ausfalls:", self.ntfy.post[2]["message"])
        self.assertNotIn("höchstens", self.ntfy.post[2]["message"])

    def test_stromausfall_sofort_bei_einer_abfrage(self):
        self.extra = {"INTERVALL": "1"}
        self.start()
        self.usv("OB")
        self.abfragen(1)
        time.sleep(0.3)
        self.assertEqual(self.titel(), ["Stromausfall"])

    def test_zweiter_ausfall_meldet_lb_erneut(self):
        self.start()
        self.usv("OB LB")
        self.warte("Stromausfall", "USV-Akku fast leer")
        self.usv("OL LB")
        self.warte("Stromausfall", "USV-Akku fast leer", "Strom wieder da")
        self.usv("OB LB")
        self.warte("Stromausfall", "USV-Akku fast leer", "Strom wieder da", "Stromausfall", "USV-Akku fast leer")

    def test_fehlende_werte(self):
        self.nut.werte = {"ups.status": "OB LB"}
        self.start()
        self.warte("Stromausfall", "USV-Akku fast leer")
        self.assertIn("Akkustand: unbekannt\nRestlaufzeit: unbekannt", self.ntfy.post[0]["message"])

    def test_unsinnige_werte(self):
        self.usv("OB", battery_charge="n/a", battery_runtime="", ups_model='X \\"1\\"')
        self.start()
        self.warte("Stromausfall")
        self.assertIn("Akkustand: unbekannt", self.ntfy.post[0]["message"])

    # -- Falschmeldungen
    def test_kurze_falschmeldungen_lb_rb(self):
        self.start()
        for status in ("OL LB", "OL RB", "OL LB RB"):
            self.usv(status)
            self.abfragen(1)
            self.usv("OL")
            self.abfragen(4)
        self.warte()

    def test_lb_im_netzbetrieb_bestaetigt(self):
        self.usv("OL LB")
        self.start()
        self.warte("USV-Akku fast leer")
        self.assertEqual(self.ntfy.post[0]["priority"], 5)

    # -- Akku ersetzen
    def test_rb_einmal_erinnerung_entwarnung(self):
        self.extra = {"ERINNERUNG": "2"}
        self.usv("ALARM OL RB", ups_alarm="Replace battery!")
        self.start()
        self.warte("USV-Akku ersetzen")
        self.assertIn("Akku ersetzen!", self.ntfy.post[0]["message"])
        self.warte("USV-Akku ersetzen", "Erinnerung: USV-Akku ersetzen")
        self.usv("OL")
        self.warte("USV-Akku ersetzen", "Erinnerung: USV-Akku ersetzen", "USV-Akku wieder in Ordnung")
        self.assertEqual({p["priority"] for p in self.ntfy.post}, {4})

    def test_rb_kurz_weg_keine_entwarnung(self):
        self.usv("OL RB")
        self.start()
        self.warte("USV-Akku ersetzen")
        self.usv("OL")
        self.abfragen(2)
        self.usv("OL RB")
        self.abfragen(10)
        self.warte("USV-Akku ersetzen")

    def test_rb_nach_container_neustart_nicht_doppelt(self):
        self.usv("OL RB")
        self.start()
        self.warte("USV-Akku ersetzen")
        for hart in (False, True):
            self.stop(hart)
            self.start()
            self.abfragen(8)
            self.warte("USV-Akku ersetzen")

    def test_keine_entwarnung_ohne_akku(self):
        self.usv("ALARM OL RB", ups_alarm="Replace battery!")
        self.start()
        self.warte("USV-Akku ersetzen")
        self.usv("ALARM OL", ups_alarm="No battery installed!")
        self.abfragen(12)
        self.warte("USV-Akku ersetzen")
        self.usv("OL")
        self.warte("USV-Akku ersetzen", "USV-Akku wieder in Ordnung")

    # -- Erreichbarkeit
    def test_nut_server_weg_und_wieder_da(self):
        self.start()
        self.nut.shutdown()
        self.nut.server_close()
        self.warte("NUT-Server nicht erreichbar")
        alt, self.nut = self.nut, NutServer(self.nut_port)
        self.nut.werte = alt.werte
        self.warte("NUT-Server nicht erreichbar", "USV wieder erreichbar")
        self.assertEqual({p["priority"] for p in self.ntfy.post}, {4})

    def test_usv_weg_und_wieder_da(self):
        self.start()
        for fehler in ("ERR DATA-STALE", "ERR DRIVER-NOT-CONNECTED"):
            self.ntfy.post.clear()
            self.nut.fehler = fehler
            self.warte("USV nicht erreichbar")
            self.assertRegex(self.ntfy.post[0]["message"], "keine (aktuellen Daten von der|Verbindung zur) USV")
            self.nut.fehler = None
            self.warte("USV nicht erreichbar", "USV wieder erreichbar")

    def test_wenige_fehlversuche_bleiben_still(self):
        self.start()
        self.nut.fehler = "ERR DATA-STALE"
        self.abfragen(3)
        self.nut.fehler = None
        self.abfragen(3)
        self.nut.abbruch = True
        self.abfragen(3)
        self.nut.abbruch = False
        self.abfragen(8)
        self.warte()

    def test_verbindungsabbruch_dauerhaft(self):
        self.start()
        self.nut.abbruch = True
        self.warte("NUT-Server nicht erreichbar")

    def test_unklarer_status(self):
        self.start()
        self.usv("WAIT")
        self.warte("USV nicht erreichbar")

    def test_ausfall_waehrend_usv_weg(self):
        self.start()
        self.usv("OB")
        self.warte("Stromausfall")
        self.nut.fehler = "ERR DATA-STALE"
        self.warte("Stromausfall", "USV nicht erreichbar")
        self.assertIn("zuletzt auf Akku", self.ntfy.post[1]["message"])
        self.usv("OL")
        self.nut.fehler = None
        self.warte("Stromausfall", "USV nicht erreichbar", "USV wieder erreichbar", "Strom wieder da")
        self.assertIn("höchstens", self.ntfy.post[3]["message"])

    # -- ntfy gestört
    def test_ntfy_weg_nachrichten_werden_nachgereicht(self):
        self.start()
        self.ntfy.shutdown()
        self.ntfy.server_close()
        self.usv("OB")
        self.abfragen(3)
        self.usv("OL")
        self.abfragen(3)
        self.stop()                         # auch über einen Neustart des Containers hinweg
        self.start()
        self.ntfy = NtfyServer(self.ntfy_port)
        self.warte("Stromausfall", "Strom wieder da")

    def test_ntfy_fehlerstatus_wird_wiederholt(self):
        self.start()
        for status in (500, 429, 403):
            self.ntfy.post.clear()
            self.ntfy.status = status
            self.usv("OB")
            self.abfragen(4)
            self.assertEqual(self.titel(), [])
            self.ntfy.status = 200
            self.warte("Stromausfall")
            self.usv("OL")
            self.warte("Stromausfall", "Strom wieder da")

    def mit_ersatz(self, token):
        ersatz = NtfyServer()
        ersatz.token = token
        self.addCleanup(ersatz.server_close)
        self.addCleanup(ersatz.shutdown)
        self.extra = {"NTFY_ERSATZ_URL": f"http://127.0.0.1:{ersatz.server_address[1]}"}
        self.schreiben("token.env", f"NTFY_TOKEN={TOKEN}\nNTFY_ERSATZ_THEMA=ersatz-thema\n"
                       + (f"NTFY_ERSATZ_TOKEN={token}\n" if token else ""))
        return ersatz

    def test_ersatz_server_springt_ein(self):
        for token in ("tk_ersatzersatzersatzersatz", None):
            with self.subTest(token=token):
                ersatz = self.mit_ersatz(token)
                self.ntfy.post.clear()
                self.start()
                self.ntfy.status = 503
                self.usv("OB")
                self.abfragen(3)
                self.usv("OL")
                self.abfragen(4)
                self.assertEqual([p["title"] for p in ersatz.post], ["Stromausfall"])   # Normales wartet noch
                self.ntfy.status = 200
                self.warte("Strom wieder da")                                           # und kommt über den Hauptserver
                self.assertEqual(len(ersatz.post), 1)
                self.assertEqual(ersatz.post[0]["topic"], "ersatz-thema")
                self.assertIn("Ersatz-Server", ersatz.post[0]["message"])
                self.assertEqual(set(ersatz.koepfe), {token and "Bearer " + token})     # nie der Haupt-Token
                self.stop()

    def test_zweitserver_vor_ersatz(self):
        ersatz = self.mit_ersatz(None)
        zweit = NtfyServer()
        zweit.token = "tk_zweitzweitzweitzweitzweit"
        self.addCleanup(zweit.server_close)
        self.addCleanup(zweit.shutdown)
        self.extra["NTFY_ZWEIT_URL"] = f"http://127.0.0.1:{zweit.server_address[1]}"
        with open(self.pfad("token.env"), "a") as f:
            f.write(f"NTFY_ZWEIT_TOKEN={zweit.token}\n")
        self.start()
        self.usv("OB")                                          # alles in Ordnung: nur Hauptserver
        self.warte("Stromausfall")
        self.assertEqual(zweit.post + ersatz.post, [])
        self.ntfy.status = 503                                  # Hauptserver weg: Zweitserver
        self.usv("OB LB")
        self.abfragen(4)
        self.assertEqual([p["title"] for p in zweit.post], ["USV-Akku fast leer"])
        self.assertEqual(zweit.post[0]["topic"], "usv")
        self.assertIn("Zweitserver", zweit.post[0]["message"])
        self.assertEqual(ersatz.koepfe, [])
        zweit.status = 503                                      # beide weg: öffentlicher Ersatz
        self.nut.fehler = "ERR DATA-STALE"
        self.abfragen(10)
        self.assertEqual([p["title"] for p in ersatz.post], ["USV nicht erreichbar"])
        self.assertEqual(set(zweit.koepfe), {"Bearer " + zweit.token})
        self.assertEqual(set(ersatz.koepfe), {None})
        self.assertEqual(self.titel(), ["Stromausfall"])

    def test_zweitserver_ohne_token_sendet_nichts(self):
        zweit = NtfyServer()
        self.addCleanup(zweit.server_close)
        self.addCleanup(zweit.shutdown)
        self.extra = {"NTFY_ZWEIT_URL": f"http://127.0.0.1:{zweit.server_address[1]}"}
        self.start()
        self.ntfy.status = 503
        self.usv("OB")
        self.abfragen(4)
        self.assertEqual(zweit.koepfe, [])
        self.assertIn("NTFY_ZWEIT_TOKEN", self.protokoll())

    def test_haengende_server_stoeren_weder_abfrage_noch_ende(self):
        ersatz = self.mit_ersatz(None)
        self.start()
        self.ntfy.haengt = ersatz.haengt = True
        self.usv("OB")
        beginn = time.time()
        self.abfragen(15)                                       # Abfrage läuft weiter
        self.assertLess(time.time() - beginn, 5)
        beginn = time.time()
        self.stop()                                             # Ende trotz laufender Zustellung
        self.assertLess(time.time() - beginn, 4)
        self.assertTrue(os.path.exists(self.pfad("beendet")))
        self.ntfy.haengt = ersatz.haengt = False
        self.boot("boot-2")
        self.start()
        frist = time.time() + 10
        while "NAS neu gestartet (nach Stromausfall)" not in self.titel() and time.time() < frist:
            time.sleep(0.05)
        self.assertIn("NAS neu gestartet (nach Stromausfall)", self.titel(), self.protokoll())
        self.assertFalse(os.path.exists(self.pfad("beendet")))

    def test_vermerk_gilt_auch_bei_hartem_ende_nach_stoppsignal(self):
        self.start()
        self.prozess.send_signal(signal.SIGTERM)
        frist = time.time() + 5
        while not os.path.exists(self.pfad("beendet")) and time.time() < frist:
            time.sleep(0.001)
        self.prozess.kill()
        self.prozess.wait(5)
        self.boot("boot-2")
        self.start()
        self.warte("NAS neu gestartet (sauber)")
        self.stop(hart=True)                                    # der alte Vermerk darf nicht nachwirken
        self.boot("boot-3")
        self.start()
        self.warte("NAS neu gestartet (sauber)", "NAS neu gestartet (vermutlich harter Ausfall)")

    def test_langsames_ntfy_keine_doppelten_meldungen(self):
        ersatz = self.mit_ersatz(None)
        self.start()
        self.ntfy.pause = 5
        self.usv("OB")
        frist = time.time() + 12
        while "Zugestellt: Stromausfall" not in self.protokoll() and time.time() < frist:
            time.sleep(0.05)
        self.warte("Stromausfall")
        self.assertEqual(ersatz.post, [])

    def test_wiederholung_behaelt_kennung(self):
        ersatz = self.mit_ersatz(None)
        self.start()
        self.ntfy.status = 503
        self.usv("OB")
        self.abfragen(3)
        self.usv("OB LB")
        self.abfragen(3)
        kennungen = [p["sequence_id"] for p in ersatz.post]
        self.assertEqual(len(kennungen), 2)
        self.assertEqual(len(set(kennungen)), 2)                # je Meldung eine eigene
        with open(self.pfad("zustand.json")) as f:
            self.assertEqual(json.load(f)["warteschlange"], [])

    def test_http_400_geht_nicht_verloren(self):
        self.start()
        self.ntfy.status = 400
        self.usv("OB")
        self.abfragen(5)
        self.assertEqual(self.gesund(STAU_MAX="0"), 1)
        self.ntfy.status = 200
        self.warte("Stromausfall")

    def test_http_400_nutzt_ersatz(self):
        ersatz = self.mit_ersatz(None)
        self.start()
        self.ntfy.status = 400
        self.usv("OB")
        self.abfragen(4)
        self.assertEqual([p["title"] for p in ersatz.post], ["Stromausfall"])
        self.assertEqual(self.gesund(STAU_MAX="0"), 1)          # bleibt sichtbar, obwohl zugestellt wurde

    def test_falsche_adressen(self):
        ersatz = self.mit_ersatz(None)
        for falsch in ("ntfy.example.org", "https://", "http://[", "http://host:abc", "https://nutzer:geheim@host",
                       "https://host/ntfy"):
            with self.subTest(falsch=falsch):
                ersatz.post.clear()
                self.usv("OL")
                self.extra["NTFY_ZWEIT_URL"] = falsch
                self.ntfy.status = 503
                self.start()
                self.usv("OB")
                self.abfragen(4)
                self.assertEqual([p["title"] for p in ersatz.post], ["Stromausfall"], self.protokoll())
                self.assertEqual(self.gesund(), 1)
                self.assertIn("NTFY_ZWEIT_URL", self.protokoll())
                self.assertNotIn("geheim", self.protokoll())
                self.stop()
                os.remove(self.pfad("zustand.json"))

    def test_ungueltiger_haupt_token_faellt_auf(self):
        self.schreiben("token.env", "NTFY_TOKEN=tk_falschfalschfalschfalsch\n")
        self.extra = {"HAUPT_PRUEFEN": "0.2"}
        self.start()                                            # ganz ohne Meldung, nur durch die Prüfung
        self.abfragen(6)
        self.assertEqual(self.gesund(), 0)                      # erst nach STAU_MAX
        self.assertEqual(self.gesund(STAU_MAX="0"), 1)
        self.schreiben("token.env", f"NTFY_TOKEN={TOKEN}\n")
        self.abfragen(6)
        self.assertEqual(self.gesund(STAU_MAX="0"), 0)
        self.warte()

    def test_abgelehntes_senden_bleibt_sichtbar(self):
        for status in (301, 500):       # Umleitung bzw. Fehler, den nur das Senden zeigt
            with self.subTest(status=status):
                ersatz = self.mit_ersatz(None)
                self.extra["HAUPT_PRUEFEN"] = "0.2"
                self.usv("OL")
                self.ntfy.status = status
                self.start()
                self.usv("OB")
                self.abfragen(4)
                self.assertEqual([p["title"] for p in ersatz.post], ["Stromausfall"])
                self.ntfy.status = 200 if status == 500 else status
                self.abfragen(8)
                self.assertEqual(self.gesund(STAU_MAX="0"), 1)
                self.assertNotIn("nimmt wieder", self.protokoll())
                self.stop()
                os.remove(self.pfad("zustand.json"))

    def test_einmaliger_sendefehler_erholt_sich(self):
        ersatz = self.mit_ersatz(None)
        self.extra.update(HAUPT_PRUEFEN="0.2", SENDEFEHLER_RUHE="2")
        self.ntfy.status = 500
        self.start()
        self.usv("OB")
        self.abfragen(4)
        self.assertEqual([p["title"] for p in ersatz.post], ["Stromausfall"])
        self.ntfy.status = 200
        self.assertEqual(self.gesund(STAU_MAX="0"), 1)
        frist = time.time() + 10
        while self.gesund(STAU_MAX="0") and time.time() < frist:
            time.sleep(0.1)
        self.assertEqual(self.gesund(STAU_MAX="0"), 0, self.protokoll())

    def test_ipv6_adresse_ohne_port(self):
        code = ("import http.client, waechter as w\n"
                "def merken(self): print(self.host, self.port); raise OSError\n"
                "http.client.HTTPConnection.connect = http.client.HTTPSConnection.connect = merken\n"
                "for u in ('http://[fd00::10]', 'https://[fd00::abcd]', 'https://[fd00::10]:8443', 'http://ntfy'):\n"
                "    try: w.ntfy_anfrage(u, None, 'GET', '/')\n"
                "    except OSError: pass\n")
        self.assertEqual(self.python(code), "fd00::10 80\nfd00::abcd 443\nfd00::10 8443\nntfy 80")

    def test_intervall_wird_begrenzt(self):
        for wert, erwartet in (("0", "1.0"), ("-5", "1.0"), ("60", "30.0"), ("nan", "10.0"), ("x", "10.0"), ("15", "15.0")):
            self.assertEqual(self.python("import waechter as w; print(w.INTERVALL)", INTERVALL=wert, INTERVALL_MIN="1"),
                             erwartet, wert)

    def python(self, code, **extra):
        aus = subprocess.run([sys.executable, "-B", "-c", code], cwd=os.path.dirname(os.path.abspath(SKRIPT)),
                             env={**self.umgebung(), **extra}, capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(aus.returncode, 0, aus.stderr)
        return aus.stdout.strip()

    def test_unendliche_werte(self):
        for wert in ("inf", "-Infinity", "1e999", "nan"):
            with self.subTest(wert=wert):
                self.ntfy.post.clear()
                self.usv("OB", battery_charge=wert, battery_runtime=wert)
                self.start()
                self.warte("Stromausfall")
                self.assertIn("Akkustand: unbekannt\nRestlaufzeit: unbekannt", self.ntfy.post[0]["message"])
                self.stop()
                os.remove(self.pfad("zustand.json"))
        self.assertEqual(self.python("import status as s; print(s.einheit({'x': 'inf'}, 'x', '{:.0f} %'))"), "unbekannt")

    def test_umleitung_faellt_ohne_meldung_auf(self):
        self.extra = {"HAUPT_PRUEFEN": "0.2"}
        self.ntfy.status = 301
        self.start()
        self.abfragen(6)
        self.assertEqual(self.gesund(STAU_MAX="0"), 1)

    def test_schreibweisen_der_env(self):
        for zeile in (f'NTFY_TOKEN="{TOKEN}"', f"NTFY_TOKEN='{TOKEN}' # Kommentar", f"NTFY_TOKEN={TOKEN} # Kommentar",
                      f"export NTFY_TOKEN = {TOKEN}\r", f"NTFY_TOKEN=tk_alt\nNTFY_TOKEN={TOKEN}"):
            with self.subTest(zeile=zeile):
                self.schreiben("token.env", f"#NTFY_TOKEN=tk_x\n{zeile}\nNTFY_TOKEN_ALT=tk_y\n")
                self.ntfy.post.clear()
                self.usv("OL")
                self.start()
                self.usv("OB")
                self.warte("Stromausfall")
                self.stop()
                os.remove(self.pfad("zustand.json"))

    def test_daten_gehoeren_anderem_benutzer(self):
        os.mkdir(self.pfad("data"), 0)
        self.extra = {"DATEN": self.pfad("data")}
        self.start()
        self.usv("OB")
        self.warte("Stromausfall")                              # meldet trotzdem
        self.assertIn("PUID", self.protokoll())
        self.assertEqual(self.gesund(), 1)

    def test_env_nicht_lesbar(self):
        os.chmod(self.pfad("token.env"), 0)
        self.start()
        self.abfragen(3)
        self.assertIn(".env nicht lesbar", self.protokoll())

    def test_lebenszeichen_nicht_schreibbar(self):
        self.extra = {"PULS_DATEI": self.pfad("fehlt/puls")}
        self.start()
        self.abfragen(4)
        self.assertEqual(self.protokoll().count("Lebenszeichen nicht schreibbar"), 1)

    def test_ersatz_server_auch_weg(self):
        ersatz = self.mit_ersatz(None)
        self.start()
        self.ntfy.status = ersatz.status = 503
        self.usv("OB")
        self.abfragen(5)
        self.assertEqual(self.titel() + ersatz.post, [])
        self.ntfy.status = 200
        self.warte("Stromausfall")
        self.assertEqual(ersatz.post, [])

    def test_ersatz_ohne_geheimes_thema_sendet_nichts(self):
        ersatz = self.mit_ersatz(None)
        self.schreiben("token.env", f"NTFY_TOKEN={TOKEN}\n")
        self.start()
        self.ntfy.status = 503
        self.usv("OB")
        self.abfragen(5)
        self.assertEqual(ersatz.koepfe, [])
        self.assertIn("kein NTFY_ERSATZ_THEMA", self.protokoll())
        self.ntfy.status = 200
        self.warte("Stromausfall")

    def test_meldungen_ohne_geraetedaten(self):
        ersatz = self.mit_ersatz(None)
        self.extra.update(ERSATZ_NACH="0", ERINNERUNG="1")
        self.ntfy.status = 503
        daten = dict(ups_alarm="Alarm GEHEIM-1", ups_model="GEHEIM-2", ups_mfr="GEHEIM-3", ups_serial="GEHEIM-4",
                     ups_firmware="GEHEIM-5", device_model="GEHEIM-6", driver_version="GEHEIM-7")

        def warte_auf(titel):
            frist = time.time() + 10
            while titel not in [p["title"] for p in ersatz.post]:
                self.assertLess(time.time(), frist, titel + self.protokoll())
                time.sleep(0.05)
        self.usv("ALARM OL RB", **daten)
        self.start()
        warte_auf("Erinnerung: USV-Akku ersetzen")
        self.usv("OB LB RB", **daten)
        warte_auf("USV-Akku fast leer")
        self.usv("OL", **daten)
        warte_auf("USV-Akku wieder in Ordnung")
        self.nut.fehler = "ERR DATA-STALE GEHEIM-8"
        warte_auf("USV nicht erreichbar")
        self.nut.fehler = None
        warte_auf("USV wieder erreichbar")
        self.nut.shutdown()
        self.nut.server_close()
        warte_auf("NUT-Server nicht erreichbar")
        self.stop()
        self.nut, befehle = NutServer(self.nut_port), self.nut.befehle
        self.nut.befehle = befehle
        self.usv("OL", **daten)
        self.boot("boot-geheim-9")
        self.start()
        warte_auf("NAS neu gestartet (sauber)")
        alles = json.dumps(ersatz.post, ensure_ascii=False)
        self.assertNotIn("geheim", alles.lower())
        self.assertNotRegex(alles, r"\d+\.\d+\.\d+\.\d+")      # keine IP-Adresse
        self.assertNotIn(os.uname().nodename, alles)

    def test_ersatz_normale_meldung_nach_wartezeit(self):
        ersatz = self.mit_ersatz(None)
        self.extra["ERSATZ_NACH"] = "0.5"
        self.start()
        self.stop()
        self.boot("boot-2")
        self.ntfy.status = 503
        self.start()
        self.abfragen(15)
        self.assertEqual([p["title"] for p in ersatz.post], ["NAS neu gestartet (sauber)"])

    def test_healthcheck(self):
        self.assertEqual(self.gesund(), 1)
        self.start()
        self.assertEqual(self.gesund(), 0)
        self.ntfy.status = 403
        self.usv("OB")
        self.abfragen(5)
        self.assertEqual(self.gesund(STAU_MAX="0"), 1)
        self.stop(hart=True)
        with open(self.pfad("puls")) as f:
            puls = json.load(f)
        puls["zeit"] -= 120
        self.schreiben("puls", json.dumps(puls))
        self.assertEqual(self.gesund(), 1)

    # -- NAS-Neustart
    def test_container_neustart_meldet_nichts(self):
        self.start()
        self.stop()
        self.start()
        self.stop(hart=True)
        self.start()
        self.warte()

    def test_nas_sauber_neu_gestartet(self):
        self.start()
        self.stop()
        self.boot("boot-2")
        self.start()
        self.warte("NAS neu gestartet (sauber)")
        self.assertEqual(self.ntfy.post[0]["priority"], 3)
        self.stop()
        self.start()
        self.warte("NAS neu gestartet (sauber)")

    def test_nas_harter_ausfall(self):
        self.start()
        self.stop(hart=True)
        self.boot("boot-2")
        self.start()
        self.warte("NAS neu gestartet (vermutlich harter Ausfall)")

    def test_nas_neustart_waechter_war_lange_aus(self):
        self.start()
        self.stop()
        self.boot("boot-2", time.time() + 7200)
        self.start()
        self.warte("NAS neu gestartet (Ursache unklar)")

    def test_sicherer_modus_und_zurueck(self):
        self.start()
        self.usv("OB")
        self.warte("Stromausfall")
        self.stop()
        self.boot("boot-2", time.time() + 7200)
        self.usv("OL CHRG")
        self.start()
        self.warte("Stromausfall", "NAS neu gestartet (nach Stromausfall)", "Strom wieder da")
        self.assertIn("höchstens", self.ntfy.post[2]["message"])

    def test_akku_versagt_waehrend_ausfall_und_erneut_akkubetrieb(self):
        self.start()
        self.usv("OB")
        self.warte("Stromausfall")
        self.stop(hart=True)
        self.boot("boot-2")
        self.start()
        self.warte("Stromausfall", "NAS neu gestartet (vermutlich harter Ausfall)", "Stromausfall")

    # -- Statusansicht
    def test_statusansicht(self):
        with http.server.HTTPServer(("127.0.0.1", 0), None) as frei:
            port = frei.server_address[1]
        ansicht = subprocess.Popen(
            [sys.executable, "-B", os.path.join(os.path.dirname(SKRIPT), "status.py")], stdout=subprocess.DEVNULL,
            env={**self.umgebung(), "STATUS_ADRESSE": "127.0.0.1", "STATUS_PORT": str(port)})

        def holen(pfad="/", methode="GET"):
            for _ in range(100):
                try:
                    c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                    c.request(methode, pfad)
                    a = c.getresponse()
                    return a.status, a.read().decode()
                except ConnectionRefusedError:
                    time.sleep(0.05)
            self.fail("Statusansicht startet nicht")
        try:
            self.assertIn("Keine Daten", holen()[1])
            self.usv("ALARM OL RB", ups_alarm="<script>x</script>", ups_model="Test-USV")
            self.start()
            self.warte("USV-Akku ersetzen")
            code, text = holen()
            self.assertEqual(code, 200)
            for teil in ("Netzbetrieb", "87 %", "ca. 25 Min.", "Test-USV", "USV-Akku ersetzen",
                         "Strom ist da, Akku muss ersetzt werden", "Original: ALARM OL RB", "&lt;script&gt;"):
                self.assertIn(teil, text)
            self.assertNotIn("<script>", text)
            self.assertNotIn(TOKEN, text)
            self.usv("OB LB", battery_charge=None)
            self.warte("USV-Akku ersetzen", "Stromausfall", "USV-Akku fast leer")
            text = holen()[1]
            self.assertIn("USV läuft auf Akku", text)
            self.assertIn("unbekannt", text)
            self.nut.fehler = "ERR DATA-STALE"
            self.warte("USV-Akku ersetzen", "Stromausfall", "USV-Akku fast leer", "USV nicht erreichbar")
            self.assertIn("zuletzt gelesenen", holen()[1])
            self.stop()
            with open(self.pfad("puls")) as f:
                puls = json.load(f)
            self.schreiben("puls", json.dumps({**puls, "zeit": puls["zeit"] - 120}))
            self.assertIn("Wächter antwortet nicht", holen()[1])
            self.schreiben("puls", json.dumps({**puls, "zeit": time.time(), "haupt_weg_seit": time.time(),
                                               "haupt_fehler": "HTTP 401", "konfig_fehler": ["NTFY_ZWEIT_URL: x"]}))
            text = holen()[1]
            self.assertIn("Haupt-ntfy ist seit", text)
            self.assertIn("NTFY_ZWEIT_URL", text)
            self.assertEqual(holen("/../run/secrets/usv.env")[0], 404)
            self.assertEqual(holen("/", "POST")[0], 501)
        finally:
            ansicht.terminate()
            self.assertEqual(ansicht.wait(10), 0)

    def test_kuerzel_in_klartext(self):
        code = ("import waechter as w; "
                "print([w.status_text(s) for s in ('OL', 'OB DISCHRG LB', 'ALARM OL', 'OL XYZ', '')], "
                "w.alarm_text('Replace battery!'), w.alarm_text('Something else'))")
        aus = subprocess.run([sys.executable, "-B", "-c", code], cwd=os.path.dirname(os.path.abspath(SKRIPT)),
                             env=self.umgebung(), capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(aus.stdout.strip(), "['Strom ist da', 'Stromausfall, läuft auf Akku, Akku fast leer, "
                         "Akku entlädt sich', 'Strom ist da, USV meldet eine Störung', "
                         "'Strom ist da, unbekannter Status „XYZ“', 'unbekannt'] Akku ersetzen! Something else",
                         aus.stderr)

    # -- Zustand
    def test_defekter_zustand(self):
        self.schreiben("zustand.json", '{"kaputt')
        self.start()
        self.usv("OB")
        self.warte("Stromausfall")


if __name__ == "__main__":
    unittest.main()
