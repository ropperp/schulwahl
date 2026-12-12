"""Fachlogik: Codes, Wahlstatus, Stimmabgabe, Auswertung."""
import json
import random
import re
import secrets
import uuid
from datetime import datetime, timedelta

from sqlalchemy import case, delete, func, select, text, update
from sqlalchemy.orm import Session, selectinload

from . import settings as app_settings
from .models import Candidate, Code, Department, Election, Image, PendingBallot, Race, Token, Vote
from .timeutil import fmt_local, utcnow

# Ohne leicht verwechselbare Zeichen (kein I, O, 0, 1): 32 Zeichen ^ 6 Stellen = ~1 Mrd. Kombinationen
ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
CODE_LENGTH = 6


# Der Wahlname steht auf jedem Code-Zettel (3 Zettel pro Zeile): länger wäre dort nicht mehr lesbar
ELECTION_NAME_MAX = 40

# Deckelt die Eingabe beim Nachtragen von Ergebnissen (mehr Stimmen als Schüler/innen an der Schule sind unsinnig)
MAX_MANUAL_VOTES = 5000


def name_problem(name: str) -> str | None:
    """Fehlermeldung, wenn der Wahlname länger als erlaubt ist, sonst None."""
    if len(name) > ELECTION_NAME_MAX:
        return (f"Der Name ist zu lang ({len(name)} Zeichen, höchstens {ELECTION_NAME_MAX}). "
                "Er wird auf die Code-Zettel gedruckt und muss dort Platz haben.")
    return None


def short_name(*parts: str) -> str:
    """Setzt einen Wahlnamen aus Teilen zusammen und lässt hinten weg, was nicht mehr in die Begrenzung passt."""
    name = ""
    for part in parts:
        candidate = f"{name} {part}".strip() if part else name
        if len(candidate) > ELECTION_NAME_MAX:
            break
        name = candidate
    return name or parts[0][:ELECTION_NAME_MAX].rstrip()


class VoteError(Exception):
    """Stimmabgabe nicht möglich; `kind` sagt warum (notfound, used, closed, notstarted, choice)."""
    def __init__(self, message: str, kind: str = "invalid"):
        super().__init__(message)
        self.message = message
        self.kind = kind  # notfound | used | closed | notstarted | choice


# ---------------------------------------------------------------- Status

def election_status(e: Election, now: datetime | None = None) -> str:
    """planned | running | ended"""
    now = now or utcnow()
    if e.closed_at is not None and e.closed_at <= now:
        return "ended"
    if now < e.start_at:
        return "planned"
    if now >= e.end_at:
        return "ended"
    return "running"


STATUS_LABEL = {"planned": "Geplant", "running": "Läuft", "ended": "Beendet"}


def election_start_problem(db: Session, election: Election) -> str:
    """Prüft vor einem manuellen Sofort-Start (`/elections/{id}/start-now`), ob überhaupt sinnvoll abgestimmt werden

    kann - leerer String, wenn alles passt, sonst eine Fehlermeldung. Verhindert, dass Codes/Zugänge verbraucht
    werden, ohne dass es etwas zum Wählen gibt (kein Wahlgang, kein Wahlgang mit Kandidat/innen, oder noch gar
    keine Codes/Zugänge erzeugt). Betrifft nur den manuellen Sofort-Start - der reguläre, zeitbasierte Übergang
    von `planned` zu `running` wird davon NICHT geprüft (siehe CLAUDE.md „Wahlgeheimnis“: der Status braucht nie
    eine manuelle Aktion; das hier ist eine zusätzliche Hürde nur für den expliziten „Jetzt starten“-Knopf).
    """
    races = db.scalars(select(Race).where(Race.election_id == election.id).options(selectinload(Race.candidates))).all()
    if not races:
        return "Diese Wahl hat noch keinen Wahlgang - bitte zuerst Kandidat/innen anlegen."
    races_without_candidates = [r.title for r in races if not r.candidates]
    if races_without_candidates:
        return f"Noch keine Kandidat/innen für: {', '.join(races_without_candidates)}."
    if election.kind == "sga":
        has_access = db.scalar(select(func.count()).select_from(Token).where(Token.election_id == election.id))
    else:
        has_access = db.scalar(select(func.count()).select_from(Code).where(Code.election_id == election.id))
    if not has_access:
        return "Es wurden noch keine Codes/Zugänge erzeugt - die Wahl wäre für niemanden erreichbar."
    return ""


# ---------------------------------------------------------------- Codes

def normalize_code(raw: str | None) -> str:
    """Code vereinheitlichen: nur Buchstaben/Ziffern, groß geschrieben (Leerzeichen und Bindestriche egal)."""
    return re.sub(r"[^A-Za-z0-9]", "", raw or "").upper()


def generate_codes(db: Session, election: Election, department: Department, count: int, group_name: str = "") -> str:
    """Erzeugt `count` neue, eindeutige Codes. Gibt die Batch-ID zurück."""
    batch = uuid.uuid4().hex[:16]
    existing = set(db.scalars(select(Code.code)))
    new: list[str] = []
    while len(new) < count:
        c = "".join(secrets.choice(ALPHABET) for _ in range(CODE_LENGTH))
        if c not in existing:
            existing.add(c)
            new.append(c)
    db.add_all(
        Code(election_id=election.id, department_id=department.id, code=c, batch=batch, group_name=group_name)
        for c in new
    )
    db.commit()
    return batch


