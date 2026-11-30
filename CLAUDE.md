# Schulwahl

Digitale Schulsprecher- und Abteilungssprecherwahl für eine HTL (ca. 1000–1200 Schüler, Abteilungen z. B. Elektrotechnik, Mechatronik, Maschinenbau).
Selbst gehostet per Docker Compose (Linux-Server der Schule, Domain z. B. wahl.htl1-klu.at; Entwicklung/Test auch auf Raspberry Pi).
Sprache der Oberfläche, Kommentare und Doku: Deutsch (österreichisch: „Klassenvorstand“).

## Stack
- Python 3.12, FastAPI, SQLAlchemy 2.x, Jinja2 (serverseitig gerendert, fast kein JavaScript), PostgreSQL 16 (SQLite für Tests/lokal)
- reportlab (PDF, QR), Pillow (Bilder), Docker Compose: `db`, `app`, optional `caddy` (Profil `https`)
- Kein Frontend-Framework, kein Build-Schritt, kein CDN. Passwort-Hashing mit `hashlib.scrypt` (keine Extra-Abhängigkeit)

## Befehle
```bash
ADMIN_PASSWORD=test python -m pytest                                          # SQLite
TEST_DATABASE_URL=postgresql+psycopg://user:pw@host/db python -m pytest        # PostgreSQL - bei Abstimmung/Auswertung IMMER beide
ADMIN_PASSWORD=test uvicorn app.main:app --reload                             # Login: admin / test
./setup.sh | docker compose up -d --build | ./scripts/backup.sh | ./scripts/restore.sh <datei>
python scripts/loadtest.py --url ... --voters 1000 --spread 30                # Lasttest gegen echten Server
docker compose exec app python -m app.manage reset-password admin            # Notfall-CLI
```

## Verzeichnisse
```
app/main.py            App, Middleware (Sicherheits-Header, Body-Limit, Sessions), Fehlerseiten
app/config.py          Env-Variablen und Limits
app/db.py              Engine, init_db() (Advisory-Lock bei PostgreSQL wegen mehrerer Worker), _migrate() (neue Spalten)
app/models.py          Election, Department, Race, Candidate, Code, Vote, PendingBallot, Image, Setting, User, AuditLog
app/services.py        Status, Codes, cast_vote, flush_ballots (Urne), Auswertung (compute_results, decide), delete_election
app/security.py        Passwörter (scrypt), Rollen/Abhängigkeiten (require_staff/require_admin, staff_form/admin_form), CSRF, Limiter, audit()
app/candidate_io.py    Export/Import von Wahlgängen + Kandidaten (JSON, Fotos als Base64, strenge Prüfung vor dem Speichern)
app/election_io.py     Export/Import GANZER abgeschlossener Wahlen (ZIP mit Prüfsumme, für einen Server-Umzug)
app/accounts.py        Ersteinrichtung (Einrichtungscode, complete_setup), optional Start-Admin aus ADMIN_PASSWORD, set_password()
app/manage.py          Kommandozeile (list-users, reset-password, create-user)
app/routes/            vote.py (Schüler) | public.py (Ergebnis, Archiv, Bilder) | auth.py (Login, Ersteinrichtung /admin/setup, Konto) | users.py (Benutzer, Protokoll)
                       settings.py (Einstellungen) | elections.py (Wahlen, Dashboard, Stichwahlen, Exporte) | candidates.py | codes.py | common.py (Hilfen)
                       sga.py (SGA-Punktewahl: öffentliche Token-Stimmabgabe + Zugänge/Beamer/Export-Import/Datenschutz-PDF im Backoffice)
docs/ENTWICKLUNG.md    Entwickler-Handbuch; app/README.md Dateiübersicht. tests/test_docs.py erzwingt Erklärungssätze (Docstrings) für jede Funktion/Klasse/Datei
app/settings.py        Schulname/Logo/QR-Adresse aus DB, Cache nur 5 s (mehrere Worker!)
app/pdfs.py, images.py, timeutil.py, web.py
scripts/               backup.sh, restore.sh, loadtest.py   |  deploy/nginx.conf.example  |  docs/ (INSTALLATION, BETRIEB, SICHERHEIT)
tests/                 test_voting, test_ballot_box, test_accounts, test_security (automatische Prüfung ALLER Routen), test_admin, test_backoffice, test_features
```

