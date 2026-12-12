"""Datenmodell.

WAHLGEHEIMNIS: Die Tabelle `votes` hat bewusst KEINEN Verweis auf `codes`, keinen Zeitstempel
und eine zufällige ID. Ein Code weiß nur, DASS er verwendet wurde - nicht, was gewählt wurde.
"""
from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, LargeBinary, String
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from .timeutil import utcnow


class Base(DeclarativeBase):
    """Gemeinsame Basisklasse aller Tabellen (SQLAlchemy)."""
    pass


class Election(Base):
    """Eine Wahl mit Zeitfenster, Status (aus Start/Ende/closed_at berechnet) und Code-Modus."""
    __tablename__ = "elections"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    start_at: Mapped[datetime] = mapped_column(DateTime)
    end_at: Mapped[datetime] = mapped_column(DateTime)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime, default=None)
    results_public: Mapped[bool] = mapped_column(Boolean, default=False)
    # "department": Codes pro Abteilung (datensparsam). "class": Codes pro Klasse (Beteiligung je Klasse sichtbar)
    code_mode: Mapped[str] = mapped_column(String(20), default="department", server_default="department")
    # "live": normale Wahl mit Codes. "manual": bereits analog durchgeführte Wahl, Ergebnisse werden nachgetragen (keine Codes)
    source: Mapped[str] = mapped_column(String(10), default="live", server_default="live")
    # "standard": Schulsprecher/Abteilungssprecher mit Codes. "sga": SGA-Punktewahl mit Einmal-Tokens (keine Abteilungen)
    kind: Mapped[str] = mapped_column(String(20), default="standard", server_default="standard")
    # "" (nur Standardwahlen, Vorgabe) oder: "live" (Konferenz, Beamer), "envelope" (Kuvert-Zettel) oder
    # "desk" (Wahlbüro-Tablet) - bei Standardwahlen UND bei der SGA-Punktewahl nutzbar
    token_mode: Mapped[str] = mapped_column(String(20), default="", server_default="")
    # Ob das freie "Klasse"-Feld bei Kandidat/innen angezeigt wird - aus bei SGA-Wahlen (Lehrkräfte haben keine
    # Klasse), sonst per Schalter auf der Kandidat/innen-Seite abschaltbar (z. B. für andere Personengruppen ohne Klasse)
    show_class: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    departments: Mapped[list["Department"]] = relationship(
        back_populates="election", cascade="all, delete-orphan", order_by="Department.name"
    )
    races: Mapped[list["Race"]] = relationship(
        back_populates="election", cascade="all, delete-orphan", order_by="Race.position, Race.id"
    )
    codes: Mapped[list["Code"]] = relationship(cascade="all, delete-orphan", passive_deletes=False)
    tokens: Mapped[list["Token"]] = relationship(cascade="all, delete-orphan", passive_deletes=False)


class Department(Base):
    """Eine Abteilung einer Wahl (z. B. Elektrotechnik); Codes und Abteilungs-Wahlgänge gehören dazu."""
    __tablename__ = "departments"

    id: Mapped[int] = mapped_column(primary_key=True)
    election_id: Mapped[int] = mapped_column(ForeignKey("elections.id"), index=True)
    name: Mapped[str] = mapped_column(String(100))
    # Automatisch angelegter Platzhalter für Wahlen OHNE echte Abteilungen (z. B. Personengruppen ohne
    # Abteilungszuordnung, nur nach Klasse/Gruppe verteilte Codes) - dient nur als Ziel für Codes, bekommt nie
    # einen eigenen Abteilungssprecher-Wahlgang. Vermeidet eine Schema-Änderung an `Code.department_id` (bleibt NOT NULL).
    is_general: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")

    election: Mapped[Election] = relationship(back_populates="departments")


class Race(Base):
    """Ein Wahlgang auf dem Stimmzettel, z. B. 'Schulsprecher/in' (department_id leer = alle)."""

    __tablename__ = "races"

    id: Mapped[int] = mapped_column(primary_key=True)
    election_id: Mapped[int] = mapped_column(ForeignKey("elections.id"), index=True)
    department_id: Mapped[int | None] = mapped_column(ForeignKey("departments.id"), default=None)
    title: Mapped[str] = mapped_column(String(200))
    position: Mapped[int] = mapped_column(Integer, default=0)
    # Stichwahl: "" = normaler Wahlgang, "speaker" = Stichwahl um Platz 1, "deputy" = Stichwahl um die Stellvertretung
    runoff_kind: Mapped[str] = mapped_column(String(20), default="", server_default="")
    # Entscheidung der Wahlleitung nach Wahlende: "" = offen, "yes" = Stichwahl durchführen, "no" = keine Stichwahl
    runoff_decision: Mapped[str] = mapped_column(String(10), default="", server_default="")
    # "" = normale Einzelstimme. "points" = SGA-Punktewahl: jede Person vergibt an alle Kandidat/innen eine Punktzahl
    voting_mode: Mapped[str] = mapped_column(String(20), default="", server_default="")
    # Nur bei voting_mode == "points": Platz 1 bekommt so viele Punkte, jeder weitere Platz einen weniger (min. 1)
    points_start: Mapped[int] = mapped_column(Integer, default=6, server_default="6")
    # Regel bei Punktegleichstand - noch offen ("" = keine automatische Entscheidung, Erweiterungspunkt für später)
    tiebreak_rule: Mapped[str] = mapped_column(String(30), default="", server_default="")
    # Von der Wahlleitung per Los/Münze entschiedene Gleichstände: JSON {"<Stimmen-oder-Punktewert>": [Kandidat-IDs
    # in entschiedener Reihenfolge, Sieger/in zuerst]}. Nie automatisch befüllt, siehe services.decide()/decide_points().
    tie_break_order: Mapped[str] = mapped_column(String(1000), default="", server_default="")

    election: Mapped[Election] = relationship(back_populates="races")
    department: Mapped[Department | None] = relationship()
    candidates: Mapped[list["Candidate"]] = relationship(
        back_populates="race", cascade="all, delete-orphan", order_by="Candidate.name"
    )
    votes: Mapped[list["Vote"]] = relationship(cascade="all, delete-orphan")


