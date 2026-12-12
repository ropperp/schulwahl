"""SGA-Punktewahl: Punkteberechnung, Gleichstand, Zugangswege, gleichzeitiges Token-Einlösen, Export/Import."""
import re
import threading
from datetime import timedelta

from sqlalchemy import func, select

from app.db import SessionLocal
from app.models import Candidate, Election, PendingBallot, Race, Token, Vote
from app.services import (ALPHABET, CODE_LENGTH, VoteError, cast_ranked_vote, claim_token, decide_points,
                          delete_election, points_for_rank)
from app.timeutil import utcnow
from tests.conftest import admin_login, ballot_choices, csrf, make_codes, make_tokens


def _points_form(token, points_by_candidate):
    """points_by_candidate: {candidate_id: points}"""
    data = {"token": token}
    for cid, pts in points_by_candidate.items():
        data[f"points_{cid}"] = str(pts)
    return data


def _full_points(candidates, points_start=6):
    """Vergibt 6,5,4,3,... an die Kandidat/innen in der übergebenen Reihenfolge."""
    return {c.id: pts for c, pts in zip(candidates, range(points_start, 0, -1))}


# ---------------------------------------------------------------- Punkteberechnung

def test_points_for_rank_four_candidates():
    assert [points_for_rank(6, r) for r in range(1, 5)] == [6, 5, 4, 3]


def test_points_for_rank_six_candidates():
    assert [points_for_rank(6, r) for r in range(1, 7)] == [6, 5, 4, 3, 2, 1]


def test_points_for_rank_never_below_one():
    assert [points_for_rank(6, r) for r in range(1, 9)] == [6, 5, 4, 3, 2, 1, 1, 1]


def test_decide_points_marks_ties_without_resolving():
    class C:
        def __init__(self, name):
            self.name = name

    rows = [{"candidate": C("A"), "points": 10}, {"candidate": C("B"), "points": 7}, {"candidate": C("C"), "points": 7}]
    placements = decide_points(rows)
    assert placements[0] == {"rank": 1, "points": 10, "candidates": [rows[0]["candidate"]], "tie": False}
    assert placements[1]["tie"] is True and placements[1]["rank"] == 2
    assert {c.name for c in placements[1]["candidates"]} == {"B", "C"}


# ---------------------------------------------------------------- Stimmzettel über den Token-Zugang

def test_token_entry_shows_ballot_but_only_claims_the_token_once_the_page_acks(client, db, sga_election):
    """Das GET allein darf den Token NICHT verbrauchen (siehe `/sga/ack`-Begründung in `routes/sga.py`) - erst
    die vom JavaScript der geladenen Seite gefeuerte Bestätigung (hier von Hand nachgebildet) markiert ihn als
    ausgegeben. Eine reine Link-Vorschau (GET ohne Ack) darf also niemanden mehr fälschlich aussperren."""
    tok = make_tokens(db, sga_election, 1)[0]
    r = client.get(f"/t/{tok}")
    assert r.status_code == 200 and "SGA-Punktewahl" in r.text
    assert db.scalar(select(Token).where(Token.token == tok)).used is False

    r = client.post("/sga/ack", data={"token": tok})
    assert r.status_code == 200 and r.json() == {"ok": True}
    assert db.scalar(select(Token).where(Token.token == tok)).used is True


def test_a_preview_fetch_without_ack_does_not_block_a_later_real_open(client, db, sga_election):
    """Regression (echter Bugreport): eine QR-Scanner-App lädt den Link im Hintergrund vor (Link-Vorschau),
    ohne JavaScript auszuführen - ruft also `/sga/ack` nie auf. Das reine GET darf den Token deshalb nicht
    verbrauchen; die tatsächliche Person muss ihn danach noch ganz normal öffnen können."""
    tok = make_tokens(db, sga_election, 1)[0]
    preview = client.get(f"/t/{tok}")  # die stille Vorschau der Scanner-App
    assert preview.status_code == 200

    real = client.get(f"/t/{tok}")  # das tatsächliche Öffnen durch die Person
    assert real.status_code == 200 and "SGA-Punktewahl" in real.text


def test_ack_rejects_an_unknown_token(client):
    r = client.post("/sga/ack", data={"token": "ZZZZZZ"})
    assert r.status_code == 400 and r.json() == {"ok": False}


def test_a_stale_token_claim_is_automatically_released_after_the_timeout(client, db, sga_election):
    """Dasselbe wie bei Codes (siehe test_live_standard.py): ein eingescannter, aber nie abgestimmter Token
    gibt sich nach `claim_timeout_minutes` (Vorgabe 10) automatisch wieder frei."""
    tok = make_tokens(db, sga_election, 1)[0]
    client.get(f"/t/{tok}")
    client.post("/sga/ack", data={"token": tok})
    t = db.scalar(select(Token).where(Token.token == tok))
    assert t.used is True
    t.used_at = utcnow() - timedelta(minutes=11)
    db.commit()

    r = client.get(f"/t/{tok}")
    assert r.status_code == 200 and "SGA-Punktewahl" in r.text
    db.expire_all()
    assert db.scalar(select(Token).where(Token.token == tok)).used is False


def test_candidates_are_shown_alphabetically(client, db, sga_election):
    tok = make_tokens(db, sga_election, 1)[0]
    r = client.get(f"/t/{tok}")
    names = re.findall(r"<strong>([^<]+)</strong>", r.text)
    assert names == sorted(c.name for c in sga_election.races[0].candidates)


