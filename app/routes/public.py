"""Öffentliche Ergebnisseite - nur wenn der Admin das Ergebnis veröffentlicht hat."""
import time

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import get_db
from .. import settings
from ..models import Candidate, Election, Image, Race
from ..security import current_user
from ..services import compute_results, election_status, participation, token_participation
from ..web import render

router = APIRouter()


@router.get("/theme.css")
def theme_css():
    """Design-Farben als eigenes Stylesheet (CSP erlaubt keine Inline-Styles) - überschreibt nur die paar
    CSS-Variablen, die von den Einstellungen abhängen (`settings.theme_css`); alles andere bleibt in style.css.
    Kurz zwischenspeicherbar wie die Einstellungen selbst (settings.CACHE_SECONDS)."""
    css = settings.theme_css(settings.get())
    return Response(css, media_type="text/css", headers={"Cache-Control": f"public, max-age={settings.CACHE_SECONDS}"})


@router.get("/ergebnis/{election_id}")
def public_results(request: Request, election_id: int, db: Session = Depends(get_db)):
    """Öffentliche Ergebnisseite; nur für beendete und veröffentlichte Wahlen, sonst 404."""
    e = db.get(Election, election_id)
    if e is None or not e.results_public or election_status(e) != "ended":
        raise HTTPException(404, "Kein veröffentlichtes Ergebnis")
    part = token_participation(db, e) if e.kind == "sga" else participation(db, e)
    return render(request, "public_results.html", e=e, results=compute_results(db, e), part=part)


_IMAGE_HEADERS = {"Cache-Control": "public, max-age=3600", "X-Content-Type-Options": "nosniff"}


def _image_response(db: Session, image_id: int | None) -> Response:
    """Liefert ein gespeichertes Bild mit Cache-Hinweis oder 404."""
    img = db.get(Image, image_id) if image_id else None
    if img is None:
        raise HTTPException(404, "Kein Bild")
    return Response(img.data, media_type=img.content_type, headers=_IMAGE_HEADERS)


# Kandidatenfotos werden beim Wählen pro Stimmzettel ~10x abgerufen: kurz im Speicher halten, statt jedes Mal
# zwei Datenbankabfragen zu stellen. Änderungen (nur vor Wahlbeginn möglich) sind nach spätestens einer Minute sichtbar.
_PHOTO_TTL = 60.0
_PHOTO_MAX = 512
_photo_cache: dict[int, tuple[float, bytes, str]] = {}


@router.get("/media/logo")
def logo(db: Session = Depends(get_db)):
    """Das Schullogo (aus den Einstellungen)."""
    return _image_response(db, settings.get()["logo_id"])


@router.get("/media/candidate/{candidate_id}")
def candidate_photo(request: Request, candidate_id: int, db: Session = Depends(get_db)):
    """Foto eines Kandidaten; kurz im Speicher gehalten, weil jeder Stimmzettel viele Fotos lädt.

    Solange die Wahl noch `planned` ist (vor Wahlbeginn), nur fürs angemeldete Personal sichtbar - sonst ließen
    sich Kandidatenfotos schon vor der Wahl öffentlich abrufen (fortlaufende IDs), was gerade bei minderjährigen
    Kandidat/innen problematisch wäre. Sobald die Wahl läuft oder beendet ist, wie bisher öffentlich - der
    Stimmzettel selbst zeigt dieselben Fotos ja ohnehin schon allen Wahlberechtigten.
    """
    now = time.monotonic()
    hit = _photo_cache.get(candidate_id)
    if hit and hit[0] > now:
        _, data, media_type, needs_auth = hit
        if needs_auth and current_user(request, db) is None:
            raise HTTPException(404, "Kein Bild")
        return Response(data, media_type=media_type, headers=_IMAGE_HEADERS)
    cand = db.get(Candidate, candidate_id)
    if cand is None:
        raise HTTPException(404, "Kein Bild")
    race = db.get(Race, cand.race_id)
    election = db.get(Election, race.election_id) if race else None
    needs_auth = election is not None and election_status(election) == "planned"
    if needs_auth and current_user(request, db) is None:
        raise HTTPException(404, "Kein Bild")
    response = _image_response(db, cand.image_id)
    if len(_photo_cache) >= _PHOTO_MAX:
        _photo_cache.clear()
    _photo_cache[candidate_id] = (now + _PHOTO_TTL, response.body, response.media_type, needs_auth)
    return response


@router.get("/vergangene")
def past_elections(request: Request, db: Session = Depends(get_db)):
    """Archiv: alle veröffentlichten, beendeten Wahlen mit Gewählten."""
    elections = [e for e in db.scalars(select(Election).where(Election.results_public.is_(True))
                                       .order_by(Election.start_at.desc()))
                 if election_status(e) == "ended"]
    items = [{"e": e, "results": compute_results(db, e)} for e in elections]
    return render(request, "past.html", items=items)
