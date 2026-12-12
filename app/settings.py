"""Einstellungen aus der Datenbank (Schulname, Logo, QR-Adresse, Design, Footer) mit kurzem Prozess-Cache.

Der Cache läuft nach wenigen Sekunden ab, damit mehrere Worker-Prozesse Änderungen zeitnah übernehmen.
"""
import re
import time
from urllib.parse import urlsplit

from sqlalchemy.orm import Session

from . import config
from .db import SessionLocal
from .models import Image, Setting
from .pdfs import DEFAULT_FONT_SIZES, DEFAULT_SPACING

CACHE_SECONDS = 5

_cache: dict | None = None
_loaded_at = 0.0

# Vorgabefarben (HTL-1-Designrichtlinien, siehe static/style.css) - ändert niemand etwas, bleibt alles wie bisher.
DEFAULT_COLOR_DARK = "#002f45"
DEFAULT_COLOR_ACCENT = "#0088ad"
DEFAULT_COLOR_TEXT = "#ffffff"  # Schrift auf Buttons/Kopf-/Fußzeile - weiß passt zu den Vorgabefarben oben

# Nach so vielen Minuten ohne Stimmabgabe gibt ein "ausgegebener" (claimed/used), aber nie abgestimmter Code/
# Token sich automatisch wieder frei (siehe services.release_stale_claims) - 0 schaltet das ab.
DEFAULT_CLAIM_TIMEOUT_MINUTES = 10

# Vorgabe-Footer (bisheriger, fest eingetragener HTL1-Inhalt) - als Standardwert, nicht mehr fix im Template.
DEFAULT_FOOTER = {
    "description": "Plattform für die Schulsprecher- und Abteilungssprecherwahl der HTL 1 Lastenstraße. Wahl, "
                   "Auswertung und Archiv an einem Ort – geheim und nachvollziehbar.",
    "address": "Lastenstraße 1\n9020 Klagenfurt am Wörthersee",
    "phone": "+43 463 56224",
    "email": "office@htl1-klagenfurt.at",
    "website_url": "https://htl1-klagenfurt.at",
    "contact_url": "https://htl1-klagenfurt.at/kontakt/",
    "impressum_url": "https://htl1-klagenfurt.at/impressum",
    "datenschutz_url": "https://htl1-klagenfurt.at/datenschutz/",
}

_HEX_RE = re.compile(r"^#[0-9a-fA-F]{6}$")


def valid_hex_color(raw: str) -> str | None:
    """Prüft eine Farbe im Format `#rrggbb`; None, wenn ungültig."""
    raw = (raw or "").strip()
    return raw if _HEX_RE.match(raw) else None


def _hex_to_rgb(h: str) -> tuple[int, int, int]:
    """Wandelt `#rrggbb` in ein (r, g, b)-Tupel (0..255)."""
    h = h.lstrip("#")
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def _rgb_to_hex(rgb: tuple[int, int, int]) -> str:
    """Wandelt ein (r, g, b)-Tupel in `#rrggbb` zurück."""
    return "#%02x%02x%02x" % rgb


def _mix(hex_color: str, target: tuple[int, int, int], amount: float) -> str:
    """Mischt eine Farbe in Richtung `target` (z. B. Schwarz oder Weiß) um `amount` (0..1)."""
    r, g, b = _hex_to_rgb(hex_color)
    tr, tg, tb = target
    return _rgb_to_hex((round(r + (tr - r) * amount), round(g + (tg - g) * amount), round(b + (tb - b) * amount)))


def _relative_luminance(hex_color: str) -> float:
    """Relative Leuchtdichte nach WCAG (für den Kontrast-Hinweis)."""
    def chan(c: int) -> float:
        """Linearisiert einen Farbkanal (0..255) nach der WCAG-Formel."""
        c = c / 255
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    r, g, b = _hex_to_rgb(hex_color)
    return 0.2126 * chan(r) + 0.7152 * chan(g) + 0.0722 * chan(b)


def contrast_ratio(hex1: str, hex2: str) -> float:
    """Kontrastverhältnis zweier Farben nach WCAG (1..21; höher = mehr Kontrast)."""
    l1, l2 = _relative_luminance(hex1), _relative_luminance(hex2)
    lighter, darker = max(l1, l2), min(l1, l2)
    return (lighter + 0.05) / (darker + 0.05)


