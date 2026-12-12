"""Personenliste (manuelle Abhak-Liste, z. B. Lehrer/innen) - unabhängig von einer einzelnen Wahl, siehe
app/roster.py und CLAUDE.md "Personenliste"."""
import json

from sqlalchemy import select

from app.models import RosterPerson
from tests.conftest import admin_login, csrf


def _import(client, token, people):
    return client.post("/admin/roster/import",
                        data={"csrf_token": token, "json_text": json.dumps({"people": people})})


def test_import_creates_people_with_eligibility(client, db):
    token = admin_login(client)
    r = _import(client, token, [
        {"short": "KACM", "last_name": "Kaczanka", "first_name": "Maria", "title": "Mag.",
         "eligible_day": True, "eligible_evening": False},
        {"short": "KACP", "last_name": "Kaczanka", "first_name": "Peter", "eligible_day": True,
         "eligible_evening": True},
    ])
    assert r.status_code == 303
    people = db.scalars(select(RosterPerson).order_by(RosterPerson.short)).all()
    assert [p.short for p in people] == ["KACM", "KACP"]
    assert people[0].title == "Mag." and people[0].eligible_evening is False
    assert people[1].eligible_day is True and people[1].eligible_evening is True
    assert all(not p.voted for p in people)


def test_import_accepts_a_bare_list_too(client, db):
    token = admin_login(client)
    r = client.post("/admin/roster/import", data={
        "csrf_token": token,
        "json_text": json.dumps([{"short": "ABC", "last_name": "Bauer", "first_name": "Anna"}]),
    })
    assert r.status_code == 303
    assert db.scalar(select(RosterPerson).where(RosterPerson.short == "ABC")) is not None


def test_import_rejects_invalid_json(client, db):
    token = admin_login(client)
    r = client.post("/admin/roster/import", data={"csrf_token": token, "json_text": "kein json {"})
    assert r.status_code == 303
    page = client.get("/admin/roster")
    assert "kein gültiges JSON" in page.text
    assert db.scalar(select(RosterPerson)) is None


def test_import_rejects_missing_required_fields(client, db):
    token = admin_login(client)
    r = _import(client, token, [{"short": "XYZ", "last_name": "Ohne Vorname"}])
    assert r.status_code == 303
    page = client.get("/admin/roster")
    assert "Pflicht" in page.text
    assert db.scalar(select(RosterPerson)) is None


def test_import_rejects_duplicate_short_in_same_file(client, db):
    token = admin_login(client)
    r = _import(client, token, [
        {"short": "ABC", "last_name": "Bauer", "first_name": "Anna"},
        {"short": "abc", "last_name": "Berger", "first_name": "Ben"},
    ])
    assert r.status_code == 303
    page = client.get("/admin/roster")
    assert "mehrfach" in page.text
    assert db.scalar(select(RosterPerson)) is None


def test_reimport_updates_fields_but_keeps_the_voted_flag(client, db):
    token = admin_login(client)
    _import(client, token, [{"short": "ABC", "last_name": "Bauer", "first_name": "Anna", "eligible_day": True}])
    person = db.scalar(select(RosterPerson).where(RosterPerson.short == "ABC"))
    client.post(f"/admin/roster/{person.id}/toggle", data={"csrf_token": token})
    db.expire_all()
    assert db.scalar(select(RosterPerson).where(RosterPerson.short == "ABC")).voted is True

    r = _import(client, token, [{"short": "ABC", "last_name": "Bauer-Neu", "first_name": "Anna",
                                 "eligible_day": True, "eligible_evening": True}])
    assert r.status_code == 303
    db.expire_all()
    updated = db.scalar(select(RosterPerson).where(RosterPerson.short == "ABC"))
    assert updated.last_name == "Bauer-Neu" and updated.eligible_evening is True
    assert updated.voted is True  # Haken bleibt beim erneuten Import erhalten
    assert db.scalar(select(RosterPerson)).id == person.id  # kein doppelter Datensatz


def test_toggle_marks_voted_and_can_be_undone(client, db):
    token = admin_login(client)
    _import(client, token, [{"short": "ABC", "last_name": "Bauer", "first_name": "Anna"}])
    person = db.scalar(select(RosterPerson).where(RosterPerson.short == "ABC"))

    r = client.post(f"/admin/roster/{person.id}/toggle", data={"csrf_token": token})
    assert r.status_code == 200 and r.json() == {"id": person.id, "voted": True}
    db.expire_all()
    assert db.scalar(select(RosterPerson).where(RosterPerson.id == person.id)).voted is True

    r = client.post(f"/admin/roster/{person.id}/toggle", data={"csrf_token": token})
    assert r.json() == {"id": person.id, "voted": False}
    db.expire_all()
    assert db.scalar(select(RosterPerson).where(RosterPerson.id == person.id)).voted is False