## Wahlgeheimnis (wichtigste Regel!)
- `votes` hat **keinen Verweis auf `codes`, keinen Zeitstempel, zufällige UUID**. `candidate_id = NULL` = ungültig. Nie Spalten ergänzen, die Stimme und Code verbinden.
- **PostgreSQL-`xmin`-Falle:** Schreibt man Code-Verbrauch und Stimmen in derselben Transaktion in `votes`, tragen beide dieselbe Transaktions-ID → per SQL zuordenbar.
  Deshalb schreibt `cast_vote` Stimmen nur in die **Urne `pending_ballots`**; `flush_ballots()` übernimmt sie nach Wahlende **in einer Transaktion, gemischt** nach `votes`
  (aufgerufen aus `compute_results`). `votes` darf NUR dort befüllt werden. Test: `test_no_transaction_id_links_votes_to_codes` (PostgreSQL).
- `cast_vote`: Code atomar per `UPDATE codes SET used = true WHERE id = ? AND used = false`; nur bei `rowcount == 1` werden die Stimmen (Urne) in **derselben Transaktion** geschrieben.
- Beide Stimmen (Schulsprecher + Abteilung) in einem Schritt; `review` speichert nichts. Kandidatenreihenfolge pro Stimmzettel zufällig (`race.ballot_candidates`, nicht die persistierte Liste verändern!).
- Wahl-Status `planned | running | ended` aus Start/Ende/`closed_at`. Ergebnisse, CSV, Protokoll erst nach Ende. Verwendete Codes sind nie löschbar.
- Der Status ist rein zeitbasiert und braucht nie eine manuelle Aktion zum "Starten" (außer beim SGA-Live-Modus mit seinem bewussten Lobby-Platzhalter, siehe dort) - wird z. B. `start_at` nachträglich über „Name & Zeitfenster“ (`admin_election.html`) geändert, springt die Wahl von selbst auf `running`, sobald die Zeit erreicht ist. Damit das auch sichtbar wird, ohne dass die Wahlleitung von Hand neu lädt, haben `admin_election.html` (Übersicht) und `admin_dashboard.html` ein `<meta http-equiv="refresh">`, solange der Status `planned` oder `running` ist (nicht mehr bei `ended` - da ändert sich nichts von selbst).

## Stichwahl-Entscheidung
- `Race.runoff_decision`: `""` offen, `yes`, `no` (setzt die Wahlleitung pro Wahlgang nach Wahlende, Route `/admin/races/{id}/runoff-decision`; gesperrt solange `results_public`).
- `services.runoff_advice()` liefert nur die **Empfehlung** (mehr als 2 Kandidat/innen ohne >50 % oder Gleichstand) und den `plan` (Kandidat/innen einer Stichwahl: Gleichstand Platz 1 / Top 2 inkl. Gleichplatzierte / Gleichstand Platz 2 = `deputy`). Die Entscheidung trifft nie das System.
- Veröffentlichen verlangt, dass jeder Wahlgang entschieden ist. „Stichwahl anlegen“ nur bei `yes`; `runoff-all` fasst alle `yes`-Wahlgänge in EINER neuen Wahl zusammen (`_build_runoff`; Abteilungs-Wahlgänge an ihre Abteilung gebunden, Abteilungen ohne Stichwahl entfallen). Platz 2 ist immer Stellvertretung (`decide()`). Eine neu angelegte Stichwahl ist immer `source="live"` (echte Codes), auch wenn sie aus einer manuellen Wahl entsteht.
- **Gleichstand per Los/Münze** (Alternative zur Stichwahl, auch für die SGA-Punktewahl, wo es keine Stichwahl gibt): Route `/admin/races/{id}/tie-break`, gesperrt solange `results_public` (wie `runoff-decision`). Die Wahlleitung trägt pro Gleichstand-Gruppe eine vollständige Reihenfolge ein (`rank_<Kandidat-ID>` = 1..N, muss eine lückenlose Permutation sein); gespeichert in `Race.tie_break_order` (JSON-Text: `{"<Stimmen-oder-Punktewert>": [Kandidat-IDs in entschiedener Reihenfolge]}`, `services.set_tie_break`/`parse_tie_break`/`clear_tie_break`). `decide()`/`decide_points()` lösen eine Gruppe, für die ein passender Eintrag existiert (gleiche Kandidat/innen-Menge), in Einzelplätze auf - der Rest der Logik (Sieger/in, Stellvertretung, `runoff_advice`) merkt den Unterschied zu einer "echten" Stimmenungleichheit nicht. Eine veraltete Los-Entscheidung (z. B. nach nachträglicher Kandidat/innen-Änderung) wird ignoriert, nicht angewendet. `services.unresolved_tie_groups()`/`resolved_tie_groups()` liefern die Gruppen für die Dashboard-Anzeige (`_results.html`: `tie_break_form`/`tie_break_resolved_note`, nur wenn ein `token` übergeben wird, also nicht auf öffentlichen Seiten).

