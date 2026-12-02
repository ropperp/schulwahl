# Schulwahl

Digitale Schulsprecher- und Abteilungssprecherwahl für Schulen. Läuft selbst gehostet auf einem eigenen Server
(Docker Compose oder nativ) – keine Cloud, keine fremde Firma sieht die Daten. Schulname, Logo, Design-Farben und
Footer-Links sind einstellbar, nicht fest einprogrammiert – passt sich also auch an andere Schulen an.

> **Installation Schritt für Schritt:** [`docs/INSTALLATION.md`](docs/INSTALLATION.md) (Docker, empfohlen) ·
> [`docs/INSTALLATION_OHNE_DOCKER.md`](docs/INSTALLATION_OHNE_DOCKER.md) (nativ mit Python/`systemd`)
> · Ablauf am Wahltag: [`docs/BETRIEB.md`](docs/BETRIEB.md) · Sicherheit: [`docs/SICHERHEIT.md`](docs/SICHERHEIT.md)

## Was kann die App?

- **Schüler/innen** geben einen 6-stelligen Code ein (oder scannen den QR-Code), wählen Schulsprecher/in und
  Abteilungssprecher/in und schicken ab. Die Stimme ist **anonym** – nirgends in der Datenbank steht, wer wie gewählt hat.
- **Wahlleitung** (Backoffice unter `/admin`) legt Kandidat/innen an, druckt Code-Zettel mit QR-Code, startet und
  beendet die Wahl, sieht die Beteiligung live und erstellt nach Wahlende Ergebnis, Protokoll-PDF und CSV.
- Bei einem Gleichstand oder zu vielen Kandidat/innen schlägt die App eine **Stichwahl** vor; entschieden wird aber
  immer von Menschen, nie automatisch - alternativ kann die Wahlleitung einen Gleichstand auch direkt per **Los/Münze**
  eintragen.
- Standardwahlen funktionieren auch **ohne eigene Abteilungen** (z. B. für eine Personengruppe ohne
  Abteilungszuordnung) und können das "Klasse"-Feld bei Kandidat/innen ein- oder ausblenden.
- **Ein Button „Wahl erstellen“** führt in drei Schritten (Wahlmethode, Stimmabgabemethode, Details/Kandidat/innen)
  durch das Anlegen, egal ob Einzelstimmen- oder Punktewahl - und egal ob per gedrucktem Kuvert-Code, live am
  Beamer oder im Wahlbüro ohne Warteraum.
- **Punktewahl** (für Wahlen mit mehreren zu besetzenden Plätzen, z. B. mehrere Vertreter/innen eines Gremiums):
  jede Person vergibt per Dropdown an alle Kandidat/innen eine Punktzahl, mit Einmal-Zugängen statt Codes - live am
  Beamer (ein QR nach dem anderen, im Browser per Kamera-Scanner eingelöst, plus fester Einstiegslink mit
  Code-Eingabe für alle ohne Kamera), im Wahlbüro per Tablet ohne Warteraum, oder als Kuvert-Zettel über den Tag
  verteilt - bekommt dieselben PDF-Protokolle wie eine Einzelstimmen-Wahl.
- **Export/Import ganzer Wahlen** (ZIP mit Prüfsumme): beendete Wahlen für einen Server-Umzug sichern und auf einem
  anderen Server wieder einspielen - ohne Codes/Tokens, ohne Benutzerkonten.
- **Design und Footer einstellbar** (Einstellungen → Design/Footer): Primär- und Akzentfarbe sowie Beschreibung,
  Kontaktangaben und die vier Footer-Links lassen sich im Backoffice ändern, ohne Code anzufassen.

## Installation

```bash
git clone https://github.com/ropperp/schulwahl.git
cd schulwahl
./setup.sh
```

`./setup.sh` fragt ein paar Dinge ab (Passwort für die Datenbank, Port, ob mit eigener Domain oder nur im Schulnetz)
und startet dann alles. Am Ende zeigt es einen Einrichtungscode – damit wird im Browser unter `/admin` der erste
Administrator-Zugang angelegt. Details, auch für eine eigene Domain mit automatischem HTTPS-Zertifikat:
[`docs/INSTALLATION.md`](docs/INSTALLATION.md).

Kein Docker erlaubt oder installiert? [`docs/INSTALLATION_OHNE_DOCKER.md`](docs/INSTALLATION_OHNE_DOCKER.md)
zeigt dieselben Schritte nativ mit Python-venv und `systemd`.

## Wichtige Befehle

```bash
docker compose ps                                                   # läuft alles?
docker compose logs app --tail 100                                  # Logs ansehen
./scripts/backup.sh                                                 # Datenbank sichern
./scripts/restore.sh backups/<datei>.sql.gz                         # Datenbank zurückspielen
docker compose exec app python -m app.manage reset-password admin   # Admin-Passwort vergessen? Notfall-Befehl
git pull && docker compose up -d --build                            # Update einspielen (vorher Backup!)
```

(Native Installation ohne Docker: dieselben Abläufe, nur mit `systemctl`/`pg_dump` statt `docker compose` - siehe
[`docs/INSTALLATION_OHNE_DOCKER.md`](docs/INSTALLATION_OHNE_DOCKER.md).)

## Entwicklung

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
ADMIN_PASSWORD=test python -m pytest                   # Tests laufen lassen (SQLite)
TEST_DATABASE_URL=postgresql+psycopg://user:pw@host/db ADMIN_PASSWORD=test python -m pytest   # zusätzlich gegen PostgreSQL
ADMIN_PASSWORD=test uvicorn app.main:app --reload       # lokal starten, Login: admin / test
```

Mehr für Entwickler/innen: [`docs/ENTWICKLUNG.md`](docs/ENTWICKLUNG.md) (Aufbau, Dateistruktur, Anleitungen) und
[`app/README.md`](app/README.md) (Dateiübersicht).