# ---------------------------------------------------------------- Stimmabgabe

def lookup_code(db: Session, raw: str | None) -> Code:
    """Sucht den Code in der Datenbank oder wirft VoteError(notfound)."""
    code = normalize_code(raw)
    found = db.scalar(select(Code).where(Code.code == code)) if len(code) == CODE_LENGTH else None
    if found is None:
        raise VoteError("Dieser Code ist ungültig. Bitte prüfe die Eingabe.", "notfound")
    return found


def ballot_for(db: Session, code: Code) -> tuple[Election, list[Race]]:
    """Prüft, ob mit dem Code jetzt gewählt werden darf, und liefert den Stimmzettel."""
    election = db.get(Election, code.election_id)
    status = election_status(election)
    if status == "planned":
        raise VoteError(f"Die Wahl beginnt erst am {fmt_local(election.start_at)} Uhr.", "notstarted")
    if status == "ended":
        raise VoteError("Die Wahl ist beendet.", "closed")
    if code.used:
        raise VoteError("Dieser Code wurde bereits verwendet.", "used")
    races = list(
        db.scalars(
            select(Race)
            .where(Race.election_id == election.id)
            .where((Race.department_id.is_(None)) | (Race.department_id == code.department_id))
            .options(selectinload(Race.candidates))
            .order_by(Race.position, Race.id)
        )
    )
    # Zufällige Reihenfolge pro Stimmzettel, damit niemand durch seine Listenposition bevorzugt wird.
    # Bewusst nur ein Attribut am Objekt: die gespeicherte Reihenfolge der Kandidaten bleibt unverändert.
    for race in races:
        shuffled = list(race.candidates)
        random.SystemRandom().shuffle(shuffled)
        race.ballot_candidates = shuffled
    return election, races


def parse_choices(races: list[Race], form) -> dict[int, int | None]:
    """Liest die Auswahl aus dem Formular. None = ungültige Stimme."""
    out: dict[int, int | None] = {}
    for race in races:
        raw = form.get(f"race_{race.id}")
        if not raw:
            raise VoteError(f"Bitte triff eine Auswahl bei „{race.title}“.", "choice")
        if raw == "invalid":
            out[race.id] = None
            continue
        try:
            cid = int(raw)
        except ValueError:
            raise VoteError("Ungültige Auswahl.", "choice") from None
        if cid not in {c.id for c in race.candidates}:
            raise VoteError("Ungültige Auswahl.", "choice")
        out[race.id] = cid
    return out


def cast_vote(db: Session, raw_code: str, form) -> None:
    """Gibt alle Stimmen eines Codes atomar ab und verbraucht den Code."""
    code = lookup_code(db, raw_code)
    _, races = ballot_for(db, code)
    choices = parse_choices(races, form)
    try:
        # Atomar: nur der erste gleichzeitige Versuch trifft used=False und gewinnt.
        result = db.execute(
            update(Code).where(Code.id == code.id, Code.used.is_(False)).values(used=True)
        )
        if result.rowcount != 1:
            db.rollback()
            raise VoteError("Dieser Code wurde bereits verwendet.", "used")
        # Die Stimmen kommen zunächst in die "Urne" (pending_ballots) und werden erst nach Wahlende gemischt
        # nach votes übernommen (siehe flush_ballots). So verrät die interne Transaktions-ID keine Zuordnung.
        db.add_all(PendingBallot(id=uuid.uuid4().hex, race_id=rid, candidate_id=cid) for rid, cid in choices.items())
        db.commit()
    except VoteError:
        raise
    except Exception:
        db.rollback()
        raise


def flush_ballots(db: Session, election: Election) -> int:
    """Übernimmt nach Wahlende alle Stimmen aus der Urne in `votes` - in einer Transaktion und in zufälliger Reihenfolge.

    Dadurch haben alle Stimmen dieselbe Transaktions-ID und keine erkennbare Reihenfolge; sie lassen sich weder
    einem Code noch einander (z. B. Schulsprecher- und Abteilungsstimme derselben Person) zuordnen.
    Mehrfach und gleichzeitig aufrufbar: jede Stimme wird genau einmal verschoben.
    """
    if election_status(election) != "ended":
        return 0
    race_ids = select(Race.id).where(Race.election_id == election.id)
    if db.scalar(select(PendingBallot.id).where(PendingBallot.race_id.in_(race_ids)).limit(1)) is None:
        db.rollback()  # nichts zu tun (häufigster Fall bei Ansichten der Ergebnisse): keine Schreibzugriffe
        return 0
    rows = db.execute(
        delete(PendingBallot).where(PendingBallot.race_id.in_(race_ids))
        .returning(PendingBallot.race_id, PendingBallot.candidate_id, PendingBallot.points)
    ).all()
    random.SystemRandom().shuffle(rows)
    db.add_all(Vote(id=uuid.uuid4().hex, race_id=rid, candidate_id=cid, points=pts) for rid, cid, pts in rows)
    db.commit()
    if rows:
        _wipe_empty_urn(db)
    return len(rows)


