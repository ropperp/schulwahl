"""SGA-Punktewahl: öffentliche Stimmabgabe per Einmal-Token sowie die zugehörigen Backoffice-Seiten.

Öffentlich (ohne Anmeldung): Token-Link scannen oder Code eingeben, Punkte per Dropdown vergeben, Zusammenfassung,
Abschicken. Backoffice (nur mit Anmeldung): neue SGA-Wahl anlegen, Zugänge erzeugen, Beamer-Anzeige.

Die Beamer-Routen (`beamer`, `beamer_status`, `beamer_qr`, `entry_qr`) bedienen seit dem Live-/Wahlbüro-Modus für
Standardwahlen BEIDE `Election.kind`: bei `kind == "sga"` zeigen sie Tokens, sonst Codes (über dieselbe
`SimpleNamespace`-Zwischenschicht, damit `admin_beamer.html` unverändert bleibt - siehe `_beamer_item()`).
"""
import base64
import binascii
from datetime import timedelta
from types import SimpleNamespace

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import election_io
from .. import settings as app_settings
from ..db import get_db
from ..models import Code, Election, Race, Token
from ..pdfs import codes_pdf, privacy_statement_pdf, qr_svg
from ..security import admin_form, audit, client_ip, require_admin, require_staff, staff_form, token_limiter
from ..services import (VoteError, cast_ranked_vote, claim_token, election_status, generate_tokens, lookup_token,
                        name_problem, next_unclaimed_code, next_unclaimed_token, parse_points, participation,
                        points_multiset, release_stale_claims, scanned_count, token_ballot, token_ballot_open,
                        token_participation, unclaimed_codes, unclaimed_tokens)
from ..timeutil import utcnow, parse_local, input_local
from ..web import flash, render
from .common import get_election, go

router = APIRouter()

ERROR_STATUS = {"notfound": 400, "used": 400, "closed": 403, "notstarted": 403, "choice": 400, "invalid": 400}


def _error(request: Request, err: VoteError):
    """Fehlerseite mit zur Fehlerart passendem Statuscode."""
    return render(request, "error.html", ERROR_STATUS.get(err.kind, 400), message=err.message)


def _check_rate(request: Request):
    """Sperre pro IP nach zu vielen falschen Zugängen; liefert die Fehlerseite, wenn gesperrt, sonst None."""
    wait = token_limiter.retry_after(client_ip(request))
    if wait:
        return render(request, "error.html", 429,
                      message=f"Zu viele Fehlversuche. Bitte warte {wait} Sekunden und versuche es dann erneut.")
    return None


