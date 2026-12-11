# Übersicht über den Programmcode

Ausführliche Erklärung: [`docs/ENTWICKLUNG.md`](../docs/ENTWICKLUNG.md). Jede Datei beginnt mit einer Beschreibung, jede Funktion hat einen Erklärungssatz.

| Datei / Ordner | Aufgabe |
|---|---|
| `main.py` | App zusammenbauen: Middleware (Sicherheits-Header, Größenlimit, Sitzungen), Fehlerseiten, Routen einhängen |
| `config.py` | Einstellungen aus Umgebungsvariablen (`.env`) und Grenzwerte |
| `db.py` | Datenbank-Verbindung, Tabellen anlegen, neue Spalten nachziehen (`_NEW_COLUMNS`) |
| `models.py` | Tabellen als Python-Klassen (Wahl, Wahlgang, Kandidat, Code, Stimme, Urne, Benutzer, Protokoll …) |
| `services.py` | Fachlogik: Code prüfen, Stimme abgeben, Urne leeren, auszählen, Stichwahl-Empfehlung |
| `security.py` | Passwörter, Anmeldung/Rollen, CSRF-Schutz, Sperre bei Fehlversuchen, Protokoll |
| `accounts.py` | Benutzer anlegen, Passwort setzen, Ersteinrichtung (Einrichtungscode) |
| `settings.py` | Einstellungen aus der Datenbank: Schulname, Logo, Adresse im QR-Code, Design-Farben (`/theme.css`), Footer-Text/Links, Protokoll-Gestaltung |
| `candidate_io.py` | Kandidaten exportieren/importieren (Datei, mit strenger Prüfung) |
| `roster.py` | Personenliste (z. B. Lehrer/innen) für die manuelle Abhak-Liste im Wahlbüro: JSON-Import/-Update, Haken umschalten/zurücksetzen - unabhängig von einer einzelnen Wahl |
| `election_io.py` | Ganze, abgeschlossene Wahlen exportieren/importieren (ZIP mit Prüfsumme, für einen Server-Umzug) |
| `pdfs.py` | Code-Zettel, Wahlprotokoll und Datenschutz-Erklärung als PDFs |
| `images.py` | Bilder prüfen, verkleinern, neu kodieren |
| `timeutil.py` | Zeit: in der Datenbank immer UTC, Anzeige in der Schulzeitzone |
| `web.py` | Gemeinsame Hilfen für die HTML-Seiten (Vorlagen-Rahmen, Meldungen, Abteilungsfarben) |
| `manage.py` | Kommandozeile für Notfälle (Passwort zurücksetzen, Einrichtungscode anzeigen) |
| `routes/` | Alle Web-Seiten, eine Datei pro Aufgabe (Übersicht in `routes/__init__.py`) |
| `templates/` | HTML-Vorlagen (`base.html` = Rahmen, `admin_*.html` = Backoffice) |
| `static/` | `style.css`, `theme.js`, `app.js`, `points.js`, `fonts/`; SGA-Scanner: `jsqr.js` (lokal vendored, MIT-Lizenz in `LICENSE-jsQR.txt`), `sga_scan.js`, `sga_wait.js`, `sga_beamer.js` (bedient jetzt auch den Live-/Wahlbüro-Beamer von Standardwahlen); `vote_wait.js` (Wartezimmer-Polling für Standardwahlen im Live-/Wahlbüro-Modus); `roster.js` (Personenliste: Suche/Haken ohne Seitenneuladen) |