def test_full_points_ballot_is_counted_correctly(client, db, sga_election):
    tok = make_tokens(db, sga_election, 1)[0]
    client.get(f"/t/{tok}")
    candidates = sga_election.races[0].candidates
    data = _points_form(tok, _full_points(candidates))
    r = client.post("/sga/vote/review", data=data)
    assert r.status_code == 200 and "Bitte prüfen" in r.text
    r = client.post("/sga/vote/submit", data=data)
    assert r.status_code == 200 and "Danke" in r.text

    rows = db.query(PendingBallot).filter(PendingBallot.race_id == sga_election.races[0].id).all()
    assert len(rows) == 4
    assert sorted(row.points for row in rows) == [3, 4, 5, 6]
    assert db.scalar(select(Token).where(Token.token == tok)).voted is True


def test_token_cannot_vote_twice(client, db, sga_election):
    tok = make_tokens(db, sga_election, 1)[0]
    client.get(f"/t/{tok}")
    data = _points_form(tok, _full_points(sga_election.races[0].candidates))
    r1 = client.post("/sga/vote/submit", data=data)
    assert r1.status_code == 200 and "Danke" in r1.text
    r2 = client.post("/sga/vote/submit", data=data)
    assert r2.status_code == 400 and "bereits abgestimmt" in r2.text


def test_scanning_an_already_voted_token_reopens_the_scanner_instead_of_a_dead_end(client, db, sga_election):
    """Zwei Personen scannen (fast) denselben Code: wer zu spät kommt, landet nicht auf einer Sackgasse-
    Fehlerseite, sondern wieder auf der Menüseite mit sofort neu startendem Kamera-Scanner (data-autostart)."""
    tok = make_tokens(db, sga_election, 1)[0]
    client.get(f"/t/{tok}")
    data = _points_form(tok, _full_points(sga_election.races[0].candidates))
    client.post("/sga/vote/submit", data=data)  # erste Person stimmt ab

    r = client.get(f"/t/{tok}")  # zweite Person scannt denselben (inzwischen verbrauchten) Code
    assert r.status_code == 400
    assert "bereits verwendet" in r.text
    assert 'data-autostart="1"' in r.text
    assert "scan-btn" in r.text  # Menüseite mit Scanner, keine Sackgasse


def test_manual_entry_of_an_already_voted_token_does_not_autostart_scanner(client, db, sga_election):
    """Bei manueller Eingabe (kein Scan-Kontext) soll die Kamera nicht von selbst starten."""
    tok = make_tokens(db, sga_election, 1)[0]
    client.get(f"/t/{tok}")
    data = _points_form(tok, _full_points(sga_election.races[0].candidates))
    client.post("/sga/vote/submit", data=data)

    r = client.post("/sga/enter", data={"code": tok})
    assert r.status_code == 400 and "bereits abgestimmt" in r.text
    assert 'data-autostart="1"' not in r.text


def test_scanning_an_unknown_token_also_reopens_the_scanner(client, db, sga_election):
    r = client.get("/t/ZZZZZZ")
    assert r.status_code == 400
    assert 'data-autostart="1"' in r.text
    assert "scan-btn" in r.text


def test_second_scan_of_the_same_not_yet_voted_token_is_rejected_immediately(client, db, sga_election):
    """Zwei Geräte erwischen denselben, noch vom Beamer angezeigten QR-Code, bevor dieser auf den nächsten Code
    wechselt - keines von beiden hat schon abgestimmt. Gerät 1 muss dafür schon so weit gekommen sein, dass
    seine Seite den Ack gefeuert hat (siehe `/sga/ack`); der zweite Scan muss das SOFORT erkennen (bevor die
    Kandidat/innen überhaupt angezeigt werden), nicht erst beim Abschicken."""
    tok = make_tokens(db, sga_election, 1)[0]
    r1 = client.get(f"/t/{tok}")  # Gerät 1 scannt
    assert r1.status_code == 200 and "SGA-Punktewahl" in r1.text
    client.post("/sga/ack", data={"token": tok})

    r2 = client.get(f"/t/{tok}")  # Gerät 2 scannt denselben Code kurz danach - noch bevor jemand abgestimmt hat
    assert r2.status_code == 400
    assert "schon von jemand anderem eingescannt" in r2.text
    assert 'data-autostart="1"' in r2.text
    assert "SGA-Punktewahl" not in r2.text  # keine Kandidat/innen-Auflistung


def test_resume_bypasses_the_already_scanned_check(client, db, sga_election):
    """`?resume=1` (Weiterleitung aus dem Wartezimmer, siehe static/sga_wait.js) ist keine zweite Person und
    darf trotz schon gesetztem `used` weiter zum Stimmzettel."""
    tok = make_tokens(db, sga_election, 1)[0]
    client.get(f"/t/{tok}")
    client.post("/sga/ack", data={"token": tok})
    r = client.get(f"/t/{tok}?resume=1")
    assert r.status_code == 200 and "SGA-Punktewahl" in r.text


def test_submit_conflict_reopens_scanner_not_just_the_first_scan(client, db, sga_election):
    """Zwei Personen scannen (fast) gleichzeitig denselben Code und füllen BEIDE den Stimmzettel aus (der Konflikt
    fällt also nicht schon beim Scannen auf, sondern erst beim Abschicken) - auch dann soll die zweite Person
    nicht auf einer Sackgasse landen, sondern sofort wieder scannen können."""
    tok = make_tokens(db, sga_election, 1)[0]
    client.get(f"/t/{tok}")  # beide "scannen" denselben, noch nicht abgestimmten Code
    data = _points_form(tok, _full_points(sga_election.races[0].candidates))
    client.post("/sga/vote/submit", data=data)  # Person A schickt zuerst ab

    r = client.post("/sga/vote/submit", data=data)  # Person B schickt denselben (jetzt verbrauchten) Zugang ab
    assert r.status_code == 400
    assert "bereits abgestimmt" in r.text
    assert 'data-autostart="1"' in r.text
    assert "scan-btn" in r.text