def _enter_with_token(request: Request, db: Session, raw: str, *, prefill: str = "", autostart: bool = False,
                      resume: bool = False):
    """Gemeinsame Logik für den direkten QR-Link (`/t/{token}`) und die manuelle Eingabe (`/sga/enter`):
    zeigt Wartezimmer oder Stimmzettel. Ausgegeben (`claim_token`, Beamer-Fortschritt) wird der Token dabei
    bewusst NICHT mehr - das übernimmt erst `/sga/ack`, aufgerufen vom JavaScript der jeweils gerenderten
    Seite sofort nach dem Laden (siehe dort und `routes/vote.py` `/vote/ack` für die identische Begründung:
    ein reines GET lässt sich nicht von der stillen Link-Vorschau eines QR-Scanners unterscheiden).

    `autostart`: nur beim Scan-Link (`/t/{token}`) gesetzt. Hat in der Zeit zwischen Anzeige und Einlösen des
    QR-Codes schon jemand anderes denselben Code eingelöst (siehe `static/sga_scan.js` - der Scan-Loop läuft
    weiter, bis ein gültiger Code erkannt wird, aber zwei Personen können trotzdem denselben Code erwischen),
    zeigt die Menüseite statt einer Sackgasse-Fehlerseite - mit sofort wieder laufendem Kamera-Scanner, damit
    direkt der nächste Code gescannt werden kann, ohne erst zurückzunavigieren.

    `resume`: nur beim automatischen Weiterleiten aus dem Wartezimmer gesetzt (`?resume=1`, siehe
    `static/sga_wait.js`), NICHT bei einem direkten Scan/einer Eingabe. Ein Token darf schon vor der
    Stimmabgabe als `used` markiert sein (Beamer-Anzeige, siehe `claim_token`) - das Wartezimmer nutzt genau
    diesen Umstand, um nach dem Start erneut denselben Link aufzurufen und so zum Stimmzettel zu wechseln.
    Ruft aber jemand anderes denselben, schon `used` markierten Code OHNE `resume` erneut auf, während die
    Wahl bereits läuft (zwei Geräte haben denselben, noch vom Beamer angezeigten QR-Code erwischt, bevor
    dieser auf den nächsten Code gewechselt hat), ist das der Konflikt zweier gleichzeitiger Scans - und zwar
    schon BEVOR jemand abgestimmt hat (`tok.voted` ist dann noch `False`). Damit das nicht erst beim Abschicken
    auffällt, zeigt schon der Einstieg hier dieselbe "schon verwendet"-Behandlung wie bei `tok.voted`.
    """
    blocked = _check_rate(request)
    if blocked:
        return blocked
    try:
        tok = lookup_token(db, raw)
    except VoteError as err:
        token_limiter.fail(client_ip(request))
        if err.kind == "notfound" and (prefill or autostart):
            return render(request, "sga_menu.html", 400, election=None, error=err.message, code=prefill,
                          autostart=autostart)
        return _error(request, err)
    election = db.get(Election, tok.election_id)
    if tok.voted:
        if autostart:
            return render(request, "sga_menu.html", 400, election=election,
                          error="Dieser Code wurde bereits verwendet - bitte den nächsten Code scannen.",
                          code="", autostart=True)
        return _error(request, VoteError("Mit diesem Zugang wurde bereits abgestimmt.", "used"))
    status = election_status(election)
    if status == "ended":
        return _error(request, VoteError("Die Wahl ist beendet.", "closed"))
    release_stale_claims(db, election)
    db.refresh(tok)
    conflict = VoteError("Dieser Code wurde schon von jemand anderem eingescannt - bitte den nächsten Code scannen.",
                         "used")
    if tok.used and not resume and status != "planned":
        # Jemand anderes hat diesen Token schon fertig geladen (siehe /sga/ack) - echter Konflikt, nicht nur
        # eine Vorschau (die ruft /sga/ack nie auf, siehe dort).
        if autostart or prefill:
            return render(request, "sga_menu.html", 400, election=election, error=conflict.message, code="",
                          autostart=True)
        return _error(request, conflict)
    if status == "planned":
        return render(request, "sga_wait.html", election=election, part=token_participation(db, election),
                      token=tok.token)
    race = token_ballot(db, election)
    return render(request, "sga_ballot.html", election=election, race=race, token=tok.token, error=None,
                  prefill={}, options=points_multiset(race.points_start, len(race.candidates)))


@router.get("/t/{token}")
def token_entry(request: Request, token: str, resume: int = 0, db: Session = Depends(get_db)):
    """Ziel des QR-Codes am Beamer: direkter Scan-Link mit dem Camera-erkannten Token.

    `?resume=1` kennzeichnet die automatische Weiterleitung aus dem Wartezimmer (`static/sga_wait.js`),
    NICHT einen echten Scan - siehe `_enter_with_token`."""
    return _enter_with_token(request, db, token, autostart=True, resume=bool(resume))