## Abteilungslose Standardwahlen (`Department.is_general`)
- `/admin/elections/new`: Das Feld „Abteilungen“ ist optional. Leer gelassen, legt `create()` **einen** Platzhalter-`Department` namens „Allgemein“ (`is_general=True`) an - als reines Codes-/Klassen-Ziel, ohne eigenen Abteilungssprecher-Wahlgang (gedacht für Personengruppen ohne Abteilungszuordnung, z. B. Lehrkräfte, oder wenn Codes bewusst nur nach Klasse statt nach Abteilung verteilt werden sollen).
- Bewusst **keine** Schema-Änderung an `Code.department_id` (bleibt `NOT NULL`) - der Platzhalter ist einfach ein ganz normaler `Department`-Datensatz, nur mit `is_general=True` markiert. Codes-Seite/PDF/Beteiligung funktionieren unverändert (bei `code_mode == "class"` weiterhin mit Klassen-Aufschlüsselung je Platzhalter).
- `is_general`-Abteilungen tauchen nie in der Dropdown „Weiteren Wahlgang anlegen“ auf (`admin_candidates.html`) und bekommen bei `standard_races` keinen Abteilungssprecher-Wahlgang. `_build_runoff()` übernimmt das Flag beim Kopieren der Abteilungen in eine neu angelegte Stichwahl.
- Bekannte Einschränkung: `election_io.py` (Export/Import ganzer Wahlen) kennt `is_general` nicht - nach einem Server-Umzug sieht der Platzhalter wie eine normale Abteilung aus (funktional ohne Auswirkung, da ohnehin kein Abteilungssprecher-Wahlgang daran hängt).

## Manuell erfasste Wahlen (`Election.source`)
- `"live"` (Standard) = normale Wahl mit Codes. `"manual"` = bereits analog durchgeführte Wahl, deren Endergebnisse einmalig nachgetragen werden (z. B. die erste Runde vor einer jetzt folgenden digitalen Stichwahl) - ohne Codes, ohne Wahlgeheimnis-Mechanismus (die Zahlen sind schon öffentlich ausgezählt).
- Anlegen über `/admin/elections/new` (Haken „Ergebnisse nachtragen“); Start/Ende dürfen in der Vergangenheit liegen, die Wahl ist sofort `ended`.
- `structure_locked()` lässt bei `source == "manual"` Wahlgänge/Kandidat/innen bearbeiten, solange `results_public` falsch ist (sonst wäre wegen des sofortigen `ended`-Status nichts mehr änderbar).
- `services.set_manual_results()` schreibt die eingetragenen Stimmenzahlen direkt nach `votes` (Route `/admin/elections/{id}/manual-results`, ersetzt bestehende Stimmen des Wahlgangs vollständig). Kein Umweg über Codes/Urne nötig, weil keine laufende geheime Abstimmung zu schützen ist.
- `compute_results()`: bei `source == "manual"` ist die Konsistenzprüfung immer erfüllt (`expected = valid + invalid`, es gibt keine Codes zum Abgleich). Dashboard/öffentliche Ergebnisseite blenden die Wahlbeteiligung (Codes) für solche Wahlen aus.
- Ab dann läuft alles normal weiter: Stichwahl-Entscheidung, Veröffentlichen, Archiv (`/vergangene`, `/ergebnis/{id}`) unterscheiden nicht, wie die `votes`-Zeilen entstanden sind.

