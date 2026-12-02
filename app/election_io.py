"""Export und Import ganzer, abgeschlossener Wahlen (ZIP: JSON + Fotos) - z. B. für einen Server-Umzug.

Im Unterschied zu `candidate_io` (nur Kandidat/innen) sichert dieses Modul eine komplette, bereits beendete
Wahl inklusive der anonymen Stimmen, Abteilungen und Entscheidungen. NIE enthalten: Codes/Tokens (weder
benutzt noch unbenutzt), Benutzer/Passwörter. Die Datei trägt eine Prüfsumme gegen unbemerkte Veränderung.
"""
import hashlib
import io
import json
import re
import uuid
import zipfile
from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import images
from .models import Candidate, Department, Election, Image, Race, Vote
from .services import flush_ballots, parse_tie_break, set_tie_break

FORMAT = "schulwahl-wahlen"
VERSION = 1
MANIFEST = "elections.json"
MAX_FILE_BYTES = 5 * 1024 * 1024
MAX_ELECTIONS = 200
MAX_RACES = 50
MAX_CANDIDATES = 500
MAX_VOTES = 200_000
# Schutz vor ZIP-Bomben: `zf.read()` entpackt eine Datei immer vollständig in den Speicher, bevor irgendeine
# andere Prüfung greift (z. B. Pillows Pixel-Limit) - eine stark komprimierte Datei könnte trotz MAX_FILE_BYTES
# (gilt nur für die komprimierte ZIP-Datei selbst) beim Entpacken riesig werden. Die unkomprimierte Größe steht
# im ZIP-Verzeichnis (`ZipInfo.file_size`) und lässt sich OHNE Entpacken prüfen - das passiert deshalb immer
# zuerst, bevor `zf.read()` auf irgendeine Datei aus dem Archiv aufgerufen wird.
MAX_MANIFEST_BYTES = 20 * 1024 * 1024
MAX_TOTAL_UNCOMPRESSED_BYTES = 100 * 1024 * 1024
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


class ImportProblem(Exception):
    """Fehler in der Export-/Import-Datei (Meldung ist für Anwender/innen gedacht)."""


def _iso(dt: datetime | None) -> str | None:
    """Datum als ISO-Text oder None."""
    return dt.isoformat() if dt else None


def _from_iso(s) -> datetime | None:
    """ISO-Text zu Datum, oder None; wirft ImportProblem bei ungültigem Wert."""
    if not s:
        return None
    if not isinstance(s, str):
        raise ImportProblem("Ungültiges Datum in der Datei.")
    try:
        return datetime.fromisoformat(s)
    except ValueError:
        raise ImportProblem("Ungültiges Datum in der Datei.") from None


def _checksum(body: dict) -> str:
    """SHA-256 über den kanonisch serialisierten Rest der Datei (ohne das Prüfsummen-Feld selbst)."""
    return hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


# ---------------------------------------------------------------- Export

def export_elections(db: Session, elections: list[Election]) -> bytes:
    """Baut ein ZIP mit `elections.json` (inkl. Prüfsumme) und den Kandidatenfotos als eigene Dateien."""
    doc_elections = []
    photo_files: dict[str, bytes] = {}
    counter = 0
    for e in elections:
        flush_ballots(db, e)  # Stimmen liegen sonst noch unausgezählt in der Urne (pending_ballots), nicht in votes
        races = []
        for race in sorted(e.races, key=lambda r: (r.position, r.id)):
            by_id = {c.id: c.name for c in race.candidates}
            cands = []
            for c in race.candidates:
                photo_file, photo_type = None, None
                if c.image_id:
                    img = db.get(Image, c.image_id)
                    if img is not None:
                        counter += 1
                        photo_file = f"images/img_{counter}.bin"
                        photo_files[photo_file] = img.data
                        photo_type = img.content_type
                cands.append({"name": c.name, "info": c.info, "photo_file": photo_file, "photo_type": photo_type})
            vote_rows = [
                {"candidate": by_id.get(cid), "points": pts}
                for cid, pts in db.execute(select(Vote.candidate_id, Vote.points).where(Vote.race_id == race.id))
            ]
            dept = next((d.name for d in e.departments if d.id == race.department_id), None)
            # Per Los/Münze entschiedene Gleichstände: Kandidat-IDs gelten nur auf diesem Server, deshalb über
            # Namen exportiert (wie bei den Stimmen oben) und beim Import auf die neu vergebenen IDs abgebildet.
            tie_break = {str(value): [by_id[cid] for cid in order if cid in by_id]
                        for value, order in parse_tie_break(race).items()}
            races.append({
                "title": race.title, "department": dept, "position": race.position,
                "runoff_kind": race.runoff_kind, "runoff_decision": race.runoff_decision,
                "voting_mode": race.voting_mode, "points_start": race.points_start,
                "tiebreak_rule": race.tiebreak_rule, "tie_break": tie_break,
                "candidates": cands, "votes": vote_rows,
            })
        doc_elections.append({
            "name": e.name, "start_at": _iso(e.start_at), "end_at": _iso(e.end_at), "closed_at": _iso(e.closed_at),
            "results_public": e.results_public, "code_mode": e.code_mode, "source": e.source, "kind": e.kind,
            "token_mode": e.token_mode, "departments": [d.name for d in e.departments], "races": races,
        })
    body = {"format": FORMAT, "version": VERSION, "elections": doc_elections}
    body["checksum"] = _checksum(body)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(MANIFEST, json.dumps(body, ensure_ascii=False, indent=1))
        for name, data in photo_files.items():
            zf.writestr(name, data)
    return buf.getvalue()


