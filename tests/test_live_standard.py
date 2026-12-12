"""Live-/Wahlbüro-Modus auch für Standardwahlen (nicht nur SGA): Beamer zeigt Codes statt Tokens."""
import re
import threading
from datetime import timedelta

from sqlalchemy import select

from app.db import SessionLocal
from app.models import Code, Election
from app.services import claim_code, generate_codes
from app.timeutil import fmt_local, input_local, utcnow
from tests.conftest import admin_login, csrf, make_codes


def _running_desk_election(db, departments=1):
    """Laufende Standardwahl im Wahlbüro-Modus mit einer Abteilung und zwei Kandidat/innen."""
    from app.models import Candidate, Department, Race
    e = Election(name="Wahlbüro Standard", start_at=utcnow() - timedelta(minutes=5),
                end_at=utcnow() + timedelta(hours=2), token_mode="desk")
    db.add(e)
    db.flush()
    dept = Department(election_id=e.id, name="ET")
    db.add(dept)
    db.flush()
    e.departments = [dept]
    race = Race(election_id=e.id, title="Schulsprecher/in", position=0)
    e.races.append(race)
    db.flush()
    race.candidates = [Candidate(name="Anna"), Candidate(name="Ben")]
    db.commit()
    return e, dept, race


# ---------------------------------------------------------------- Anlegen mit token_mode

def test_create_live_mode_uses_lobby_placeholder_like_sga(client, db):
    token = admin_login(client)
    r = client.post("/admin/elections", data={
        "csrf_token": token, "name": "Konferenz-Wahl", "token_mode": "live",
        "departments": "", "standard_races": "1",
    })
    assert r.status_code == 303
    e = db.scalar(select(Election).where(Election.name == "Konferenz-Wahl"))
    assert e.token_mode == "live"
    assert e.start_at > utcnow() + timedelta(days=365)  # Lobby-Platzhalter, kein echter Zeitplan


def test_create_desk_mode_uses_real_schedule(client, db):
    token = admin_login(client)
    start = utcnow() + timedelta(hours=1)
    r = client.post("/admin/elections", data={
        "csrf_token": token, "name": "Wahlbüro-Wahl", "token_mode": "desk",
        "start_at": input_local(start), "end_at": input_local(start + timedelta(hours=2)),
        "departments": "", "standard_races": "1",
    })
    assert r.status_code == 303
    e = db.scalar(select(Election).where(Election.name == "Wahlbüro-Wahl"))
    assert e.token_mode == "desk"
    assert e.start_at < utcnow() + timedelta(days=1)


def test_create_without_token_mode_is_unchanged_plain_codes(client, db, election):
    assert election.token_mode == ""


# ---------------------------------------------------------------- Codes-Seite und Beamer

def test_codes_page_offers_beamer_link_and_redirects_after_generation(client, db):
    e, dept, race = _running_desk_election(db)
    token = admin_login(client)
    r = client.get(f"/admin/elections/{e.id}/codes")
    assert "Zur Beamer-/Tablet-Anzeige" in r.text
    r = client.post(f"/admin/elections/{e.id}/codes",
                    data={"csrf_token": token, "department_id": str(dept.id), "count": "5"})
    assert r.status_code == 303 and r.headers["location"].endswith(f"/elections/{e.id}/beamer")


def test_envelope_mode_codes_page_unchanged(client, db, election):
    """Ohne token_mode (Default "") bleibt alles wie zuvor: PDF-Download, kein Beamer-Link."""
    admin_login(client)
    r = client.get(f"/admin/elections/{election.id}/codes")
    assert "Zur Beamer" not in r.text
    assert 'target="_blank"' in r.text


def test_beamer_shows_generic_instructions_for_standard_election(client, db):
    e, dept, race = _running_desk_election(db)
    make_codes_result = generate_codes(db, e, dept, 3)
    admin_login(client)
    r = client.get(f"/admin/elections/{e.id}/beamer")
    assert r.status_code == 200
    assert "Das ist dein Code" in r.text
    assert "Mit der Handykamera scannen oder den Code unten eintippen." in r.text
    assert "Code scannen" not in r.text  # SGA-spezifischer In-Browser-Scanner-Hinweis nicht hier