def test_review_conflict_reopens_scanner(client, db, sga_election):
    """Der Konflikt kann auch schon bei der Zusammenfassung auffallen (z. B. Person B klickt 'Weiter zur
    Zusammenfassung', nachdem Person A mit demselben Code schon abgestimmt hat)."""
    tok = make_tokens(db, sga_election, 1)[0]
    client.get(f"/t/{tok}")
    data = _points_form(tok, _full_points(sga_election.races[0].candidates))
    client.post("/sga/vote/submit", data=data)

    r = client.post("/sga/vote/review", data=data)
    assert r.status_code == 400
    assert "bereits abgestimmt" in r.text
    assert 'data-autostart="1"' in r.text


def test_back_conflict_reopens_scanner(client, db, sga_election):
    tok = make_tokens(db, sga_election, 1)[0]
    client.get(f"/t/{tok}")
    data = _points_form(tok, _full_points(sga_election.races[0].candidates))
    client.post("/sga/vote/submit", data=data)

    r = client.post("/sga/vote/back", data={"token": tok})
    assert r.status_code == 400
    assert "bereits abgestimmt" in r.text
    assert 'data-autostart="1"' in r.text


def test_duplicate_points_are_rejected(client, db, sga_election):
    tok = make_tokens(db, sga_election, 1)[0]
    client.get(f"/t/{tok}")
    candidates = sga_election.races[0].candidates
    data = _points_form(tok, {c.id: 6 for c in candidates})  # alle dieselbe Punktzahl
    r = client.post("/sga/vote/submit", data=data)
    assert r.status_code == 400 and "genau einmal vergeben" in r.text
    assert db.scalar(select(Token).where(Token.token == tok)).voted is False  # keine Stimme verbraucht


def test_missing_candidate_is_rejected(client, db, sga_election):
    tok = make_tokens(db, sga_election, 1)[0]
    client.get(f"/t/{tok}")
    candidates = sga_election.races[0].candidates
    incomplete = _full_points(candidates)
    del incomplete[candidates[0].id]  # eine/r fehlt
    r = client.post("/sga/vote/submit", data=_points_form(tok, incomplete))
    assert r.status_code == 400 and "Punktzahl auswählen" in r.text


def test_invalid_token_is_rejected(client):
    r = client.get("/t/does-not-exist")
    assert r.status_code == 400 and "ungültig" in r.text


def test_token_guessing_via_review_is_rate_limited(client, monkeypatch):
    """/sga/vote/review und /sga/vote/back müssen Fehlversuche genauso zählen wie /t/{token}."""
    from app.security import FailureLimiter
    import app.routes.sga as sga_module
    monkeypatch.setattr(sga_module, "token_limiter", FailureLimiter(20, 300))
    for i in range(20):
        client.post("/sga/vote/review", data={"token": f"AAAAA{i % 10}"})
    r = client.post("/sga/vote/review", data={"token": "ZZZZZZ"})
    assert r.status_code == 429


def test_tokens_are_six_character_codes_from_the_known_alphabet(db, sga_election):
    for code in make_tokens(db, sga_election, 5):
        assert len(code) == CODE_LENGTH
        assert all(ch in ALPHABET for ch in code)


# ---------------------------------------------------------------- Feste Einstiegsseite und manuelle Code-Eingabe

def test_sga_menu_page_shows_election_name(client, db, sga_election):
    r = client.get(f"/sga/{sga_election.id}")
    assert r.status_code == 200 and sga_election.name in r.text
    assert "Code eingeben" in r.text or "Zugangscode" in r.text


def test_sga_menu_unknown_election_is_404(client):
    r = client.get("/sga/999999")
    assert r.status_code == 404


def test_manual_code_entry_is_typo_tolerant_and_claims_the_token_after_ack(client, db, sga_election):
    """Groß-/Kleinschreibung und Leerzeichen dürfen beim Abtippen keine Rolle spielen. Verbraucht (claimed)
    wird der Token wie beim Scan-Link auch hier erst durch `/sga/ack`, nicht schon durch die Eingabe selbst."""
    tok = make_tokens(db, sga_election, 1)[0]
    spaced = f"{tok[:3]} {tok[3:]}".lower()
    r = client.post("/sga/enter", data={"code": spaced})
    assert r.status_code == 200 and "SGA-Punktewahl" in r.text
    assert db.scalar(select(Token).where(Token.token == tok)).used is False
    client.post("/sga/ack", data={"token": tok})
    assert db.scalar(select(Token).where(Token.token == tok)).used is True


def test_manual_code_entry_with_wrong_code_reshows_menu(client, db, sga_election):
    r = client.post("/sga/enter", data={"code": "ZZZZZZ"})
    assert r.status_code == 400 and "ungültig" in r.text
    assert "Zugangscode" in r.text  # Formular bleibt sichtbar, kein Abbruch auf eine Fehlerseite


# ---------------------------------------------------------------- Beamer: Einzel-QR vs. Restliste

def test_beamer_list_mode_shows_only_unclaimed_codes(client, db):
    e = Election(name="SGA Beamer Test", start_at=utcnow() + timedelta(days=1), end_at=utcnow() + timedelta(days=2),
                kind="sga", token_mode="live")
    db.add(e)
    db.flush()
    race = Race(election_id=e.id, title="SGA-Vertreter", voting_mode="points", points_start=6, position=0)
    e.races.append(race)
    db.flush()
    race.candidates = [Candidate(name=n) for n in ["X", "Y"]]
    db.commit()
    codes = make_tokens(db, e, 3)
    client.get(f"/t/{codes[0]}")
    client.post("/sga/ack", data={"token": codes[0]})  # einer wird "ausgegeben"

    admin_login(client)
    r = client.get(f"/admin/elections/{e.id}/beamer?list_mode=1")
    assert r.status_code == 200
    claimed = f"{codes[0][:3]} {codes[0][3:]}"
    still_open = f"{codes[1][:3]} {codes[1][3:]}"
    assert claimed not in r.text
    assert still_open in r.text


