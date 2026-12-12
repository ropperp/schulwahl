"""Personenliste (z. B. Lehrer/innen): manuelle Abhak-Liste im Wahlbüro, unabhängig von einer einzelnen Wahl
und ohne jede Verknüpfung zur anonymen Stimmabgabe - siehe app/roster.py und CLAUDE.md „Personenliste“.
"""
import json

from fastapi import APIRouter, Depends, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import get_db
from ..models import RosterPerson
from ..roster import RosterImportError, delete_all_roster, import_roster, parse_roster_json, reset_all_voted, toggle_voted
from ..security import audit, require_staff, staff_form
from ..web import flash, render
from .common import go, not_found

router = APIRouter(prefix="/admin")


def _as_json(p: RosterPerson) -> dict:
    """Kleine, client-seitig genutzte Darstellung einer Person (siehe static/roster.js)."""
    return {"id": p.id, "short": p.short, "last_name": p.last_name, "first_name": p.first_name,
            "title": p.title, "degree": p.degree, "homeroom": p.homeroom,
            "eligible_day": p.eligible_day, "eligible_evening": p.eligible_evening, "voted": p.voted}


@router.get("/roster")
def roster_page(request: Request, db: Session = Depends(get_db), _=Depends(require_staff)):
    """Suchbare Abhak-Liste; die komplette Liste wird als JSON eingebettet, Suche/Haken laufen clientseitig
    (static/roster.js) ohne Seitenneuladen."""
    people = list(db.scalars(select(RosterPerson).order_by(RosterPerson.last_name, RosterPerson.first_name)))
    return render(request, "admin_roster.html", people=people,
                  roster_json=json.dumps([_as_json(p) for p in people]))


@router.post("/roster/import")
def roster_import(request: Request, form=Depends(staff_form), db: Session = Depends(get_db)):
    """Importiert/aktualisiert die Personenliste aus eingefügtem JSON-Text (siehe roster.parse_roster_json)."""
    text = str(form.get("json_text", ""))
    try:
        entries = parse_roster_json(text)
    except RosterImportError as err:
        flash(request, err.message, "error")
        return go("/admin/roster")
    created, updated = import_roster(db, entries)
    audit(db, request, "roster_imported", f"{created} neu, {updated} aktualisiert")
    db.commit()
    flash(request, f"{created} neue Personen angelegt, {updated} aktualisiert.")
    return go("/admin/roster")


@router.post("/roster/{person_id}/toggle")
def roster_toggle(person_id: int, form=Depends(staff_form), db: Session = Depends(get_db)):
    """Schaltet den Haken einer Person um (per fetch() aus static/roster.js, kein Seitenneuladen)."""
    person = db.get(RosterPerson, person_id) or not_found()
    voted = toggle_voted(db, person)
    return {"id": person.id, "voted": voted}


@router.post("/roster/reset")
def roster_reset(request: Request, form=Depends(staff_form), db: Session = Depends(get_db)):
    """Setzt alle Haken zurück (z. B. um dieselbe Liste bei einer künftigen Wahl wiederzuverwenden)."""
    n = reset_all_voted(db)
    audit(db, request, "roster_reset", f"{n} Haken zurückgesetzt")
    db.commit()
    flash(request, f"{n} Haken zurückgesetzt.")
    return go("/admin/roster")


@router.post("/roster/delete-all")
def roster_delete_all(request: Request, form=Depends(staff_form), db: Session = Depends(get_db)):
    """Löscht die GESAMTE Personenliste (nicht nur die Haken) - für einen anderen Anlass mit einer ganz
    anderen Personengruppe, bei dem die bisherige Liste nicht mehr passt."""
    n = delete_all_roster(db)
    audit(db, request, "roster_deleted", f"{n} Personen gelöscht")
    db.commit()
    flash(request, f"Personenliste gelöscht ({n} Personen).")
    return go("/admin/roster")