@router.post("/sga/ack")
async def ack(request: Request, db: Session = Depends(get_db)):
    """Markiert einen Token als 'ausgegeben' (Beamer-Fortschritt) - wie `/vote/ack` bei Standardwahlen, siehe
    dort für die ausführliche Begründung (JavaScript-Bestätigung statt Claim beim bloßen GET, wegen stiller
    Link-Vorschauen von QR-Scanner-Apps). Fire-and-forget: die echte Sperre ist `cast_ranked_vote()`."""
    form = await request.form()
    try:
        tok = lookup_token(db, form.get("token"))
    except VoteError:
        return JSONResponse({"ok": False}, status_code=400, headers={"Cache-Control": "no-store"})
    election = db.get(Election, tok.election_id)
    if tok.voted or election_status(election) == "ended":
        return JSONResponse({"ok": False}, status_code=400, headers={"Cache-Control": "no-store"})
    release_stale_claims(db, election)
    db.refresh(tok)
    ok = claim_token(db, tok)
    return JSONResponse({"ok": ok}, headers={"Cache-Control": "no-store"})


@router.get("/sga/wait-status")
def wait_status(request: Request, token: str = "", db: Session = Depends(get_db)):
    """Leichter Status-Abruf fürs Wartezimmer: Hintergrund-Polling statt sichtbarem Meta-Refresh.

    Liefert nur, ob die Wahl noch `planned` ist (und die Beteiligungszahlen, die ohnehin schon öffentlich auf der
    Seite stehen) - keine neuen Daten, nur ohne die alle paar Sekunden flackernde Ganzseiten-Aktualisierung.

    WICHTIG - Routenreihenfolge: muss vor `/sga/{election_id}` registriert sein, sonst matcht FastAPI
    "wait-status" als `election_id` (siehe CLAUDE.md, gleiche Falle wie bei `/admin/elections/new-sga`).
    """
    blocked = _check_rate(request)
    if blocked:
        return blocked
    try:
        tok = lookup_token(db, token)
    except VoteError:
        token_limiter.fail(client_ip(request))
        return JSONResponse({"error": "notfound"}, status_code=400, headers={"Cache-Control": "no-store"})
    election = db.get(Election, tok.election_id)
    part = token_participation(db, election)
    return JSONResponse({"status": election_status(election), "scanned": part["scanned"], "total": part["total"]},
                        headers={"Cache-Control": "no-store"})


@router.get("/sga/{election_id}")
def sga_menu(request: Request, election_id: int, db: Session = Depends(get_db)):
    """Feste Einstiegsseite für eine SGA-Wahl (eigener QR-Code, ändert sich nicht): Scannen oder Code eingeben."""
    election = db.get(Election, election_id)
    if election is None or election.kind != "sga":
        return render(request, "error.html", 404, message="Diese Wahl gibt es nicht.")
    return render(request, "sga_menu.html", election=election, error=None, code="", autostart=False)


@router.post("/sga/enter")
async def sga_enter(request: Request, db: Session = Depends(get_db)):
    """Manuelle Code-Eingabe (Alternative zum Scannen, z. B. für Nachzügler ohne Smartphone-Kamera)."""
    form = await request.form()
    raw = str(form.get("code", ""))
    return _enter_with_token(request, db, raw, prefill=raw)


def _load_ballot(db: Session, raw_token: str):
    """Token+Wahlgang laden, ohne etwas zu verändern. Wirft VoteError bei ungültigem/verbrauchtem Zugang."""
    tok = lookup_token(db, raw_token)
    if tok.voted:
        raise VoteError("Du hast mit diesem Zugang bereits abgestimmt.", "used")
    election = db.get(Election, tok.election_id)
    token_ballot_open(election)
    race = token_ballot(db, election)
    return election, race


def _reopen_ballot(request: Request, db: Session, raw_token: str, error: str, prefill: dict[int, int]):
    """Zeigt den Stimmzettel erneut mit Fehlermeldung und den zuletzt eingegebenen Punkten."""
    try:
        election, race = _load_ballot(db, raw_token)
    except VoteError as err:
        return _used_recovery(request, db, raw_token, err) if err.kind in ("used", "notfound") else _error(request, err)
    return render(request, "sga_ballot.html", 400, election=election, race=race, token=raw_token, error=error,
                 prefill=prefill, options=points_multiset(race.points_start, len(race.candidates)))


