"""Gleichstand per Los/Münze: Wahlleitung trägt die Reihenfolge manuell ein (Alternative zur Stichwahl)."""
from datetime import timedelta

from sqlalchemy import select

from app.models import Candidate, Election, Race
from app.services import compute_results, decide, decide_points
from app.timeutil import utcnow
from tests.conftest import admin_login, csrf
from tests.test_runoff_decision import ended_election, result_of


# ---------------------------------------------------------------- decide()/decide_points() mit tie_break

def test_decide_resolves_top_tie_when_tie_break_given():
    class C:
        def __init__(self, id, name):
            self.id, self.name = id, name
    a, b = C(1, "Anna"), C(2, "Ben")
    rows = [{"candidate": a, "votes": 5}, {"candidate": b, "votes": 5}]
    without = decide(rows)
    assert without["runoff_first"] == [a, b] and without["winner"] is None

    with_tb = decide(rows, tie_break={5: [2, 1]})  # Ben hat das Los gewonnen
    assert with_tb["winner"] is b and with_tb["deputy"] is a and with_tb["runoff_first"] == []


def test_decide_points_resolves_tie_when_tie_break_given():
    class C:
        def __init__(self, id, name):
            self.id, self.name = id, name
    a, b, c = C(1, "A"), C(2, "B"), C(3, "C")
    rows = [{"candidate": a, "points": 10}, {"candidate": b, "points": 7}, {"candidate": c, "points": 7}]
    placements = decide_points(rows, tie_break={7: [2, 3]})
    assert placements[1] == {"rank": 2, "points": 7, "candidates": [b], "tie": False}
    assert placements[2] == {"rank": 3, "points": 7, "candidates": [c], "tie": False}


def test_tie_break_ignored_if_candidate_set_no_longer_matches():
    """Eine veraltete/unpassende Los-Entscheidung (z. B. nach Kandidaten-Änderung) wird nicht angewendet."""
    class C:
        def __init__(self, id, name):
            self.id, self.name = id, name
    a, b, d = C(1, "A"), C(2, "B"), C(3, "D")
    rows = [{"candidate": a, "votes": 5}, {"candidate": b, "votes": 5}, {"candidate": d, "votes": 1}]
    out = decide(rows, tie_break={5: [1, 3]})  # 3 (D) hat gar nicht 5 Stimmen -> passt nicht zur Gruppe
    assert out["runoff_first"] == [a, b]  # unverändert, Gleichstand bleibt offen


# ---------------------------------------------------------------- Über die Route (Standardwahl)

def test_dashboard_shows_tie_break_form_when_tied(client, db):
    e, race = ended_election(db, {"Anna": 2, "Ben": 2})
    admin_login(client)
    r = client.get(f"/admin/elections/{e.id}/dashboard")
    assert r.status_code == 200
    assert "Stimmengleichheit um Platz 1" in r.text
    assert "tiebreak" in r.text
    assert f'action="/admin/races/{race.id}/tie-break"' in r.text


def test_tie_break_route_resolves_tie_and_can_be_cleared(client, db):
    e, race = ended_election(db, {"Anna": 2, "Ben": 2})
    anna, ben = db.scalars(select(Candidate).where(Candidate.race_id == race.id).order_by(Candidate.name)).all()
    admin_login(client)
    token = csrf(client)

    r = client.post(f"/admin/races/{race.id}/tie-break",
                    data={"csrf_token": token, "value": "2", f"rank_{anna.id}": "1", f"rank_{ben.id}": "2"})
    assert r.status_code == 303

    r = client.get(f"/admin/elections/{e.id}/dashboard")
    assert "per Los entschieden" in r.text and "Anna vor Ben" in r.text
    result = result_of(db, e)
    assert result["winner"] is anna and result["deputy"] is ben and result["runoff_first"] == []

    client.post(f"/admin/races/{race.id}/tie-break", data={"csrf_token": token, "value": "2", "clear": "1"})
    r = client.get(f"/admin/elections/{e.id}/dashboard")
    assert "Stimmengleichheit um Platz 1" in r.text
    result = result_of(db, e)
    assert result["runoff_first"] == [anna, ben]  # wieder offen