def test_beamer_qr_svg_is_generated_for_standard_election(client, db):
    e, dept, race = _running_desk_election(db)
    generate_codes(db, e, dept, 2)
    admin_login(client)
    r = client.get(f"/admin/elections/{e.id}/beamer-qr.svg")
    assert r.status_code == 200 and r.headers["content-type"] == "image/svg+xml"


def test_nav_shows_beamer_tab_only_for_live_or_desk_standard_elections(client, db, election):
    admin_login(client)
    r = client.get(f"/admin/elections/{election.id}/codes")
    assert '/beamer"' not in r.text

    e, dept, race = _running_desk_election(db)
    r = client.get(f"/admin/elections/{e.id}/codes")
    assert f'href="/admin/elections/{e.id}/beamer"' in r.text


# ---------------------------------------------------------------- /c/{code}: Einlösen, Wartezimmer, Stimmabgabe

def test_envelope_code_link_only_prefills_as_before(client, db, election):
    """Regression: ohne Live-/Wahlbüro-Modus darf /c/{code} weiterhin NICHTS verbrauchen."""
    code = make_codes(db, election, 0, 1)[0]
    r = client.get(f"/c/{code}")
    assert r.status_code == 200
    assert f'value="{code}"' in r.text
    db.expire_all()
    assert db.scalar(select(Code).where(Code.code == code)).claimed is False


def test_desk_code_link_opens_ballot_without_claiming_until_the_page_acks(client, db):
    """Das GET allein darf den Code NICHT verbrauchen (siehe `/vote/ack`-Begründung in `routes/vote.py`) - erst
    die vom JavaScript der geladenen Seite gefeuerte Bestätigung (hier von Hand nachgebildet) markiert ihn als
    ausgegeben. Eine reine Link-Vorschau (GET ohne Ack) darf also niemanden mehr fälschlich aussperren."""
    e, dept, race = _running_desk_election(db)
    code = generate_codes(db, e, dept, 1) and db.scalar(select(Code).where(Code.election_id == e.id)).code
    r = client.get(f"/c/{code}")
    assert r.status_code == 200
    assert 'name="race_' in r.text
    db.expire_all()
    c = db.scalar(select(Code).where(Code.code == code))
    assert c.claimed is False and c.used is False

    r = client.post("/vote/ack", data={"code": code})
    assert r.status_code == 200 and r.json() == {"ok": True}
    db.expire_all()
    assert db.scalar(select(Code).where(Code.code == code)).claimed is True


def test_desk_code_link_shows_wait_room_with_start_time_when_planned(client, db):
    from app.models import Candidate, Department, Race
    start = utcnow() + timedelta(minutes=30)
    e = Election(name="Wahlbüro Wartet", start_at=start, end_at=start + timedelta(hours=2), token_mode="desk")
    db.add(e)
    db.flush()
    dept = Department(election_id=e.id, name="ET")
    db.add(dept)
    db.flush()
    e.departments = [dept]
    race = Race(election_id=e.id, title="Schulsprecher/in", position=0)
    e.races.append(race)
    db.flush()
    race.candidates = [Candidate(name="Anna"), Candidate(name="Ben")]
    db.commit()
    generate_codes(db, e, dept, 1)
    code = db.scalar(select(Code).where(Code.election_id == e.id)).code

    r = client.get(f"/c/{code}")
    assert r.status_code == 200 and "Bitte warten" in r.text
    assert fmt_local(start) in r.text
    db.expire_all()
    assert db.scalar(select(Code).where(Code.code == code)).claimed is False  # erst nach /vote/ack

    r = client.post("/vote/ack", data={"code": code})
    assert r.status_code == 200 and r.json() == {"ok": True}
    db.expire_all()
    assert db.scalar(select(Code).where(Code.code == code)).claimed is True

    r = client.get(f"/vote/wait-status?code={code}")
    assert r.status_code == 200 and r.json()["status"] == "planned"

    e.start_at = utcnow() - timedelta(minutes=1)
    db.commit()
    r = client.get(f"/vote/wait-status?code={code}")
    assert r.json()["status"] == "running"