def _used_recovery(request: Request, db: Session, raw_token: str, err: VoteError):
    """Bei 'bereits verwendet'/'ungültig' - egal ob beim Scannen, bei der Zusammenfassung, bei "Zurück" oder erst
    beim Abschicken (zwei Personen füllen gleichzeitig denselben Stimmzettel aus, nur wer zuerst abschickt, kommt
    durch) - keine Sackgasse-Fehlerseite, sondern wieder die Menüseite mit sofort neu startendem Kamera-Scanner,
    damit direkt der nächste Code gescannt werden kann (siehe `_enter_with_token`/`sga_scan.js`)."""
    election = None
    try:
        tok = lookup_token(db, raw_token)
        election = db.get(Election, tok.election_id)
    except VoteError:
        pass
    return render(request, "sga_menu.html", 400, election=election, error=err.message, code="", autostart=True)


@router.post("/sga/vote/review")
async def sga_review(request: Request, db: Session = Depends(get_db)):
    """Zeigt die Punktevergabe zur Bestätigung; speichert nichts."""
    blocked = _check_rate(request)
    if blocked:
        return blocked
    form = await request.form()
    raw_token = str(form.get("token", ""))
    try:
        election, race = _load_ballot(db, raw_token)
    except VoteError as err:
        if err.kind == "notfound":
            token_limiter.fail(client_ip(request))
        if err.kind in ("used", "notfound"):
            return _used_recovery(request, db, raw_token, err)
        return _error(request, err)
    try:
        assignments = parse_points(race, form)
    except VoteError as err:
        prefill = {c.id: form.get(f"points_{c.id}") for c in race.candidates if form.get(f"points_{c.id}")}
        return _reopen_ballot(request, db, raw_token, err.message, prefill)
    names = {c.id: c.name for c in race.candidates}
    summary = sorted(
        ({"candidate_id": cid, "name": names[cid], "points": pts} for cid, pts in assignments.items()),
        key=lambda s: -s["points"]
    )
    return render(request, "sga_review.html", election=election, summary=summary, token=raw_token)


@router.post("/sga/vote/back")
async def sga_back(request: Request, db: Session = Depends(get_db)):
    """Zurück zum Stimmzettel, mit der zuletzt gewählten Punktevergabe statt einer leeren."""
    blocked = _check_rate(request)
    if blocked:
        return blocked
    form = await request.form()
    raw_token = str(form.get("token", ""))
    try:
        election, race = _load_ballot(db, raw_token)
    except VoteError as err:
        if err.kind == "notfound":
            token_limiter.fail(client_ip(request))
        if err.kind in ("used", "notfound"):
            return _used_recovery(request, db, raw_token, err)
        return _error(request, err)
    prefill = {c.id: form.get(f"points_{c.id}") for c in race.candidates if form.get(f"points_{c.id}")}
    return render(request, "sga_ballot.html", election=election, race=race, token=raw_token, error=None,
                 prefill=prefill, options=points_multiset(race.points_start, len(race.candidates)))


@router.post("/sga/vote/submit")
async def sga_submit(request: Request, db: Session = Depends(get_db)):
    """Gibt die Punkte-Stimme verbindlich ab (Token atomar sperren, Stimmen in die Urne)."""
    blocked = _check_rate(request)
    if blocked:
        return blocked
    form = await request.form()
    raw_token = str(form.get("token", ""))
    try:
        cast_ranked_vote(db, raw_token, form)
    except VoteError as err:
        if err.kind == "notfound":
            token_limiter.fail(client_ip(request))
        if err.kind == "choice":
            prefill = {int(k.removeprefix("points_")): v for k, v in form.items() if k.startswith("points_") and v}
            return _reopen_ballot(request, db, raw_token, err.message, prefill)
        if err.kind in ("used", "notfound"):
            return _used_recovery(request, db, raw_token, err)
        return _error(request, err)
    return render(request, "done.html")


# ------------------------------------------------------------ Backoffice: Punktewahl anlegen (`kind == "sga"`)