def _wipe_empty_urn(db: Session) -> None:
    """PostgreSQL: Ist die Urne leer, TRUNCATE statt gelöschter Zeilen, damit keine Reste auf der Platte bleiben."""
    if db.get_bind().dialect.name != "postgresql":
        return
    try:
        db.execute(text("SET LOCAL lock_timeout = '2s'"))
        db.execute(text("LOCK TABLE pending_ballots IN ACCESS EXCLUSIVE MODE"))
        if db.scalar(select(PendingBallot.id).limit(1)) is None:
            db.execute(text("TRUNCATE pending_ballots"))
        db.commit()
    except Exception:  # noqa: BLE001 - reine Aufräumhilfe, darf die Auswertung nie verhindern
        db.rollback()


# ------------------------------------------------------- Nachtragen (manuelle Wahl)

def set_manual_results(db: Session, race: Race, counts: dict[int, int], invalid: int) -> None:
    """Ersetzt die Stimmen eines Wahlgangs einer manuell erfassten (bereits analog durchgeführten) Wahl.

    Nur für Wahlen mit `source == "manual"` gedacht: dort gibt es keine Codes und keine laufende, geheime
    Stimmabgabe zu schützen - die Endergebnisse sind bereits ausgezählt und werden hier direkt eingetragen.
    """
    counts = {cid: min(max(0, n), MAX_MANUAL_VOTES) for cid, n in counts.items()}
    invalid = min(max(0, invalid), MAX_MANUAL_VOTES)
    db.execute(delete(Vote).where(Vote.race_id == race.id))
    db.add_all(Vote(id=uuid.uuid4().hex, race_id=race.id, candidate_id=cid) for cid, n in counts.items() for _ in range(n))
    db.add_all(Vote(id=uuid.uuid4().hex, race_id=race.id, candidate_id=None) for _ in range(invalid))


# ---------------------------------------------------------------- SGA-Punktewahl: Einmal-Tokens

def generate_tokens(db: Session, election: Election, count: int) -> str:
    """Erzeugt `count` neue, eindeutige Tokens (Lehrer/innen, keine Abteilungszuordnung). Gibt die Batch-ID zurück.

    Gleiches Alphabet/gleiche Länge wie bei `Code` (6 Zeichen, ohne verwechselbare Zeichen) - damit lassen sie sich
    notfalls auch manuell abtippen (siehe `lookup_token`/`/sga/enter`). Global eindeutig (wie bei `generate_codes`).
    """
    batch = uuid.uuid4().hex[:16]
    existing = set(db.scalars(select(Token.token)))
    new: list[str] = []
    while len(new) < count:
        t = "".join(secrets.choice(ALPHABET) for _ in range(CODE_LENGTH))
        if t not in existing:
            existing.add(t)
            new.append(t)
    db.add_all(Token(election_id=election.id, token=t, batch=batch) for t in new)
    db.commit()
    return batch


def lookup_token(db: Session, raw: str | None) -> Token:
    """Normalisiert wie bei Codes (tippfehlertolerant), damit sich ein Token notfalls auch abtippen lässt."""
    code = normalize_code(raw)
    found = db.scalar(select(Token).where(Token.token == code)) if len(code) == CODE_LENGTH else None
    if found is None:
        raise VoteError("Dieser Zugangscode ist ungültig.", "notfound")
    return found


def claim_token(db: Session, token: Token) -> bool:
    """Markiert den Token als 'ausgegeben' (für die Beamer-Anzeige: zeigt sofort den nächsten Code).

    Das ist NICHT die Stimmabgabe-Sperre (dafür ist `Token.voted`, siehe `cast_ranked_vote`) - ein Token kann
    also mehrfach erneut aufgerufen werden, solange noch nicht abgestimmt wurde (z. B. beim Warten auf den Start).

    Gibt True zurück, wenn der Token jetzt als ausgegeben gilt (wie bei `claim_code` - siehe dort für die
    Begründung der atomaren `rowcount`-Prüfung gegen den Konflikt zweier gleichzeitiger Scans); False nur, wenn
    ein zweites Gerät gleichzeitig denselben, noch nicht ausgegebenen Token erwischt hat und hier zu spät kam.
    Setzt `used_at` (Scan-Zeitpunkt, NICHT Stimmabgabe) für `release_stale_claims()`."""
    if token.used:
        return True
    result = db.execute(
        update(Token).where(Token.id == token.id, Token.used.is_(False)).values(used=True, used_at=utcnow())
    )
    db.commit()
    return result.rowcount == 1


def token_ballot(db: Session, election: Election) -> Race:
    """Der eine Punktewahl-Wahlgang dieser SGA-Wahl, Kandidat/innen alphabetisch (Punktevergabe per Dropdown)."""
    race = db.scalar(
        select(Race).where(Race.election_id == election.id, Race.voting_mode == "points")
        .options(selectinload(Race.candidates))
    )
    if race is None:
        raise VoteError("Diese Wahl hat keinen Punkte-Wahlgang.", "invalid")
    race.ballot_candidates = sorted(race.candidates, key=lambda c: c.name.lower())
    return race