# ---------------------------------------------------------------- Import: parsen (nichts wird gespeichert)

@dataclass
class ParsedVote:
    """Eine anonyme Stimmen-Zeile aus der Import-Datei (Kandidat/in oder None = ungültig, optional Punkte)."""

    candidate: str | None
    points: int | None


@dataclass
class ParsedCandidate:
    """Ein geprüfter Kandidat/eine geprüfte Kandidatin aus der Import-Datei, mit bereits verarbeitetem Foto."""

    name: str
    info: str = ""
    photo: tuple[bytes, str] | None = None


@dataclass
class ParsedRace:
    """Ein geprüfter Wahlgang samt Kandidat/innen und Stimmen aus der Import-Datei."""

    title: str
    department: str | None
    position: int
    runoff_kind: str
    runoff_decision: str
    voting_mode: str
    points_start: int
    tiebreak_rule: str
    candidates: list[ParsedCandidate] = field(default_factory=list)
    votes: list[ParsedVote] = field(default_factory=list)
    tie_break: dict[int, list[str]] = field(default_factory=dict)


@dataclass
class ParsedElection:
    """Eine geprüfte Wahl samt Wahlgängen aus der Import-Datei, bereit zum Anlegen (`apply`)."""

    name: str
    start_at: datetime
    end_at: datetime
    closed_at: datetime | None
    results_public: bool
    code_mode: str
    source: str
    kind: str
    token_mode: str
    departments: list[str]
    races: list[ParsedRace] = field(default_factory=list)

    @property
    def vote_count(self) -> int:
        """Anzahl der Stimmen-Einträge über alle Wahlgänge."""
        return sum(len(r.votes) for r in self.races)

    @property
    def candidate_count(self) -> int:
        """Anzahl der Kandidat/innen über alle Wahlgänge."""
        return sum(len(r.candidates) for r in self.races)


@dataclass
class Parsed:
    """Ergebnis einer erfolgreichen Prüfung: alle Wahlen plus Anzahl übersprungener Fotos."""

    elections: list[ParsedElection]
    photo_problems: int = 0


def _text(value, limit: int, what: str, required: bool = False) -> str:
    """Liest ein Textfeld aus rohen JSON-Daten, kürzt und entfernt Steuerzeichen; wirft bei leerem Pflichtfeld."""
    if value is None and not required:
        return ""
    if not isinstance(value, str):
        raise ImportProblem(f"Ungültige Datei: „{what}“ muss Text sein.")
    value = _CONTROL.sub("", value).strip()[:limit]
    if required and not value:
        raise ImportProblem(f"Ungültige Datei: „{what}“ darf nicht leer sein.")
    return value