@router.get("/admin/elections/new-sga")
def new_sga_form(request: Request, _=Depends(require_staff)):
    """Formular „Neue Punktewahl“ (intern weiterhin `kind == "sga"` - ursprünglich für die SGA-Wahl gebaut, aber
    ein allgemeines Punktesystem: Titel, Kandidat/innen und „Klasse anzeigen“ sind frei wählbar, nicht auf die
    SGA-Lehrervertreter/innen-Wahl festgelegt)."""
    start = utcnow().replace(second=0, microsecond=0) + timedelta(days=1)
    return render(request, "admin_new_sga.html", start=input_local(start),
                 end=input_local(start + timedelta(hours=8)), error=None)


@router.post("/admin/elections/sga")
def create_sga(request: Request, form=Depends(staff_form), db: Session = Depends(get_db)):
    """Legt eine Punktewahl mit genau einem Punktewahl-Wahlgang an (frei benennbarer Titel, `race_title` - fällt
    auf den Namen der Wahl zurück, wenn leer gelassen)."""
    name = str(form.get("name", "")).strip()
    race_title = str(form.get("race_title", "")).strip()[:60]
    show_class = str(form.get("show_class", "")) == "1"
    token_mode = str(form.get("token_mode", "")) if form.get("token_mode") in ("live", "desk") else "envelope"
    try:
        points_start = int(str(form.get("points_start", "6")))
    except ValueError:
        points_start = 0
    error = None
    start = end = None
    if not name:
        error = "Bitte einen Namen angeben."
    elif name_problem(name):
        error = name_problem(name)
    elif not 2 <= points_start <= 20:
        error = "Die Startpunktzahl muss zwischen 2 und 20 liegen."
    if not error and token_mode == "live":
        # "Lobby": Start weit in der Zukunft, wird erst per "Wahl starten" am Beamer gesetzt (wie start-now)
        start = utcnow() + timedelta(days=3650)
        end = start + timedelta(hours=12)
    elif not error:
        try:
            start, end = parse_local(str(form.get("start_at", ""))), parse_local(str(form.get("end_at", "")))
        except ValueError:
            start = end = None
        if start is None:
            error = "Bitte Start und Ende angeben."
        elif end <= start:
            error = "Das Ende muss nach dem Start liegen."
    if error:
        return render(request, "admin_new_sga.html", 400, error=error,
                      start=form.get("start_at", ""), end=form.get("end_at", ""))
    e = Election(name=name, start_at=start, end_at=end, kind="sga", token_mode=token_mode, show_class=show_class)
    db.add(e)
    db.flush()
    e.races.append(Race(election_id=e.id, title=race_title or name, voting_mode="points",
                        points_start=points_start, position=0))
    audit(db, request, "sga_election_created", name)
    db.commit()
    flash(request, "Punktewahl angelegt. Als Nächstes die Kandidat/innen eintragen.")
    return go(f"/admin/elections/{e.id}/candidates")


# ------------------------------------------------------------ Backoffice: Zugänge, Beamer

@router.get("/admin/elections/{election_id}/tokens")
def tokens_page(request: Request, election_id: int, db: Session = Depends(get_db), _=Depends(require_staff)):
    """Reiter „Zugänge“: Zugänge erzeugen, Übersicht, fester Eingangs-QR."""
    e = get_election(db, election_id)
    return render(request, "admin_tokens.html", e=e, status=election_status(e), tab="tokens",
                  part=token_participation(db, e))