def token_ballot_open(election: Election) -> None:
    """Prüft, ob mit einem gültigen, noch nicht verwendeten Token jetzt abgestimmt werden darf."""
    status = election_status(election)
    if status == "planned":
        raise VoteError("Die Wahl hat noch nicht begonnen - bitte warten, bis die Wahlleitung startet.", "notstarted")
    if status == "ended":
        raise VoteError("Die Wahl ist beendet.", "closed")


def points_for_rank(points_start: int, rank: int) -> int:
    """Platz 1 (rank=1) bekommt points_start Punkte, jeder weitere Platz einen weniger, mindestens 1."""
    return max(points_start - (rank - 1), 1)


def points_multiset(points_start: int, n: int) -> list[int]:
    """Die Punktzahlen, die bei `n` Kandidat/innen insgesamt genau einmal vergeben werden müssen."""
    return [points_for_rank(points_start, r) for r in range(1, n + 1)]


def parse_points(race: Race, form) -> dict[int, int]:
    """Liest die Punktevergabe aus dem Formular: ein Dropdown je Kandidat/in (Feld `points_<id>`).

    Jede Punktzahl aus `points_multiset` muss genau einmal vergeben werden - keine Enthaltung,
    keine doppelte Vergabe derselben Punktzahl.
    """
    assignments: dict[int, int] = {}
    for c in race.candidates:
        raw = form.get(f"points_{c.id}")
        try:
            assignments[c.id] = int(raw)
        except (TypeError, ValueError):
            raise VoteError("Bitte für jede/n Kandidat/in eine Punktzahl auswählen.", "choice") from None
    expected = sorted(points_multiset(race.points_start, len(race.candidates)), reverse=True)
    given = sorted(assignments.values(), reverse=True)
    if given != expected:
        raise VoteError("Bitte jede Punktzahl genau einmal vergeben.", "choice")
    return assignments


def cast_ranked_vote(db: Session, raw_token: str, form) -> None:
    """Gibt eine SGA-Punkte-Stimme atomar ab und sperrt den Token endgültig gegen eine zweite Stimmabgabe.

    Analog zu `cast_vote`: Token-Sperre und Urne-Eintrag in derselben Transaktion, nur bei gewonnenem
    atomaren Update (`rowcount == 1`) werden die Stimmen geschrieben.
    """
    token = lookup_token(db, raw_token)
    if token.voted:
        raise VoteError("Du hast mit diesem Zugang bereits abgestimmt.", "used")
    election = db.get(Election, token.election_id)
    token_ballot_open(election)
    race = token_ballot(db, election)
    assignments = parse_points(race, form)
    try:
        result = db.execute(update(Token).where(Token.id == token.id, Token.voted.is_(False)).values(voted=True))
        if result.rowcount != 1:
            db.rollback()
            raise VoteError("Du hast mit diesem Zugang bereits abgestimmt.", "used")
        db.add_all(
            PendingBallot(id=uuid.uuid4().hex, race_id=race.id, candidate_id=cid, points=pts)
            for cid, pts in assignments.items()
        )
        db.commit()
    except VoteError:
        raise
    except Exception:
        db.rollback()
        raise


def claim_cutoff() -> datetime | None:
    """Älteste noch gültige Scan-Zeit, oder None, wenn die automatische Freigabe deaktiviert ist
    (`claim_timeout_minutes == 0`, siehe Einstellungen)."""
    minutes = app_settings.get()["claim_timeout_minutes"]
    return utcnow() - timedelta(minutes=minutes) if minutes > 0 else None


def release_stale_claims(db: Session, election: Election) -> int:
    """Gibt Codes/Tokens, die zwar 'ausgegeben' (claimed/used), aber seit `claim_timeout_minutes` nicht
    abgestimmt wurden, automatisch wieder frei (Bugreport: ein paar versehentliche Mehrfach-Scans/-Vorschauen
    sollen keine Zugänge dauerhaft blockieren, ohne dass je abgestimmt wird - ansonsten bräuchte man am Ende
    mehr Codes/Zugänge als tatsächlich Personen abstimmen). Rein die Beamer-Anzeige-Markierung, NICHT die
    echte Stimmsperre (`Code.used`/`Token.voted` bleiben unberührt) - betrifft also nie das Wahlgeheimnis.
    Wird vor jedem Blick auf 'nächster/offener Code' und vor der Konflikt-Prüfung beim Einstieg aufgerufen;
    0, wenn das Zeitlimit deaktiviert ist oder nichts freizugeben war."""
    cutoff = claim_cutoff()
    if cutoff is None:
        return 0
    if election.kind == "sga":
        result = db.execute(
            update(Token).where(Token.election_id == election.id, Token.used.is_(True), Token.voted.is_(False),
                               Token.used_at.is_not(None), Token.used_at < cutoff)
            .values(used=False, used_at=None)
        )
    else:
        result = db.execute(
            update(Code).where(Code.election_id == election.id, Code.claimed.is_(True), Code.used.is_(False),
                               Code.claimed_at.is_not(None), Code.claimed_at < cutoff)
            .values(claimed=False, claimed_at=None)
        )
    db.commit()
    return result.rowcount