## SGA-Punktewahl (`Election.kind == "sga"`)
- Eigener Wahltyp für die Lehrervertreter/innen-Wahl in den Schulgemeinschaftsausschuss: ein einziger Wahlgang mit `Race.voting_mode == "points"`, Kandidat/innen alphabetisch (nicht zufällig gemischt - bei Dropdowns gibt die Reihenfolge keinen Vorteil). Platz 1 bekommt `Race.points_start` (Default 6) Punkte, jeder weitere Platz einen weniger (`points_for_rank`, min. 1). `services.parse_points()` verlangt, dass jede Punktzahl aus `points_multiset()` genau einmal vergeben wird (serverseitig geprüft, funktioniert auch ohne JavaScript - `static/points.js` sperrt vergebene Punktzahlen nur zusätzlich in den anderen Dropdowns). `.pointsrow` bricht auf schmalen Handybreiten per `flex-wrap`/Media-Query zweizeilig um (Name/Avatar oben, Dropdown darunter über die volle Breite) - sonst würde das Dropdown bei langen Namen seitlich abgeschnitten.
- **Eigenes Token-Modell** (`Token`, keine Abteilungszuordnung) statt `Code`: 6-stellige Codes wie bei Schüler-Codes (gleiches Alphabet, global eindeutig), damit sie sich notfalls abtippen lassen. Zwei getrennte Felder: `used` steuert nur die Beamer-Anzeige (welcher Code als Nächstes gezeigt wird), `voted` ist die einzige echte Stimmsperre (atomar wie bei `Code.used`, siehe `cast_ranked_vote`). Kein Zeitstempel, keine Verknüpfung zur Stimme (Wahlgeheimnis wie bei Codes).
- Drei Zugangs-Modi (`Election.token_mode`): `"live"` (Konferenz, Beamer zeigt nacheinander je einen QR-Code; Start erst wenn alle gescannt haben oder "trotzdem starten", wie bei `start_now`), `"envelope"` (Kuvert-Zettel wie bei Schüler-Codes, fester Zeitraum, PDF-Ausdruck) oder `"desk"` (Wahlbüro-Tablet: echtes Start/Ende wie bei `envelope`, aber kein PDF - die Tokens werden über dieselbe Beamer-Ansicht ausgegeben wie im Live-Modus, nur ohne Warteraum/Lobby-Trick; Lehrkräfte kommen über den ganzen Zeitraum verteilt einzeln herein und stimmen sofort ab, sobald die Uhrzeit den Start erreicht hat). Fester Einstiegs-QR (`/sga/{election_id}`, ändert sich nie) bietet ein Menü: mit der Kamera scannen oder Code manuell eingeben (`/sga/enter`) - für Nachzügler ohne Smartphone-Kamera; die Beamer-Seite kann zusätzlich auf eine "Restliste" (alle offenen Codes in Klartext) umschalten.
  - Beamer während `running`: bei `token_mode == "desk"` zusätzlich zur abgestimmt-Zahl auch die eingescannt-Zahl (`part.scanned`/`part.total`) - bei `desk` kommen ja laufend neue Leute dazu, bei `live` haben praktisch alle schon vor dem Start gescannt, daher dort nur die abgestimmt-Zahl.
  - Wartezimmer (`sga_wait.html`): bei `token_mode` `"envelope"`/`"desk"` (echter Zeitplan) zeigt es die konkrete Startzeit (`election.start_at`); bei `"live"` (10-Jahre-Lobby-Platzhalter als `start_at`) bleibt die generische Formulierung „die Wahlleitung hat die Wahl noch nicht gestartet“, sonst stünde dort ein sinnloses Datum.
  - Beamer-Eckbox (fester Einstiegs-QR, `.beamer-corner`): größenveränderbar per reinem CSS (`resize: both; overflow: auto`, kein JavaScript nötig) - am Laptop kleiner, am tatsächlichen Beamer größer ziehbar. Startgröße ist bewusst so gewählt, dass QR-Bild (skaliert über `width: 100%`) und Beschriftung ohne Scrollen hineinpassen.
  - Beamer: Schalter „Bildschirm wach halten“ (`#wakelock-btn` in `admin_beamer.html`, Logik in `static/sga_beamer.js`) nutzt die Wake-Lock-API (`navigator.wakeLock`); bleibt per `hidden`-Attribut unsichtbar, wenn der Browser sie nicht unterstützt (reines Progressive Enhancement, keine Fallback-Meldung nötig). Braucht HTTPS wie der Kamera-Scanner. Bei Tab-Wechsel (`visibilitychange`) wird der Wake Lock automatisch neu angefordert, falls er aktiv war - Browser geben ihn beim Verstecken der Seite sonst automatisch wieder frei.