@router.post("/admin/elections/{election_id}/tokens")
def make_tokens(request: Request, election_id: int, form=Depends(staff_form), db: Session = Depends(get_db)):
    """Erzeugt neue Zugänge; funktioniert auch während die Wahl schon läuft (Nachzügler)."""
    e = get_election(db, election_id)
    if election_status(e) == "ended":
        flash(request, "Die Wahl ist beendet, es können keine Zugänge mehr erzeugt werden.", "error")
        return go(f"/admin/elections/{e.id}/tokens")
    try:
        count = int(str(form.get("count", "0")))
    except ValueError:
        count = 0
    if not 1 <= count <= 2000:
        flash(request, "Bitte eine Anzahl zwischen 1 und 2000 angeben.", "error")
        return go(f"/admin/elections/{e.id}/tokens")
    batch = generate_tokens(db, e, count)
    audit(db, request, "tokens_created", f"{e.name}: {count}")
    db.commit()
    if e.token_mode in ("live", "desk"):
        flash(request, f"{count} Zugänge erzeugt. Weiter zur Beamer-/Tablet-Anzeige.")
        return go(f"/admin/elections/{e.id}/beamer")
    flash(request, f"{count} Zugänge erzeugt. Das PDF wird geöffnet.")
    return go(f"/admin/elections/{e.id}/tokens.pdf?batch={batch}")


@router.get("/admin/elections/{election_id}/tokens.pdf")
def tokens_download(election_id: int, request: Request, batch: str = "", unused: int = 1,
                    db: Session = Depends(get_db), _=Depends(require_staff)):
    """Zugänge als druckfertiges PDF (Kuvert-Modus), wie die Schüler-Codes."""
    e = get_election(db, election_id)
    q = select(Token).where(Token.election_id == e.id)
    if batch:
        q = q.where(Token.batch == batch)
    if unused:
        q = q.where(Token.used.is_(False))
    tokens = db.scalars(q.order_by(Token.id)).all()
    base = app_settings.public_url(request)
    audit(db, request, "tokens_pdf", e.name)
    db.commit()
    pdf = codes_pdf(e.name, [("", t.token) for t in tokens], base, path_prefix="/t")
    return Response(pdf, media_type="application/pdf",
                    headers={"Content-Disposition": f'inline; filename="sga-zugaenge-{e.id}.pdf"',
                             "Cache-Control": "no-store"})


def _beamer_item(obj, raw: str):
    """Normalisiert Token/Code auf dieselbe Form, damit `admin_beamer.html` für beide Wahlarten unverändert
    bleibt (das Attribut heißt dort `.token`, auch wenn es bei Standardwahlen eigentlich ein Code ist)."""
    return SimpleNamespace(id=obj.id, token=raw) if obj else None


def _beamer_part(db: Session, e: Election) -> dict:
    """Beteiligung für die Beamer-Anzeige: Tokens bei SGA-Wahlen, sonst Codes (mit `scanned` = ausgegebene Codes,
    analog zu `token_participation()["scanned"]`)."""
    if e.kind == "sga":
        return token_participation(db, e)
    part = participation(db, e)
    part["scanned"] = scanned_count(db, e)
    return part


@router.get("/admin/elections/{election_id}/beamer")
def beamer(request: Request, election_id: int, list_mode: int = 0, db: Session = Depends(get_db),
          _=Depends(require_staff)):
    """Vollbild-Anzeige für den Beamer: fester Eingangs-QR, Einzel-QR oder Restliste, Start/Beenden.

    Gilt für SGA-Wahlen UND für Standardwahlen mit `token_mode` `"live"`/`"desk"` (zeigt dann Codes statt Tokens).
    """
    e = get_election(db, election_id)
    if e.kind == "sga":
        nxt, rest = next_unclaimed_token(db, e), (unclaimed_tokens(db, e) if list_mode else [])
        raw_of = lambda o: o.token
        entry_url = f"{app_settings.public_url(request)}/sga/{e.id}"
    else:
        nxt, rest = next_unclaimed_code(db, e), (unclaimed_codes(db, e) if list_mode else [])
        raw_of = lambda o: o.code
        entry_url = app_settings.public_url(request)
    return render(request, "admin_beamer.html", e=e, status=election_status(e), list_mode=bool(list_mode),
                  next_token=_beamer_item(nxt, raw_of(nxt) if nxt else ""),
                  rest=[_beamer_item(r, raw_of(r)) for r in rest],
                  part=_beamer_part(db, e), entry_url=entry_url)


