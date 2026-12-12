"""Einstellungen (nur Administratoren): Schulname, Logo, Adresse im QR-Code, Protokoll-Gestaltung."""
from types import SimpleNamespace

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response
from sqlalchemy.orm import Session

from .. import images
from .. import settings as app_settings
from ..db import get_db
from ..models import Image
from ..pdfs import DEFAULT_FONT_SIZES, DEFAULT_SPACING, official_protocol_pdf
from ..security import admin_form, audit, require_admin
from ..timeutil import utcnow
from ..web import flash, render
from .common import go

router = APIRouter(prefix="/admin")


@router.get("/settings")
def settings_page(request: Request, _=Depends(require_admin)):
    """Einstellungen: Schulname, Logo, Adresse im QR-Code (nur Administrator)."""
    return render(request, "admin_settings.html", cfg=app_settings.get(), tab=None, error=None,
                  qr_url=app_settings.public_url(request))


@router.post("/settings")
def settings_save(request: Request, form=Depends(admin_form), db: Session = Depends(get_db)):
    """Speichert die Einstellungen (Adresse und Logo werden streng geprüft) und protokolliert die Änderung."""
    name = str(form.get("school_name", "")).strip()[:100]
    if not name:
        flash(request, "Bitte einen Schulnamen angeben.", "error")
        return go("/admin/settings")
    url, problem = None, None
    if form.get("public_url") is not None:
        url, problem = app_settings.clean_public_url(str(form.get("public_url")))
    if problem:
        flash(request, problem, "error")
        return go("/admin/settings")
    try:
        timeout = int(str(form.get("claim_timeout_minutes", app_settings.DEFAULT_CLAIM_TIMEOUT_MINUTES)))
    except ValueError:
        timeout = -1
    if not 0 <= timeout <= 180:
        flash(request, "Die Zeitspanne zur automatischen Freigabe muss zwischen 0 und 180 Minuten liegen.", "error")
        return go("/admin/settings")
    logo = None
    try:
        raw = images.read_upload(form.get("logo"))
        logo = images.process(raw, "logo") if raw else None
    except images.ImageError as err:
        flash(request, str(err), "error")
        return go("/admin/settings")
    changed_url = url is not None and url != app_settings.get()["public_url"]
    app_settings.save(db, name, logo, remove_logo=bool(form.get("remove_logo")), public_url=url,
                      claim_timeout_minutes=timeout)
    audit(db, request, "settings_changed", f"QR-Adresse: {url}" if changed_url else "")
    db.commit()
    flash(request, "Einstellungen gespeichert." + (
        " Bereits gedruckte Zettel behalten die alte Adresse im QR-Code." if changed_url else ""))
    return go("/admin/settings")


@router.get("/settings/design")
def design_settings_page(request: Request, _=Depends(require_admin)):
    """Reiter „Design“: Primär-, Akzent- und Schriftfarbe, mit Kontrast-Hinweis und „Standard wiederherstellen“."""
    cfg = app_settings.get()
    contrast_dark = round(app_settings.contrast_ratio(cfg["color_dark"], cfg["color_text"]), 1)
    contrast_accent = round(app_settings.contrast_ratio(cfg["color_accent"], cfg["color_text"]), 1)
    return render(request, "admin_settings_design.html", cfg=cfg, contrast_dark=contrast_dark,
                 contrast_accent=contrast_accent,
                 defaults={"color_dark": app_settings.DEFAULT_COLOR_DARK,
                           "color_accent": app_settings.DEFAULT_COLOR_ACCENT,
                           "color_text": app_settings.DEFAULT_COLOR_TEXT})


@router.post("/settings/design")
def design_settings_save(request: Request, form=Depends(admin_form), db: Session = Depends(get_db)):
    """Speichert Primär-, Akzent- und Schriftfarbe; warnt (aber blockiert nicht) bei zu schwachem Kontrast

    zwischen Schriftfarbe und Primär-/Akzentfarbe (z. B. weiße Schrift auf einer hellen Akzentfarbe wie Gelb)."""
    dark = app_settings.valid_hex_color(str(form.get("color_dark", "")))
    accent = app_settings.valid_hex_color(str(form.get("color_accent", "")))
    text = app_settings.valid_hex_color(str(form.get("color_text", "")))
    if not dark or not accent or not text:
        flash(request, "Bitte gültige Farben im Format #rrggbb angeben.", "error")
        return go("/admin/settings/design")
    app_settings.save(db, app_settings.get()["school_name"],
                      colors={"color_dark": dark, "color_accent": accent, "color_text": text})
    audit(db, request, "settings_changed", "Design-Farben")
    db.commit()
    warnings = []
    if app_settings.contrast_ratio(dark, text) < 3:
        warnings.append("Die Schriftfarbe hat wenig Kontrast zur Primärfarbe im Kopf-/Fußbereich - schwer lesbar.")
    if app_settings.contrast_ratio(accent, text) < 3:
        warnings.append("Die Schriftfarbe hat wenig Kontrast zur Akzentfarbe auf Buttons - schwer lesbar.")
    flash(request, "Design gespeichert." + ((" Achtung: " + " ".join(warnings)) if warnings else ""),
         "error" if warnings else "ok")
    return go("/admin/settings/design")