def theme_css(cfg: dict) -> str:
    """CSS-Variablen-Überschreibung für die gewählten Farben (`/theme.css`) - style.css definiert alle Werte schon
    als Vorgabe, hier kommen nur `--accent`/`--btn*`/`--primary`/`--head`/`--head-text`/`--glow` (hell UND dunkel)
    dazu, abgeleitet aus den drei gewählten Farben (Akzent hell/dunkel abgestuft wie in den Vorgabewerten, Primärfarbe
    im Dunkelmodus zum Lesen aufgehellt). Alles andere (Hintergrund, Schrift, Abteilungsfarben) bleibt unverändert."""
    dark, accent, text = cfg["color_dark"], cfg["color_accent"], cfg["color_text"]
    btn, btn_hover, primary = _mix(accent, (0, 0, 0), .09), _mix(accent, (0, 0, 0), .22), _mix(accent, (0, 0, 0), .17)
    dark_primary = _mix(accent, (255, 255, 255), .45)
    ar, ag, ab = _hex_to_rgb(accent)
    return (
        f':root {{ --accent: {accent}; --btn: {btn}; --btn-hover: {btn_hover}; --btn-text: {text}; '
        f'--primary: {primary}; --head: {dark}; --head-text: {text}; --glow: rgba({ar}, {ag}, {ab}, .35); }}\n'
        f':root:not([data-theme="light"]) {{ --primary: {dark_primary}; --glow: rgba({ar}, {ag}, {ab}, .55); }}\n'
        f':root[data-theme="dark"] {{ --primary: {dark_primary}; --glow: rgba({ar}, {ag}, {ab}, .55); }}\n'
    )


def _protocol_font(rows: dict, key: str) -> float:
    """Liest eine Protokoll-Schriftgröße aus den Einstellungen; Vorgabewert, wenn nichts/Ungültiges hinterlegt ist."""
    raw = rows.get(f"protocol_font_{key}", "")
    try:
        n = float(raw)
    except ValueError:
        return DEFAULT_FONT_SIZES[key]
    return n if 6 <= n <= 40 else DEFAULT_FONT_SIZES[key]


def _protocol_spacing(rows: dict, key: str) -> float:
    """Liest einen Protokoll-Abstand (mm) aus den Einstellungen; Vorgabewert, wenn nichts/Ungültiges hinterlegt ist."""
    raw = rows.get(f"protocol_space_{key}", "")
    try:
        n = float(raw)
    except ValueError:
        return DEFAULT_SPACING[key]
    return n if 0 <= n <= 30 else DEFAULT_SPACING[key]


def _claim_timeout_minutes(rows: dict) -> int:
    """Liest `claim_timeout_minutes` (0..180, 0 = deaktiviert); Vorgabewert, wenn nichts/Ungültiges hinterlegt ist."""
    raw = rows.get("claim_timeout_minutes", "")
    try:
        n = int(raw)
    except ValueError:
        return DEFAULT_CLAIM_TIMEOUT_MINUTES
    return n if 0 <= n <= 180 else DEFAULT_CLAIM_TIMEOUT_MINUTES


def get() -> dict:
    """Aktuelle Einstellungen (Schulname, Logo, QR-Adresse, Design, Footer, Protokoll); für 5 Sekunden zwischengespeichert."""
    global _cache, _loaded_at
    if _cache is None or time.monotonic() - _loaded_at > CACHE_SECONDS:
        with SessionLocal() as db:
            rows = {s.key: s.value for s in db.query(Setting).all()}
        logo = rows.get("logo_image_id", "")
        protocol_logo = rows.get("protocol_logo_image_id", "")
        _cache = {"school_name": rows.get("school_name") or config.SCHOOL_NAME,
                  "logo_id": int(logo) if logo.isdigit() else None,
                  "protocol_logo_id": int(protocol_logo) if protocol_logo.isdigit() else None,
                  "public_url": rows.get("public_url") or config.PUBLIC_URL,
                  "color_dark": valid_hex_color(rows.get("color_dark", "")) or DEFAULT_COLOR_DARK,
                  "color_accent": valid_hex_color(rows.get("color_accent", "")) or DEFAULT_COLOR_ACCENT,
                  "color_text": valid_hex_color(rows.get("color_text", "")) or DEFAULT_COLOR_TEXT,
                  "footer": {k: (rows[f"footer_{k}"] if f"footer_{k}" in rows else default)
                            for k, default in DEFAULT_FOOTER.items()},
                  "protocol_location": rows.get("protocol_location", "")[:100],
                  "protocol_fonts": {k: _protocol_font(rows, k) for k in DEFAULT_FONT_SIZES},
                  "protocol_spacing": {k: _protocol_spacing(rows, k) for k in DEFAULT_SPACING},
                  "claim_timeout_minutes": _claim_timeout_minutes(rows)}
        _loaded_at = time.monotonic()
    return _cache


def invalidate() -> None:
    """Zwischenspeicher verwerfen (nach dem Speichern)."""
    global _cache
    _cache = None