@router.get("/admin/elections/{election_id}/beamer-status.json")
def beamer_status(request: Request, election_id: int, list_mode: int = 0, db: Session = Depends(get_db),
                  _=Depends(require_staff)):
    """Leichter Status-Abruf für den Beamer: Hintergrund-Polling statt sichtbarem Meta-Refresh.

    Der Beamer lädt damit nur noch die Stellen neu, die sich tatsächlich geändert haben (nächster Code, Zähler,
    Restliste); ein echtes `location.reload()` passiert client-seitig nur bei einem Phasenwechsel (z. B.
    `planned` -> `running`), nicht bei jedem Abruf.
    """
    e = get_election(db, election_id)
    if e.kind == "sga":
        nxt = next_unclaimed_token(db, e)
        raw = nxt.token if nxt else None
    else:
        nxt = next_unclaimed_code(db, e)
        raw = nxt.code if nxt else None
    part = _beamer_part(db, e)
    data = {
        "status": election_status(e),
        "next_token_id": nxt.id if nxt else None,
        "next_token": f"{raw[:3]} {raw[3:]}" if raw else None,
        "scanned": part["scanned"], "used": part["used"], "total": part["total"],
    }
    if list_mode:
        rest_raw = [r.token for r in unclaimed_tokens(db, e)] if e.kind == "sga" else [r.code for r in unclaimed_codes(db, e)]
        data["rest"] = [f"{r[:3]} {r[3:]}" for r in rest_raw]
    return JSONResponse(data, headers={"Cache-Control": "no-store"})


@router.get("/admin/elections/{election_id}/beamer-qr.svg")
def beamer_qr(election_id: int, request: Request, db: Session = Depends(get_db), _=Depends(require_staff)):
    """QR-Code des aktuell nächsten, noch nicht ausgegebenen Tokens/Codes (ändert sich mit jedem Scan)."""
    e = get_election(db, election_id)
    if e.kind == "sga":
        nxt = next_unclaimed_token(db, e)
        path = f"/t/{nxt.token}" if nxt else None
    else:
        nxt = next_unclaimed_code(db, e)
        path = f"/c/{nxt.code}" if nxt else None
    if path is None:
        raise HTTPException(404, "Kein offener Zugang mehr")
    svg = qr_svg(f"{app_settings.public_url(request)}{path}")
    return Response(svg, media_type="image/svg+xml", headers={"Cache-Control": "no-store"})


@router.get("/admin/elections/{election_id}/sga-entry-qr.svg")
def entry_qr(election_id: int, request: Request, db: Session = Depends(get_db), _=Depends(require_staff)):
    """Fester Einstiegs-QR (ändert sich nicht, anders als `beamer_qr`): bei SGA-Wahlen die Menüseite mit
    Scannen/Code-Eingabe, sonst einfach die Startseite."""
    e = get_election(db, election_id)
    path = f"/sga/{e.id}" if e.kind == "sga" else "/"
    svg = qr_svg(f"{app_settings.public_url(request)}{path}")
    return Response(svg, media_type="image/svg+xml", headers={"Cache-Control": "no-store"})


# ------------------------------------------------------------ Backoffice: Export/Import ganzer Wahlen

@router.get("/admin/elections/export")
def export_page(request: Request, db: Session = Depends(get_db), _=Depends(require_admin)):
    """Liste aller beendeten Wahlen zum Export auswählen (nur Administrator)."""
    elections = [e for e in db.scalars(select(Election).order_by(Election.start_at.desc()))
                if election_status(e) == "ended"]
    return render(request, "admin_export.html", elections=elections)


