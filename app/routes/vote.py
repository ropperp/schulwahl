"""Seiten für Schüler: Code eingeben, wählen, prüfen, abschicken."""
from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy.orm import Session

from ..db import get_db
from ..models import Election
from ..security import client_ip, code_limiter, public_form
from ..services import (VoteError, ballot_for, cast_vote, claim_code, election_status, lookup_code, lookup_token,
                        parse_choices, release_stale_claims)
from ..web import render

router = APIRouter()

ERROR_STATUS = {"notfound": 400, "used": 400, "closed": 403, "notstarted": 403, "choice": 400, "invalid": 400}


def _entry_error(request: Request, err: VoteError, code: str = ""):
    """Zeigt die Code-Eingabe mit Fehlermeldung (Statuscode je nach Fehlerart)."""
    return render(request, "index.html", ERROR_STATUS.get(err.kind, 400), error=err.message, code=code)


def _check_rate(request: Request):
    """Sperre pro IP nach zu vielen falschen Codes; liefert die Fehlerseite, wenn gesperrt, sonst None."""
    wait = code_limiter.retry_after(client_ip(request))
    if wait:
        return render(request, "index.html", 429,
                      error=f"Zu viele Fehlversuche. Bitte warte {wait} Sekunden und versuche es dann erneut.",
                      code="")
    return None


@router.get("/")
def index(request: Request):
    """Startseite der Schüler/innen: Code eingeben."""
    return render(request, "index.html", error=None, code="")


@router.get("/c/{code}")
def index_with_code(request: Request, code: str, resume: int = 0, db: Session = Depends(get_db)):
    """Ziel des QR-Links: bei Kuvert-Codes füllt er nur das Feld aus, verbraucht nichts (unverändert). Im
    Live-/Wahlbüro-Modus (`Election.token_mode`) zeigt er Wartezimmer oder Stimmzettel - wie beim Token-Link
    der SGA-Punktewahl (`/t/{token}`). Verbraucht (`claimed`, Beamer-Fortschritt) wird der Code dabei bewusst
    NICHT: das übernimmt erst `/vote/ack` (siehe dort) - ein reines GET auf diese Adresse ist nicht zuverlässig
    von einer stillen Link-Vorschau eines QR-Scanners zu unterscheiden (Bugreport: Lehrkräfte wurden beim
    ECHTEN Öffnen mit "schon verwendet" abgewiesen, weil die Scanner-App die Adresse vorher schon unsichtbar
    abgerufen hatte). `claim_code()` braucht dafür nicht mehr aufgerufen zu werden.

    `?resume=1` kennzeichnet die automatische Weiterleitung aus dem Wartezimmer (`static/vote_wait.js`), NICHT
    einen echten Scan - siehe `claimed`-Prüfung unten (analog zu `routes/sga.py` `_enter_with_token`).

    Wie `_open_ballot`/`/vote/start`: Rate-Limit und Fehlversuchszählung gelten schon beim Nachschlagen, nicht
    erst ab dem Live-/Wahlbüro-Modus - sonst ließen sich Codes über dieses GET unbegrenzt erraten."""
    blocked = _check_rate(request)
    if blocked:
        return blocked
    try:
        c = lookup_code(db, code)
    except VoteError:
        code_limiter.fail(client_ip(request))
        return render(request, "index.html", error=None, code=code[:12])
    election = db.get(Election, c.election_id)
    if election.token_mode not in ("live", "desk"):
        return render(request, "index.html", error=None, code=code[:12])
    if c.used:
        return _entry_error(request, VoteError("Dieser Code wurde bereits verwendet.", "used"), code)
    status = election_status(election)
    if status == "ended":
        return _entry_error(request, VoteError("Die Wahl ist beendet.", "closed"), code)
    release_stale_claims(db, election)
    db.refresh(c)
    conflict = VoteError("Dieser Code wurde schon von jemand anderem eingescannt - bitte einen neuen Code "
                         "verwenden.", "used")
    if c.claimed and not resume and status != "planned":
        # Jemand anderes hat diesen Code schon fertig geladen (siehe /vote/ack) - echter Konflikt, nicht nur
        # eine Vorschau (die ruft /vote/ack nie auf, siehe dort).
        return _entry_error(request, conflict, code)
    if status == "planned":
        return render(request, "vote_wait.html", election=election, code=c.code)
    return _open_ballot(request, db, code)


@router.post("/vote/ack")
async def ack(request: Request, db: Session = Depends(get_db)):
    """Markiert einen Code als 'ausgegeben' (Beamer-Fortschritt), aufgerufen vom JavaScript der Wartezimmer-
    bzw. Stimmzettel-Seite SOFORT beim Laden (`static/ack.js`) - also erst, wenn die Seite im Browser
    tatsächlich fertig gerendert ist ("in der Wahl zum Anklicken"), nicht schon beim bloßen GET auf `/c/{code}`.

    Bewusst "fire-and-forget" aus Sicht des Aufrufers: schlägt dieser Aufruf fehl (weil ein zweites Gerät
    gleichzeitig denselben Code erwischt hat, oder weil JavaScript aus irgendeinem Grund gar nicht gelaufen
    ist), bleibt die Stimmabgabe trotzdem sicher - die eigentliche, nicht umgehbare Sperre ist die atomare
    Prüfung in `cast_vote()` beim tatsächlichen Abschicken (siehe CLAUDE.md „Wahlgeheimnis“). Ein JSON-Fehler
    hier führt zu keiner Fehlerseite; die Schüler/innen-Seite macht im Zweifel einfach normal weiter."""
    form = await request.form()
    try:
        c = lookup_code(db, form.get("code"))
    except VoteError:
        return JSONResponse({"ok": False}, status_code=400, headers={"Cache-Control": "no-store"})
    election = db.get(Election, c.election_id)
    if election.token_mode not in ("live", "desk") or c.used or election_status(election) == "ended":
        return JSONResponse({"ok": False}, status_code=400, headers={"Cache-Control": "no-store"})
    release_stale_claims(db, election)
    db.refresh(c)
    ok = claim_code(db, c)
    return JSONResponse({"ok": ok}, headers={"Cache-Control": "no-store"})