- **Die Wahl endet nie automatisch**, auch wenn alle Zugänge verbraucht sind - neue Zugänge lassen sich jederzeit nachtragen (`/admin/elections/{id}/tokens`, solange nicht `ended`) und funktionieren sofort, wenn die Wahl schon läuft (kein Wartezimmer mehr nach dem Start).
- **In-Browser-Kamera-Scanner** (`static/sga_scan.js` + lokal eingebundenes `static/jsqr.js`, MIT-Lizenz in `static/LICENSE-jsQR.txt`): Auf der festen Einstiegsseite `/sga/{election_id}` startet „Code scannen“ per `getUserMedia` einen Scan-Loop, der laufend Kameraframes gegen `jsQR()` prüft - **ohne Timeout und ohne blockierende Zwischenmeldung**, bis ein gültiger Code erkannt wird (dann sofortige Navigation zur im QR-Code codierten URL). Bewusst **nicht** die native Kamera-App des Handys: die hat bis zum tatsächlichen Öffnen der Seite oft 3-5 Sekunden Verzögerung, in der schon jemand anderes denselben Zugang eingelöst haben könnte. Braucht HTTPS (Secure-Context-Pflicht von `getUserMedia`); ohne Kamera-Freigabe bleibt die manuelle Code-Eingabe als Fallback.
- **Zwei QR-Codes am Beamer, bewusst unterschiedlich beschriftet**: groß/primär der aktuelle Token-QR („Das ist dein Code“, wird vom In-Browser-Scanner abgescannt), klein unten rechts der feste Einstiegs-QR („QR-Code zur Wahlseite“, bringt Nachzügler überhaupt erst auf `/sga/{election_id}`).
- **Hintergrund-Polling statt Meta-Refresh**: Wartezimmer (`static/sga_wait.js`, Endpunkt `/sga/wait-status`) und Beamer (`static/sga_beamer.js`, Endpunkt `/admin/elections/{id}/beamer-status.json`) fragen per `fetch()` nur noch leichte JSON-Status ab und aktualisieren gezielt DOM-Teile (Zähler, QR-Bild, Restliste) statt die ganze Seite alle paar Sekunden sichtbar neu zu laden. Ein echtes `location.reload()`/Weiterleiten passiert nur bei einem tatsächlichen Phasenwechsel (z. B. `planned` → `running`). `/sga/wait-status` muss - wie `/admin/elections/new-sga` - vor der generischen `/sga/{election_id}`-Route registriert sein, sonst matcht FastAPI den Token-Query als `election_id`.
- Gleichstand (`services.decide_points()`) wird nur markiert (`tie: True`), nie automatisch aufgelöst - `Race.tiebreak_rule` ist als Erweiterungspunkt für eine spätere Regel vorgesehen.
- `compute_results()` hat für `voting_mode == "points"` einen eigenen Zweig (Punktesumme statt Stimmen, `placements` statt `decision`/`plan`); Dashboard/Protokoll/CSV/öffentliche Ergebnisseite verzweigen entsprechend (`points_results_block` statt `results_block`). Kein PDF-Protokoll für SGA-Wahlen (nur CSV) - `protocol.pdf`/`protocol-form.pdf` lehnen mit 400 ab.
- Export/Import (`election_io.py`) trägt `kind`/`token_mode` mit; importierte Punkte-Stimmen tragen `Vote.points`.

## Export/Import ganzer Wahlen (`election_io.py`)
- Nur bereits **beendete** Wahlen exportierbar (`/admin/elections/export`, nur Administrator). ZIP mit `elections.json` (inkl. SHA-256-Prüfsumme über den Rest der Datei) plus Kandidatenfotos als eigene Dateien. Enthält NIE Codes/Tokens (weder benutzt noch unbenutzt) und keine Benutzerkonten.
- Import (`/admin/elections/import`) ist zweistufig: `parse()` prüft die ganze Datei (inkl. Prüfsumme) ohne zu speichern, die Vorschau trägt die hochgeladene Datei als Base64 in einem Hidden-Feld weiter (zustandslos, funktioniert auch bei mehreren Worker-Prozessen); `apply()` legt dann die ausgewählten Wahlen mit neuen IDs an. Schon vorhandene Wahlen (gleicher Name + Zeitraum, `is_duplicate()`) werden übersprungen, nie überschrieben.
- `export_elections()` ruft zuerst `flush_ballots()` auf jede Wahl - sonst wären gerade erst beendete Wahlen mit noch nicht ausgezählten Stimmen in der Urne (`pending_ballots`) im Export leer.