def test_wait_status_rejects_unknown_code(client):
    r = client.get("/vote/wait-status?code=ZZZZZZ")
    assert r.status_code == 400 and r.json() == {"error": "notfound"}


def test_second_scan_of_the_same_claimed_code_is_rejected_immediately(client, db):
    """Zwei Geräte erwischen denselben, noch vom Beamer angezeigten QR-Code, bevor dieser auf den nächsten
    Code wechselt - analog zur SGA-Punktewahl (siehe test_sga.py), nur mit `Code.claimed` statt `Token.used`.
    Das erste Gerät muss dafür schon so weit gekommen sein, dass seine Seite den Ack gefeuert hat (siehe
    `/vote/ack`) - ein reines zweites GET ohne vorherigen Ack wäre nur eine harmlose Vorschau, kein Konflikt
    (siehe `test_a_preview_fetch_without_ack_does_not_block_a_later_real_open`)."""
    e, dept, race = _running_desk_election(db)
    generate_codes(db, e, dept, 1)
    code = db.scalar(select(Code).where(Code.election_id == e.id)).code

    r1 = client.get(f"/c/{code}")
    assert r1.status_code == 200 and 'name="race_' in r1.text
    client.post("/vote/ack", data={"code": code})

    r2 = client.get(f"/c/{code}")
    assert r2.status_code == 400
    assert "schon von jemand anderem eingescannt" in r2.text


def test_a_preview_fetch_without_ack_does_not_block_a_later_real_open(client, db):
    """Regression (echter Bugreport): eine QR-Scanner-App lädt den Link im Hintergrund vor (Link-Vorschau),
    ohne JavaScript auszuführen - ruft also `/vote/ack` nie auf. Das reine GET darf den Code deshalb nicht
    verbrauchen; die tatsächliche Person muss ihn danach noch ganz normal öffnen können."""
    e, dept, race = _running_desk_election(db)
    generate_codes(db, e, dept, 1)
    code = db.scalar(select(Code).where(Code.election_id == e.id)).code

    preview = client.get(f"/c/{code}")  # die stille Vorschau der Scanner-App
    assert preview.status_code == 200

    real = client.get(f"/c/{code}")  # das tatsächliche Öffnen durch die Person
    assert real.status_code == 200 and 'name="race_' in real.text


def test_resume_bypasses_the_already_claimed_check(client, db):
    e, dept, race = _running_desk_election(db)
    generate_codes(db, e, dept, 1)
    code = db.scalar(select(Code).where(Code.election_id == e.id)).code
    client.get(f"/c/{code}")
    client.post("/vote/ack", data={"code": code})
    r = client.get(f"/c/{code}?resume=1")
    assert r.status_code == 200 and 'name="race_' in r.text


def test_ack_rejects_an_unknown_code(client):
    r = client.post("/vote/ack", data={"code": "ZZZZZZ"})
    assert r.status_code == 400 and r.json() == {"ok": False}


def test_a_stale_claim_is_automatically_released_after_the_timeout(client, db):
    """Bugreport: ein paar Lehrkräfte haben sich beim Scannen vertan und nie abgestimmt - ihr eingescannter,
    aber nie verwendeter Code blockierte dauerhaft einen Zugang, obwohl genug Codes für alle da waren. Nach
    `claim_timeout_minutes` (Vorgabe 10) gibt sich ein solcher Code automatisch wieder frei."""
    e, dept, race = _running_desk_election(db)
    generate_codes(db, e, dept, 1)
    code = db.scalar(select(Code).where(Code.election_id == e.id)).code
    client.get(f"/c/{code}")
    client.post("/vote/ack", data={"code": code})
    db.expire_all()
    c = db.scalar(select(Code).where(Code.code == code))
    assert c.claimed is True
    c.claimed_at = utcnow() - timedelta(minutes=11)
    db.commit()

    r = client.get(f"/c/{code}")  # neuer Scan nach Ablauf der Frist - kein "schon eingescannt"-Konflikt mehr
    assert r.status_code == 200 and 'name="race_' in r.text
    db.expire_all()
    assert db.scalar(select(Code).where(Code.code == code)).claimed is False