def next_unclaimed_token(db: Session, election: Election) -> Token | None:
    """Für die Beamer-Anzeige: der nächste noch nicht ausgegebene Token (zustandslos, keine eigene Reihenfolge nötig)."""
    release_stale_claims(db, election)
    return db.scalar(
        select(Token).where(Token.election_id == election.id, Token.used.is_(False)).order_by(Token.id).limit(1)
    )


def unclaimed_tokens(db: Session, election: Election) -> list[Token]:
    """Für die „Restliste“ am Beamer: alle noch nicht ausgegebenen Tokens zum Abtippen (Nachzügler ohne Scan)."""
    release_stale_claims(db, election)
    return list(db.scalars(
        select(Token).where(Token.election_id == election.id, Token.used.is_(False)).order_by(Token.id)
    ))


def token_participation(db: Session, election: Election) -> dict:
    """`used` = tatsächlich abgegebene Stimmen (Token.voted); `scanned` = ausgegebene Codes (für die Beamer-Anzeige)."""
    release_stale_claims(db, election)
    total = db.scalar(select(func.count()).select_from(Token).where(Token.election_id == election.id)) or 0
    scanned = db.scalar(
        select(func.count()).select_from(Token).where(Token.election_id == election.id, Token.used.is_(True))
    ) or 0
    voted = db.scalar(
        select(func.count()).select_from(Token).where(Token.election_id == election.id, Token.voted.is_(True))
    ) or 0
    pct = round(100 * voted / total, 1) if total else 0.0
    return {"total": total, "scanned": scanned, "used": voted, "percent": pct, "departments": []}


# ---------------------------------------------------------------- Live/Wahlbüro-Modus für Standardwahlen (Beamer)

def claim_code(db: Session, code: Code) -> bool:
    """Markiert den Code als 'ausgegeben' (Beamer zeigt sofort den nächsten) - wie `claim_token` bei der
    SGA-Punktewahl. KEINE Stimmsperre (dafür bleibt `Code.used`, siehe `cast_vote`).

    Gibt True zurück, wenn der Code jetzt als ausgegeben gilt - durch diesen Aufruf, oder schon vorher durch
    denselben Aufrufer (z. B. beim Wartezimmer-`?resume=1`). False nur, wenn zwei Geräte gleichzeitig denselben,
    noch nicht ausgegebenen Code erwischt haben: beide laden den Code dann noch mit `claimed=False`, eine reine
    `if code.claimed`-Prüfung im Aufrufer reicht also NICHT, um den zu spät gekommenen zu erkennen - erst die
    atomare UPDATE-Bedingung (`claimed.is_(False)`) lässt nur eines der beiden Code-Objekte durch (`rowcount == 1`);
    das andere bekommt hier `False` zurück und muss den Konflikt selbst behandeln (siehe `routes/vote.py`
    `index_with_code`). Setzt `claimed_at` (Scan-Zeitpunkt, NICHT Stimmabgabe) für `release_stale_claims()`."""
    if code.claimed:
        return True
    result = db.execute(
        update(Code).where(Code.id == code.id, Code.claimed.is_(False)).values(claimed=True, claimed_at=utcnow())
    )
    db.commit()
    return result.rowcount == 1


def next_unclaimed_code(db: Session, election: Election) -> Code | None:
    """Für die Beamer-Anzeige (Live/Wahlbüro-Modus einer Standardwahl): der nächste noch nicht ausgegebene Code,
    über alle Abteilungen hinweg (die Codes sind ja schon vorab je Abteilung erzeugt worden)."""
    release_stale_claims(db, election)
    return db.scalar(
        select(Code).where(Code.election_id == election.id, Code.claimed.is_(False)).order_by(Code.id).limit(1)
    )


def unclaimed_codes(db: Session, election: Election) -> list[Code]:
    """Für die „Restliste“ am Beamer: alle noch nicht ausgegebenen Codes zum Abtippen."""
    release_stale_claims(db, election)
    return list(db.scalars(
        select(Code).where(Code.election_id == election.id, Code.claimed.is_(False)).order_by(Code.id)
    ))


def scanned_count(db: Session, election: Election) -> int:
    """Anzahl bereits ausgegebener (nicht zwingend schon abgestimmter) Codes - für die Beamer-Anzeige im
    Live/Wahlbüro-Modus einer Standardwahl, analog zu `token_participation()["scanned"]`."""
    release_stale_claims(db, election)
    return db.scalar(
        select(func.count()).select_from(Code).where(Code.election_id == election.id, Code.claimed.is_(True))
    ) or 0


def parse_tie_break(race: Race) -> dict[int, list[int]]:
    """Liest `Race.tie_break_order` (JSON-Text) als {Stimmen- oder Punktewert: [Kandidat-IDs in entschiedener
    Reihenfolge, Sieger/in zuerst]}. Ungültiger/leerer Inhalt zählt als "nichts entschieden"."""
    if not race.tie_break_order:
        return {}
    try:
        raw = json.loads(race.tie_break_order)
        return {int(k): [int(c) for c in v] for k, v in raw.items()}
    except (ValueError, TypeError, AttributeError):
        return {}