def test_toggle_unknown_person_is_404(client, db):
    token = admin_login(client)
    r = client.post("/admin/roster/999999/toggle", data={"csrf_token": token})
    assert r.status_code == 404


def test_reset_clears_all_voted_flags(client, db):
    token = admin_login(client)
    _import(client, token, [
        {"short": "ABC", "last_name": "Bauer", "first_name": "Anna"},
        {"short": "DEF", "last_name": "Diamant", "first_name": "David"},
    ])
    for p in db.scalars(select(RosterPerson)):
        client.post(f"/admin/roster/{p.id}/toggle", data={"csrf_token": token})
    db.expire_all()
    assert all(p.voted for p in db.scalars(select(RosterPerson)))

    r = client.post("/admin/roster/reset", data={"csrf_token": token})
    assert r.status_code == 303
    db.expire_all()
    assert all(not p.voted for p in db.scalars(select(RosterPerson)))


def test_roster_page_embeds_the_people_as_json_for_the_client_side_search(client, db):
    token = admin_login(client)
    _import(client, token, [{"short": "ABC", "last_name": "Bauer", "first_name": "Anna", "eligible_day": True}])
    r = client.get("/admin/roster")
    assert r.status_code == 200
    assert "ABC" in r.text and "Bauer" in r.text
    assert 'src="/static/roster.js"' in r.text


def test_delete_all_removes_every_person(client, db):
    token = admin_login(client)
    _import(client, token, [
        {"short": "ABC", "last_name": "Bauer", "first_name": "Anna"},
        {"short": "DEF", "last_name": "Diamant", "first_name": "David"},
    ])
    assert db.scalar(select(RosterPerson)) is not None
    client.get("/admin/roster")  # vorherige Import-Meldung abholen, bevor wir die nächste prüfen

    r = client.post("/admin/roster/delete-all", data={"csrf_token": token})
    assert r.status_code == 303
    db.expire_all()
    assert db.scalars(select(RosterPerson)).all() == []

    page = client.get("/admin/roster")
    assert "gelöscht" in page.text


def test_delete_all_is_a_no_op_on_an_empty_list(client, db):
    token = admin_login(client)
    r = client.post("/admin/roster/delete-all", data={"csrf_token": token})
    assert r.status_code == 303
    page = client.get("/admin/roster")
    assert "0 Personen" in page.text


def test_roster_page_shows_the_json_prompt_helper_and_delete_button(client, db):
    admin_login(client)
    r = client.get("/admin/roster")
    assert "JSON-Struktur erzeugen" in r.text
    assert "/admin/roster/delete-all" in r.text


def test_roster_page_has_a_copy_button_pointing_at_the_prompt_textarea(client, db):
    admin_login(client)
    r = client.get("/admin/roster")
    assert 'id="roster-prompt"' in r.text
    assert 'data-copy-target="#roster-prompt"' in r.text
    assert 'class="btn primary copybtn"' in r.text


def test_roster_page_has_a_count_heading_for_the_client_side_tally(client, db):
    admin_login(client)
    r = client.get("/admin/roster")
    assert 'id="roster-count"' in r.text


def test_toggling_the_same_person_twice_flips_back_to_the_original_state(client, db):
    """Grundlage des 'Rückgängig'-Links in der Erfolgsmeldung (static/roster.js): ein zweiter Toggle
    derselben Person macht den ersten einfach wieder rückgängig - kein eigener Verlauf im Backend nötig."""
    token = admin_login(client)
    _import(client, token, [{"short": "ABC", "last_name": "Bauer", "first_name": "Anna"}])
    person = db.scalar(select(RosterPerson).where(RosterPerson.short == "ABC"))

    r1 = client.post(f"/admin/roster/{person.id}/toggle", data={"csrf_token": token})
    assert r1.json() == {"id": person.id, "voted": True}

    r2 = client.post(f"/admin/roster/{person.id}/toggle", data={"csrf_token": token})
    assert r2.json() == {"id": person.id, "voted": False}


def test_roster_entry_point_is_on_the_elections_overview_menu(client, db):
    admin_login(client)
    r = client.get("/admin")
    assert '/admin/roster"' in r.text


def test_wahlleiter_can_use_roster_without_admin_role(client, db):
    from tests.conftest import make_user
    make_user(db, "leiter", "geheim-test2", role="wahlleiter")
    token = admin_login(client, "leiter", "geheim-test2")
    r = _import(client, token, [{"short": "ABC", "last_name": "Bauer", "first_name": "Anna"}])
    assert r.status_code == 303
    assert db.scalar(select(RosterPerson).where(RosterPerson.short == "ABC")) is not None