class Candidate(Base):
    """Ein Kandidat bzw. eine Kandidatin eines Wahlgangs, optional mit Foto (Image)."""
    __tablename__ = "candidates"

    id: Mapped[int] = mapped_column(primary_key=True)
    race_id: Mapped[int] = mapped_column(ForeignKey("races.id"), index=True)
    name: Mapped[str] = mapped_column(String(200))
    info: Mapped[str] = mapped_column(String(200), default="")
    image_id: Mapped[int | None] = mapped_column(ForeignKey("images.id"), default=None)

    race: Mapped[Race] = relationship(back_populates="candidates")


class Code(Base):
    """Ein einmaliger Wahlcode. Er weiß nur, DASS er benutzt wurde (`used`), nie was damit gewählt wurde."""
    __tablename__ = "codes"

    id: Mapped[int] = mapped_column(primary_key=True)
    election_id: Mapped[int] = mapped_column(ForeignKey("elections.id"), index=True)
    department_id: Mapped[int] = mapped_column(ForeignKey("departments.id"))
    code: Mapped[str] = mapped_column(String(12), unique=True, index=True)
    used: Mapped[bool] = mapped_column(Boolean, default=False)
    batch: Mapped[str] = mapped_column(String(32), default="", index=True)
    group_name: Mapped[str] = mapped_column(String(100), default="", server_default="")  # Klasse (nur Modus "class")
    # Nur bei Election.token_mode in ("live", "desk"): Beamer-Anzeige (welcher Code als Nächstes gezeigt wird),
    # KEINE Stimmsperre (das bleibt `used`, wie beim Kuvert-Modus) - wie Token.used bei der SGA-Punktewahl.
    claimed: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    # Zeitpunkt des Scans (NICHT der Stimmabgabe, siehe `votes`/`pending_ballots` - bleibt wahlgeheimnis-neutral):
    # nur dafür, einen "ausgegebenen", aber nie abgestimmten Code nach `claim_timeout_minutes` automatisch wieder
    # freizugeben (`services.release_stale_claims`) - sonst blockieren versehentliche Mehrfach-Scans Zugänge dauerhaft.
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime, default=None)

    department: Mapped[Department] = relationship()


class Vote(Base):
    """Eine ausgezählte Stimme (nur nach Wahlende befüllt). Bewusst OHNE Verweis auf einen Code (Wahlgeheimnis)."""
    __tablename__ = "votes"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)  # zufällige UUID, keine Reihenfolge
    race_id: Mapped[int] = mapped_column(ForeignKey("races.id"), index=True)
    candidate_id: Mapped[int | None] = mapped_column(ForeignKey("candidates.id"), default=None)
    # candidate_id = NULL bedeutet: ungültige Stimme (nur bei normalen Wahlgängen möglich)
    # Nur bei Race.voting_mode == "points": Punkte dieser Zeile (ein Stimmzettel ergibt mehrere Vote-Zeilen,
    # eine je Kandidat/in). NULL bei normalen Einzelstimmen-Wahlgängen.
    points: Mapped[int | None] = mapped_column(Integer, default=None)


class PendingBallot(Base):
    """Zwischenspeicher der Urne: Stimmen warten hier bis zum Ende der Wahl und werden dann gemischt nach `votes` verschoben.

    WAHLGEHEIMNIS: PostgreSQL speichert in jeder Zeile die ID der schreibenden Transaktion (xmin). Würden die Stimmen
    direkt mit dem Verbrauch des Codes geschrieben, ließe sich per SQL jede Stimme ihrem Code zuordnen. Deshalb gilt:
    `votes` wird ausschließlich von `flush_ballots` in EINER Transaktion und in zufälliger Reihenfolge befüllt.
    """

    __tablename__ = "pending_ballots"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    race_id: Mapped[int] = mapped_column(ForeignKey("races.id"), index=True)
    candidate_id: Mapped[int | None] = mapped_column(ForeignKey("candidates.id"), default=None)
    points: Mapped[int | None] = mapped_column(Integer, default=None)