def set_tie_break(race: Race, value: int, order_ids: list[int]) -> None:
    """Trägt die Los-/Münze-Entscheidung der Wahlleitung für eine Gleichstand-Gruppe ein (oder ersetzt sie)."""
    data = parse_tie_break(race)
    data[value] = order_ids
    race.tie_break_order = json.dumps({str(k): v for k, v in data.items()})


def clear_tie_break(race: Race, value: int) -> None:
    """Nimmt eine Los-Entscheidung zurück."""
    data = parse_tie_break(race)
    data.pop(value, None)
    race.tie_break_order = json.dumps({str(k): v for k, v in data.items()})


def unresolved_tie_groups(rows: list[dict], value_key: str, tie_break: dict[int, list[int]]) -> list[dict]:
    """Gruppen mit (noch) ungelöstem Gleichstand - für die Los-Eingabemaske im Dashboard.

    Eine Gruppe gilt als bereits gelöst, wenn `tie_break` für ihren Wert genau dieselben Kandidat/innen enthält
    (unabhängig von der Reihenfolge) - sonst (z. B. nach nachträglicher Kandidatenänderung) bleibt sie offen.
    """
    groups: dict[int, list] = {}
    for r in rows:
        if value_key == "votes" and r["votes"] <= 0:
            continue
        groups.setdefault(r[value_key], []).append(r["candidate"])
    out = []
    for v, cands in groups.items():
        if len(cands) <= 1:
            continue
        if v in tie_break and set(tie_break[v]) == {c.id for c in cands}:
            continue
        out.append({"value": v, "candidates": cands})
    return sorted(out, key=lambda g: -g["value"])


def resolved_tie_groups(rows: list[dict], value_key: str, tie_break: dict[int, list[int]]) -> list[dict]:
    """Bereits per Los entschiedene Gleichstände - für eine transparente Anzeige samt "Zurücksetzen"."""
    groups: dict[int, list] = {}
    for r in rows:
        if value_key == "votes" and r["votes"] <= 0:
            continue
        groups.setdefault(r[value_key], []).append(r["candidate"])
    out = []
    for v, cands in groups.items():
        if len(cands) > 1 and v in tie_break and set(tie_break[v]) == {c.id for c in cands}:
            by_id = {c.id: c for c in cands}
            out.append({"value": v, "order": [by_id[cid] for cid in tie_break[v]]})
    return sorted(out, key=lambda g: -g["value"])


def _apply_tie_break(groups: list[tuple[int, list]], tie_break: dict[int, list[int]]) -> list[tuple[int, list]]:
    """Löst Gruppen auf, für die eine Los-Entscheidung vorliegt: macht aus (10, [A, B]) (Gleichstand) zwei
    Einzelgruppen (10, [A]), (10, [B]) in der entschiedenen Reihenfolge - der Rest der Platzierungslogik merkt
    den Unterschied dann nicht."""
    out = []
    for v, cands in groups:
        if len(cands) > 1 and v in tie_break and set(tie_break[v]) == {c.id for c in cands}:
            by_id = {c.id: c for c in cands}
            out.extend((v, [by_id[cid]]) for cid in tie_break[v])
        else:
            out.append((v, cands))
    return out


def decide_points(rows: list[dict], tie_break: dict[int, list[int]] | None = None) -> list[dict]:
    """Platzierungen nach Punktesumme, absteigend. Gleichstand wird nur markiert, nie automatisch aufgelöst -

    außer die Wahlleitung hat ihn per Los/Münze entschieden (`tie_break`, siehe `set_tie_break`/`parse_tie_break`).
    `Race.tiebreak_rule` bleibt als Erweiterungspunkt für eine spätere automatische Regel vorgesehen.
    """
    tie_break = tie_break or {}
    groups: dict[int, list] = {}
    for r in rows:
        groups.setdefault(r["points"], []).append(r["candidate"])
    ordered = _apply_tie_break([(pts, groups[pts]) for pts in sorted(groups, reverse=True)], tie_break)
    placements, rank = [], 1
    for pts, cands in ordered:
        placements.append({"rank": rank, "points": pts, "candidates": cands, "tie": len(cands) > 1})
        rank += len(cands)
    return placements


# ---------------------------------------------------------------- Auswertung

def participation(db: Session, election: Election) -> dict:
    """Beteiligung (verwendete/erzeugte Codes) gesamt, je Abteilung und je Klasse."""
    rows = db.execute(
        select(
            Code.department_id,
            Code.group_name,
            func.count(Code.id),
            func.coalesce(func.sum(case((Code.used.is_(True), 1), else_=0)), 0),
        )
        .where(Code.election_id == election.id)
        .group_by(Code.department_id, Code.group_name)
    ).all()

    def pct(used, total):
        """Prozentwert, 0 bei leerem Nenner."""
        return round(100 * used / total, 1) if total else 0.0

    by_dept: dict[int, list[int]] = {}
    groups = []
    names = {d.id: d.name for d in election.departments}
    for dept_id, group, total, used in rows:
        t = by_dept.setdefault(dept_id, [0, 0])
        t[0] += int(total)
        t[1] += int(used)
        if group:
            groups.append({"department_id": dept_id, "department": names.get(dept_id, ""), "name": group,
                           "total": int(total), "used": int(used), "percent": pct(int(used), int(total))})
    groups.sort(key=lambda g: (g["department"], g["name"]))
    departments = []
    for dept in election.departments:
        total, used = by_dept.get(dept.id, (0, 0))
        departments.append({"id": dept.id, "name": dept.name, "total": total, "used": used, "percent": pct(used, total),
                            "groups": [g for g in groups if g["department_id"] == dept.id]})
    total = sum(d["total"] for d in departments)
    used = sum(d["used"] for d in departments)
    return {"departments": departments, "groups": groups, "total": total, "used": used, "percent": pct(used, total)}


