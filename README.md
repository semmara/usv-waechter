# USV-Wächter

Kleiner Docker-Container, der alle 10 Sekunden den Status einer USV über [NUT](https://networkupstools.org/) liest und Änderungen
über [ntfy](https://ntfy.sh/) meldet: Stromausfall, Akku fast leer, Akku ersetzen, USV nicht erreichbar, NAS neu gestartet.
Dazu gibt es eine schlichte Statusseite im Browser.

**[Projektseite mit Bildern und Anleitung](https://semmara.github.io/usv-waechter/)**

<img src="docs/bilder/status-ausfall-hell.png" width="380" alt="Statusseite während eines Stromausfalls (Beispieldaten)">

Entstanden für eine Synology mit DSM 7, deren eingebauter USV-Dienst ein NUT-Server ist. Läuft mit jedem NUT-Server, der Lesen ohne
Anmeldung erlaubt. Nur Python-Standardbibliothek, keine Zusatzpakete.

> **English:** Small Docker container that polls a UPS via NUT (read-only) and sends change notifications through ntfy, with a tiny
> status page. Built for Synology DSM 7, works with any NUT server that allows anonymous reads. Messages, code comments and docs are in German.

- **Nur lesen:** Es wird ausschließlich `LIST VAR` benutzt, nie ein Befehl an die USV geschickt.
- **Nichts geht verloren:** Meldungen werden gespeichert und nachgereicht, auf Wunsch über Ausweichserver.
- **Abgeschottet:** ohne root, `read_only`, `cap_drop: ALL`, `no-new-privileges`, 64 MB. Der Wächter öffnet keinen Port.

> **Ersetzt keinen NUT-Client:** Der Wächter meldet nur, er fährt nichts herunter.
> Bei Stromausfall kommen Meldungen nur an, wenn auch Router und Glasfasermodem an der USV hängen.

## Einrichten

Voraussetzungen: Docker mit Compose, ein NUT-Server und ein ntfy-Server. Auf Synology: *Systemsteuerung → Hardware & Energie → USV* aktivieren.

```
git clone https://github.com/semmara/usv-waechter.git && cd usv-waechter
cp .env.example .env && chmod 600 .env     # anpassen
chmod 700 data
docker compose up -d --build
```

`data/` und `.env` müssen dem Benutzer aus `PUID`/`PGID` gehören. Den Token auf dem ntfy-Server erzeugen und als `NTFY_TOKEN` eintragen,
am besten für ein Konto, das nur in dieses eine Thema schreiben darf:

```
ntfy user add usv
ntfy access usv usv write-only
ntfy token add --label=usv-waechter usv
```

Die Statusseite ist zunächst nur unter `127.0.0.1:2587` erreichbar. Für das Heimnetz in der `.env` bei `STATUS_ADRESSE` die Adresse des
Servers eintragen. Sie hat **keine Anmeldung** und gehört nicht ins Internet.

### Vom eigenen Rechner aus auf ein NAS

Mit `deploy.env` (Vorlage: `deploy.env.example`) laufen diese Skripte per SSH:

| Skript | Zweck |
|---|---|
| `konto-einrichten.sh` | legt Konto und Token im ntfy-Container desselben Servers an und trägt den Token in die `.env` ein, ohne ihn anzuzeigen |
| `deploy.sh` | kopiert die Dateien, baut das Image auf dem Server und startet es; die `.env` dort bleibt unberührt |
| `zweitserver-einrichten.sh` | fragt den Token für den zweiten Server verdeckt ab |
| `ersatz-einrichten.sh` | erzeugt das geheime Thema für den öffentlichen Ersatz und legt es in die Zwischenablage; fehlt `NTFY_ERSATZ_URL`, trägt es `https://ntfy.sh` ein |

Voraussetzungen: SSH-Anmeldung mit Schlüssel, und der SSH-Benutzer darf auf dem Server **Docker ohne sudo** benutzen. Auf einer Synology ist
das nicht voreingestellt: Der Benutzer braucht dafür Zugriff auf `/var/run/docker.sock`, was praktisch Root-Rechten entspricht. Ohne dieses Recht
die Befehle aus „Einrichten“ direkt auf dem Server mit `sudo` ausführen. `PUID` muss die Kennung des SSH-Benutzers sein (`id -u`).

Die `.env` auf dem Server zuerst nach Vorlage anlegen. Im Container Manager erscheint das Projekt, wenn man es dort einmalig mit
diesem Ordner als vorhandenes Projekt anlegt.

## Meldungen

| Ereignis | Priorität | Wann |
|---|---|---|
| Stromausfall (OB) | hoch | sofort, mit Akkustand und Restlaufzeit |
| Akku fast leer (LB) | höchste | im Akkubetrieb sofort, im Netzbetrieb nach 3 Abfragen in Folge |
| Strom wieder da | normal | sofort, mit Dauer („höchstens“, wenn der Wächter zwischendurch nichts sehen konnte) |
| Akku ersetzen (RB) | hoch | nach 3 Abfragen in Folge, danach wöchentlich |
| Akku wieder in Ordnung | hoch | wenn im Netzbetrieb 30 Abfragen (5 Minuten) lang weder RB noch ein anderer Alarm ansteht |
| USV oder NUT-Server nicht erreichbar | hoch | nach 6 Fehlversuchen (rund 1 Minute) |
| USV wieder erreichbar | hoch | sofort, nur wenn der Ausfall gemeldet wurde |
| NAS neu gestartet | normal | beim ersten Start des Wächters nach einem Neustart des Servers |

**Sauber oder hart?** Beim Stoppsignal vermerkt der Wächter das sofort in `data/beendet`. Fehlt der Vermerk nach einem Neustart des Servers,
meldet er „vermutlich harter Ausfall“. War der Container dabei schon länger als 30 Minuten gestoppt, meldet er „Ursache unklar“.
Den Neustart erkennt er an der Boot-Kennung des Kernels, ein Neustart nur des Containers löst nichts aus.

**ntfy nicht erreichbar:** Nachrichten bleiben gespeichert und werden in der richtigen Reihenfolge nachgesendet, mit der Zeit des Ereignisses.
Doppelt kann eine Nachricht nur ausnahmsweise kommen: wenn der Wächter genau zwischen Senden und Speichern abbricht oder ein Server
sie annimmt, aber länger als 10 Sekunden nicht antwortet. Wiederholungen tragen dieselbe Kennung (`sequence_id`).

**Healthcheck:** „unhealthy“, wenn die Abfrage hängt, eine ntfy-Adresse falsch eingetragen ist, `data/` nicht beschreibbar ist, Nachrichten seit mehr als 15 Minuten warten
oder der Hauptserver so lange gestört ist (z. B. Token ungültig), auch wenn ein Ausweichserver einspringt. Der Hauptserver wird dafür
alle 5 Minuten geprüft, ohne etwas zu senden. Umleitungen gelten als Störung: Leitet der Server von http auf https um, gleich die
https-Adresse eintragen. Ein einmaliger Fehler beim Senden (z. B. HTTP 500)
gilt nach 10 Minuten ohne weiteren Fehler als behoben. Lehnt er nur das Senden ab (z. B. falsches Thema oder fehlendes Recht), verschwindet
die Störung nach der nächsten erfolgreichen Meldung oder nach `docker restart usv-waechter`.

**Datenschutz:** Meldungen enthalten keine Gerätenamen, Modelle, Versionen, Seriennummern oder IP-Adressen (per Test abgesichert).

## Ausweichserver (optional)

Reihenfolge: Hauptserver → zweiter eigener Server → öffentlicher Ersatz. Jede Meldung geht nur an den ersten, der sie annimmt.
Wichtige Meldungen weichen sofort aus, normale nach 2 Minuten. Jeder Server bekommt nur seinen eigenen Token.

- **Zweiter eigener Server:** `NTFY_ZWEIT_URL`, `NTFY_ZWEIT_TOKEN` und bei Bedarf `NTFY_ZWEIT_THEMA`. Er sollte auf einem anderen Gerät laufen,
  über das Internet nur mit `https://`.
- **Öffentlicher Ersatz:** `NTFY_ERSATZ_URL`, z. B. `https://ntfy.sh`. Die Texte liegen dann bei einem fremden Dienst, und lesen kann sie jeder,
  der den Themennamen kennt. `NTFY_ERSATZ_THEMA` deshalb lang und zufällig wählen; ohne eigenes Thema wird nichts dorthin gesendet.
  `NTFY_ERSATZ_TOKEN` nur, falls der Server einen verlangt.

Die Themen auf den Ausweichservern auch in der ntfy-App abonnieren.

## Einstellungen

Alle in der `.env`, Vorlage mit Erklärungen: [.env.example](.env.example). Danach `docker compose up -d` ausführen;
nach Änderungen an Tokens oder dem Ersatz-Thema `docker restart usv-waechter`.

| Variable | Bedeutung | Vorgabe |
|---|---|---|
| `INTERVALL` | Sekunden zwischen zwei Abfragen, 1 bis 30 (andere Werte werden angepasst) | 10 |
| `BESTAETIGEN` | Abfragen in Folge, bis RB (im Netzbetrieb auch LB) gemeldet wird | 3 |
| `RB_ENTWARNEN` | Abfragen ohne Alarm bis zur Entwarnung | 30 |
| `FEHLVERSUCHE` | Fehlversuche bis „nicht erreichbar“ | 6 |
| `ERINNERUNG` | Abstand der Erinnerung „Akku ersetzen“ in Sekunden | 604800 |

Token erneuern: `konto-einrichten.sh` erneut ausführen, danach auf dem ntfy-Server den alten mit `ntfy token remove usv <token>` entfernen.

## Testen

```
tests/alle.sh
```

Spielt alle Ereignisse mit nachgestelltem NUT- und ntfy-Server durch, ohne USV und ohne Netz nach außen. Braucht nur Docker.

## Lizenz

[MIT](LICENSE), © 2026 Rainer Semma