class Token(Base):
    """Einmal-Token für die SGA-Punktewahl (Lehrer/innen, keine Abteilungszuordnung).

    WAHLGEHEIMNIS: Wie bei `Code` kein Zeitstempel, keine Verknüpfung zu einer Stimme - ein Token weiß nur,
    DASS er verwendet wurde, nicht was gewählt wurde.
    """

    __tablename__ = "tokens"

    id: Mapped[int] = mapped_column(primary_key=True)
    election_id: Mapped[int] = mapped_column(ForeignKey("elections.id"), index=True)
    token: Mapped[str] = mapped_column(String(40), unique=True, index=True)
    # "ausgegeben" (gescannt/aufgerufen) - steuert nur die Beamer-Anzeige (nächster Code), KEINE Stimmsperre
    used: Mapped[bool] = mapped_column(Boolean, default=False)
    # Zeitpunkt des Scans (NICHT der Stimmabgabe - siehe `Code.claimed_at`, dieselbe Begründung): nur für die
    # automatische Freigabe nach `claim_timeout_minutes` (`services.release_stale_claims`).
    used_at: Mapped[datetime | None] = mapped_column(DateTime, default=None)
    # Endgültige Sperre gegen eine zweite Stimmabgabe (siehe cast_ranked_vote)
    voted: Mapped[bool] = mapped_column(Boolean, default=False)
    batch: Mapped[str] = mapped_column(String(32), default="", index=True)


class User(Base):
    """Backoffice-Zugang. Rollen: `admin` (alles) und `wahlleiter` (Wahlen durchführen)."""

    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(50), unique=True)
    role: Mapped[str] = mapped_column(String(20), default="wahlleiter")
    password_hash: Mapped[str] = mapped_column(String(300))
    # Vollständiger Name (optional), z. B. für das Papierform-Protokoll - der Login-Benutzername bleibt oft kürzer
    full_name: Mapped[str] = mapped_column(String(100), default="", server_default="")
    # Nach einem Zurücksetzen durch den Admin muss die Person beim nächsten Login ein eigenes Passwort wählen.
    must_change: Mapped[bool] = mapped_column(Boolean, default=False)
    # Wird bei jeder Passwortänderung erhöht und macht alle bestehenden Sitzungen ungültig.
    session_version: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class AuditLog(Base):
    """Wer hat wann was im Backoffice getan (nur Verwaltungsaktionen, nie Wahlinhalte)."""

    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(primary_key=True)
    at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    username: Mapped[str] = mapped_column(String(50), default="")
    ip: Mapped[str] = mapped_column(String(64), default="")
    action: Mapped[str] = mapped_column(String(60))
    detail: Mapped[str] = mapped_column(String(300), default="")


class Image(Base):
    """Hochgeladene, bereits verkleinerte Bilder (Kandidatenfotos, Schullogo)."""

    __tablename__ = "images"

    id: Mapped[int] = mapped_column(primary_key=True)
    content_type: Mapped[str] = mapped_column(String(50))
    data: Mapped[bytes] = mapped_column(LargeBinary)


class Setting(Base):
    """Einstellung als Schlüssel/Wert (Schulname, Logo, QR-Adresse, Einrichtungscode)."""
    __tablename__ = "settings"

    key: Mapped[str] = mapped_column(String(50), primary_key=True)
    value: Mapped[str] = mapped_column(String(500), default="")


class RosterPerson(Base):
    """Personenliste (z. B. Lehrer/innen) für die manuelle Abhak-Liste im Wahlbüro - UNABHÄNGIG von einer
    einzelnen Wahl (dieselbe Liste gilt z. B. für eine Tages- und eine Abendwahl gleichzeitig) und OHNE jede
    Verknüpfung zur anonymen Stimmabgabe: `voted` ist nur eine Anwesenheits-Markierung, damit die Wahlleitung
    von Hand abhakt, wer schon da war, und niemand zweimal mit derselben Einladung erscheint - kein Ersatz für
    die geheime Stimmabgabe per Code/Token, siehe CLAUDE.md „Personenliste“.
    """

    __tablename__ = "roster_persons"

    id: Mapped[int] = mapped_column(primary_key=True)
    # Kürzel: eindeutiger Schlüssel für einen erneuten Import (siehe app/roster.py) - bleibt beim Update erhalten
    short: Mapped[str] = mapped_column(String(20), unique=True, index=True)
    last_name: Mapped[str] = mapped_column(String(100))
    first_name: Mapped[str] = mapped_column(String(100))
    title: Mapped[str] = mapped_column(String(50), default="")      # Diensttitel
    degree: Mapped[str] = mapped_column(String(50), default="")      # akademischer Grad
    homeroom: Mapped[str] = mapped_column(String(50), default="")     # Ordinariat
    eligible_day: Mapped[bool] = mapped_column(Boolean, default=False)
    eligible_evening: Mapped[bool] = mapped_column(Boolean, default=False)
    voted: Mapped[bool] = mapped_column(Boolean, default=False)
    voted_at: Mapped[datetime | None] = mapped_column(DateTime, default=None)
