"""Vereinheitlichter Assistent "Wahl erstellen": ein Button, drei Schritte, sendet am Ende an die
bestehenden Anlege-Routen (/admin/elections bzw. /admin/elections/sga) - keine eigene Anlege-Logik hier."""
import re

from sqlalchemy import select

from app.models import Election
from tests.conftest import admin_login, csrf


def test_elections_page_has_one_create_button(client):
    admin_login(client)
    r = client.get("/admin")
    assert 'href="/admin/elections/wizard"' in r.text
    assert "+ Wahl erstellen" in r.text
    assert "/admin/elections/new-sga" not in r.text
    assert '"/admin/elections/new"' not in r.text


def test_step1_offers_both_voting_methods(client):
    admin_login(client)
    r = client.get("/admin/elections/wizard")
    assert r.status_code == 200
    assert 'value="standard"' in r.text and 'value="sga"' in r.text
    assert 'action="/admin/elections/wizard/step2"' in r.text


def test_step2_offers_same_three_access_modes_for_both_kinds(client):
    token = admin_login(client)
    for kind in ("standard", "sga"):
        r = client.post("/admin/elections/wizard/step2", data={"csrf_token": token, "kind": kind})
        assert r.status_code == 200
        assert 'value="live"' in r.text and 'value="envelope"' in r.text and 'value="desk"' in r.text
        assert f'value="{kind}"' in r.text  # kind wird als Hidden-Feld weitergetragen


def test_step3_adapts_fields_to_kind_and_token_mode(client):
    token = admin_login(client)
    r = client.post("/admin/elections/wizard/step3", data={"csrf_token": token, "kind": "standard", "token_mode": "envelope"})
    assert 'action="/admin/elections"' in r.text
    assert 'name="departments"' in r.text and 'name="points_start"' not in r.text
    assert 'name="start_at"' in r.text

    r = client.post("/admin/elections/wizard/step3", data={"csrf_token": token, "kind": "sga", "token_mode": "live"})
    assert 'action="/admin/elections/sga"' in r.text
    assert 'name="points_start"' in r.text and 'name="departments"' not in r.text
    assert 'name="start_at"' not in r.text  # Live-Modus braucht kein Zeitfenster


def test_full_wizard_flow_creates_standard_desk_election(client, db):
    token = admin_login(client)
    client.post("/admin/elections/wizard/step2", data={"csrf_token": token, "kind": "standard"})
    r = client.post("/admin/elections/wizard/step3", data={"csrf_token": token, "kind": "standard", "token_mode": "desk"})
    start = re.search(r'id="start_at"[^>]*value="([^"]+)"', r.text).group(1)
    end = re.search(r'id="end_at"[^>]*value="([^"]+)"', r.text).group(1)
    r = client.post("/admin/elections", data={
        "csrf_token": token, "name": "Wizard E2E Standard", "token_mode": "desk",
        "start_at": start, "end_at": end, "departments": "", "standard_races": "1", "code_mode": "department",
    })
    assert r.status_code == 303
    e = db.scalar(select(Election).where(Election.name == "Wizard E2E Standard"))
    assert e.token_mode == "desk" and e.kind == "standard"


def test_full_wizard_flow_creates_sga_live_election(client, db):
    token = admin_login(client)
    client.post("/admin/elections/wizard/step2", data={"csrf_token": token, "kind": "sga"})
    client.post("/admin/elections/wizard/step3", data={"csrf_token": token, "kind": "sga", "token_mode": "live"})
    r = client.post("/admin/elections/sga", data={
        "csrf_token": token, "name": "Wizard E2E SGA", "points_start": "6", "token_mode": "live",
    })
    assert r.status_code == 303
    e = db.scalar(select(Election).where(Election.name == "Wizard E2E SGA"))
    assert e.kind == "sga" and e.token_mode == "live"


def test_old_direct_new_forms_still_work_standalone(client, db):
    """Die Original-Formulare bleiben als direkte Routen funktionsfähig, auch ohne Verlinkung."""
    admin_login(client)
    assert client.get("/admin/elections/new").status_code == 200
    assert client.get("/admin/elections/new-sga").status_code == 200