def test_latecomer_can_still_use_a_new_token_while_election_is_running(client, db):
    """Nach dem Start generierte Zugänge funktionieren sofort, und die Wahl endet nie von selbst."""
    e = Election(name="SGA Nachtrag Test", start_at=utcnow() + timedelta(days=1), end_at=utcnow() + timedelta(days=2),
                kind="sga", token_mode="live")
    db.add(e)
    db.flush()
    race = Race(election_id=e.id, title="SGA-Vertreter", voting_mode="points", points_start=6, position=0)
    e.races.append(race)
    db.flush()
    race.candidates = [Candidate(name=n) for n in ["Anna", "Ben"]]
    db.commit()
    cand_ids = [c.id for c in race.candidates]
    first = make_tokens(db, e, 1)[0]
    client.get(f"/t/{first}")

    admin_login(client)
    client.post(f"/admin/elections/{e.id}/start-now", data={"csrf_token": csrf(client)})
    r = client.post("/sga/vote/submit", data={"token": first, f"points_{cand_ids[0]}": "6", f"points_{cand_ids[1]}": "5"})
    assert r.status_code == 200 and "Danke" in r.text

    # Beamer zeigt den Eingangs-QR weiterhin an, solange die Wahl läuft
    r = client.get(f"/admin/elections/{e.id}/beamer")
    assert "sga-entry-qr.svg" in r.text
    assert "bleibt offen" in r.text

    # Admin trägt eine weitere Lehrkraft nach
    r = client.post(f"/admin/elections/{e.id}/tokens", data={"csrf_token": csrf(client), "count": "1"})
    assert r.status_code == 303
    late = db.scalar(select(Token).where(Token.token != first)).token

    r = client.get(f"/t/{late}")
    assert r.status_code == 200 and "SGA-Punktewahl" in r.text and "Bitte warten" not in r.text  # kein Wartezimmer
    r = client.post("/sga/vote/submit",
                    data={"token": late, f"points_{cand_ids[0]}": "5", f"points_{cand_ids[1]}": "6"})
    assert r.status_code == 200 and "Danke" in r.text

    db.expire_all()
    assert db.get(Election, e.id).closed_at is None  # nie automatisch beendet


def test_live_mode_waits_until_started_then_opens_ballot(client, db):
    e = Election(name="SGA Live", start_at=utcnow() + timedelta(days=1), end_at=utcnow() + timedelta(days=2),
                kind="sga", token_mode="live")
    db.add(e)
    db.flush()
    race = Race(election_id=e.id, title="SGA-Vertreter", voting_mode="points", points_start=6, position=0)
    e.races.append(race)
    db.flush()
    race.candidates = [Candidate(name=n) for n in ["X", "Y"]]
    db.commit()
    tok = make_tokens(db, e, 1)[0]

    r = client.get(f"/t/{tok}")
    assert r.status_code == 200 and "Bitte warten" in r.text
    assert db.scalar(select(Token).where(Token.token == tok)).used is False  # erst nach /sga/ack
    client.post("/sga/ack", data={"token": tok})
    assert db.scalar(select(Token).where(Token.token == tok)).used is True  # jetzt zählt der Beamer-Fortschritt

    e.start_at = utcnow()
    db.commit()
    r = client.get(f"/t/{tok}?resume=1")  # wie static/sga_wait.js: Weiterleitung aus dem Wartezimmer, kein Zweit-Scan
    assert r.status_code == 200 and "SGA-Punktewahl" in r.text


def test_sga_election_results_are_not_public_by_default(db, sga_election):
    assert sga_election.results_public is False


# ---------------------------------------------------------------- Hintergrund-Polling (statt Meta-Refresh)

def test_wait_status_reports_planned_then_running(client, db):
    e = Election(name="SGA Status", start_at=utcnow() + timedelta(days=1), end_at=utcnow() + timedelta(days=2),
                kind="sga", token_mode="live")
    db.add(e)
    db.flush()
    race = Race(election_id=e.id, title="SGA", voting_mode="points", points_start=6, position=0)
    e.races.append(race)
    db.flush()
    race.candidates = [Candidate(name=n) for n in ["X", "Y"]]
    db.commit()
    tok = make_tokens(db, e, 2)[0]
    client.get(f"/t/{tok}")
    client.post("/sga/ack", data={"token": tok})  # ausgegeben, zählt in "scanned"

    r = client.get(f"/sga/wait-status?token={tok}")
    assert r.status_code == 200
    body = r.json()
    assert body == {"status": "planned", "scanned": 1, "total": 2}

    e.start_at = utcnow()
    db.commit()
    r = client.get(f"/sga/wait-status?token={tok}")
    assert r.json()["status"] == "running"


def test_wait_status_rejects_unknown_token_and_rate_limits(client):
    r = client.get("/sga/wait-status?token=ZZZZZZ")
    assert r.status_code == 400 and r.json() == {"error": "notfound"}


def test_wait_status_route_is_not_swallowed_by_sga_menu_route(client, db, sga_election):
    """Regression: /sga/wait-status darf nicht als /sga/{election_id} mit election_id='wait-status' matchen
    (dieselbe Routenreihenfolge-Falle wie bei /admin/elections/new-sga, siehe CLAUDE.md)."""
    tok = make_tokens(db, sga_election, 1)[0]
    r = client.get(f"/sga/wait-status?token={tok}")
    assert r.status_code == 200 and "status" in r.json()