def decide(rows: list[dict], runoff_kind: str = "", tie_break: dict[int, list[int]] | None = None) -> dict:
    """Platz 1 = Sprecher/in, Platz 2 = Stellvertreter/in. Eine Stichwahl ist nur bei Gleichstand nötig -

    außer die Wahlleitung hat ihn per Los/Münze entschieden (`tie_break`, siehe `set_tie_break`/`parse_tie_break`);
    dann wird so gerechnet, als hätten die Betroffenen von Anfang an unterschiedlich viele Stimmen gehabt.
    Nur Kandidat/innen mit mindestens einer Stimme können einen Platz bekommen.
    """
    tie_break = tie_break or {}
    by_votes: dict[int, list] = {}
    for r in rows:
        if r["votes"] > 0:
            by_votes.setdefault(r["votes"], []).append(r["candidate"])
    resolved = _apply_tie_break([(v, by_votes[v]) for v in sorted(by_votes, reverse=True)], tie_break)
    ordered = [cands for _, cands in resolved]
    out = {"winner": None, "deputy": None, "runoff_first": [], "runoff_second": [], "deputy_pending": False,
           "leaders": ordered[0] if ordered else []}
    if not ordered:
        return out
    first = ordered[0]
    if len(first) > 1:
        out["runoff_first"] = first
        out["deputy_pending"] = runoff_kind != "deputy"  # Stellvertretung ergibt sich nach der Stichwahl
        return out
    out["winner"] = first[0]
    if runoff_kind == "deputy":
        return out  # bei einer Stichwahl um die Stellvertretung wird nur ein Platz vergeben
    if len(ordered) > 1:
        second = ordered[1]
        if len(second) == 1:
            out["deputy"] = second[0]
        else:
            out["runoff_second"] = second
    return out


def runoff_advice(rows: list[dict], decision: dict, valid: int, runoff_kind: str = "") -> dict:
    """Empfehlung zur Stichwahl (die Wahlleitung entscheidet) und die Kandidat/innen, die in einer Stichwahl antreten würden.

    Empfohlen wird eine Stichwahl bei Stimmengleichheit und bei mehr als zwei Kandidat/innen, wenn niemand mehr als die
    Hälfte der gültigen Stimmen hat. Bei nur zwei Kandidat/innen bringt eine Stichwahl nichts.
    """
    n = len(rows)
    top = rows[0] if rows else None
    majority = bool(valid) and top["votes"] * 2 > valid
    if valid == 0:
        recommend, reason = False, "Es gibt keine gültigen Stimmen."
    elif decision["runoff_first"]:
        recommend, reason = True, "Stimmengleichheit um Platz 1 - ohne Stichwahl gibt es keine Entscheidung."
    elif runoff_kind == "deputy":
        recommend, reason = False, "Das war bereits die Stichwahl um die Stellvertretung."
    elif n <= 2:
        recommend, reason = False, (f"Nur {n} Kandidat/innen - eine Stichwahl bringt hier nichts "
                                    f"({top['candidate'].name}: {top['percent']:.1f} % der gültigen Stimmen).")
    elif majority and decision["runoff_second"]:
        recommend, reason = True, "Stimmengleichheit um Platz 2 (Stellvertretung)."
    elif majority:
        recommend, reason = False, f"{top['candidate'].name} hat die absolute Mehrheit ({top['percent']:.1f} % der gültigen Stimmen)."
    else:
        recommend = True
        reason = (f"{top['candidate'].name} hat nur {top['percent']:.1f} % der gültigen Stimmen - keine absolute Mehrheit "
                  f"(mehr als 50 %) bei {n} Kandidat/innen.")

    voted = [r for r in rows if r["votes"] > 0]
    if decision["runoff_first"]:
        plan_kind, plan = "speaker", list(decision["runoff_first"])
    elif majority and decision["runoff_second"] and runoff_kind != "deputy":
        plan_kind, plan = "deputy", list(decision["runoff_second"])
    elif voted:
        second_votes = next((r["votes"] for r in voted if r["votes"] < voted[0]["votes"]), None)
        group = [r["candidate"] for r in voted if second_votes is not None and r["votes"] == second_votes]
        plan_kind, plan = "speaker", ([voted[0]["candidate"]] + group if group else [])
    else:
        plan_kind, plan = "speaker", []
    if runoff_kind == "deputy" and plan_kind == "speaker":
        plan_kind = "deputy"
    return {"recommend": recommend, "reason": reason, "majority": majority, "plan_kind": plan_kind, "plan": plan}