@router.get("/vote/wait-status")
def wait_status(request: Request, code: str = "", db: Session = Depends(get_db)):
    """Leichter Status-Abruf fürs Wartezimmer (Live-/Wahlbüro-Modus): Hintergrund-Polling statt Meta-Refresh,
    wie `/sga/wait-status` bei der SGA-Punktewahl."""
    blocked = _check_rate(request)
    if blocked:
        return blocked
    try:
        c = lookup_code(db, code)
    except VoteError:
        code_limiter.fail(client_ip(request))
        return JSONResponse({"error": "notfound"}, status_code=400, headers={"Cache-Control": "no-store"})
    election = db.get(Election, c.election_id)
    return JSONResponse({"status": election_status(election)}, headers={"Cache-Control": "no-store"})


def _open_ballot(request, db, raw_code, prefill=None, error=None):
    """Prüft Code und Wahlstatus und zeigt den Stimmzettel (Kandidaten in zufälliger Reihenfolge).

    Ist die Eingabe kein normaler Code, aber ein gültiger SGA-Zugangs-Token, leitet sie zur passenden
    Punktewahl weiter (`/t/{token}`, übernimmt von dort an die unveränderte Logik aus `routes/sga.py`) - damit
    man auf der Startseite nicht mehr zwischen einem Schulsprecher-Code und einem Lehrer-Zugang unterscheiden
    muss (beide Tabellen sind unabhängig voneinander eindeutig, siehe CLAUDE.md/`services.py`)."""
    blocked = _check_rate(request)
    if blocked:
        return blocked
    try:
        code = lookup_code(db, raw_code)
    except VoteError as err:
        if err.kind == "notfound":
            try:
                tok = lookup_token(db, raw_code)
                return RedirectResponse(f"/t/{tok.token}", status_code=303)
            except VoteError:
                pass
        code_limiter.fail(client_ip(request))
        return _entry_error(request, err, raw_code or "")
    try:
        election, races = ballot_for(db, code)
    except VoteError as err:
        return _entry_error(request, err, raw_code or "")
    return render(request, "ballot.html", 400 if error else 200, election=election, races=races,
                  department=code.department.name, code=code.code, prefill=prefill or {}, error=error)


@router.post("/vote/start")
def start(request: Request, form=Depends(public_form), db: Session = Depends(get_db)):
    """Schritt 1: Code prüfen, Stimmzettel anzeigen. Speichert nichts."""
    prefill = {k: v for k, v in form.items() if k.startswith("race_")}
    return _open_ballot(request, db, form.get("code"), prefill)


@router.post("/vote/review")
def review(request: Request, form=Depends(public_form), db: Session = Depends(get_db)):
    """Schritt 2: Auswahl prüfen und Zusammenfassung zeigen. Speichert nichts."""
    blocked = _check_rate(request)
    if blocked:
        return blocked
    raw = form.get("code")
    try:
        code = lookup_code(db, raw)
        election, races = ballot_for(db, code)
    except VoteError as err:
        code_limiter.fail(client_ip(request)) if err.kind == "notfound" else None
        return _entry_error(request, err, raw or "")
    try:
        choices = parse_choices(races, form)
    except VoteError as err:
        prefill = {k: v for k, v in form.items() if k.startswith("race_")}
        return render(request, "ballot.html", 400, election=election, races=races,
                      department=code.department.name, code=code.code, prefill=prefill, error=err.message)
    summary = []
    for race in races:
        cid = choices[race.id]
        label = next((c.name for c in race.candidates if c.id == cid), None) if cid else None
        summary.append({"race": race, "label": label, "invalid": cid is None,
                        "value": "invalid" if cid is None else str(cid)})
    return render(request, "review.html", election=election, summary=summary, code=code.code)


@router.post("/vote/submit")
def submit(request: Request, form=Depends(public_form), db: Session = Depends(get_db)):
    """Schritt 3: Stimmen verbindlich abgeben (Code atomar verbrauchen, Stimmen in die Urne)."""
    blocked = _check_rate(request)
    if blocked:
        return blocked
    raw = form.get("code")
    try:
        cast_vote(db, raw or "", form)
    except VoteError as err:
        if err.kind == "notfound":
            code_limiter.fail(client_ip(request))
        if err.kind == "choice":
            return _open_ballot(request, db, raw, {k: v for k, v in form.items() if k.startswith("race_")}, err.message)
        return _entry_error(request, err, raw or "")
    return render(request, "done.html")