## Design (HTL-1-Designrichtlinien)
- Farben: Dunkelblau `#002f45` (Kopf/Footer/dunkler Grund), Hellblau `#0088ad` (Akzent); Abteilungen `.dept-mb/et/me/lu` (`#004e8c`, `#d2232a`, `#007a8b`, `#19682d`) über den Jinja-Filter `dept_class` (`web.py`). Tokens als CSS-Variablen in `static/style.css`, Hell/Dunkel über `data-theme` + `prefers-color-scheme`.
- Schriften: Fließtext `Bahnschrift` (nur `local`, Microsoft-Lizenz verbietet Auslieferung) → `Barlow` (OFL, in `static/fonts/`); Überschriften/Fett `Roadgeek 2005 Mittelschrift` (Lizenztext liegt bei); Schönschrift `Morsal` nur wenn auf dem Gerät installiert (nicht lizenziert, nicht im Repo). **Keine Schriften von CDNs.**
- `static/theme.js` wird **synchron im `<head>`** geladen (kein Aufblitzen) und speichert die Wahl in `localStorage` (kein Cookie!). Kopf `base.html`, Footer `_footer.html` (Daten der HTL 1 fest eingetragen), Backoffice-Menü per `<details>` in `admin_base.html`.
- **i-Punkte**: kurze Begriffserklärungen (z. B. „Standard-Wahlgänge“, „SGA“) über `{% from "_info.html" import info %}` + `{{ info("...") }}` - wie das Backoffice-Menü rein mit `<details>`/`<summary>` auf-/zuklappbar, **keine Zeile JavaScript**, damit CSP-konform. Nicht für jedes Feld nötig (die meisten Formularfelder haben schon erklärenden `<p class="muted small">`-Text darunter) - nur für Begriffe, die sonst nirgends erklärt werden.
- Gedruckte PDFs: **nur Schwarz auf Weiß** (Toner sparen); Logos über `pdfs.logo_for_print` (weißes Logo wird schwarze Silhouette). Test: `tests/test_design.py`.
  Einzige bewusste Ausnahme: `pdfs.official_protocol_pdf` (siehe unten) - dort nur das eingebettete SVG-Logo, keine Farben in `pdfs.py` selbst (`colors.*` bleibt dort immer Schwarz/Weiß, Test prüft das).