def protocol_footer_text(cfg: dict) -> str:
    """Einzeilige Kontaktzeile fürs Papierform-Protokoll (`pdfs.official_protocol_pdf`), aus denselben Angaben wie

    der Website-Footer - Adresse (Zeilenumbrüche zu Kommas geglättet), Telefon, E-Mail, durch Leerraum getrennt.
    """
    f = cfg["footer"]
    parts = [f["address"].replace("\n", ", ").strip(", ")]
    if f["phone"]:
        parts.append(f"Tel: {f['phone']}")
    if f["email"]:
        parts.append(f["email"])
    return "    ".join(p for p in parts if p)


def public_url(request=None) -> str:
    """Adresse, die in die QR-Codes geschrieben wird (Einstellung, sonst .env, sonst die aktuelle Adresse)."""
    url = get()["public_url"]
    if not url and request is not None:
        url = str(request.base_url)
    return url.rstrip("/")


def clean_public_url(raw: str) -> tuple[str | None, str | None]:
    """Prüft die QR-Adresse. Gibt (bereinigte Adresse, Fehlermeldung) zurück."""
    raw = raw.strip().rstrip("/")
    if not raw:
        return None, "Bitte eine Adresse angeben, z. B. https://wahl.meineschule.at"
    if len(raw) > 200 or any(c.isspace() or ord(c) < 32 for c in raw):
        return None, "Die Adresse ist ungültig."
    try:
        parts = urlsplit(raw)
        host, port = parts.hostname, parts.port
    except ValueError:
        return None, "Die Adresse ist ungültig."
    if parts.scheme not in ("http", "https") or not host:
        return None, "Die Adresse muss mit https:// (oder http://) beginnen, z. B. https://wahl.meineschule.at"
    if parts.username or parts.password or parts.path or parts.query or parts.fragment:
        return None, "Bitte nur die Hauptadresse ohne Pfad, Parameter oder Zugangsdaten angeben."
    if any(not (c.isalnum() or c in ".-") for c in host):
        return None, "Der Rechnername enthält ungültige Zeichen."
    return f"{parts.scheme}://{host}{':' + str(port) if port else ''}", None


def _set(db: Session, key: str, value: str) -> None:
    """Setzt einen Einstellungswert (legt die Zeile bei Bedarf an), ohne zu committen."""
    row = db.get(Setting, key)
    if row is None:
        db.add(Setting(key=key, value=value))
    else:
        row.value = value


def save(db: Session, school_name: str, logo: tuple[bytes, str] | None = None, remove_logo: bool = False,
         public_url: str | None = None, protocol_logo: tuple[bytes, str] | None = None,
         remove_protocol_logo: bool = False, protocol_location: str | None = None,
         protocol_fonts: dict[str, float] | None = None, protocol_spacing: dict[str, float] | None = None,
         colors: dict[str, str] | None = None, footer: dict[str, str] | None = None,
         claim_timeout_minutes: int | None = None) -> None:
    """Speichert Schulname, optional Logo(s), QR-Adresse, Design-Farben, Footer und Protokoll-Einstellungen;

    committet (auch andere offene Änderungen derselben Sitzung).
    """
    cfg = get()
    _set(db, "school_name", school_name)
    if public_url is not None:
        _set(db, "public_url", public_url)
    if claim_timeout_minutes is not None:
        _set(db, "claim_timeout_minutes", str(claim_timeout_minutes))
    if protocol_location is not None:
        _set(db, "protocol_location", protocol_location)
    if protocol_fonts:
        for key, value in protocol_fonts.items():
            _set(db, f"protocol_font_{key}", str(value))
    if protocol_spacing:
        for key, value in protocol_spacing.items():
            _set(db, f"protocol_space_{key}", str(value))
    if colors:
        for key in ("color_dark", "color_accent", "color_text"):
            if key in colors:
                _set(db, key, colors[key])
    if footer:
        for key in DEFAULT_FOOTER:
            if key in footer:
                _set(db, f"footer_{key}", footer[key])
    if logo or remove_logo:
        if cfg["logo_id"]:
            db.query(Image).filter(Image.id == cfg["logo_id"]).delete()
        if logo:
            img = Image(data=logo[0], content_type=logo[1])
            db.add(img)
            db.flush()
            _set(db, "logo_image_id", str(img.id))
        else:
            _set(db, "logo_image_id", "")
    if protocol_logo or remove_protocol_logo:
        if cfg["protocol_logo_id"]:
            db.query(Image).filter(Image.id == cfg["protocol_logo_id"]).delete()
        if protocol_logo:
            img = Image(data=protocol_logo[0], content_type=protocol_logo[1])
            db.add(img)
            db.flush()
            _set(db, "protocol_logo_image_id", str(img.id))
        else:
            _set(db, "protocol_logo_image_id", "")
    db.commit()
    invalidate()
