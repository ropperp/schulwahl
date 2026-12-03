"""Seiten für Schüler: Code eingeben, wählen, prüfen, abschicken."""
from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from ..db import get_db
from ..models import Election
from ..security import client_ip, code_limiter, public_form
from ..services import VoteError, ballot_for, cast_vote, claim_code, election_status, lookup_code, parse_choices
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
    Live-/Wahlbüro-Modus (`Election.token_mode`) scannt er sofort ein (Beamer zeigt den nächsten Code) und
    zeigt Wartezimmer oder Stimmzettel - wie beim Token-Link der SGA-Punktewahl (`/t/{token}`).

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
    conflict = VoteError("Dieser Code wurde schon von jemand anderem eingescannt - bitte einen neuen Code "
                         "verwenden.", "used")
    if c.claimed and not resume and status != "planned":
        # Zwei Geräte haben denselben, noch vom Beamer angezeigten QR-Code erwischt, bevor dieser auf den
        # nächsten Code gewechselt hat - noch bevor jemand abgestimmt hat (c.used wäre sonst schon True).
        return _entry_error(request, conflict, code)
    if not claim_code(db, c) and not resume and status != "planned":
        # Derselbe Konflikt, aber erst durch die atomare UPDATE-Bedingung in claim_code() erkannt: beide
        # Geräte haben den Code hier oben noch mit claimed=False geladen (siehe claim_code()-Docstring).
        return _entry_error(request, conflict, code)
    if status == "planned":
        return render(request, "vote_wait.html", election=election, code=c.code)
    return _open_ballot(request, db, code)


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
    """Prüft Code und Wahlstatus und zeigt den Stimmzettel (Kandidaten in zufälliger Reihenfolge)."""
    blocked = _check_rate(request)
    if blocked:
        return blocked
    try:
        code = lookup_code(db, raw_code)
    except VoteError as err:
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