def test_tie_break_requires_full_permutation_without_gaps_or_duplicates(client, db):
    e, race = ended_election(db, {"Anna": 2, "Ben": 2})
    anna, ben = db.scalars(select(Candidate).where(Candidate.race_id == race.id).order_by(Candidate.name)).all()
    admin_login(client)
    token = csrf(client)
    r = client.post(f"/admin/races/{race.id}/tie-break",
                    data={"csrf_token": token, "value": "2", f"rank_{anna.id}": "1", f"rank_{ben.id}": "1"})
    assert r.status_code == 303
    result = result_of(db, e)
    assert result["runoff_first"] == [anna, ben]  # ungültige Eingabe wurde nicht übernommen


def test_tie_break_is_locked_once_results_are_published(client, db):
    e, race = ended_election(db, {"Anna": 2, "Ben": 2})
    anna, ben = db.scalars(select(Candidate).where(Candidate.race_id == race.id).order_by(Candidate.name)).all()
    admin_login(client)
    token = csrf(client)
    client.post(f"/admin/races/{race.id}/runoff-decision", data={"csrf_token": token, "answer": "no"})
    client.post(f"/admin/elections/{e.id}/publish", data={"csrf_token": token})
    db.expire_all()
    assert db.get(Election, e.id).results_public is True

    r = client.post(f"/admin/races/{race.id}/tie-break",
                    data={"csrf_token": token, "value": "2", f"rank_{anna.id}": "1", f"rank_{ben.id}": "2"})
    assert r.status_code == 303
    result = result_of(db, e)
    assert result["runoff_first"] == [anna, ben]  # weiterhin offen - Sperre hat gegriffen


def test_tie_break_lets_standard_election_be_published_without_runoff(client, db):
    """Alternative zur Stichwahl: nach der Los-Entscheidung reicht "keine Stichwahl" zum Veröffentlichen."""
    e, race = ended_election(db, {"Anna": 2, "Ben": 2})
    anna, ben = db.scalars(select(Candidate).where(Candidate.race_id == race.id).order_by(Candidate.name)).all()
    admin_login(client)
    token = csrf(client)
    client.post(f"/admin/races/{race.id}/tie-break",
               data={"csrf_token": token, "value": "2", f"rank_{anna.id}": "1", f"rank_{ben.id}": "2"})
    client.post(f"/admin/races/{race.id}/runoff-decision", data={"csrf_token": token, "answer": "no"})
    r = client.post(f"/admin/elections/{e.id}/publish", data={"csrf_token": token})
    assert r.status_code == 303
    db.expire_all()
    assert db.get(Election, e.id).results_public is True


# ---------------------------------------------------------------- Über die Route (SGA-Punktewahl)

def test_sga_dashboard_shows_tie_break_form_and_resolves(client, db, sga_election):
    race = sga_election.races[0]
    sga_election.end_at = utcnow() - timedelta(minutes=1)
    db.commit()
    admin_login(client)
    token = csrf(client)

    r = client.get(f"/admin/elections/{sga_election.id}/dashboard")
    assert "Gleichstand" in r.text  # alle 4 Kandidat/innen haben 0 Punkte -> ein großer Gleichstand

    cand_ids = [c.id for c in race.candidates]
    data = {"csrf_token": token, "value": "0"}
    for i, cid in enumerate(cand_ids, start=1):
        data[f"rank_{cid}"] = str(i)
    r = client.post(f"/admin/races/{race.id}/tie-break", data=data)
    assert r.status_code == 303

    results = compute_results(db, sga_election)
    placements = results[0]["placements"]
    assert all(not p["tie"] for p in placements)
    assert [p["rank"] for p in placements] == list(range(1, len(cand_ids) + 1))
