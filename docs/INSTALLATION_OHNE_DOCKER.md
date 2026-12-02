# Installation ohne Docker (native Installation)

Alternative zu [`INSTALLATION.md`](INSTALLATION.md) für Server, auf denen Docker nicht erlaubt oder nicht
installiert ist. Läuft direkt mit Python/`systemd` auf dem Server - funktional identisch zur Docker-Variante
(dieselbe App, dieselbe Datenbank-Logik), nur ohne Container.

**Inhalt:** [1 Voraussetzungen](#1-voraussetzungen) · [2 Datenbank](#2-datenbank-wählen) ·
[3 Installieren](#3-installieren) · [4 Testen](#4-testen) · [5 Dauerbetrieb mit systemd](#5-dauerbetrieb-mit-systemd) ·
[6 HTTPS](#6-https) · [7 Erste Einrichtung](#7-erste-einrichtung) · [8 Backup](#8-backup) · [9 Updates](#9-updates)

---

## 1. Voraussetzungen

| Was | Empfehlung |
|---|---|
| **Server** | Linux (Ubuntu 24.04 LTS oder Debian 12/13) mit `sudo`-Rechten |
| **Python** | 3.12 oder neuer |
| **Datenbank** | PostgreSQL 16 empfohlen (siehe [2](#2-datenbank-wählen)); für sehr kleine Wahlen (z. B. eine einzelne Abteilung) reicht auch SQLite |

```bash
sudo apt-get update
sudo apt-get install -y python3.12 python3.12-venv python3-pip git
```

## 2. Datenbank wählen

**PostgreSQL** (empfohlen, auch ohne Docker ein normales System-Paket):

```bash
sudo apt-get install -y postgresql
sudo -u postgres psql -c "CREATE USER schulwahl WITH PASSWORD 'HIER-EIN-SICHERES-PASSWORT';"
sudo -u postgres psql -c "CREATE DATABASE schulwahl OWNER schulwahl;"
```

**SQLite** (keine Installation nötig, aber nur für kleine, unkritische Wahlen - eine Datei statt eines
Datenbank-Servers, siehe Hinweis in [`CLAUDE.md`](../CLAUDE.md#stack)): einfach `DATABASE_URL` in Schritt 3 weglassen.

## 3. Installieren

```bash
git clone https://github.com/ropperp/schulwahl.git /opt/schulwahl
cd /opt/schulwahl
python3.12 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt

sudo useradd --system --home /opt/schulwahl --shell /usr/sbin/nologin schulwahl
sudo chown -R schulwahl:schulwahl /opt/schulwahl
```

`.env` anlegen (`sudo -u schulwahl nano /opt/schulwahl/.env`):

```bash
# Mit PostgreSQL (aus Schritt 2):
DATABASE_URL=postgresql+psycopg://schulwahl:HIER-EIN-SICHERES-PASSWORT@localhost/schulwahl
# Ohne die Zeile: SQLite-Datei ./schulwahl.db im Arbeitsverzeichnis

SECRET_KEY=HIER-ZUFÄLLIGER-WERT          # erzeugen mit: openssl rand -hex 32
PUBLIC_URL=https://wahl.meineschule.at    # ändert sich später jederzeit unter Einstellungen
WEB_CONCURRENCY=2                         # Anzahl der Worker-Prozesse (CPU-Kerne der Maschine)
```

(Weitere, optionale Variablen wie `TRUST_PROXY`, `COOKIE_SECURE`, `TZ` siehe [`docker-compose.yml`](../docker-compose.yml) -
dieselben Namen gelten auch hier, nur direkt in dieser `.env` statt in der von Docker Compose gelesenen.)

## 4. Testen

```bash
cd /opt/schulwahl
set -a; source .env; set +a
.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000
```

In einem zweiten Terminal: `curl -s http://127.0.0.1:8000/health` sollte `{"status":"ok"}` zeigen. Mit `Strg+C` beenden,
wenn es funktioniert - weiter mit dem Dauerbetrieb.

## 5. Dauerbetrieb mit systemd

`/etc/systemd/system/schulwahl.service`:

```ini
[Unit]
Description=Schulwahl
After=network.target postgresql.service

[Service]
Type=simple
User=schulwahl
Group=schulwahl
WorkingDirectory=/opt/schulwahl
EnvironmentFile=/opt/schulwahl/.env
ExecStart=/opt/schulwahl/.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000 \
  --no-access-log --no-server-header --timeout-keep-alive 20
Restart=on-failure
RestartSec=3
NoNewPrivileges=true
ProtectSystem=strict
ReadWritePaths=/opt/schulwahl
PrivateTmp=true

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now schulwahl
sudo systemctl status schulwahl          # "active (running)"?
journalctl -u schulwahl -f               # Logs ansehen
```

`--host 127.0.0.1` bindet die App nur lokal - sie ist absichtlich **nicht** direkt aus dem Internet erreichbar,
sondern nur über den Reverse-Proxy aus Schritt 6 (genau wie bei der Docker-Variante).

## 6. HTTPS

Ein Reverse-Proxy übernimmt HTTPS und reicht Anfragen an `127.0.0.1:8000` weiter - entweder:

- **Caddy** (am einfachsten, holt automatisch ein Let's-Encrypt-Zertifikat): System-Paket installieren
  ([offizielle Anleitung](https://caddyserver.com/docs/install#debian-ubuntu-raspbian)), dann `/etc/caddy/Caddyfile`:

  ```caddyfile
  wahl.meineschule.at {
      reverse_proxy 127.0.0.1:8000
  }
  ```

  `sudo systemctl reload caddy`.

- **NGINX** (falls die Schule schon einen Proxy betreibt): Vorlage [`deploy/nginx.conf.example`](../deploy/nginx.conf.example)
  verwenden - wichtig ist dort vor allem, dass `X-Forwarded-For` **ersetzt**, nicht angehängt wird (siehe
  Kommentar in der Vorlage), sonst lässt sich die Fehlversuchs-Sperre umgehen. In der `.env` dann zusätzlich
  `TRUST_PROXY=1` und `COOKIE_SECURE=1` setzen und `schulwahl` neu starten (`sudo systemctl restart schulwahl`).

## 7. Erste Einrichtung

Wie bei der Docker-Variante: `https://wahl.meineschule.at/admin` öffnen, Einrichtungscode eingeben (steht im Log:
`journalctl -u schulwahl | grep EINRICHTUNGSCODE`, oder erneut anzeigen mit
`cd /opt/schulwahl && . .venv/bin/activate && set -a && source .env && set +a && python -m app.manage setup-code`).
Ab hier identisch zu [`INSTALLATION.md`, Kapitel 5](INSTALLATION.md#5-erste-einrichtung-im-browser).

## 8. Backup

`scripts/backup.sh`/`restore.sh` setzen Docker voraus - nativ stattdessen direkt:

```bash
# PostgreSQL:
sudo -u postgres pg_dump --no-owner schulwahl | gzip > /sicher/schulwahl-$(date +%Y%m%d-%H%M%S).sql.gz

# SQLite (Dienst kurz anhalten, damit die Datei nicht mitten im Schreiben kopiert wird):
sudo systemctl stop schulwahl
cp /opt/schulwahl/schulwahl.db /sicher/schulwahl-$(date +%Y%m%d-%H%M%S).db
sudo systemctl start schulwahl
```

Automatisch jede Stunde per Cron (Beispiel für PostgreSQL), und wie beim Docker-Backup **zusätzlich auf ein
zweites Gerät kopieren**:

```bash
sudo crontab -e
# 0 * * * *  pg_dump --no-owner -U postgres schulwahl | gzip > /sicher/schulwahl-$(date +\%Y\%m\%d-\%H\%M\%S).sql.gz
```

Zurückspielen (PostgreSQL):

```bash
sudo systemctl stop schulwahl
gunzip -c /sicher/schulwahl-20261105-120000.sql.gz | sudo -u postgres psql schulwahl
sudo systemctl start schulwahl
```

## 9. Updates

```bash
cd /opt/schulwahl
# vorher sichern! (Schritt 8)
sudo -u schulwahl git pull
sudo -u schulwahl .venv/bin/pip install -r requirements.txt
sudo systemctl restart schulwahl   # Datenbank wird beim Start automatisch erweitert
sudo systemctl status schulwahl
```

Nicht während einer laufenden Wahl aktualisieren. Weiter: [`BETRIEB.md`](BETRIEB.md) (Ablauf am Wahltag) ·
[`SICHERHEIT.md`](SICHERHEIT.md) (Sicherheitskonzept und Tests).