def compute_results(db: Session, election: Election) -> list[dict]:
    """Zählt alle Wahlgänge einer beendeten Wahl aus (übernimmt zuerst die Urne), inkl. Konsistenzprüfung und Empfehlung zur Stichwahl."""
    flush_ballots(db, election)
    races = list(
        db.scalars(
            select(Race)
            .where(Race.election_id == election.id)
            .options(selectinload(Race.candidates), selectinload(Race.department))
            .order_by(Race.position, Race.id)
        )
    )
    counts: dict[tuple[int, int | None], int] = {
        (rid, cid): n
        for rid, cid, n in db.execute(
            select(Vote.race_id, Vote.candidate_id, func.count(Vote.id))
            .join(Race, Race.id == Vote.race_id)
            .where(Race.election_id == election.id)
            .group_by(Vote.race_id, Vote.candidate_id)
        )
    }
    part = participation(db, election) if election.kind != "sga" else None
    used_by_dept = {d["id"]: d["used"] for d in part["departments"]} if part else {}
    point_sums: dict[tuple[int, int], int] = {
        (rid, cid): int(total or 0)
        for rid, cid, total in db.execute(
            select(Vote.race_id, Vote.candidate_id, func.sum(Vote.points))
            .join(Race, Race.id == Vote.race_id)
            .where(Race.election_id == election.id, Vote.candidate_id.is_not(None))
            .group_by(Vote.race_id, Vote.candidate_id)
        )
    }
    tok_part = token_participation(db, election) if election.kind == "sga" else None

    results = []
    for race in races:
        tie_break = parse_tie_break(race)
        if race.voting_mode == "points":
            rows = [{"candidate": c, "points": point_sums.get((race.id, c.id), 0)} for c in race.candidates]
            rows.sort(key=lambda r: (-r["points"], r["candidate"].name.lower()))
            n = len(race.candidates)
            total_rows = db.scalar(select(func.count()).select_from(Vote).where(Vote.race_id == race.id)) or 0
            ballots_cast = total_rows // n if n else 0
            placements = decide_points(rows, tie_break)
            results.append({
                "race": race,
                "department": None,
                "mode": "points",
                "rows": rows,
                "placements": placements,
                "ballots_cast": ballots_cast,
                "expected": tok_part["used"] if tok_part else 0,
                "consistent": ballots_cast == (tok_part["used"] if tok_part else 0),
                "tie": any(p["tie"] for p in placements),
                "decision": race.runoff_decision,
                "tie_groups": unresolved_tie_groups(rows, "points", tie_break),
                "tie_break_resolved": resolved_tie_groups(rows, "points", tie_break),
            })
            continue
        rows = [{"candidate": c, "votes": counts.get((race.id, c.id), 0)} for c in race.candidates]
        rows.sort(key=lambda r: (-r["votes"], r["candidate"].name.lower()))
        valid = sum(r["votes"] for r in rows)
        invalid = counts.get((race.id, None), 0)
        for r in rows:
            r["percent"] = round(100 * r["votes"] / valid, 1) if valid else 0.0
        decision = decide(rows, race.runoff_kind, tie_break)
        if election.source == "manual":
            expected = valid + invalid  # keine Codes: die eingetragene Stimmenzahl ist per Definition "erwartet"
        else:
            expected = part["used"] if race.department_id is None else used_by_dept.get(race.department_id, 0)
        advice = runoff_advice(rows, decision, valid, race.runoff_kind)
        results.append({
            "race": race,
            "department": race.department.name if race.department else None,
            "mode": "",
            "rows": rows,
            "valid": valid,
            "invalid": invalid,
            "total": valid + invalid,
            "expected": expected,
            "consistent": valid + invalid == expected,
            "tie": len(decision["leaders"]) > 1,
            "decision": race.runoff_decision,
            "tie_groups": unresolved_tie_groups(rows, "votes", tie_break),
            "tie_break_resolved": resolved_tie_groups(rows, "votes", tie_break),
            **advice,
            **decision,
        })
    return results


def delete_election(db: Session, election: Election) -> None:
    """Löscht eine Wahl samt Codes und Stimmen in FK-sicherer Reihenfolge."""
    race_ids = select(Race.id).where(Race.election_id == election.id)
    image_ids = list(db.scalars(select(Candidate.image_id).where(Candidate.race_id.in_(race_ids),
                                                                   Candidate.image_id.is_not(None))))
    db.execute(delete(PendingBallot).where(PendingBallot.race_id.in_(race_ids)))
    db.execute(delete(Vote).where(Vote.race_id.in_(race_ids)))
    db.execute(delete(Candidate).where(Candidate.race_id.in_(race_ids)))
    if image_ids:
        db.execute(delete(Image).where(Image.id.in_(image_ids)))
    db.execute(delete(Code).where(Code.election_id == election.id))
    db.execute(delete(Token).where(Token.election_id == election.id))
    db.execute(delete(Race).where(Race.election_id == election.id))
    db.execute(delete(Department).where(Department.election_id == election.id))
    db.execute(delete(Election).where(Election.id == election.id))
    db.commit()