## Wahlprotokoll im Papierform-Stil (`pdfs.official_protocol_pdf`)
- Zusätzlich zum tonersparenden `protocol_pdf` gibt es `/admin/elections/{id}/protocol-form.pdf` (ein Blatt je Wahlgang, farbiges Logo - bewusste Ausnahme von der Schwarz/Weiß-Regel, für Unterschrift/Ablage gedacht, nicht für den Massendruck). `?race_id=` (optional) beschränkt auf einen einzelnen Wahlgang; leerer String (so schickt ihn das Formular, wenn nichts ausgewählt ist) zählt als "kein Filter" (nicht als FastAPI-Query-Typfehler - `race_id` ist bewusst `str`, nicht `int`).
- Dashboard: **ein** Button „Protokoll“ (`<details>`) bündelt beide Varianten statt zwei Buttons: „Gesammelt“ verlinkt direkt auf das bestehende, tonersparende `/admin/elections/{id}/protocol.pdf` (unverändert); „Einzeln“ ist das Formular für `protocol-form.pdf` (Wahlzeugen-Felder). Keine Vermischung der beiden PDF-Erzeugungswege in einer Route - nur UI-seitig unter einem gemeinsamen Button zusammengefasst.
- Kopf: „Ergebnis der Schulsprecherwahl {Schuljahr}“ + „SchulsprecherIn“ für den Wahlgang ohne Abteilung, „Ergebnis der Abteilungssprecherwahl {Schuljahr}“ + der Abteilungsname für Abteilungs-Wahlgänge (`race.department_id`). Die Kopfbox (Logo/„Wahlen“) selbst bleibt mit Rahmen.
- Je Wahlgang: Gewählte/r + 1. Stellvertreter/in (aus `decide()`), weitere Kandidat/innen mit Stimmen unter „Weitere Ergebnisse“. Bei Gleichstand/offener Stichwahl (`decision == "yes"` und `plan_kind == "speaker"`) wird „wurde gewählt“ durchgestrichen und die Kandidat/innen der Stichwahl aufgelistet - auch wenn `decide()` rein rechnerisch schon eine/n Führende/n kennt (nur mehr Stimmen reicht ohne Mehrheit nicht als Entscheidung).
- **Platzierungen richten sich nach der tatsächlichen Anzahl Kandidat/innen mit Stimmen** (derselben Wahl/desselben Wahlgangs) - nichts wird durchgestrichen. Bei 2 Antretenden gibt es nur „Gewählt“ + „1. Stellvertreter/in“, bei 3 zusätzlich „2. Stellvertreter/in“, ab 4 gehen die übrigen unter „Weitere Ergebnisse“. Gleichstand innerhalb eines Platzes: alle Betroffenen stehen gemeinsam in dieser Zeile. Bewusst **keine** Verknüpfung über eine Stichwahl hinweg zu ihrer Ursprungswahl: Stimmenzahlen zweier verschiedener Wahlen (z. B. 800 Stimmen in der Stichwahl vs. 105 Stimmen auf dem ursprünglichen 3. Platz) sind nicht vergleichbar. Solange eine Stichwahl noch offen ist (`decision == "yes"`, `plan_kind == "speaker"`), bleiben auch „1./2. Stellvertreter/in“ offen - alle übrigen Kandidat/innen stehen direkt unter „Weitere Ergebnisse“.
- Die Name/Klasse/Stimmen-Tabellen und die Unterschriftsfelder sind **bewusst ohne Rahmen** (keine `GRID`-Linien in `pdfs.py`).
- Abstände: `Setting`-Schlüssel `protocol_space_{heading,result,header_gap}` (mm, Vorgaben `pdfs.DEFAULT_SPACING`) - "heading" = Platz nach einer Überschrift vor ihrer Tabelle, "result" = Platz nach einer Person/einem Ergebnis vor der nächsten Überschrift, "header_gap" = Platz nach den Spaltentiteln Name/Klasse/Stimmen vor den dynamischen Werten darunter (eigene `BOTTOMPADDING` nur auf Zeile 0 der Tabelle). In `pdfs.official_protocol_pdf` über `heading_table()`/`mini_style` angewendet.
- Schriftgrößen `protocol_font_{header,title,table,caption,footer,invalid}` (Vorgaben `pdfs.DEFAULT_FONT_SIZES`): "footer" = die HTL1-Kontaktdaten am Blattende, "invalid" = die Zeile „ungültige Stimmen“.
- Unterschriften: Formular im Dashboard fragt bis zu 6 Namen der Wahlzeugen ab (`?witnesses=Name1&witnesses=Name2&...`, leere Felder entfallen), gedruckt als randlose Unterschriftsfelder (Platz zum Unterschreiben, Linie, Name darunter in Schwarz/nicht fett) – zusätzlich immer ein Feld „Wahlleitung: {voller Name aus „Mein Konto“, sonst Benutzername}“. Ab 3 Unterschriften (Wahlleitung + Wahlzeugen zusammengezählt) stehen 3 Felder nebeneinander, sonst so viele Spalten wie Unterschriften. Ort und Datum sowie die HTL1-Kontaktdaten (Fußzeile) stehen fix am unteren Rand jeder Seite (`onFirstPage`/`onLaterPages`, nicht Teil des fließenden Inhalts).
- `User.full_name`: optionaler vollständiger Name, selbst änderbar unter „Mein Konto“ (`/admin/account/name`) - erscheint auf dem Protokoll statt des (oft kürzeren) Login-Benutzernamens.
- **Protokollbearbeitung** (`/admin/settings/protocol`, eigener Reiter unter Einstellungen, nur Administrator): Protokoll-Logo, Ort (für die Zeile „Ort, Datum“), vier Schriftgrößen und zwei Abstände (`settings.get()["protocol_fonts"]`/`["protocol_spacing"]`). „Vorschau mit Testdaten“ (zweiter Submit-Button mit `formaction`/`formtarget`, kein JavaScript) rendert `official_protocol_pdf` mit den **eingegebenen, noch nicht gespeicherten** Werten und zwei Beispiel-Wahlgängen (`routes/settings._preview_results`).

