"""Personenliste (z. B. Lehrer/innen) für die manuelle Abhak-Liste im Wahlbüro.

Unabhängig von einer einzelnen Wahl und OHNE jede Verknüpfung zur anonymen Stimmabgabe - siehe
`models.RosterPerson` und CLAUDE.md „Personenliste“. Dieses Modul prüft/importiert die JSON-Liste und
schaltet den Haken um; die Routen (`routes/roster.py`) bleiben dünn.
"""
import json

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from .models import RosterPerson
from .timeutil import utcnow


class RosterImportError(Exception):
    """Die eingefügte JSON-Struktur ist kein gültiges Personenlisten-Format."""

    def __init__(self, message: str):
        self.message = message
        super().__init__(message)


def _str(value, limit: int) -> str:
    """Schneidet einen optionalen String-Wert auf die Spaltenlänge zu, leer wenn nicht vorhanden."""
    return str(value or "").strip()[:limit]


def parse_roster_json(text: str) -> list[dict]:
    """Prüft die importierte JSON-Struktur (`{"people": [...]}`, eine Liste tut's auch) und liefert geprüfte
    Einträge als Liste von Dicts.

    Je Person: `short` (Kürzel, PFLICHT, eindeutiger Schlüssel für einen erneuten Import - bestehende Haken
    bleiben beim erneuten Import über dasselbe Kürzel erhalten), `last_name`/`first_name` (beide Pflicht),
    optional `title` (Diensttitel), `degree` (akademischer Grad), `homeroom` (Ordinariat), `eligible_day`/
    `eligible_evening` (bool, Vorgabe False - eine Person ohne beide Angaben erscheint zwar in der Liste, aber
    ohne „Tag“/„Abend“-Kennzeichnung)."""
    try:
        data = json.loads(text)
    except (json.JSONDecodeError, TypeError):
        raise RosterImportError("Das ist kein gültiges JSON.")
    people = data.get("people") if isinstance(data, dict) else data
    if not isinstance(people, list) or not people:
        raise RosterImportError('Erwarte {"people": [...]} mit mindestens einer Person.')
    seen: set[str] = set()
    result = []
    for i, raw in enumerate(people, 1):
        if not isinstance(raw, dict):
            raise RosterImportError(f"Eintrag {i} ist kein Objekt.")
        short = _str(raw.get("short"), 20)
        last_name = _str(raw.get("last_name"), 100)
        first_name = _str(raw.get("first_name"), 100)
        if not short or not last_name or not first_name:
            raise RosterImportError(f"Eintrag {i} ({short or '?'}): short, last_name und first_name sind Pflicht.")
        if short.lower() in seen:
            raise RosterImportError(f"Kürzel „{short}“ kommt mehrfach in der Datei vor.")
        seen.add(short.lower())
        result.append({
            "short": short, "last_name": last_name, "first_name": first_name,
            "title": _str(raw.get("title"), 50), "degree": _str(raw.get("degree"), 50),
            "homeroom": _str(raw.get("homeroom"), 50),
            "eligible_day": bool(raw.get("eligible_day", False)),
            "eligible_evening": bool(raw.get("eligible_evening", False)),
        })
    return result


def import_roster(db: Session, entries: list[dict]) -> tuple[int, int]:
    """Legt neue Personen an bzw. aktualisiert bestehende (gematcht über `short`, Groß-/Kleinschreibung
    ignoriert) - der Haken `voted` bleibt beim Aktualisieren unverändert, damit ein erneuter Import (z. B. mit
    nachgetragenen Personen) niemanden versehentlich wieder freischaltet. Gibt (neu, aktualisiert) zurück."""
    existing = {p.short.lower(): p for p in db.scalars(select(RosterPerson))}
    created = updated = 0
    for e in entries:
        p = existing.get(e["short"].lower())
        if p is None:
            p = RosterPerson(short=e["short"])
            db.add(p)
            created += 1
        else:
            updated += 1
        p.short = e["short"]
        p.last_name = e["last_name"]
        p.first_name = e["first_name"]
        p.title = e["title"]
        p.degree = e["degree"]
        p.homeroom = e["homeroom"]
        p.eligible_day = e["eligible_day"]
        p.eligible_evening = e["eligible_evening"]
    db.commit()
    return created, updated


def toggle_voted(db: Session, person: RosterPerson) -> bool:
    """Schaltet den Haken einer Person um (reine Anwesenheits-Markierung, siehe Moduldoc) und liefert den
    neuen Zustand."""
    person.voted = not person.voted
    person.voted_at = utcnow() if person.voted else None
    db.commit()
    return person.voted


def reset_all_voted(db: Session) -> int:
    """Setzt alle Haken zurück (z. B. um dieselbe Liste bei einer künftigen Wahl wiederzuverwenden). Gibt die
    Anzahl der zurückgesetzten Personen zurück."""
    people = list(db.scalars(select(RosterPerson).where(RosterPerson.voted.is_(True))))
    for p in people:
        p.voted = False
        p.voted_at = None
    db.commit()
    return len(people)


def delete_all_roster(db: Session) -> int:
    """Löscht die GESAMTE Personenliste (nicht nur die Haken) - für einen anderen Anlass mit einer ganz
    anderen Personengruppe, bei dem die bisherige Liste nicht mehr passt. Gibt die Anzahl der gelöschten
    Personen zurück."""
    count = len(db.scalars(select(RosterPerson.id)).all())
    db.execute(delete(RosterPerson))
    db.commit()
    return count