def parse(raw: bytes | None) -> Parsed:
    """Prüft die Datei vollständig (inkl. Prüfsumme), ohne etwas zu speichern."""
    if not raw:
        raise ImportProblem("Bitte eine Datei auswählen.")
    if len(raw) > MAX_FILE_BYTES:
        raise ImportProblem("Die Datei ist zu groß (max. 5 MB).")
    try:
        zf = zipfile.ZipFile(io.BytesIO(raw))
    except zipfile.BadZipFile:
        raise ImportProblem("Das ist keine gültige Export-Datei der Schulwahl (ZIP erwartet).") from None
    try:
        infos = zf.infolist()
    except Exception:  # noqa: BLE001 - defekte ZIP-Daten können je nach Bitfehler verschiedene Fehler auslösen
        raise ImportProblem("Die Datei ist beschädigt (ungültiges ZIP).") from None
    if sum(i.file_size for i in infos) > MAX_TOTAL_UNCOMPRESSED_BYTES:
        raise ImportProblem("Die Datei ist beim Entpacken zu groß (möglicherweise beschädigt oder manipuliert).")
    try:
        manifest_info = zf.getinfo(MANIFEST)
    except KeyError:
        raise ImportProblem("Die Datei enthält keine elections.json.") from None
    if manifest_info.file_size > MAX_MANIFEST_BYTES:
        raise ImportProblem("Die Datei ist beim Entpacken zu groß (möglicherweise beschädigt oder manipuliert).")
    try:
        manifest_raw = zf.read(MANIFEST)
    except KeyError:
        raise ImportProblem("Die Datei enthält keine elections.json.") from None
    except Exception:  # noqa: BLE001 - defekte ZIP-Daten können je nach Bitfehler verschiedene Fehler auslösen
        raise ImportProblem("Die Datei ist beschädigt (ungültiges ZIP).") from None
    try:
        body = json.loads(manifest_raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise ImportProblem("elections.json ist kein gültiges JSON.") from None
    if not isinstance(body, dict) or body.get("format") != FORMAT:
        raise ImportProblem("Das ist keine Wahl-Export-Datei der Schulwahl.")
    if body.get("version") != VERSION:
        raise ImportProblem("Diese Datei stammt aus einer nicht unterstützten Version.")
    checksum = body.pop("checksum", None)
    if not isinstance(checksum, str) or checksum != _checksum(body):
        raise ImportProblem("Die Prüfsumme stimmt nicht - die Datei ist beschädigt oder wurde verändert.")
    elections_raw = body.get("elections")
    if not isinstance(elections_raw, list) or not elections_raw:
        raise ImportProblem("Die Datei enthält keine Wahlen.")
    if len(elections_raw) > MAX_ELECTIONS:
        raise ImportProblem(f"Zu viele Wahlen (max. {MAX_ELECTIONS}).")

    out, bad_photos = [], 0
    for ed in elections_raw:
        if not isinstance(ed, dict):
            raise ImportProblem("Ungültige Datei: Aufbau einer Wahl stimmt nicht.")
        pe = ParsedElection(
            name=_text(ed.get("name"), 200, "Name", required=True),
            start_at=_from_iso(ed.get("start_at")), end_at=_from_iso(ed.get("end_at")),
            closed_at=_from_iso(ed.get("closed_at")), results_public=bool(ed.get("results_public")),
            code_mode=_text(ed.get("code_mode"), 20, "code_mode") or "department",
            source=_text(ed.get("source"), 10, "source") or "live",
            kind=_text(ed.get("kind"), 20, "kind") or "standard",
            token_mode=_text(ed.get("token_mode"), 20, "token_mode"),
            departments=[_text(d, 100, "Abteilung", required=True) for d in (ed.get("departments") or [])],
        )
        if pe.start_at is None or pe.end_at is None:
            raise ImportProblem(f"Wahl „{pe.name}“: Start/Ende fehlt in der Datei.")
        races_raw = ed.get("races")
        if not isinstance(races_raw, list) or not races_raw:
            raise ImportProblem(f"Wahl „{pe.name}“ enthält keine Wahlgänge.")
        if len(races_raw) > MAX_RACES:
            raise ImportProblem(f"Zu viele Wahlgänge in „{pe.name}“ (max. {MAX_RACES}).")
        total_cands = 0
        for rd in races_raw:
            if not isinstance(rd, dict):
                raise ImportProblem("Ungültige Datei: Aufbau eines Wahlgangs stimmt nicht.")
            try:
                position = int(rd.get("position") or 0)
                points_start = int(rd.get("points_start") or 6)
            except (TypeError, ValueError):
                raise ImportProblem("Ungültige Zahl in der Datei.") from None
            pr = ParsedRace(
                title=_text(rd.get("title"), 200, "Titel", required=True),
                department=_text(rd.get("department"), 100, "Abteilung") or None,
                position=position,
                runoff_kind=_text(rd.get("runoff_kind"), 20, "runoff_kind"),
                runoff_decision=_text(rd.get("runoff_decision"), 10, "runoff_decision"),
                voting_mode=_text(rd.get("voting_mode"), 20, "voting_mode"),
                points_start=points_start,
                tiebreak_rule=_text(rd.get("tiebreak_rule"), 30, "tiebreak_rule"),
            )
            for cd in rd.get("candidates") or []:
                if not isinstance(cd, dict):
                    raise ImportProblem("Ungültige Datei: Aufbau eines Kandidaten stimmt nicht.")
                total_cands += 1
                if total_cands > MAX_CANDIDATES:
                    raise ImportProblem(f"Zu viele Kandidat/innen in „{pe.name}“ (max. {MAX_CANDIDATES}).")
                cand = ParsedCandidate(_text(cd.get("name"), 200, "Name", required=True),
                                      _text(cd.get("info"), 200, "Info"))
                photo_file = cd.get("photo_file")
                if photo_file:
                    try:
                        if not isinstance(photo_file, str):
                            raise ValueError
                        if zf.getinfo(photo_file).file_size > images.MAX_UPLOAD_BYTES:
                            raise ValueError  # zu groß beim Entpacken - wie read_upload() bei einem echten Upload
                        cand.photo = images.process(zf.read(photo_file), "candidate")
                    except (KeyError, ValueError, images.ImageError):
                        bad_photos += 1  # Kandidat/in wird ohne Foto übernommen
                pr.candidates.append(cand)
            votes_raw = rd.get("votes") or []
            if not isinstance(votes_raw, list):
                raise ImportProblem("Ungültige Datei: Stimmen eines Wahlgangs sind kein Feld.")
            if len(votes_raw) > MAX_VOTES:
                raise ImportProblem(f"Zu viele Stimmen in „{pe.name}“ (max. {MAX_VOTES}).")
            known = {c.name.lower() for c in pr.candidates}
            for vd in votes_raw:
                if not isinstance(vd, dict):
                    raise ImportProblem("Ungültige Datei: Aufbau einer Stimme stimmt nicht.")
                cand_name = vd.get("candidate")
                if cand_name is not None and (not isinstance(cand_name, str) or cand_name.lower() not in known):
                    raise ImportProblem(f"Stimme in „{pe.name}“ verweist auf unbekannte/n Kandidat/in.")
                pts = vd.get("points")
                if pts is not None and not isinstance(pts, int):
                    raise ImportProblem("Ungültige Punktzahl in der Datei.")
                pr.votes.append(ParsedVote(cand_name, pts))
            tie_break_raw = rd.get("tie_break") or {}
            if not isinstance(tie_break_raw, dict):
                raise ImportProblem("Ungültige Datei: Los-Entscheidung eines Wahlgangs ist kein Objekt.")
            for value_raw, names_raw in tie_break_raw.items():
                try:
                    value = int(value_raw)
                except (TypeError, ValueError):
                    raise ImportProblem("Ungültiger Stimmen-/Punktewert bei einer Los-Entscheidung.") from None
                if not isinstance(names_raw, list) or not names_raw:
                    raise ImportProblem("Ungültige Datei: Los-Entscheidung ohne Kandidat/innen.")
                names = []
                for n in names_raw:
                    if not isinstance(n, str) or n.lower() not in known:
                        raise ImportProblem("Los-Entscheidung in der Datei verweist auf unbekannte/n Kandidat/in.")
                    names.append(n)
                pr.tie_break[value] = names
            pe.races.append(pr)
        out.append(pe)
    return Parsed(out, bad_photos)


def is_duplicate(db: Session, pe: ParsedElection) -> bool:
    """Gleicher Name und gleicher Zeitraum = schon vorhanden (wird beim Import nachgefragt, nie überschrieben)."""
    return db.scalar(
        select(Election.id).where(Election.name == pe.name, Election.start_at == pe.start_at,
                                  Election.end_at == pe.end_at)
    ) is not None


def apply(db: Session, pe: ParsedElection) -> Election:
    """Legt eine einzelne importierte Wahl frisch an (neue IDs) - abgeschlossen, mit den Original-Stimmen.

    Kein Umweg über Codes/Tokens/Urne: Die Stimmen sind bereits anonym und stammen aus einer abgeschlossenen Wahl.
    """
    e = Election(name=pe.name, start_at=pe.start_at, end_at=pe.end_at, closed_at=pe.closed_at or pe.end_at,
                results_public=pe.results_public, code_mode=pe.code_mode, source=pe.source, kind=pe.kind,
                token_mode=pe.token_mode)
    e.departments = [Department(name=n) for n in pe.departments]
    db.add(e)
    db.flush()
    dept_by_name = {d.name.lower(): d for d in e.departments}
    for pr in pe.races:
        dept_id = dept_by_name[pr.department.lower()].id if pr.department else None
        race = Race(election_id=e.id, department_id=dept_id, title=pr.title, position=pr.position,
                   runoff_kind=pr.runoff_kind, runoff_decision=pr.runoff_decision, voting_mode=pr.voting_mode,
                   points_start=pr.points_start, tiebreak_rule=pr.tiebreak_rule)
        db.add(race)
        db.flush()
        cand_id_by_name = {}
        for pc in pr.candidates:
            cand = Candidate(race_id=race.id, name=pc.name, info=pc.info)
            if pc.photo:
                img = Image(data=pc.photo[0], content_type=pc.photo[1])
                db.add(img)
                db.flush()
                cand.image_id = img.id
            db.add(cand)
            db.flush()
            cand_id_by_name[pc.name.lower()] = cand.id
        for pv in pr.votes:
            cid = cand_id_by_name.get(pv.candidate.lower()) if pv.candidate else None
            db.add(Vote(id=uuid.uuid4().hex, race_id=race.id, candidate_id=cid, points=pv.points))
        for value, names in pr.tie_break.items():
            ids = [cand_id_by_name[n.lower()] for n in names]
            set_tie_break(race, value, ids)
    db.flush()
    return e