@router.post("/admin/elections/export")
def export_download(request: Request, form=Depends(admin_form), db: Session = Depends(get_db)):
    """Baut das Export-ZIP der ausgewählten, beendeten Wahlen."""
    raw_ids = form.getlist("election_id") if hasattr(form, "getlist") else []
    ids = [int(x) for x in raw_ids if str(x).isdigit()]
    elections = [e for e in (db.get(Election, i) for i in ids) if e is not None and election_status(e) == "ended"]
    if not elections:
        flash(request, "Bitte mindestens eine beendete Wahl auswählen.", "error")
        return go("/admin/elections/export")
    data = election_io.export_elections(db, elections)
    audit(db, request, "elections_exported", ", ".join(e.name for e in elections))
    db.commit()
    return Response(data, media_type="application/zip",
                    headers={"Content-Disposition": 'attachment; filename="schulwahl-export.zip"',
                             "Cache-Control": "no-store"})


@router.get("/admin/elections/import")
def import_page(request: Request, _=Depends(require_admin)):
    """Formular zum Hochladen einer Export-Datei (nur Administrator)."""
    return render(request, "admin_import.html", preview=None, file_b64=None, error=None)


def _read_zip_upload(upload) -> bytes | None:
    """Liest die hochgeladene ZIP-Datei (mit Größenlimit); None, wenn keine ausgewählt wurde."""
    if upload is None or not getattr(upload, "filename", ""):
        return None
    data = upload.file.read(election_io.MAX_FILE_BYTES + 1)
    if len(data) > election_io.MAX_FILE_BYTES:
        raise election_io.ImportProblem("Die Datei ist zu groß (max. 5 MB).")
    return data or None


@router.post("/admin/elections/import/preview")
def import_preview(request: Request, form=Depends(admin_form)):
    """Prüft die hochgeladene Datei vollständig und zeigt eine Vorschau, bevor etwas gespeichert wird."""
    try:
        raw = _read_zip_upload(form.get("import_file"))
        parsed = election_io.parse(raw)
    except election_io.ImportProblem as err:
        return render(request, "admin_import.html", 400, preview=None, file_b64=None, error=str(err))
    return render(request, "admin_import.html", preview=parsed.elections, photo_problems=parsed.photo_problems,
                 file_b64=base64.b64encode(raw).decode(), error=None)


@router.post("/admin/elections/import/confirm")
def import_confirm(request: Request, form=Depends(admin_form), db: Session = Depends(get_db)):
    """Importiert die ausgewählten Wahlen aus der (im Formular mitgeführten) geprüften Datei."""
    try:
        raw = base64.b64decode(str(form.get("file_b64", "")), validate=True)
        parsed = election_io.parse(raw)
    except (election_io.ImportProblem, binascii.Error, ValueError) as err:
        flash(request, str(err) if isinstance(err, election_io.ImportProblem) else "Ungültige Übertragung.", "error")
        return go("/admin/elections/import")
    wanted = set(form.getlist("selected") if hasattr(form, "getlist") else [])
    imported, skipped_dup = 0, 0
    for i, pe in enumerate(parsed.elections):
        if str(i) not in wanted:
            continue
        if election_io.is_duplicate(db, pe):
            skipped_dup += 1
            continue
        election_io.apply(db, pe)
        imported += 1
    audit(db, request, "elections_imported", f"{imported} importiert, {skipped_dup} Duplikate übersprungen")
    db.commit()
    flash(request, f"{imported} Wahl(en) importiert." +
         (f" {skipped_dup} Duplikat(e) übersprungen (gleicher Name und Zeitraum)." if skipped_dup else ""))
    return go("/admin")


# ------------------------------------------------------------ Backoffice: Datenschutz-Erklärung

@router.get("/admin/settings/privacy.pdf")
def privacy_pdf(db: Session = Depends(get_db), _=Depends(require_admin)):
    """Allgemeine Erklärung zur technischen Anonymität der Stimmabgabe (zum Ausdrucken/Unterschreiben/Ablegen)."""
    pdf = privacy_statement_pdf(app_settings.get()["school_name"])
    return Response(pdf, media_type="application/pdf",
                    headers={"Content-Disposition": 'inline; filename="datenschutz-anonymitaet.pdf"'})