## "Klasse"-Feld bei Kandidat/innen (`Election.show_class`)
- Schalter auf der Kandidat/innen-Seite (`/admin/elections/{id}/show-class`): blendet das freie "Klasse"-Feld bei Kandidat/innen ein/aus - für Wahlen, deren Kandidat/innen keiner Schulklasse angehören (z. B. eine andere Personengruppe), ohne gleich eine SGA-Wahl anzulegen. Default `true`.
- SGA-Wahlen (`kind == "sga"`) haben das Feld **immer** aus: `create_sga()` setzt `show_class=False` beim Anlegen, und die Templates prüfen zusätzlich `e.kind != 'sga'` (Verteidigung in der Tiefe, falls eine SGA-Wahl je ohne diese Route entsteht). Der Schalter selbst wird bei SGA-Wahlen gar nicht angezeigt.

## Benutzer, Rollen, Sitzungen
- Tabelle `users` (Rollen `admin`, `wahlleiter`), `must_change` (Einmal-Passwort), `session_version` (Passwortänderung/Logout entwertet alle Sitzungen). **Ersteinrichtung:** keine Benutzer → `/admin` leitet auf `/admin/setup` (Einrichtungscode aus DB/Log/`manage setup-code` + Admin-Passwort + Schulname + QR-Adresse); danach ist die Seite gesperrt. `ADMIN_PASSWORD` ist nur optional (Tests, automatische Installation).
- **Jede neue Route unter `/admin` braucht `require_staff`/`require_admin` bzw. `staff_form`/`admin_form`.** `tests/test_security.py` prüft automatisch alle Routen (Login, CSRF, Rollen) und schlägt sonst fehl.
- Zweiter Administrator über Benutzer → Rolle; nie sich selbst/letzten Admin löschen.
- Nur Admin: Einstellungen (inkl. QR-Adresse `public_url`), Benutzer, Protokoll, Wahl löschen. Wahlleiter: alles andere.
- Verwaltungsaktionen mit `audit(db, request, "aktion", "detail")` protokollieren (wird mit dem nächsten `commit` gespeichert).
- QR-Adresse: `settings.public_url(request)` (DB-Einstellung > `PUBLIC_URL` > aktuelle Adresse); nicht per Parameter überschreibbar.

## Sicherheit und bekannte Fallen
- **CSP** (`default-src 'self'; style-src 'self'; script-src 'self'`): keine Inline-Styles/-Skripte/`onclick`. Balkenbreiten über CSS-Klassen `w0`…`w100`, Bestätigungen über `data-confirm` + `static/app.js`.
- FastAPI hängt eingebundene Router lazy ein: Routen für Tests direkt an `router.routes` ablesen, nicht an `app.routes`.
- Wahlseiten setzen keine Cookies, Access-Log aus. Rate-Limits im Prozessspeicher (pro Worker). `TRUST_PROXY=1` nur hinter Proxy, der `X-Forwarded-For` **ersetzt**; `COOKIE_SECURE=1` nur mit funktionierendem HTTPS.
- Body-Limits: 32 KB Schülerseiten, 8 MB Backoffice (`BodyLimit` in `main.py`). Bilder: Whitelist, Neukodierung, max. 25 Mio. Pixel, Kandidatenfotos 240×240.
- CSV-Export entschärft Formel-Zellen. Riesige IDs/Nullbytes → 400 (Handler für `DataError`/`OverflowError`).
- Neue DB-Spalten: in `models.py` ergänzen **und** in `db._NEW_COLUMNS` eintragen (kein Alembic; neue Tabellen legt `create_all` selbst an).
- Zeit in der DB immer naive UTC (`timeutil.utcnow()`).
- `docker-compose.yml`: App mit `read_only`, `cap_drop: ALL`, `no-new-privileges`; DB ohne veröffentlichten Port.
- Backup/Restore-Skripte prüfen die Dumps auf Vollständigkeit (ein leerer Dump hat schon einmal die Datenbank geleert - nicht aufweichen).

## Deployment
- `./setup.sh`: (1) Schulnetz HTTP, (2) Domain + Caddy/Let's Encrypt, (3) Schulnetz selbstsigniert, (4) hinter vorhandenem Reverse-Proxy. Details: `docs/INSTALLATION.md`.
- `DB_PASSWORD` lässt sich nach dem ersten Start nicht mehr über die `.env` ändern (PostgreSQL setzt es nur beim ersten Start des Volumes).
- Healthcheck der DB: `start_period: 120s`, 20 Versuche (langsame Datenträger). Feste IP für den Server.

## Offene Ideen
- Stichwahl-Verknüpfung mit Ursprungswahl, automatische Ablaufdaten/Löschfristen für Altdaten, 2-Faktor-Login für Admins.
