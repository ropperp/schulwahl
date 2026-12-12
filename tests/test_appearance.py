"""Design-Einstellungen (Farben) und Footer-Konfiguration - damit die Software auch ohne Code-Änderung für andere
Schulen nutzbar ist (Primär-/Akzentfarbe, Footer-Text/Kontakt/Links, PDF-Protokoll-Fußzeile)."""
import re

from app import settings as app_settings
from tests.conftest import admin_login


def test_claim_timeout_minutes_can_be_saved_and_defaults_to_ten(client, db):
    assert app_settings.get()["claim_timeout_minutes"] == 10
    token = admin_login(client)
    r = client.post("/admin/settings", data={"csrf_token": token, "school_name": "S", "claim_timeout_minutes": "5"})
    assert r.status_code == 303
    assert app_settings.get()["claim_timeout_minutes"] == 5


def test_claim_timeout_minutes_rejects_out_of_range_values(client, db):
    token = admin_login(client)
    r = client.post("/admin/settings",
                    data={"csrf_token": token, "school_name": "S", "claim_timeout_minutes": "200"})
    assert r.status_code == 303
    page = client.get("/admin/settings")
    assert "zwischen 0 und 180 Minuten" in page.text
    assert app_settings.get()["claim_timeout_minutes"] == 10  # nichts gespeichert


def test_theme_css_reflects_saved_colors(client, db):
    token = admin_login(client)
    r = client.post("/admin/settings/design", data={"csrf_token": token, "color_dark": "#112233",
                                                     "color_accent": "#445566", "color_text": "#000000"})
    assert r.status_code == 303
    css = client.get("/theme.css").text
    assert "--head: #112233" in css
    assert "--accent: #445566" in css
    assert "--head-text: #000000" in css and "--btn-text: #000000" in css


def test_design_settings_reject_invalid_hex(client, db):
    token = admin_login(client)
    r = client.post("/admin/settings/design", data={"csrf_token": token, "color_dark": "blau",
                                                     "color_accent": "#445566", "color_text": "#ffffff"})
    assert r.status_code == 303
    page = client.get("/admin/settings/design")
    assert "Bitte gültige Farben" in page.text
    assert app_settings.get()["color_dark"] == app_settings.DEFAULT_COLOR_DARK  # nichts gespeichert


def test_design_settings_requires_text_color_too(client, db):
    token = admin_login(client)
    r = client.post("/admin/settings/design", data={"csrf_token": token, "color_dark": "#112233",
                                                     "color_accent": "#445566"})
    assert r.status_code == 303
    page = client.get("/admin/settings/design")
    assert "Bitte gültige Farben" in page.text


def test_design_settings_reset_restores_defaults(client, db):
    token = admin_login(client)
    client.post("/admin/settings/design", data={"csrf_token": token, "color_dark": "#112233",
                                                 "color_accent": "#445566", "color_text": "#000000"})
    assert app_settings.get()["color_dark"] == "#112233"
    r = client.post("/admin/settings/design/reset", data={"csrf_token": token})
    assert r.status_code == 303
    cfg = app_settings.get()
    assert cfg["color_dark"] == app_settings.DEFAULT_COLOR_DARK
    assert cfg["color_accent"] == app_settings.DEFAULT_COLOR_ACCENT
    assert cfg["color_text"] == app_settings.DEFAULT_COLOR_TEXT


def test_design_settings_warns_on_low_contrast_but_still_saves(client, db):
    """Weiße Schrift auf einer hellen Akzentfarbe (z. B. Gelb) wäre kaum lesbar - Hinweis, aber kein Blocker."""
    token = admin_login(client)
    r = client.post("/admin/settings/design", data={"csrf_token": token, "color_dark": "#002f45",
                                                     "color_accent": "#eedd00", "color_text": "#ffffff"})
    assert r.status_code == 303
    page = client.get("/admin/settings/design")
    assert "wenig Kontrast" in page.text
    assert app_settings.get()["color_accent"] == "#eedd00"  # trotzdem gespeichert


def test_design_settings_dark_text_fixes_low_contrast_on_light_accent(client, db):
    """Genau der vom Benutzer gemeldete Fall: Gelbe Primär-/Akzentfarbe + schwarze statt weißer Schrift -> kein
    Kontrast-Hinweis mehr (mit weißer Schrift aus dem vorigen Test wäre das kaum lesbar gewesen)."""
    token = admin_login(client)
    r = client.post("/admin/settings/design", data={"csrf_token": token, "color_dark": "#eedd00",
                                                     "color_accent": "#eedd00", "color_text": "#000000"})
    assert r.status_code == 303
    page = client.get("/admin/settings/design")
    assert "wenig Kontrast" not in page.text


def test_contrast_ratio_matches_known_wcag_values():
    assert abs(app_settings.contrast_ratio("#ffffff", "#000000") - 21.0) < 0.1
    assert abs(app_settings.contrast_ratio("#ffffff", "#ffffff") - 1.0) < 0.01


def test_footer_settings_round_trip_appears_on_public_page(client, db):
    token = admin_login(client)
    r = client.post("/admin/settings/footer", data={
        "csrf_token": token, "footer_description": "Testbeschreibung", "footer_address": "Musterweg 1\n1234 Musterort",
        "footer_phone": "+43 1 2345678", "footer_email": "info@musterschule.at",
        "footer_website_url": "https://musterschule.at", "footer_contact_url": "https://musterschule.at/kontakt",
        "footer_impressum_url": "https://musterschule.at/impressum", "footer_datenschutz_url": "https://musterschule.at/datenschutz",
    })
    assert r.status_code == 303
    html = client.get("/").text
    assert "Testbeschreibung" in html
    assert "Musterweg 1" in html and "1234 Musterort" in html
    assert "+43 1 2345678" in html and "info@musterschule.at" in html
    assert 'href="https://musterschule.at"' in html
    assert 'href="https://musterschule.at/kontakt"' in html
    assert "htl1-klagenfurt.at" not in html  # alte HTL1-Vorgabe ist komplett ersetzt


def test_footer_settings_reject_non_http_link(client, db):
    token = admin_login(client)
    r = client.post("/admin/settings/footer", data={
        "csrf_token": token, "footer_website_url": "javascript:alert(1)",
    })
    assert r.status_code == 303
    page = client.get("/admin/settings/footer")
    assert "http:// oder https://" in page.text
    assert "javascript:" not in client.get("/").text


def test_protocol_form_footer_uses_configured_contact_details(client, db, election):
    token = admin_login(client)
    client.post("/admin/settings/footer", data={
        "csrf_token": token, "footer_address": "Musterweg 1\n1234 Musterort",
        "footer_phone": "+43 1 2345678", "footer_email": "info@musterschule.at",
    })
    client.post(f"/admin/elections/{election.id}/close", data={"csrf_token": token})
    r = client.get(f"/admin/elections/{election.id}/protocol-form.pdf")
    assert r.status_code == 200 and r.content.startswith(b"%PDF")
    import shutil
    import subprocess
    if shutil.which("pdftotext"):
        text = subprocess.run(["pdftotext", "-", "-"], input=r.content, capture_output=True, check=True) \
            .stdout.decode("utf-8", "replace")
        assert "Musterweg 1" in text
        assert "+43 1 2345678" in text
        assert "info@musterschule.at" in text
        assert "htl1-klagenfurt" not in text