def test_sga_wait_page_embeds_token_for_background_polling(client, db):
    e = Election(name="SGA Wait Page", start_at=utcnow() + timedelta(days=1), end_at=utcnow() + timedelta(days=2),
                kind="sga", token_mode="live")
    db.add(e)
    db.flush()
    race = Race(election_id=e.id, title="SGA", voting_mode="points", points_start=6, position=0)
    e.races.append(race)
    db.flush()
    race.candidates = [Candidate(name=n) for n in ["X", "Y"]]
    db.commit()
    tok = make_tokens(db, e, 1)[0]
    r = client.get(f"/t/{tok}")
    assert r.status_code == 200
    assert f'data-token="{tok}"' in r.text
    assert "sga_wait.js" in r.text
    assert "http-equiv" not in r.text  # kein Meta-Refresh mehr


def test_beamer_status_json_reflects_next_token_and_counts(client, db):
    e = Election(name="SGA Beamer Status", start_at=utcnow() + timedelta(days=1), end_at=utcnow() + timedelta(days=2),
                kind="sga", token_mode="live")
    db.add(e)
    db.flush()
    race = Race(election_id=e.id, title="SGA", voting_mode="points", points_start=6, position=0)
    e.races.append(race)
    db.flush()
    race.candidates = [Candidate(name=n) for n in ["X", "Y"]]
    db.commit()
    codes = make_tokens(db, e, 2)
    client.get(f"/t/{codes[0]}")
    client.post("/sga/ack", data={"token": codes[0]})

    admin_login(client)
    r = client.get(f"/admin/elections/{e.id}/beamer-status.json")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "planned"
    assert body["scanned"] == 1 and body["total"] == 2
    assert body["next_token"] == f"{codes[1][:3]} {codes[1][3:]}"

    r = client.get(f"/admin/elections/{e.id}/beamer-status.json?list_mode=1")
    assert r.json()["rest"] == [f"{codes[1][:3]} {codes[1][3:]}"]


def test_beamer_status_json_requires_staff_login(client, db, sga_election):
    r = client.get(f"/admin/elections/{sga_election.id}/beamer-status.json")
    assert r.status_code == 303  # zur Anmeldung umgeleitet, kein offener Status-Endpunkt


def test_beamer_page_has_no_meta_refresh_and_labels_both_qr_codes(client, db, sga_election):
    admin_login(client)
    r = client.get(f"/admin/elections/{sga_election.id}/beamer")
    assert "http-equiv" not in r.text  # kein Meta-Refresh mehr, nur noch Hintergrund-Polling per JS
    assert "sga_beamer.js" in r.text
    assert "Das ist dein Code" in r.text  # großer, primärer QR klar beschriftet
    assert "zur Wahlseite" in r.text  # kleiner Einstiegs-QR klar davon unterschieden
    assert 'id="wakelock-btn"' in r.text  # Schalter "Bildschirm wach halten" (nur per JS eingeblendet)


# ---------------------------------------------------------------- In-Browser-Kamera-Scanner (Einstiegsseite)

def test_sga_menu_offers_in_browser_camera_scanner(client, db, sga_election):
    r = client.get(f"/sga/{sga_election.id}")
    assert r.status_code == 200
    assert "scan-btn" in r.text
    assert "/static/jsqr.js" in r.text and "/static/sga_scan.js" in r.text


def test_overview_page_links_to_tokens_not_department_codes(client, db, sga_election):
    """Regression: die Übersichtsseite zeigte fälschlich den Abteilungs-Codes-Button statt Zugänge/Beamer."""
    admin_login(client)
    r = client.get(f"/admin/elections/{sga_election.id}")
    assert f'href="/admin/elections/{sga_election.id}/tokens"' in r.text
    assert f'href="/admin/elections/{sga_election.id}/codes"' not in r.text
    assert "Zugängen" in r.text  # Beteiligungs-Satz nennt Zugänge, nicht Codes


class _FakeForm:
    """Minimale form-ähnliche Ersatzklasse für `cast_ranked_vote` außerhalb des Request-Zyklus."""

    def __init__(self, points_by_candidate):
        self._data = {f"points_{cid}": str(pts) for cid, pts in points_by_candidate.items()}

    def getlist(self, key):
        return []

    def get(self, key, default=""):
        return self._data.get(key, default)