@router.post("/settings/design/reset")
def design_settings_reset(request: Request, form=Depends(admin_form), db: Session = Depends(get_db)):
    """Setzt Primär-, Akzent- und Schriftfarbe auf die HTL-1-Vorgabewerte zurück."""
    app_settings.save(db, app_settings.get()["school_name"],
                      colors={"color_dark": app_settings.DEFAULT_COLOR_DARK,
                              "color_accent": app_settings.DEFAULT_COLOR_ACCENT,
                              "color_text": app_settings.DEFAULT_COLOR_TEXT})
    audit(db, request, "settings_changed", "Design-Farben zurückgesetzt")
    db.commit()
    flash(request, "Design auf die Vorgabe zurückgesetzt.")
    return go("/admin/settings/design")


@router.get("/settings/footer")
def footer_settings_page(request: Request, _=Depends(require_admin)):
    """Reiter „Footer“: Beschreibung, Kontaktangaben und die vier externen Links am Seitenende."""
    return render(request, "admin_settings_footer.html", cfg=app_settings.get())


_FOOTER_LINK_KEYS = ("website_url", "contact_url", "impressum_url", "datenschutz_url")


@router.post("/settings/footer")
def footer_settings_save(request: Request, form=Depends(admin_form), db: Session = Depends(get_db)):
    """Speichert Footer-Text, Kontaktangaben und Links (je max. 200 Zeichen). Die vier Links müssen mit http(s)://

    beginnen - sonst könnte z. B. ein `javascript:`-Link im öffentlichen Footer landen und bei jedem Klick laufen.
    """
    footer = {
        "description": str(form.get("footer_description", "")).strip()[:300],
        "address": str(form.get("footer_address", "")).strip()[:200],
        "phone": str(form.get("footer_phone", "")).strip()[:40],
        "email": str(form.get("footer_email", "")).strip()[:200],
    }
    for key in _FOOTER_LINK_KEYS:
        url = str(form.get(f"footer_{key}", "")).strip()[:200]
        if url and not (url.startswith("http://") or url.startswith("https://")):
            flash(request, "Die Links müssen mit http:// oder https:// beginnen.", "error")
            return go("/admin/settings/footer")
        footer[key] = url
    app_settings.save(db, app_settings.get()["school_name"], footer=footer)
    audit(db, request, "settings_changed", "Footer")
    db.commit()
    flash(request, "Footer gespeichert.")
    return go("/admin/settings/footer")


@router.get("/settings/protocol-logo")
def protocol_logo_preview(db: Session = Depends(get_db), _=Depends(require_admin)):
    """Vorschau des farbigen Protokoll-Logos auf der Einstellungsseite (nur Administrator)."""
    cfg = app_settings.get()
    img = db.get(Image, cfg["protocol_logo_id"]) if cfg["protocol_logo_id"] else None
    if img is None:
        raise HTTPException(404, "Kein Logo")
    return Response(img.data, media_type=img.content_type, headers={"Cache-Control": "no-store"})


@router.get("/settings/protocol")
def protocol_settings_page(request: Request, _=Depends(require_admin)):
    """Reiter „Protokollbearbeitung“: Protokoll-Logo, Ort und Schriftgrößen des Papierform-Protokolls."""
    return render(request, "admin_settings_protocol.html", cfg=app_settings.get())


def _font_from_form(form, key: str) -> float:
    """Liest eine Schriftgröße aus dem Formular; bei ungültiger/fehlender Eingabe der Vorgabewert, sonst 6-40 pt begrenzt."""
    raw = str(form.get(f"protocol_font_{key}", "")).strip()
    try:
        n = float(raw)
    except ValueError:
        return DEFAULT_FONT_SIZES[key]
    return max(6.0, min(40.0, n))


def _spacing_from_form(form, key: str) -> float:
    """Liest einen Abstand (mm) aus dem Formular; bei ungültiger/fehlender Eingabe der Vorgabewert, sonst 0-30 mm begrenzt."""
    raw = str(form.get(f"protocol_space_{key}", "")).strip()
    try:
        n = float(raw)
    except ValueError:
        return DEFAULT_SPACING[key]
    return max(0.0, min(30.0, n))