def test_claim_timeout_disabled_keeps_a_stale_claim_blocked(client, db):
    """`claim_timeout_minutes == 0` schaltet die automatische Freigabe ab - auch ein sehr altes `claimed` bleibt
    dann ein echter Konflikt."""
    from app import settings as app_settings
    app_settings.save(db, app_settings.get()["school_name"], claim_timeout_minutes=0)
    e, dept, race = _running_desk_election(db)
    generate_codes(db, e, dept, 1)
    code = db.scalar(select(Code).where(Code.election_id == e.id)).code
    client.get(f"/c/{code}")
    client.post("/vote/ack", data={"code": code})
    db.expire_all()
    c = db.scalar(select(Code).where(Code.code == code))
    c.claimed_at = utcnow() - timedelta(days=1)
    db.commit()

    r = client.get(f"/c/{code}")
    assert r.status_code == 400 and "schon von jemand anderem eingescannt" in r.text


def test_ack_is_a_no_op_for_envelope_mode_codes(client, db, election):
    """Kuvert-Codes haben keinen Beamer, der auf `claimed` reagiert - `/vote/ack` darf sie trotzdem nicht
    verbrauchen (sonst könnte das reine Laden der Stimmzettel-Seite unbeabsichtigt etwas markieren)."""
    code = make_codes(db, election, 0, 1)[0]
    r = client.post("/vote/ack", data={"code": code})
    assert r.status_code == 400 and r.json() == {"ok": False}
    db.expire_all()
    assert db.scalar(select(Code).where(Code.code == code)).claimed is False


def test_concurrent_first_scan_of_the_same_code_only_claims_it_once(db):
    """Regression (echter Bugreport): zwei Schüler/innen scannen gleichzeitig denselben, noch nicht
    ausgegebenen Code - jedes Gerät lädt den Code dabei noch mit `claimed=False` (keiner der beiden Requests
    hat zu diesem Zeitpunkt schon committet), eine reine `if code.claimed`-Prüfung im Aufrufer
    (`routes/vote.py` `index_with_code`) sieht also bei beiden False und beide kämen auf den Stimmzettel.
    `claim_code()` muss trotzdem nur EINEN der beiden gewinnen lassen (atomare UPDATE-Bedingung, Rückgabewert)."""
    e, dept, race = _running_desk_election(db)
    generate_codes(db, e, dept, 1)
    code_str = db.scalar(select(Code).where(Code.election_id == e.id)).code
    results = []

    def run():
        with SessionLocal() as s:
            c = s.scalar(select(Code).where(Code.code == code_str))
            if c.claimed:
                # Entspricht der Vorab-Prüfung in index_with_code() - wäre schon vorher mit dem
                # "schon eingescannt"-Konflikt abgelehnt worden, ruft claim_code() gar nicht erst auf.
                results.append(False)
                return
            results.append(claim_code(s, c))

    threads = [threading.Thread(target=run) for _ in range(6)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert results.count(True) == 1


def test_desk_code_can_still_vote_after_claim(client, db):
    e, dept, race = _running_desk_election(db)
    generate_codes(db, e, dept, 1)
    code = db.scalar(select(Code).where(Code.election_id == e.id)).code
    client.get(f"/c/{code}")
    cand_id = race.candidates[0].id
    r = client.post("/vote/submit", data={"code": code, f"race_{race.id}": str(cand_id)})
    assert r.status_code == 200 and "Danke" in r.text
    db.expire_all()
    assert db.scalar(select(Code).where(Code.code == code)).used is True