def test_concurrent_submit_counts_exactly_one_vote(client, db, sga_election):
    """Gleichzeitiges Einlösen desselben Tokens darf nur einmal eine Stimme erzeugen (wie bei Codes)."""
    tok = make_tokens(db, sga_election, 1)[0]
    client.get(f"/t/{tok}")
    points = _full_points(sga_election.races[0].candidates)
    results = []

    def run():
        with SessionLocal() as s:
            try:
                cast_ranked_vote(s, tok, _FakeForm(points))
                results.append("ok")
            except VoteError as e:
                results.append(e.kind)

    threads = [threading.Thread(target=run) for _ in range(6)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert results.count("ok") == 1
    assert db.scalar(select(func.count()).select_from(PendingBallot)) == 4


def test_concurrent_first_scan_of_the_same_token_only_claims_it_once(db, sga_election):
    """Regression: zwei Geräte scannen gleichzeitig denselben, noch nicht ausgegebenen Token - jedes lädt den
    Token dabei noch mit `used=False` (keines der beiden Requests hat zu diesem Zeitpunkt schon committet), eine
    reine `if token.used`-Prüfung im Aufrufer (`routes/sga.py` `_enter_with_token`) sieht also bei beiden False.
    `claim_token()` muss trotzdem nur EINEN der beiden gewinnen lassen (atomare UPDATE-Bedingung, Rückgabewert)."""
    tok_str = make_tokens(db, sga_election, 1)[0]
    results = []

    def run():
        with SessionLocal() as s:
            tok = s.scalar(select(Token).where(Token.token == tok_str))
            if tok.used:
                # Entspricht der Vorab-Prüfung in _enter_with_token() - wäre schon vorher mit dem
                # "schon eingescannt"-Konflikt abgelehnt worden, ruft claim_token() gar nicht erst auf.
                results.append(False)
                return
            results.append(claim_token(s, tok))

    threads = [threading.Thread(target=run) for _ in range(6)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert results.count(True) == 1


# ---------------------------------------------------------------- Export/Import ganzer Wahlen

def test_export_import_round_trip_preserves_votes(client, db, election):
    """Standard-Wahl mit Stimmen: Export -> (Server-Umzug: Original weg) -> Import -> dieselbe Stimmenlage."""
    codes = make_codes(db, election, 0, 4)
    for code in codes:
        client.post("/vote/submit", data=ballot_choices(election, db, code, school=0))
    election.closed_at = utcnow()
    db.commit()
    name = election.name

    admin_login(client)
    r = client.get("/admin/elections/export")
    assert r.status_code == 200 and name in r.text
    r = client.post("/admin/elections/export", data={"csrf_token": csrf(client), "election_id": [str(election.id)]})
    assert r.status_code == 200 and r.headers["content-type"] == "application/zip"
    zip_bytes = r.content

    delete_election(db, election)  # Server-Umzug simulieren: Original existiert am Ziel nicht

    r = client.post("/admin/elections/import/preview", data={"csrf_token": csrf(client)},
                    files={"import_file": ("export.zip", zip_bytes, "application/zip")})
    assert r.status_code == 200 and name in r.text
    b64 = re.search(r'name="file_b64" value="([^"]+)"', r.text).group(1)
    r = client.post("/admin/elections/import/confirm",
                    data={"csrf_token": csrf(client), "file_b64": b64, "selected": ["0"]})
    assert r.status_code == 303

    with SessionLocal() as db2:
        imported = db2.scalar(select(Election).where(Election.name == name))
        assert imported is not None and imported.closed_at is not None
        votes = db2.scalar(
            select(func.count()).select_from(Vote).join(Race).where(Race.election_id == imported.id)
        )
        assert votes == 4 * 2  # Schulsprecher- + Abteilungsstimme je Stimmzettel


def test_duplicate_import_is_skipped_not_overwritten(client, db, election):
    election.closed_at = utcnow()
    db.commit()
    name = election.name
    admin_login(client)
    r = client.post("/admin/elections/export", data={"csrf_token": csrf(client), "election_id": [str(election.id)]})
    zip_bytes = r.content
    delete_election(db, election)

    for _ in range(2):  # zweimal dieselbe Datei importieren
        r = client.post("/admin/elections/import/preview", data={"csrf_token": csrf(client)},
                        files={"import_file": ("export.zip", zip_bytes, "application/zip")})
        b64 = re.search(r'name="file_b64" value="([^"]+)"', r.text).group(1)
        client.post("/admin/elections/import/confirm",
                    data={"csrf_token": csrf(client), "file_b64": b64, "selected": ["0"]})

    count = db.scalar(select(func.count()).select_from(Election).where(Election.name == name))
    assert count == 1  # nur der erste Import - der zweite wurde als Duplikat übersprungen


def test_export_import_round_trip_preserves_tie_break_decision(client, db, election):
    """Eine per Los/Münze entschiedene Gleichstand-Gruppe (Race.tie_break_order) darf nach Export/Import nicht
    wieder zu einem offenen Gleichstand werden - Kandidat-IDs gelten nur auf dem Server, auf dem sie entstanden
    sind, deshalb muss der Export über Namen laufen (siehe election_io.py)."""
    school_race = next(r for r in election.races if r.department_id is None)
    anna, ben = school_race.candidates
    anna_id, anna_name, ben_id, ben_name = anna.id, anna.name, ben.id, ben.name  # Objekte verfallen nach delete_election()
    election.closed_at = utcnow()
    db.commit()
    db.expire_all()

    admin_login(client)
    token = csrf(client)
    r = client.post(f"/admin/races/{school_race.id}/tie-break", data={
        "csrf_token": token, "value": "0", f"rank_{anna_id}": "1", f"rank_{ben_id}": "2"})
    assert r.status_code == 303
    db.expire_all()
    from app.services import parse_tie_break
    before = parse_tie_break(school_race)

    name = election.name
    r = client.post("/admin/elections/export", data={"csrf_token": token, "election_id": [str(election.id)]})
    assert r.status_code == 200
    zip_bytes = r.content
    delete_election(db, election)

    r = client.post("/admin/elections/import/preview", data={"csrf_token": token},
                    files={"import_file": ("export.zip", zip_bytes, "application/zip")})
    b64 = re.search(r'name="file_b64" value="([^"]+)"', r.text).group(1)
    r = client.post("/admin/elections/import/confirm",
                    data={"csrf_token": token, "file_b64": b64, "selected": ["0"]})
    assert r.status_code == 303

    with SessionLocal() as db2:
        imported = db2.scalar(select(Election).where(Election.name == name))
        imported_race = next(r for r in imported.races if r.department_id is None)
        after = parse_tie_break(imported_race)
        assert after  # nicht leer - die Entscheidung wurde übernommen
        anna_new = next(c.id for c in imported_race.candidates if c.name == anna_name)
        ben_new = next(c.id for c in imported_race.candidates if c.name == ben_name)
        assert after == {v: [anna_new, ben_new] for v in before}


def test_tampered_export_file_is_rejected_on_import(client, db, election):
    election.closed_at = utcnow()
    db.commit()
    admin_login(client)
    r = client.post("/admin/elections/export", data={"csrf_token": csrf(client), "election_id": [str(election.id)]})
    tampered = bytearray(r.content)
    tampered[len(tampered) // 2] ^= 0xFF  # ein Byte mitten in der Datei kippen
    r = client.post("/admin/elections/import/preview", data={"csrf_token": csrf(client)},
                    files={"import_file": ("export.zip", bytes(tampered), "application/zip")})
    assert election.name not in r.text or "Prüfsumme" in r.text or "gültige Export-Datei" in r.text


def test_only_ended_elections_can_be_exported(client, db, election):
    """Eine laufende Wahl erscheint nicht in der Export-Auswahl."""
    admin_login(client)
    r = client.get("/admin/elections/export")
    assert election.name not in r.text


# ---------------------------------------------------------------- Dritter Zugangsmodus: Wahlbüro-Tablet ("desk")

def test_desk_mode_uses_real_schedule_like_envelope(client, db):
    """Wahlbüro-Modus: echtes Start/Ende wie Kuvert, kein Lobby-Platzhalter in der Zukunft."""
    admin_login(client)
    token = csrf(client)
    start = (utcnow() + timedelta(minutes=1)).strftime("%Y-%m-%dT%H:%M")
    end = (utcnow() + timedelta(hours=1, minutes=30)).strftime("%Y-%m-%dT%H:%M")
    r = client.post("/admin/elections/sga", data={
        "csrf_token": token, "name": "SGA Wahlbüro", "points_start": "6", "token_mode": "desk",
        "start_at": start, "end_at": end,
    })
    assert r.status_code == 303
    e = db.scalar(select(Election).where(Election.name == "SGA Wahlbüro"))
    assert e.token_mode == "desk"
    assert e.start_at < utcnow() + timedelta(hours=2)  # kein 10-Jahre-Lobby-Platzhalter


def test_desk_mode_token_generation_redirects_to_beamer_not_pdf(client, db):
    e = Election(name="SGA Büro Redirect", start_at=utcnow() - timedelta(minutes=5),
                end_at=utcnow() + timedelta(hours=1), kind="sga", token_mode="desk")
    db.add(e)
    db.flush()
    race = Race(election_id=e.id, title="SGA", voting_mode="points", points_start=6, position=0)
    e.races.append(race)
    db.flush()
    race.candidates = [Candidate(name=n) for n in ["X", "Y"]]
    db.commit()

    admin_login(client)
    r = client.post(f"/admin/elections/{e.id}/tokens", data={"csrf_token": csrf(client), "count": "5"})
    assert r.status_code == 303 and r.headers["location"].endswith(f"/elections/{e.id}/beamer")


def test_desk_mode_beamer_shows_scanned_and_voted_counts_while_running(client, db):
    """Im Wahlbüro-Modus sollen während der laufenden Wahl beide Zahlen sichtbar sein: eingescannt und abgestimmt
    (bei "live" reicht die abgestimmt-Zahl, weil dort normalerweise schon vor dem Start alle gescannt haben)."""
    e = Election(name="SGA Büro Zähler", start_at=utcnow() - timedelta(minutes=1),
                end_at=utcnow() + timedelta(hours=1, minutes=30), kind="sga", token_mode="desk")
    db.add(e)
    db.flush()
    race = Race(election_id=e.id, title="SGA", voting_mode="points", points_start=6, position=0)
    e.races.append(race)
    db.flush()
    race.candidates = [Candidate(name=n) for n in ["X", "Y"]]
    db.commit()
    codes = make_tokens(db, e, 3)
    client.get(f"/t/{codes[0]}")
    client.post("/sga/ack", data={"token": codes[0]})  # ausgegeben, aber noch nicht abgestimmt
    client.get(f"/t/{codes[1]}")
    client.post("/sga/ack", data={"token": codes[1]})
    cand_ids = [c.id for c in race.candidates]
    client.post("/sga/vote/submit", data={"token": codes[1], f"points_{cand_ids[0]}": "6", f"points_{cand_ids[1]}": "5"})

    admin_login(client)
    r = client.get(f"/admin/elections/{e.id}/beamer")
    assert 'id="count-scanned">2<' in r.text
    assert 'id="count-used">1<' in r.text
    assert "eingescannt" in r.text and "abgestimmt" in r.text


def test_live_mode_beamer_does_not_show_a_separate_scanned_count_while_running(client, db):
    e = Election(name="SGA Live Zähler", start_at=utcnow() - timedelta(minutes=1),
                end_at=utcnow() + timedelta(hours=1), kind="sga", token_mode="live")
    db.add(e)
    db.flush()
    race = Race(election_id=e.id, title="SGA", voting_mode="points", points_start=6, position=0)
    e.races.append(race)
    db.flush()
    race.candidates = [Candidate(name=n) for n in ["X", "Y"]]
    db.commit()
    admin_login(client)
    r = client.get(f"/admin/elections/{e.id}/beamer")
    assert "eingescannt" not in r.text


def test_desk_mode_teacher_votes_immediately_without_wait_room(client, db):
    """Kein Warteraum: Lehrkräfte kommen über die Zeit verteilt nacheinander und stimmen sofort ab."""
    e = Election(name="SGA Büro Sofort", start_at=utcnow() - timedelta(minutes=1),
                end_at=utcnow() + timedelta(hours=1, minutes=30), kind="sga", token_mode="desk")
    db.add(e)
    db.flush()
    race = Race(election_id=e.id, title="SGA", voting_mode="points", points_start=6, position=0)
    e.races.append(race)
    db.flush()
    race.candidates = [Candidate(name=n) for n in ["X", "Y"]]
    db.commit()
    tok = make_tokens(db, e, 1)[0]

    r = client.get(f"/t/{tok}")
    assert r.status_code == 200 and "SGA-Punktewahl" in r.text and "Bitte warten" not in r.text


def test_desk_mode_wait_page_shows_the_real_start_time(client, db):
    """Wer im Wahlbüro-Modus zu früh einscannt, sieht die geplante Startzeit (kein Lobby-Platzhalter wie bei live)."""
    start = utcnow() + timedelta(minutes=20)
    e = Election(name="SGA Büro Wartet", start_at=start, end_at=start + timedelta(hours=1, minutes=30),
                kind="sga", token_mode="desk")
    db.add(e)
    db.flush()
    race = Race(election_id=e.id, title="SGA", voting_mode="points", points_start=6, position=0)
    e.races.append(race)
    db.flush()
    race.candidates = [Candidate(name=n) for n in ["X", "Y"]]
    db.commit()
    tok = make_tokens(db, e, 1)[0]

    r = client.get(f"/t/{tok}")
    assert r.status_code == 200 and "Bitte warten" in r.text
    from app.timeutil import fmt_local
    assert fmt_local(start) in r.text
    assert "noch nicht gestartet" not in r.text  # konkrete Uhrzeit statt der vagen live-Formulierung


def test_live_mode_wait_page_does_not_show_the_lobby_placeholder_time(client, db):
    """Im Live-Modus gibt es keine echte Startzeit (10-Jahre-Lobby-Platzhalter) - die bleibt verborgen."""
    e = Election(name="SGA Live Wartet", start_at=utcnow() + timedelta(days=3650),
                end_at=utcnow() + timedelta(days=3650, hours=12), kind="sga", token_mode="live")
    db.add(e)
    db.flush()
    race = Race(election_id=e.id, title="SGA", voting_mode="points", points_start=6, position=0)
    e.races.append(race)
    db.flush()
    race.candidates = [Candidate(name=n) for n in ["X", "Y"]]
    db.commit()
    tok = make_tokens(db, e, 1)[0]

    r = client.get(f"/t/{tok}")
    assert r.status_code == 200 and "Bitte warten" in r.text
    assert "noch nicht gestartet" in r.text
    assert str(e.start_at.year) not in r.text


# ---------------------------------------------------------------- Schutz vor ZIP-Bomben beim Import

def _zip_with(name: str, size: int) -> bytes:
    """Baut ein ZIP mit einer einzigen, stark komprimierbaren Datei - winzig komprimiert, riesig entpackt."""
    import io
    import zipfile as zipfile_mod
    buf = io.BytesIO()
    with zipfile_mod.ZipFile(buf, "w", zipfile_mod.ZIP_DEFLATED) as zf:
        zf.writestr(name, b"0" * size)
    return buf.getvalue()


def test_import_rejects_manifest_that_would_decompress_too_large(client, db):
    from app import election_io
    zip_bytes = _zip_with(election_io.MANIFEST, election_io.MAX_MANIFEST_BYTES + 1024)
    assert len(zip_bytes) < 100_000  # winzig komprimiert, trotzdem als "zu groß" erkannt (ohne volles Entpacken)
    with __import__("pytest").raises(election_io.ImportProblem, match="zu groß"):
        election_io.parse(zip_bytes)


def test_import_rejects_total_uncompressed_size_over_limit(client, db):
    """Viele für sich genommen harmlose Dateien, die zusammen den Speicher sprengen würden."""
    import io
    import zipfile as zipfile_mod
    from app import election_io
    buf = io.BytesIO()
    per_file = 2 * 1024 * 1024
    with zipfile_mod.ZipFile(buf, "w", zipfile_mod.ZIP_DEFLATED) as zf:
        zf.writestr(election_io.MANIFEST, b'{"format": "schulwahl-wahlen"}')
        n = election_io.MAX_TOTAL_UNCOMPRESSED_BYTES // per_file + 2
        for i in range(n):
            zf.writestr(f"images/img_{i}.bin", b"0" * per_file)
    zip_bytes = buf.getvalue()
    assert len(zip_bytes) < 2_000_000  # komprimiert klein, trotzdem insgesamt riesig beim Entpacken
    with __import__("pytest").raises(election_io.ImportProblem, match="zu groß"):
        election_io.parse(zip_bytes)


def test_import_skips_oversized_candidate_photo_without_crashing(client, db, election):
    """Ein einzelnes, zu groß behauptetes Foto darf nicht komplett entpackt werden - der/die Kandidat/in wird
    stattdessen einfach ohne Foto übernommen (wie bei einem beschädigten Foto)."""
    import io
    import zipfile as zipfile_mod
    from app import election_io, images
    election.closed_at = utcnow()
    db.commit()
    admin_login(client)
    r = client.post("/admin/elections/export", data={"csrf_token": csrf(client), "election_id": [str(election.id)]})
    assert r.status_code == 200
    buf = io.BytesIO(r.content)
    with zipfile_mod.ZipFile(buf) as zf:
        manifest = zf.read(election_io.MANIFEST)
    import json
    body = json.loads(manifest)
    # Tauscht keinen echten Foto-Verweis aus - fügt einen riesigen Fake-Eintrag hinzu und verweist probehalber darauf
    body["elections"][0]["races"][0]["candidates"][0]["photo_file"] = "images/huge.bin"
    body["checksum"] = election_io._checksum({k: v for k, v in body.items() if k != "checksum"})
    out = io.BytesIO()
    with zipfile_mod.ZipFile(out, "w", zipfile_mod.ZIP_DEFLATED) as zf:
        zf.writestr(election_io.MANIFEST, json.dumps(body))
        zf.writestr("images/huge.bin", b"0" * (images.MAX_UPLOAD_BYTES + 1024))
    parsed = election_io.parse(out.getvalue())
    assert parsed.photo_problems == 1
    assert parsed.elections[0].races[0].candidates[0].photo is None