@router.post("/settings/protocol")
def protocol_settings_save(request: Request, form=Depends(admin_form), db: Session = Depends(get_db)):
    """Speichert Protokoll-Logo, Ort und Schriftgrößen für das Papierform-Protokoll."""
    protocol_logo = None
    try:
        raw_svg = images.read_svg_upload(form.get("protocol_logo"))
        protocol_logo = (images.process_svg(raw_svg), "image/svg+xml") if raw_svg else None
    except images.ImageError as err:
        flash(request, str(err), "error")
        return go("/admin/settings/protocol")
    location = str(form.get("protocol_location", "")).strip()[:100]
    fonts = {key: _font_from_form(form, key) for key in DEFAULT_FONT_SIZES}
    spacing = {key: _spacing_from_form(form, key) for key in DEFAULT_SPACING}
    app_settings.save(db, app_settings.get()["school_name"], protocol_logo=protocol_logo,
                      remove_protocol_logo=bool(form.get("remove_protocol_logo")), protocol_location=location,
                      protocol_fonts=fonts, protocol_spacing=spacing)
    audit(db, request, "settings_changed", "Protokoll-Gestaltung")
    db.commit()
    flash(request, "Protokoll-Einstellungen gespeichert.")
    return go("/admin/settings/protocol")


def _preview_results() -> list[dict]:
    """Zwei Beispiel-Wahlgänge (Schulsprecher/in, Abteilungssprecher/in) mit Testwerten für die Protokoll-Vorschau."""
    def cand(cid, name, info, votes):
        """Baut eine Beispiel-Kandidat/in mit Stimmenzahl (candidate, votes)."""
        return SimpleNamespace(id=cid, name=name, info=info), votes

    school = [cand(1, "Anna Musterfrau", "5AHET", 70), cand(2, "Ben Beispiel", "4BHMES", 55),
             cand(3, "Clara Testweis", "4BHMES", 20)]
    dept = [cand(4, "David Probe", "4AHET", 40), cand(5, "Erna Muster", "5AHET", 18)]
    race_school = SimpleNamespace(title="Schulsprecher/in", department_id=None, runoff_kind="")
    race_dept = SimpleNamespace(title="Abteilungssprecher/in", department_id=1, runoff_kind="")

    def build(race, cands, department, invalid):
        """Baut ein Ergebnis-Dict für `official_protocol_pdf`, wie `compute_results` es sonst liefert."""
        rows = [{"candidate": c, "votes": v} for c, v in cands]
        rows.sort(key=lambda r: (-r["votes"], r["candidate"].name.lower()))
        winner = rows[0]["candidate"] if rows else None
        deputy = rows[1]["candidate"] if len(rows) > 1 else None
        return {"race": race, "department": department, "mode": "", "rows": rows, "winner": winner, "deputy": deputy,
               "decision": "", "plan": [], "plan_kind": "speaker", "invalid": invalid}

    return [build(race_school, school, None, 4), build(race_dept, dept, "Elektrotechnik", 2)]


@router.post("/settings/protocol/preview")
def protocol_settings_preview(request: Request, form=Depends(admin_form), db: Session = Depends(get_db)):
    """Protokoll-Vorschau mit Testdaten anhand der (noch nicht gespeicherten) Formularwerte."""
    logo = None
    upload = form.get("protocol_logo")
    if upload is not None and getattr(upload, "filename", ""):
        try:
            raw_svg = images.read_svg_upload(upload)
            logo = images.process_svg(raw_svg) if raw_svg else None
        except images.ImageError as err:
            flash(request, str(err), "error")
            return go("/admin/settings/protocol")
    cfg = app_settings.get()
    if logo is None and cfg["protocol_logo_id"]:
        img = db.get(Image, cfg["protocol_logo_id"])
        logo = img.data if img else None
    location = str(form.get("protocol_location", "")).strip()[:100]
    fonts = {key: _font_from_form(form, key) for key in DEFAULT_FONT_SIZES}
    spacing = {key: _spacing_from_form(form, key) for key in DEFAULT_SPACING}
    election = SimpleNamespace(name="Vorschau", closed_at=utcnow(), end_at=utcnow(), show_class=True)
    pdf = official_protocol_pdf(election, _preview_results(), cfg["school_name"], logo, "Mia Mustermann",
                                witnesses=["Max Beispiel", "Lena Beispiel"], location=location, font_sizes=fonts,
                                spacing=spacing, footer_text=app_settings.protocol_footer_text(cfg))
    return Response(pdf, media_type="application/pdf",
                    headers={"Content-Disposition": 'inline; filename="protokoll-vorschau.pdf"'})
