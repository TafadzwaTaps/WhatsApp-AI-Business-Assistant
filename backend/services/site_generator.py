"""
services/site_generator.py
══════════════════════════
Professional Website Generator — generates a complete, multi-section branded
website for any WaziBot business from their existing data.

PLACEMENT: backend/services/site_generator.py

Called by:
  routes/marketplace_routes.py  GET /site/{slug}

No AI API calls — uses template rendering from existing business data.
Falls back gracefully if data is unavailable.
Never modifies any existing data.

Phases implemented:
  1  Website structure (nav, hero, business info, about, contact)
  2  Theme presets  (dark-modern / light-clean / vibrant / warm / minimal / luxury)
  3  Design customization (color, font, layout)
  4  Page builder toggles (show_hours, show_location, show_reviews, show_gallery,
                           enable_ordering)
  5  Product cards with description + order button
  6  Category filter pills
  7  About section (from features_json.site_generator.description, fallback generated)
  8  Reviews section (from user_memory.last_rating — real customer ratings)
  9  Gallery (product images)
 10  Sticky WhatsApp button
 11  SEO (title, meta, OG, JSON-LD LocalBusiness)
 12  Architecture ready for custom domains / AI content / bookings / payments
"""
from __future__ import annotations

import contextvars
import logging
import html as _html_escape
import json
import re
from typing import Optional
from urllib.parse import quote

log = logging.getLogger("wazibot")


# ── Dynamic-content translation registry ────────────────────────────────────
# Translation fix (site-generator half): the static SITE_I18N dict below only
# ever covered ~21 fixed UI chrome labels (nav/buttons/section titles) — real
# business-supplied content (the About description, product/service
# descriptions) was ALWAYS rendered once in whatever language it was typed
# in and never touched by the language switcher. That's the main reason the
# audit found "only a few labels translate".
#
# Fix: section-builder functions that touch business-supplied free text call
# `_register_dynamic_text(key, raw_text, business_id)` and place `key` on a
# `data-i18n-dyn="key"` span around the (still server-rendered, still in the
# source language) text. `generate_site_html()` brackets one page's
# generation with `_dyn_i18n_start()` / `_dyn_i18n_collect_and_translate()`;
# the latter runs every registered string through
# services.translation_service (Argos Translate, lazy/optional — see that
# module) for every supported language and returns a
# `{lang: {key: translated_text}}` blob that gets embedded as
# `WZ_I18N_DYNAMIC` alongside the existing `WZ_I18N`, with the client-side
# switcher in `_i18n_script()` extended to also swap `[data-i18n-dyn]`
# elements from it. A `contextvars.ContextVar` (not a plain module dict) is
# used deliberately — this module's render function can be invoked
# concurrently for different businesses on different request threads, and a
# shared mutable dict would let one business's registered strings leak into
# another's translation pass.
_dyn_i18n_ctx: "contextvars.ContextVar[dict | None]" = contextvars.ContextVar("dyn_i18n", default=None)


_site_lang_ctx: "contextvars.ContextVar[str]" = contextvars.ContextVar("site_lang", default="en")
_dyn_status_ctx: "contextvars.ContextVar[dict | None]" = contextvars.ContextVar("dyn_status", default=None)

# Work bounds for one page render (translation is CPU-heavy and runs on the
# request path): beyond these, strings are left in their original language and
# the page is reported as "partial" instead of silently hanging or lying.
_MAX_DYNAMIC_STRINGS = 60
_MAX_DYNAMIC_CHARS   = 1500


def _dyn_i18n_start(site_lang: str = "en") -> None:
    _dyn_i18n_ctx.set({})
    _site_lang_ctx.set(site_lang or "en")
    _dyn_status_ctx.set(None)


def _register_dynamic_text(key: str, text: str, business_id, source_lang: str | None = None) -> None:
    """Register a piece of text for translation. `source_lang=None` means
    "owner-written text" → the site's own language (the language the owner wrote
    in); pass "en" explicitly for WaziBot-generated English fallback copy. No-op
    (never raises) outside a _dyn_i18n_start()..collect() bracket or for empty text."""
    reg = _dyn_i18n_ctx.get()
    if reg is None or not text or not text.strip():
        return
    reg[key] = {"text": text, "business_id": business_id,
                "source_lang": source_lang or _site_lang_ctx.get()}


def _dyn_i18n_status() -> dict:
    """Outcome of the most recent collect: {"status": none|complete|partial|unavailable,
    "lang_ok": {lang: bool}, "failed": int, "skipped": int}."""
    return _dyn_status_ctx.get() or {"status": "none", "lang_ok": {}, "failed": 0, "skipped": 0}


def _dyn_i18n_collect_and_translate() -> dict:
    """End-of-render: translate every registered string into every supported
    site language (services.translation_service caches and falls back to the
    original text if Argos Translate / a language pair isn't available).

    HONEST about coverage: a language entry is only embedded for a key when the
    text was really translated (an unchanged multi-word result counts as a failed
    translation, not a success). Missing entries make the page fall back to the
    original text per element AND flip that language to "not fully translated" so
    the page can tell the visitor instead of pretending. Returns the
    {lang: {key: text}} shape _i18n_script() embeds as WZ_I18N_DYNAMIC."""
    reg = _dyn_i18n_ctx.get() or {}
    langs = [c for c, _, _ in SITE_I18N_LANGS]
    out: dict = {}
    lang_ok = {l: True for l in langs}
    failed = skipped = 0
    out_any = False                                  # did ANY string get a real translation?
    if reg:
        try:
            from services.translation_service import translate_for_all_languages
            for i, (key, meta) in enumerate(reg.items()):
                src = meta["source_lang"]
                if i >= _MAX_DYNAMIC_STRINGS or len(meta["text"]) > _MAX_DYNAMIC_CHARS:
                    skipped += 1
                    for l in langs:
                        if l != src:
                            lang_ok[l] = False
                    continue
                translations = translate_for_all_languages(
                    meta["text"], source_lang=src, business_id=meta["business_id"],
                )
                multiword = len(meta["text"].split()) >= 4
                for lang in langs:
                    t = translations.get(lang)
                    if lang == src:
                        out.setdefault(lang, {})[key] = meta["text"]
                    elif t and not (multiword and t.strip() == meta["text"].strip()):
                        out.setdefault(lang, {})[key] = t
                        if t.strip() != meta["text"].strip():      # an unchanged short string proves nothing
                            out_any = True
                    else:
                        lang_ok[lang] = False
                        failed += 1
        except Exception as exc:
            # Never let a translation-layer failure break site generation —
            # the page still renders correctly in its original language.
            log.warning("site_generator: dynamic translation pass failed: %s", exc)
            out = {}
            lang_ok = {l: False for l in langs}
    site_lang = _site_lang_ctx.get()
    others = [l for l in langs if l != site_lang]
    if not reg:
        status = "none"
    elif all(lang_ok[l] for l in others):
        status = "complete"
    elif not out_any:
        status = "unavailable"
    else:
        status = "partial"
    if status in ("partial", "unavailable"):
        log.warning("site_generator: dynamic translation %s  failed=%d skipped=%d", status, failed, skipped)
    _dyn_status_ctx.set({"status": status, "lang_ok": lang_ok, "failed": failed, "skipped": skipped})
    _dyn_i18n_ctx.set(None)
    return out


# ── Helpers ──────────────────────────────────────────────────────────────────

def _slug_to_name(slug: str) -> str:
    return slug.replace("-", " ")


def _name_to_slug(name: str) -> str:
    """'Flavoury Foods (Pvt) Ltd' -> 'flavoury-foods-pvt-ltd'"""
    import re as _re
    return _re.sub(r"[^a-z0-9]+", "-", (name or "").lower()).strip("-")


def _hex_darken(hex_colour: str, amount: int = 30) -> str:
    hex_colour = hex_colour.lstrip("#")
    if len(hex_colour) != 6:
        return "#009c3b"
    r, g, b = int(hex_colour[0:2], 16), int(hex_colour[2:4], 16), int(hex_colour[4:6], 16)
    r, g, b = max(0, r - amount), max(0, g - amount), max(0, b - amount)
    return f"#{r:02x}{g:02x}{b:02x}"


def _e(s: str) -> str:
    """HTML-escape a string safely."""
    return _html_escape.escape(str(s or ""))


def _wa_url(phone: str, text: str = "") -> str:
    """Build a wa.me URL. phone may include +263 prefix or be blank."""
    number = re.sub(r"[^\d]", "", phone or "")
    # SECURITY: percent-encode EVERYTHING (the old code only encoded space, ' and !,
    # so a business name containing  "  or  <  could break out of the href attribute
    # this URL is placed in). The result contains only URL-safe characters.
    encoded = quote(text or "", safe="")
    if number:
        return f"https://wa.me/{number}?text={encoded}"
    return f"https://wa.me/?text={encoded}"


# ── Schema probing (unchanged from existing code) ────────────────────────────

_ALWAYS_SAFE_FIELDS = "id,name,category,currency_symbol,features_json"
_OPTIONAL_FIELDS     = ("tagline", "logo_url", "theme_colour", "contact_phone",
                        "ecocash_number", "paypal_email", "use_shared_number",
                        "is_service_business", "working_hours_start",
                        "working_hours_end", "booking_lead_hrs")
_columns_cache: set | None = None

_ALWAYS_SAFE_PRODUCT_FIELDS = "id,name,price"
_OPTIONAL_PRODUCT_FIELDS    = ("description", "image_url", "category", "stock")
_product_columns_cache: set | None = None


def _get_businesses_columns() -> set:
    global _columns_cache
    if _columns_cache is None:
        try:
            from core.db import supabase
            res = supabase.table("businesses").select("*").limit(1).execute()
            _columns_cache = set(res.data[0].keys()) if res.data else set(_ALWAYS_SAFE_FIELDS.split(","))
        except Exception:
            _columns_cache = set()
    return _columns_cache


def _get_products_columns() -> set:
    global _product_columns_cache
    if _product_columns_cache is None:
        try:
            from core.db import supabase
            res = supabase.table("products").select("*").limit(1).execute()
            _product_columns_cache = set(res.data[0].keys()) if res.data else set(_ALWAYS_SAFE_PRODUCT_FIELDS.split(","))
        except Exception:
            _product_columns_cache = set()
    return _product_columns_cache


# ── Theme / Font / Layout presets (additive — existing sites unchanged) ───────

# ── Theme presets — 30 curated themes across 13 business categories ─────────
# Dict structure is backward-compatible with the original 6-theme version.
# "accent" = button/link colour (used as --brand in CSS).
# "accent_text" = text colour when placed on accent background.
# Custom accent colour can override "accent" via features_json.site_generator.accent_color.

def _theme(label, bg, surface, surface2, text, muted, border,
           header_bg, footer_bg, nav_text, nav_active, card_shadow,
           accent="#00c853", accent_text="#000"):
    return dict(label=label, bg=bg, surface=surface, surface2=surface2,
                text=text, muted=muted, border=border,
                header_bg=header_bg, footer_bg=footer_bg,
                nav_text=nav_text, nav_active=nav_active,
                card_shadow=card_shadow, accent=accent, accent_text=accent_text)

THEME_PRESETS = {
    # ── General (keep original keys for backward compat) ──────────────
    "dark_modern": _theme("Dark Modern",
        "#0a0a0a","#141414","#1e1e1e","#f0f0f0","#888","rgba(255,255,255,0.08)",
        "#141414","#0d0d0d","rgba(255,255,255,0.75)","#fff","rgba(0,0,0,0.5)",
        "#22c55e","#000"),
    "light_clean": _theme("Light Clean",
        "#fff","#f7f7f8","#eeeeef","#1a1a1a","#666","rgba(0,0,0,0.08)",
        "#fff","#f0f0f0","rgba(0,0,0,0.65)","#1a1a1a","rgba(0,0,0,0.08)",
        "#2563eb","#fff"),
    "minimal": _theme("Minimal",
        "#fafafa","#fff","#f0f0f0","#111","#777","rgba(0,0,0,0.06)",
        "#fafafa","#f0f0f0","rgba(0,0,0,0.55)","#111","rgba(0,0,0,0.06)",
        "#111","#fff"),
    "midnight_blue": _theme("Midnight Blue",
        "#0a0f1e","#101828","#1a2540","#e8edf5","#7a90b0","rgba(255,255,255,0.07)",
        "#101828","#080d18","rgba(232,237,245,0.65)","#e8edf5","rgba(0,0,0,0.5)",
        "#3b82f6","#fff"),
    "vibrant": _theme("Vibrant Purple",
        "#1a0f2e","#241541","#2e1b52","#f5f0ff","#a895c9","rgba(255,255,255,0.1)",
        "#241541","#140c23","rgba(245,240,255,0.7)","#f5f0ff","rgba(0,0,0,0.4)",
        "#8b5cf6","#fff"),

    # ── Food & Beverage ───────────────────────────────────────────────
    "spice_market": _theme("Spice Market",
        "#1a0a00","#2d1200","#3d1a00","#fdebd0","#c4956a","rgba(255,255,255,0.08)",
        "#2d1200","#150900","rgba(253,235,208,0.7)","#fdebd0","rgba(0,0,0,0.5)",
        "#e85d04","#fff"),
    "fresh_greens": _theme("Fresh Greens",
        "#f0fdf4","#fff","#dcfce7","#14532d","#4a7c59","rgba(0,0,0,0.07)",
        "#fff","#f0fdf4","rgba(20,83,45,0.65)","#14532d","rgba(0,0,0,0.08)",
        "#16a34a","#fff"),
    "cafe_noir": _theme("Cafe Noir",
        "#1a1208","#261b0c","#322514","#f2e8d8","#b09070","rgba(255,255,255,0.07)",
        "#261b0c","#140e06","rgba(242,232,216,0.65)","#f2e8d8","rgba(0,0,0,0.5)",
        "#c8a96e","#000"),

    # ── Fashion & Retail ─────────────────────────────────────────────
    "fashion_noir": _theme("Fashion Noir",
        "#080808","#111","#1a1a1a","#f5f5f5","#808080","rgba(255,255,255,0.06)",
        "#111","#050505","rgba(245,245,245,0.6)","#f5f5f5","rgba(0,0,0,0.6)",
        "#e5e5e5","#000"),
    "boutique_pink": _theme("Boutique Pink",
        "#fff5f9","#fff","#fce7f3","#831843","#c060a0","rgba(0,0,0,0.07)",
        "#fff","#fce7f3","rgba(131,24,67,0.65)","#831843","rgba(0,0,0,0.08)",
        "#db2777","#fff"),

    # ── Beauty & Wellness ────────────────────────────────────────────
    "blush_rose": _theme("Blush Rose",
        "#fff5f8","#fff","#fde8f0","#5c1a33","#b06080","rgba(0,0,0,0.07)",
        "#fff","#fde8f0","rgba(92,26,51,0.65)","#5c1a33","rgba(0,0,0,0.08)",
        "#e11d74","#fff"),
    "lavender_spa": _theme("Lavender Spa",
        "#f8f5ff","#fff","#ede9fe","#2e1065","#7c5bb0","rgba(0,0,0,0.07)",
        "#fff","#ede9fe","rgba(46,16,101,0.6)","#2e1065","rgba(0,0,0,0.07)",
        "#7c3aed","#fff"),
    "midnight_glam": _theme("Midnight Glam",
        "#0d0714","#17101f","#231630","#fce7f3","#c480a8","rgba(255,255,255,0.08)",
        "#17101f","#0a0510","rgba(252,231,243,0.65)","#fce7f3","rgba(0,0,0,0.5)",
        "#f472b6","#000"),

    # ── Luxury ───────────────────────────────────────────────────────
    "luxury": _theme("Luxury Gold",
        "#0d0d0d","#161616","#1f1f1f","#f0e6d2","#9c8f72","rgba(212,175,55,0.2)",
        "#161616","#0a0a0a","rgba(240,230,210,0.65)","#f0e6d2","rgba(0,0,0,0.5)",
        "#c9a84c","#000"),
    "obsidian": _theme("Obsidian",
        "#050508","#0e0e14","#16161e","#e8e4f0","#7870a0","rgba(167,139,250,0.15)",
        "#0e0e14","#030305","rgba(232,228,240,0.6)","#e8e4f0","rgba(0,0,0,0.6)",
        "#a78bfa","#000"),

    # ── Health & Medical ─────────────────────────────────────────────
    "medical_clean": _theme("Medical Clean",
        "#f0fbff","#fff","#e0f7fe","#0c3d52","#2a8090","rgba(0,0,0,0.06)",
        "#fff","#e0f7fe","rgba(12,61,82,0.65)","#0c3d52","rgba(0,0,0,0.06)",
        "#0891b2","#fff"),
    "wellness_sage": _theme("Wellness Sage",
        "#f4faf6","#fff","#d1fae5","#1a3a24","#4a7060","rgba(0,0,0,0.07)",
        "#fff","#d1fae5","rgba(26,58,36,0.65)","#1a3a24","rgba(0,0,0,0.07)",
        "#4d7c5a","#fff"),

    # ── Hospitality & Travel ─────────────────────────────────────────
    "resort": _theme("Resort",
        "#f0f9ff","#fff","#bfdbfe","#073b54","#2080a0","rgba(0,0,0,0.07)",
        "#fff","#bfdbfe","rgba(7,59,84,0.65)","#073b54","rgba(0,0,0,0.07)",
        "#0891b2","#fff"),
    "safari": _theme("Safari",
        "#1a1208","#26190c","#342210","#fef3c7","#c09040","rgba(255,255,255,0.07)",
        "#26190c","#150e06","rgba(254,243,199,0.7)","#fef3c7","rgba(0,0,0,0.5)",
        "#d97706","#000"),

    # ── Tech & Professional ──────────────────────────────────────────
    "tech_dark": _theme("Tech Dark",
        "#050a0f","#0d1520","#132030","#d8eaf5","#5090b0","rgba(0,212,255,0.12)",
        "#0d1520","#030810","rgba(216,234,245,0.65)","#d8eaf5","rgba(0,0,0,0.5)",
        "#00d4ff","#000"),
    "corporate_blue": _theme("Corporate Blue",
        "#f0f4fc","#fff","#e1e9f8","#0f172a","#4060a0","rgba(0,0,0,0.07)",
        "#fff","#e1e9f8","rgba(15,23,42,0.65)","#0f172a","rgba(0,0,0,0.08)",
        "#1d4ed8","#fff"),

    # ── Automotive ───────────────────────────────────────────────────
    "garage_steel": _theme("Garage Steel",
        "#0a0c10","#101420","#18202e","#e2e8f0","#6080a0","rgba(255,255,255,0.07)",
        "#101420","#060810","rgba(226,232,240,0.65)","#e2e8f0","rgba(0,0,0,0.5)",
        "#64748b","#fff"),
    "racing_red": _theme("Racing Red",
        "#0f0505","#1a0808","#260c0c","#fef2f2","#c06060","rgba(255,255,255,0.07)",
        "#1a0808","#0a0404","rgba(254,242,242,0.65)","#fef2f2","rgba(0,0,0,0.5)",
        "#ef4444","#fff"),

    # ── Nature & Earth ───────────────────────────────────────────────
    "earth_tone": _theme("Earth Tone",
        "#faf7f2","#fff","#f0e8d8","#2d1f0f","#8b6030","rgba(0,0,0,0.07)",
        "#fff","#f0e8d8","rgba(45,31,15,0.65)","#2d1f0f","rgba(0,0,0,0.07)",
        "#92400e","#fff"),
    "forest": _theme("Forest",
        "#0f1a0f","#162416","#1e301e","#e8f5e8","#70a070","rgba(255,255,255,0.07)",
        "#162416","#0c160c","rgba(232,245,232,0.65)","#e8f5e8","rgba(0,0,0,0.5)",
        "#15803d","#fff"),

    # ── Education ────────────────────────────────────────────────────
    "academy": _theme("Academy",
        "#f5f3ff","#fff","#ede9fe","#1e0a52","#6040b0","rgba(0,0,0,0.07)",
        "#fff","#ede9fe","rgba(30,10,82,0.65)","#1e0a52","rgba(0,0,0,0.07)",
        "#7c3aed","#fff"),
    "chalkboard": _theme("Chalkboard",
        "#1a2010","#222e14","#2c3c1a","#f0fde4","#708040","rgba(255,255,255,0.07)",
        "#222e14","#10180a","rgba(240,253,228,0.65)","#f0fde4","rgba(0,0,0,0.5)",
        "#84cc16","#000"),

    # ── African & Cultural ───────────────────────────────────────────
    "ubuntu": _theme("Ubuntu",
        "#1a0a05","#2d1208","#3d180a","#fef2f2","#c07060","rgba(255,255,255,0.07)",
        "#2d1208","#150806","rgba(254,242,242,0.7)","#fef2f2","rgba(0,0,0,0.5)",
        "#dc2626","#fff"),
    "kente": _theme("Kente",
        "#1a1005","#261808","#32200c","#fffbeb","#c09030","rgba(255,255,255,0.07)",
        "#261808","#140c04","rgba(255,251,235,0.7)","#fffbeb","rgba(0,0,0,0.5)",
        "#f59e0b","#000"),
    "savanna": _theme("Savanna",
        "#faf6f0","#fff","#fde8d0","#1c0e06","#906030","rgba(0,0,0,0.07)",
        "#fff","#fde8d0","rgba(28,14,6,0.65)","#1c0e06","rgba(0,0,0,0.07)",
        "#78350f","#fff"),

    # ── Lifestyle ────────────────────────────────────────────────────
    "warm": _theme("Warm Sunset",
        "#1f1410","#2b1d16","#36251c","#fdf3ea","#c4a385","rgba(255,255,255,0.08)",
        "#2b1d16","#1a110d","rgba(253,243,234,0.7)","#fdf3ea","rgba(0,0,0,0.4)",
        "#f97316","#fff"),
    "ocean": _theme("Ocean Breeze",
        "#f0f9ff","#fff","#e0f2fe","#0c2d48","#2a7090","rgba(0,0,0,0.07)",
        "#fff","#e0f2fe","rgba(12,45,72,0.65)","#0c2d48","rgba(0,0,0,0.07)",
        "#0ea5e9","#fff"),
}

FONT_PRESETS = {
    # Modern
    "inter":           "'Inter', system-ui, sans-serif",
    "poppins":         "'Poppins', sans-serif",
    "nunito":          "'Nunito', sans-serif",
    "dm_sans":         "'DM Sans', sans-serif",
    "rubik":           "'Rubik', sans-serif",
    "outfit":          "'Outfit', sans-serif",
    # Elegant
    "plus_jakarta":    "'Plus Jakarta Sans', sans-serif",
    "space_grotesk":   "'Space Grotesk', sans-serif",
    "syne":            "'Syne', sans-serif",
    "manrope":         "'Manrope', sans-serif",
    "figtree":         "'Figtree', sans-serif",
    "urbanist":        "'Urbanist', sans-serif",
    # Classic
    "open_sans":       "'Open Sans', sans-serif",
    "montserrat":      "'Montserrat', sans-serif",
    "lato":            "'Lato', sans-serif",
    "raleway":         "'Raleway', sans-serif",
    # Warm
    "quicksand":       "'Quicksand', sans-serif",
    "josefin_sans":    "'Josefin Sans', sans-serif",
    "nunito_sans":     "'Nunito Sans', sans-serif",
    "karla":           "'Karla', sans-serif",
    "mulish":          "'Mulish', sans-serif",
    "barlow":          "'Barlow', sans-serif",
    # Bold
    "exo_2":           "'Exo 2', sans-serif",
    "oxanium":         "'Oxanium', sans-serif",
    "big_shoulders":   "'Big Shoulders Display', sans-serif",
    # Refined
    "cormorant":       "'Cormorant Garamond', serif",
    "playfair":        "'Playfair Display', serif",
    "libre_baskerville":"'Libre Baskerville', serif",
}

FONT_GOOGLE_FAMILIES = {
    "inter":            "Inter:wght@400;500;600;700;800",
    "poppins":          "Poppins:wght@400;500;600;700;800",
    "nunito":           "Nunito:wght@400;500;600;700;800",
    "dm_sans":          "DM+Sans:wght@400;500;600;700;800",
    "rubik":            "Rubik:wght@400;500;600;700;800",
    "outfit":           "Outfit:wght@400;500;600;700;800",
    "plus_jakarta":     "Plus+Jakarta+Sans:wght@400;500;600;700;800",
    "space_grotesk":    "Space+Grotesk:wght@400;500;600;700",
    "syne":             "Syne:wght@400;600;700;800",
    "manrope":          "Manrope:wght@400;500;600;700;800",
    "figtree":          "Figtree:wght@400;500;600;700;800",
    "urbanist":         "Urbanist:wght@400;500;600;700;800",
    "open_sans":        "Open+Sans:wght@400;500;600;700;800",
    "montserrat":       "Montserrat:wght@400;500;600;700;800",
    "lato":             "Lato:wght@400;700;900",
    "raleway":          "Raleway:wght@400;500;600;700;800",
    "quicksand":        "Quicksand:wght@400;500;600;700",
    "josefin_sans":     "Josefin+Sans:wght@400;600;700",
    "nunito_sans":      "Nunito+Sans:wght@400;500;600;700;800",
    "karla":            "Karla:wght@400;500;600;700",
    "mulish":           "Mulish:wght@400;500;600;700;800",
    "barlow":           "Barlow:wght@400;500;600;700;800",
    "exo_2":            "Exo+2:wght@400;500;600;700;800",
    "oxanium":          "Oxanium:wght@400;500;600;700;800",
    "big_shoulders":    "Big+Shoulders+Display:wght@400;600;700;800",
    "cormorant":        "Cormorant+Garamond:wght@400;500;600;700",
    "playfair":         "Playfair+Display:wght@400;600;700;800",
    "libre_baskerville":"Libre+Baskerville:wght@400;700",
}

# Fonts served from our own /static/fonts (no request to Google when a visitor opens a site).
SELF_HOSTED_FONT_CSS = {
    "syne":    "/static/fonts/syne-dm-mono.css",
    "dm_sans": "/static/fonts/instrument-serif-dm-sans.css",
}

LAYOUT_PRESETS = {
    "standard": {"max_width": "1200px", "grid_min": "260px"},
    "wide":     {"max_width": "1440px", "grid_min": "300px"},
    "compact":  {"max_width": "920px",  "grid_min": "220px"},
}


def _get_site_settings(features_json: dict | None) -> dict:
    """
    Read Site Generator customization from features_json.site_generator.
    Safe defaults reproduce the original appearance — fully backward compatible.
    """
    cfg = (features_json or {}).get("site_generator") or {}
    return {
        "theme_style":    cfg.get("theme_style",    "dark_modern"),
        "font":           cfg.get("font",           "inter"),
        "layout":         cfg.get("layout",         "standard"),
        "show_hours":     cfg.get("show_hours",     True),
        "show_location":  cfg.get("show_location",  True),
        "show_reviews":   cfg.get("show_reviews",   False),
        "show_gallery":   cfg.get("show_gallery",   True),
        "show_ordering":  cfg.get("show_ordering",  True),
        # New: optional embedded map of the business's location — off by
        # default (opt-in) since not every business wants their address
        # geocoded/displayed, and requires "location" to actually be filled in.
        "show_map":       cfg.get("show_map",       False),
        "business_hours": cfg.get("business_hours", ""),
        "location":       cfg.get("location",       ""),
        "description":    cfg.get("description",    ""),
        # Custom accent colour — overrides the theme's default accent when set.
        # Stored as a hex string e.g. "#ff6b35". Empty string = use theme default.
        "accent_color":   cfg.get("accent_color",   ""),
        # Owner-editable text overrides (limited, per-site). Empty = keep the
        # existing default copy. Length-capped here; HTML-escaped at render.
        # Language the owner writes the site content in (drives <html lang>, the
        # default language and the translation SOURCE). Only supported codes are
        # accepted; anything else is ignored (auto-detected instead).
        "language":       cfg.get("language") if cfg.get("language") in ("en", "pl", "fr", "pt", "es", "de", "ar") else "",
        "hero_title":     _clip_text(cfg.get("hero_title"),   80),
        "hero_tagline":   _clip_text(cfg.get("hero_tagline"), 160),
        "cta_text":       _clip_text(cfg.get("cta_text"),     40),
        "contact_title":  _clip_text(cfg.get("contact_title"), 60),
        # Optional uploaded logo for the public site (replaces the initial-letter
        # placeholder). Only an http(s) URL is accepted; anything else is ignored.
        "logo_url":       _safe_logo_url(cfg.get("logo_url")),
    }


def _safe_logo_url(v) -> str:
    """Return v if it is a plain http(s) URL (no whitespace/quotes), else ''."""
    if not isinstance(v, str):
        return ""
    v = v.strip()
    if len(v) > 600 or not v.lower().startswith(("https://", "http://")):
        return ""
    if any(c.isspace() or c in "\"'<>\\" for c in v):
        return ""
    return v


def _clip_text(v, limit: int) -> str:
    """Whitespace-normalised, length-limited plain text ('' if not a string)."""
    if not isinstance(v, str):
        return ""
    return " ".join(v.split())[:limit]


# Social platforms the owner can link from their site. Each value in
# features_json.social_links is a handle or URL; _social_url() turns it into
# a safe https URL on the platform's own domain (never an arbitrary scheme).
SOCIAL_PLATFORMS = {
    "instagram": ("📸", "Instagram", "https://instagram.com/{h}"),
    "facebook":  ("📘", "Facebook",  "https://facebook.com/{h}"),
    "tiktok":    ("🎵", "TikTok",    "https://tiktok.com/@{h}"),
    "telegram":  ("✈️", "Telegram",  "https://t.me/{h}"),
    "x":         ("𝕏",  "X",         "https://x.com/{h}"),
    "youtube":   ("▶️", "YouTube",   "https://youtube.com/@{h}"),
    "linkedin":  ("💼", "LinkedIn",  "https://linkedin.com/company/{h}"),
}


def _social_url(platform: str, value) -> str:
    """Normalise a handle/URL to https://<platform domain>/<handle>; '' if invalid."""
    if platform not in SOCIAL_PLATFORMS or not isinstance(value, str):
        return ""
    v = value.strip()
    if not v or len(v) > 200:
        return ""
    tmpl = SOCIAL_PLATFORMS[platform][2]
    domain = tmpl.split("/")[2].replace("www.", "")
    if re.match(r"^https?://", v, re.I):
        host = (re.match(r"^https?://([^/?#]+)", v, re.I).group(1) or "").lower().replace("www.", "")
        # Browsers treat a backslash like "/" and "@" starts userinfo: only a plain hostname may pass.
        if not re.fullmatch(r"[a-z0-9.-]+", host):
            return ""
        if host == domain or host.endswith("." + domain) or (platform == "x" and (host in ("twitter.com", "x.com") or host.endswith((".twitter.com", ".x.com")))) \
                or (platform == "telegram" and host in ("t.me", "telegram.me")):
            return v if len(v) <= 200 and not re.search(r"[\s\"'<>]", v) else ""
        return ""
    handle = v.lstrip("@").strip("/")
    # also tolerate "domain/handle" pasted without scheme
    handle = re.sub(r"^(?:www\.)?[a-z0-9.-]+\.[a-z]{2,}/", "", handle, flags=re.I).lstrip("@")
    if not re.match(r"^[A-Za-z0-9._\-]{1,64}$", handle):
        return ""
    return tmpl.format(h=handle)


def _social_links_html(biz: dict) -> str:
    fj = biz.get("features_json") or {}
    links = dict(fj.get("social_links") or {}) if isinstance(fj, dict) else {}
    # Legacy instagram/facebook columns still count when no explicit link set
    for k in ("instagram", "facebook"):
        if not links.get(k) and biz.get(k):
            links[k] = biz.get(k)
    out = []
    for key, (icon, label, _t) in SOCIAL_PLATFORMS.items():
        url = _social_url(key, links.get(key))
        if url:
            out.append(f'<a class="social-link" href="{_e(url)}" target="_blank" rel="noopener noreferrer">{icon} {label}</a>')
    return f'<div class="social-links">{"".join(out)}</div>' if out else ""


# ── Data fetching ─────────────────────────────────────────────────────────────

def _get_business_and_products(slug: str) -> tuple[dict, list]:
    """Fetch business data, products, and recent ratings. Returns ({}, [], []) on error."""
    try:
        from core.db import supabase
        cols   = _get_businesses_columns()
        extra  = [f for f in _OPTIONAL_FIELDS if f in cols]
        fields = ",".join(_ALWAYS_SAFE_FIELDS.split(",") + extra)

        # Same unambiguous lookup as the JSON API (core.slug): the slug is never used as an ILIKE
        # pattern (so '_' or '%' cannot match another business) and a vague slug that matches several
        # businesses resolves to none instead of whichever came first. The page bakes this
        # business_id into its checkout, so a wrong match would send a customer's payment elsewhere.
        from core.slug import find_active_business_by_slug
        biz = find_active_business_by_slug(supabase, slug, fields)
        if not biz:
            return {}, []

        prod_cols   = _get_products_columns()
        prod_extra  = [f for f in _OPTIONAL_PRODUCT_FIELDS if f in prod_cols]
        prod_fields = ",".join(_ALWAYS_SAFE_PRODUCT_FIELDS.split(",") + prod_extra)

        prod_res = (
            supabase.table("products")
            .select(prod_fields)
            .eq("business_id", biz["id"])
            .execute()
        )
        products = prod_res.data or []

        return biz, products
    except Exception as exc:
        log.warning("site_generator fetch error: %s", exc)
        return {}, []


def _get_reviews(business_id: int, limit: int = 6) -> list[dict]:
    """Fetch recent customer ratings from user_memory. Returns [] on error."""
    try:
        from core.db import supabase
        res = (
            supabase.table("user_memory")
            .select("customer_name,last_rating,order_count,updated_at")
            .eq("business_id", business_id)
            .neq("last_rating", "")
            .not_.is_("last_rating", "null")
            .order("updated_at", desc=True)
            .limit(limit)
            .execute()
        )
        return [r for r in (res.data or []) if r.get("last_rating")]
    except Exception as exc:
        log.warning("site_generator reviews error: %s", exc)
        return []


# ── HTML section builders ─────────────────────────────────────────────────────

# ── Multi-language support (free, client-side, zero dependencies) ──────────
# UI CHROME only — nav labels, buttons, section headers, and other fixed
# text baked into every generated site. Business-entered content (product
# names/descriptions, tagline, about text, reviews) is written by the
# business owner in whatever language they used and is intentionally left
# untranslated — auto-translating someone else's own words risks changing
# their meaning, and a real translation API for that would not be free at
# any real scale. This covers the parts of the page WaziBot itself writes.
#
# Implemented as a plain embedded JSON dict + vanilla JS text-swap (see
# _i18n_switcher_html/_i18n_script below) — no external library, so there
# is no CDN dependency, no added page-load latency, and nothing that can
# fail if a third-party script is blocked or offline.
SITE_I18N = {
  "en": {
    "nav_home": "Home",
    "nav_products": "Products",
    "nav_about": "About",
    "nav_reviews": "Reviews",
    "nav_gallery": "Gallery",
    "nav_contact": "Contact",
    "hero_cta": "Order on WhatsApp",
    "our_products": "Our Products",
    "our_services": "Our Services",
    "our_menu": "Our Menu",
    "available": "Available",
    "out_of_stock": "Out of stock",
    "order_btn": "Order",
    "book_btn": "Book",
    "buy_now": "Buy Now",
    "pay_btn": "Pay",
    "products_soon": "Products coming soon. Contact us on WhatsApp!",
    "services_soon": "Services coming soon. Contact us on WhatsApp!",
    "about_us": "About Us",
    "whatsapp_ordering": "WhatsApp Ordering",
    "customer_reviews": "Customer Reviews",
    "get_in_touch": "Get In Touch",
    "message_us": "Message Us on WhatsApp",
    "checkout": "Checkout",
    "total": "Total",
    "pay_securely": "Pay Securely",
    "powered_by": "Powered by",
    "contact_below": "Contact us on WhatsApp below.",
    "fast_delivery": "Fast Delivery",
    "trusted_secure": "Trusted & Secure",
    "redirecting_stripe": "Redirecting to Stripe…",
    "checkout_unavailable": "Checkout unavailable",
    "checkout_connect_error": "Could not connect to checkout. Please use WhatsApp to order.",
    "chat_whatsapp": "Chat on WhatsApp",
    "order_on_whatsapp": "Order on WhatsApp",
    "book_appointment": "Book an Appointment",
    "gallery": "Gallery"
  },
  "pl": {
    "nav_home": "Strona główna",
    "nav_products": "Produkty",
    "nav_about": "O nas",
    "nav_reviews": "Opinie",
    "nav_gallery": "Galeria",
    "nav_contact": "Kontakt",
    "hero_cta": "Zamów przez WhatsApp",
    "our_products": "Nasze Produkty",
    "our_services": "Nasze Usługi",
    "our_menu": "Nasze Menu",
    "available": "Dostępne",
    "out_of_stock": "Niedostępne",
    "order_btn": "Zamów",
    "book_btn": "Zarezerwuj",
    "buy_now": "Kup Teraz",
    "pay_btn": "Zapłać",
    "products_soon": "Produkty wkrótce dostępne. Skontaktuj się z nami przez WhatsApp!",
    "services_soon": "Usługi wkrótce dostępne. Skontaktuj się z nami przez WhatsApp!",
    "about_us": "O Nas",
    "whatsapp_ordering": "Zamówienia przez WhatsApp",
    "customer_reviews": "Opinie Klientów",
    "get_in_touch": "Skontaktuj się",
    "message_us": "Napisz na WhatsApp",
    "checkout": "Zamówienie",
    "total": "Razem",
    "pay_securely": "Zapłać Bezpiecznie",
    "powered_by": "Obsługiwane przez",
    "contact_below": "Skontaktuj się z nami przez WhatsApp poniżej.",
    "fast_delivery": "Szybka Dostawa",
    "trusted_secure": "Zaufane i Bezpieczne",
    "redirecting_stripe": "Przekierowywanie do Stripe…",
    "checkout_unavailable": "Płatność niedostępna",
    "checkout_connect_error": "Nie można połączyć się z płatnością. Skorzystaj z WhatsApp, aby złożyć zamówienie.",
    "chat_whatsapp": "Czat na WhatsApp",
    "order_on_whatsapp": "Zamów przez WhatsApp",
    "book_appointment": "Umów Wizytę",
    "gallery": "Galeria"
  },
  "fr": {
    "nav_home": "Accueil",
    "nav_products": "Produits",
    "nav_about": "À propos",
    "nav_reviews": "Avis",
    "nav_gallery": "Galerie",
    "nav_contact": "Contact",
    "hero_cta": "Commander sur WhatsApp",
    "our_products": "Nos Produits",
    "our_services": "Nos Services",
    "our_menu": "Notre Menu",
    "available": "Disponible",
    "out_of_stock": "Rupture de stock",
    "order_btn": "Commander",
    "book_btn": "Réserver",
    "buy_now": "Acheter",
    "pay_btn": "Payer",
    "products_soon": "Produits bientôt disponibles. Contactez-nous sur WhatsApp !",
    "services_soon": "Services bientôt disponibles. Contactez-nous sur WhatsApp !",
    "about_us": "À Propos de Nous",
    "whatsapp_ordering": "Commandes via WhatsApp",
    "customer_reviews": "Avis Clients",
    "get_in_touch": "Contactez-nous",
    "message_us": "Écrivez-nous sur WhatsApp",
    "checkout": "Commande",
    "total": "Total",
    "pay_securely": "Payer en Sécurité",
    "powered_by": "Propulsé par",
    "contact_below": "Contactez-nous sur WhatsApp ci-dessous.",
    "fast_delivery": "Livraison Rapide",
    "trusted_secure": "Fiable et Sécurisé",
    "redirecting_stripe": "Redirection vers Stripe…",
    "checkout_unavailable": "Paiement indisponible",
    "checkout_connect_error": "Impossible de se connecter au paiement. Veuillez commander via WhatsApp.",
    "chat_whatsapp": "Discuter sur WhatsApp",
    "order_on_whatsapp": "Commander sur WhatsApp",
    "book_appointment": "Prendre Rendez-vous",
    "gallery": "Galerie"
  },
  "pt": {
    "nav_home": "Início",
    "nav_products": "Produtos",
    "nav_about": "Sobre",
    "nav_reviews": "Avaliações",
    "nav_gallery": "Galeria",
    "nav_contact": "Contato",
    "hero_cta": "Pedir pelo WhatsApp",
    "our_products": "Nossos Produtos",
    "our_services": "Nossos Serviços",
    "our_menu": "Nosso Cardápio",
    "available": "Disponível",
    "out_of_stock": "Esgotado",
    "order_btn": "Pedir",
    "book_btn": "Reservar",
    "buy_now": "Comprar",
    "pay_btn": "Pagar",
    "products_soon": "Produtos em breve. Fale conosco pelo WhatsApp!",
    "services_soon": "Serviços em breve. Fale conosco pelo WhatsApp!",
    "about_us": "Sobre Nós",
    "whatsapp_ordering": "Pedidos pelo WhatsApp",
    "customer_reviews": "Avaliações de Clientes",
    "get_in_touch": "Entre em Contato",
    "message_us": "Mande Mensagem no WhatsApp",
    "checkout": "Finalizar Pedido",
    "total": "Total",
    "pay_securely": "Pagar com Segurança",
    "powered_by": "Desenvolvido por",
    "contact_below": "Fale conosco pelo WhatsApp abaixo.",
    "fast_delivery": "Entrega Rápida",
    "trusted_secure": "Confiável e Seguro",
    "redirecting_stripe": "Redirecionando para o Stripe…",
    "checkout_unavailable": "Checkout indisponível",
    "checkout_connect_error": "Não foi possível conectar ao checkout. Por favor, peça pelo WhatsApp.",
    "chat_whatsapp": "Conversar no WhatsApp",
    "order_on_whatsapp": "Pedir pelo WhatsApp",
    "book_appointment": "Marcar um Horário",
    "gallery": "Galeria"
  },
  "es": {
    "nav_home": "Inicio",
    "nav_products": "Productos",
    "nav_about": "Nosotros",
    "nav_reviews": "Reseñas",
    "nav_gallery": "Galería",
    "nav_contact": "Contacto",
    "hero_cta": "Pedir por WhatsApp",
    "our_products": "Nuestros Productos",
    "our_services": "Nuestros Servicios",
    "our_menu": "Nuestro Menú",
    "available": "Disponible",
    "out_of_stock": "Agotado",
    "order_btn": "Pedir",
    "book_btn": "Reservar",
    "buy_now": "Comprar",
    "pay_btn": "Pagar",
    "products_soon": "Productos disponibles pronto. ¡Contáctanos por WhatsApp!",
    "services_soon": "Servicios disponibles pronto. ¡Contáctanos por WhatsApp!",
    "about_us": "Sobre Nosotros",
    "whatsapp_ordering": "Pedidos por WhatsApp",
    "customer_reviews": "Reseñas de Clientes",
    "get_in_touch": "Contáctanos",
    "message_us": "Escríbenos por WhatsApp",
    "checkout": "Finalizar Compra",
    "total": "Total",
    "pay_securely": "Pagar de Forma Segura",
    "powered_by": "Desarrollado por",
    "contact_below": "Contáctanos por WhatsApp abajo.",
    "fast_delivery": "Entrega Rápida",
    "trusted_secure": "Confiable y Seguro",
    "redirecting_stripe": "Redirigiendo a Stripe…",
    "checkout_unavailable": "Pago no disponible",
    "checkout_connect_error": "No se pudo conectar con el pago. Por favor pide por WhatsApp.",
    "chat_whatsapp": "Chatear por WhatsApp",
    "order_on_whatsapp": "Pedir por WhatsApp",
    "book_appointment": "Reservar una Cita",
    "gallery": "Galería"
  },
  "de": {
    "nav_home": "Startseite",
    "nav_products": "Produkte",
    "nav_about": "Über uns",
    "nav_reviews": "Bewertungen",
    "nav_gallery": "Galerie",
    "nav_contact": "Kontakt",
    "hero_cta": "Über WhatsApp bestellen",
    "our_products": "Unsere Produkte",
    "our_services": "Unsere Dienstleistungen",
    "our_menu": "Unsere Speisekarte",
    "available": "Verfügbar",
    "out_of_stock": "Nicht vorrätig",
    "order_btn": "Bestellen",
    "book_btn": "Buchen",
    "buy_now": "Jetzt Kaufen",
    "pay_btn": "Bezahlen",
    "products_soon": "Produkte bald verfügbar. Kontaktieren Sie uns über WhatsApp!",
    "services_soon": "Dienstleistungen bald verfügbar. Kontaktieren Sie uns über WhatsApp!",
    "about_us": "Über Uns",
    "whatsapp_ordering": "Bestellung über WhatsApp",
    "customer_reviews": "Kundenbewertungen",
    "get_in_touch": "Kontaktieren Sie Uns",
    "message_us": "Schreiben Sie uns auf WhatsApp",
    "checkout": "Kasse",
    "total": "Gesamt",
    "pay_securely": "Sicher Bezahlen",
    "powered_by": "Bereitgestellt von",
    "contact_below": "Kontaktieren Sie uns unten über WhatsApp.",
    "fast_delivery": "Schnelle Lieferung",
    "trusted_secure": "Vertrauenswürdig & Sicher",
    "redirecting_stripe": "Weiterleitung zu Stripe…",
    "checkout_unavailable": "Kasse nicht verfügbar",
    "checkout_connect_error": "Verbindung zur Kasse fehlgeschlagen. Bitte über WhatsApp bestellen.",
    "chat_whatsapp": "Auf WhatsApp chatten",
    "order_on_whatsapp": "Über WhatsApp bestellen",
    "book_appointment": "Termin Buchen",
    "gallery": "Galerie"
  },
  "ar": {
    "nav_home": "الرئيسية",
    "nav_products": "المنتجات",
    "nav_about": "من نحن",
    "nav_reviews": "التقييمات",
    "nav_gallery": "المعرض",
    "nav_contact": "اتصل بنا",
    "hero_cta": "اطلب عبر واتساب",
    "our_products": "منتجاتنا",
    "our_services": "خدماتنا",
    "our_menu": "قائمتنا",
    "available": "متوفر",
    "out_of_stock": "غير متوفر",
    "order_btn": "اطلب",
    "book_btn": "احجز",
    "buy_now": "اشترِ الآن",
    "pay_btn": "ادفع",
    "products_soon": "المنتجات قريبًا. تواصل معنا عبر واتساب!",
    "services_soon": "الخدمات قريبًا. تواصل معنا عبر واتساب!",
    "about_us": "من نحن",
    "whatsapp_ordering": "الطلب عبر واتساب",
    "customer_reviews": "آراء العملاء",
    "get_in_touch": "تواصل معنا",
    "message_us": "راسلنا على واتساب",
    "checkout": "الدفع",
    "total": "الإجمالي",
    "pay_securely": "ادفع بأمان",
    "powered_by": "مدعوم من",
    "contact_below": "تواصل معنا عبر واتساب أدناه.",
    "fast_delivery": "توصيل سريع",
    "trusted_secure": "موثوق وآمن",
    "redirecting_stripe": "جارٍ التحويل إلى Stripe…",
    "checkout_unavailable": "الدفع غير متاح",
    "checkout_connect_error": "تعذر الاتصال بالدفع. يرجى الطلب عبر واتساب.",
    "chat_whatsapp": "تحدث عبر واتساب",
    "order_on_whatsapp": "اطلب عبر واتساب",
    "book_appointment": "احجز موعدًا",
    "gallery": "المعرض"
  }
}

# code, flag, display-name, rtl — SITE_I18N_LANGS is the single source of
# truth for which languages the site switcher offers; kept in sync with
# services.translation_service.SUPPORTED_SITE_LANGS by hand (both lists are
# short and reviewed together — see that module's own comment).
SITE_I18N_LANGS = [
    ("en", "🇬🇧", "English"), ("pl", "🇵🇱", "Polski"), ("fr", "🇫🇷", "Français"),
    ("pt", "🇵🇹", "Português"), ("es", "🇪🇸", "Español"), ("de", "🇩🇪", "Deutsch"),
    ("ar", "🇸🇦", "العربية"),
]

SITE_I18N_RTL_LANGS = {"ar"}

# Strings that used to be hardcoded English in the generated page (cart overlay,
# footer, category "All" pill, aria/title labels, review labels) plus the notice
# shown when a language is only partly translated. Merged into SITE_I18N so the
# existing switcher/_wzT machinery handles them like every other label.
_EXTRA_I18N = {
  "en": {"secure_payments": "Payments processed securely by Stripe • SSL Encrypted",
         "footer_tagline": "AI Employee for WhatsApp Businesses",
         "footer_secure": "Payments processed securely by Stripe • PCI DSS Level 1 • SSL Encrypted",
         "filter_all": "All", "menu_label": "Menu", "map_title": "Location map",
         "orders_label": "Orders", "customer_fallback": "Customer",
         "translation_partial": "Some content is shown in its original language."},
  "pl": {"secure_payments": "Płatności bezpiecznie obsługiwane przez Stripe • Szyfrowanie SSL",
         "footer_tagline": "Pracownik AI dla firm korzystających z WhatsApp",
         "footer_secure": "Płatności bezpiecznie obsługiwane przez Stripe • PCI DSS poziom 1 • Szyfrowanie SSL",
         "filter_all": "Wszystko", "menu_label": "Menu", "map_title": "Mapa lokalizacji",
         "orders_label": "Zamówienia", "customer_fallback": "Klient",
         "translation_partial": "Część treści jest wyświetlana w języku oryginału."},
  "fr": {"secure_payments": "Paiements traités en toute sécurité par Stripe • Chiffrement SSL",
         "footer_tagline": "Employé IA pour les entreprises sur WhatsApp",
         "footer_secure": "Paiements traités en toute sécurité par Stripe • PCI DSS niveau 1 • Chiffrement SSL",
         "filter_all": "Tout", "menu_label": "Menu", "map_title": "Carte de localisation",
         "orders_label": "Commandes", "customer_fallback": "Client",
         "translation_partial": "Certains contenus sont affichés dans leur langue d'origine."},
  "pt": {"secure_payments": "Pagamentos processados com segurança pela Stripe • Encriptação SSL",
         "footer_tagline": "Funcionário de IA para empresas no WhatsApp",
         "footer_secure": "Pagamentos processados com segurança pela Stripe • PCI DSS nível 1 • Encriptação SSL",
         "filter_all": "Tudo", "menu_label": "Menu", "map_title": "Mapa de localização",
         "orders_label": "Pedidos", "customer_fallback": "Cliente",
         "translation_partial": "Alguns conteúdos são apresentados no idioma original."},
  "es": {"secure_payments": "Pagos procesados de forma segura por Stripe • Cifrado SSL",
         "footer_tagline": "Empleado de IA para negocios en WhatsApp",
         "footer_secure": "Pagos procesados de forma segura por Stripe • PCI DSS nivel 1 • Cifrado SSL",
         "filter_all": "Todo", "menu_label": "Menú", "map_title": "Mapa de ubicación",
         "orders_label": "Pedidos", "customer_fallback": "Cliente",
         "translation_partial": "Parte del contenido se muestra en su idioma original."},
  "de": {"secure_payments": "Zahlungen werden sicher über Stripe abgewickelt • SSL-verschlüsselt",
         "footer_tagline": "KI-Mitarbeiter für WhatsApp-Unternehmen",
         "footer_secure": "Zahlungen werden sicher über Stripe abgewickelt • PCI DSS Stufe 1 • SSL-verschlüsselt",
         "filter_all": "Alle", "menu_label": "Menü", "map_title": "Standortkarte",
         "orders_label": "Bestellungen", "customer_fallback": "Kunde",
         "translation_partial": "Einige Inhalte werden in der Originalsprache angezeigt."},
  "ar": {"secure_payments": "تتم معالجة المدفوعات بأمان عبر Stripe • تشفير SSL",
         "footer_tagline": "موظف ذكاء اصطناعي لأنشطة واتساب التجارية",
         "footer_secure": "تتم معالجة المدفوعات بأمان عبر Stripe • PCI DSS المستوى 1 • تشفير SSL",
         "filter_all": "الكل", "menu_label": "القائمة", "map_title": "خريطة الموقع",
         "orders_label": "الطلبات", "customer_fallback": "عميل",
         "translation_partial": "يتم عرض بعض المحتوى بلغته الأصلية."},
}
for _l, _d in _EXTRA_I18N.items():
    SITE_I18N[_l].update(_d)


def _site_language(biz: dict, settings: dict) -> str:
    """The language the OWNER writes their site content in. Order: explicit
    Website-settings language → explicit (non-default) profile language → detected
    from their own text → English."""
    supported = [c for c, _, _ in SITE_I18N_LANGS]
    lang = settings.get("language")
    if lang in supported:
        return lang
    fj = biz.get("features_json") if isinstance(biz.get("features_json"), dict) else {}
    prof = (fj.get("language") or "") if isinstance(fj, dict) else ""
    if prof in supported and prof != "en":
        return prof
    sample = settings.get("description") or settings.get("hero_tagline") or biz.get("tagline") or ""
    try:
        from services.translation_service import detect_language
        d = detect_language(sample)
        if d in supported:
            return d
    except Exception as _exc:
        log.debug("language detection failed, defaulting to en: %s", _exc)
    return "en"


def _i18n_switcher_html() -> str:
    """
    Small language dropdown rendered inside the nav bar. Flag emojis need
    no icon library or asset files — genuinely zero-dependency.
    """
    options = "".join(
        f'<option value="{code}">{flag} {name}</option>'
        for code, flag, name in SITE_I18N_LANGS
    )
    return f'''<select id="wz-lang-switch" class="i18n-switch" onchange="_wzSetLang(this.value)"
        aria-label="Language / Język / Langue / Idioma / Sprache / اللغة">{options}</select>'''


def _i18n_script(dynamic_i18n: Optional[dict] = None, default_lang: str = "en",
                 lang_ok: Optional[dict] = None) -> str:
    """
    Vanilla-JS language switcher. Swaps the textContent of every
    [data-i18n] element using the SITE_I18N dict embedded in the page as
    JSON — no external library, no network request, works offline.
    Remembers the visitor's choice in localStorage; otherwise tries to
    match their browser language, falling back to English.

    Extended (translation fix): also swaps
      - [data-i18n-dyn]   — business-supplied dynamic content (About
        description, product/service descriptions), translated server-side
        via services.translation_service/Argos Translate and passed in as
        `dynamic_i18n` ({lang: {key: text}}, see _dyn_i18n_collect_and_translate).
      - [data-i18n-aria]  — swaps the `aria-label` attribute (accessibility
        labels were previously never translated at all).
      - [data-i18n-title] — swaps the `title` attribute.
    and sets `dir="rtl"` on <html> for right-to-left languages (Arabic),
    switching the WHOLE already-rendered page in one JS pass rather than
    reloading English over translated content or only handling the visible
    viewport — a full document.querySelectorAll pass covers offscreen
    content too.
    """
    # Tenant-controlled text lives in dynamic_i18n, so neutralise anything that
    # could close the <script> element or otherwise break out of the JSON.
    def _script_safe(obj):
        return (json.dumps(obj, ensure_ascii=False)
                .replace("<", "\\u003c").replace(">", "\\u003e")
                .replace("&", "\\u0026")
                .replace("\u2028", "\\u2028").replace("\u2029", "\\u2029"))
    i18n_json = _script_safe(SITE_I18N)
    dyn_json  = _script_safe(dynamic_i18n or {})
    supported = json.dumps([c for c, _, _ in SITE_I18N_LANGS])
    rtl_langs = json.dumps(sorted(SITE_I18N_RTL_LANGS))
    # "</" can never appear inside the embedded JSON blobs (owner/translated text
    # could contain "</script>"): escape it so the data can't close the script tag.
    i18n_json = i18n_json.replace("<", "\\u003c")      # valid inside JS strings
    dyn_json  = dyn_json.replace("<", "\\u003c")
    default_js = json.dumps(default_lang if default_lang in [c for c, _, _ in SITE_I18N_LANGS] else "en")
    ok_json    = json.dumps(lang_ok or {})
    return f'''
<script>
const WZ_I18N = {i18n_json};
const WZ_I18N_DYNAMIC = {dyn_json};
const WZ_I18N_SUPPORTED = {supported};
const WZ_I18N_RTL = {rtl_langs};
const WZ_I18N_DEFAULT = {default_js};
const WZ_I18N_LANG_OK = {ok_json};
var _wzCurrentLang = WZ_I18N_DEFAULT;

function _wzApplyLang(lang) {{
  const dict = WZ_I18N[lang] || WZ_I18N['en'];
  const dynDict = WZ_I18N_DYNAMIC[lang] || {{}};
  document.querySelectorAll('[data-i18n]').forEach(el => {{
    const key = el.getAttribute('data-i18n');
    if (dict[key]) el.textContent = dict[key];
  }});
  document.querySelectorAll('[data-i18n-dyn]').forEach(el => {{
    const key = el.getAttribute('data-i18n-dyn');
    // The original (source-language) text is remembered the first time, and restored when this
    // language has no translation for the key (e.g. Argos pair missing). Without this, switching
    // from a translated language to an untranslated one left the PREVIOUS language on screen.
    // Never blanks the element.
    if (!el.hasAttribute('data-orig')) el.setAttribute('data-orig', el.textContent);
    el.textContent = dynDict[key] ? dynDict[key] : el.getAttribute('data-orig');
  }});
  document.querySelectorAll('[data-i18n-dyn-content]').forEach(el => {{
    const key = el.getAttribute('data-i18n-dyn-content');
    if (!el.hasAttribute('data-orig-content')) el.setAttribute('data-orig-content', el.getAttribute('content') || '');
    el.setAttribute('content', dynDict[key] ? dynDict[key] : el.getAttribute('data-orig-content'));
  }});
  // Honest status: if this language's dynamic content was not fully translated
  // (engine unavailable / pair missing) tell the visitor instead of implying it was.
  const note = document.getElementById('wz-translation-note');
  if (note) note.hidden = (WZ_I18N_LANG_OK[lang] !== false);
  document.querySelectorAll('[data-i18n-aria]').forEach(el => {{
    const key = el.getAttribute('data-i18n-aria');
    if (dict[key]) el.setAttribute('aria-label', dict[key]);
  }});
  document.querySelectorAll('[data-i18n-title]').forEach(el => {{
    const key = el.getAttribute('data-i18n-title');
    if (dict[key]) el.setAttribute('title', dict[key]);
  }});
  const sw = document.getElementById('wz-lang-switch');
  if (sw) sw.value = lang;
  _wzCurrentLang = lang;
  document.documentElement.setAttribute('lang', lang);
  document.documentElement.setAttribute('dir', WZ_I18N_RTL.includes(lang) ? 'rtl' : 'ltr');
}}

function _wzSetLang(lang) {{
  try {{ localStorage.setItem('wz_lang', lang); }} catch (e) {{}}
  _wzApplyLang(lang);
}}

// Small helper so JS-generated strings (checkout button states, alerts —
// previously hardcoded English, see wzCheckout() below) go through the
// same dictionary as everything else instead of a second, English-only
// copy living inside a <script> block.
function _wzT(key, fallback) {{
  const dict = WZ_I18N[_wzCurrentLang] || WZ_I18N['en'];
  return dict[key] || fallback || key;
}}

(function _wzInitLang() {{
  let lang = WZ_I18N_DEFAULT;
  try {{
    const saved = localStorage.getItem('wz_lang');
    if (saved && WZ_I18N_SUPPORTED.includes(saved)) {{
      lang = saved;
    }} else {{
      // Auto-match the visitor's browser language only when this site can serve
      // it completely (or it is the site's own language) - never auto-switch a
      // visitor into a half-translated page.
      const browserLang = (navigator.language || 'en').slice(0, 2).toLowerCase();
      if (WZ_I18N_SUPPORTED.includes(browserLang) &&
          (browserLang === WZ_I18N_DEFAULT || WZ_I18N_LANG_OK[browserLang] !== false)) lang = browserLang;
    }}
  }} catch (e) {{}}
  _wzApplyLang(lang);
}})();
</script>
'''


def _nav_html(sections: dict, biz_name: str) -> str:
    """Sticky top navigation bar with links to visible sections."""
    # (anchor, emoji-prefix, translation key) — emoji kept OUTSIDE the
    # data-i18n span so swapping languages never wipes it out.
    links = [('home', '', 'nav_home'), ('products', '🛍 ', 'nav_products')]
    if sections.get("about"):
        links.append(('about', '', 'nav_about'))
    if sections.get("reviews"):
        links.append(('reviews', '⭐ ', 'nav_reviews'))
    if sections.get("gallery"):
        links.append(('gallery', '', 'nav_gallery'))
    links.append(('contact', '', 'nav_contact'))

    items = "".join(
        f'<a href="#{anchor}" class="nav-link">{emoji}<span data-i18n="{key}">'
        f'{SITE_I18N["en"][key]}</span></a>'
        for anchor, emoji, key in links
    )
    return f"""
  <nav class="site-nav" id="top-nav">
    <div class="nav-inner">
      <span class="nav-brand">{_e(biz_name)}</span>
      {_i18n_switcher_html()}
      <button class="nav-toggle" onclick="toggleMobileNav()" data-i18n-aria="menu_label" aria-label="{SITE_I18N["en"]["menu_label"]}">&#9776;</button>
      <div class="nav-links" id="nav-links">{items}</div>
    </div>
  </nav>"""


def _hero_html(biz: dict, settings: dict, wa_phone: str, is_service: bool = False) -> str:
    name        = _e(biz.get("name", "Our Business"))  # protected — never translated
    _custom_title = settings.get("hero_title") or ""
    hero_title  = _e(_custom_title or biz.get("name", "Our Business"))
    raw_category= biz.get("category", "") or ""
    category    = _e(raw_category)
    _custom_title = settings.get("hero_title") or ""
    hero_title  = _e(_custom_title or biz.get("name", "Our Business"))
    _tagline_custom = settings.get("hero_tagline") or biz.get("tagline") or settings.get("description") or ""
    raw_tagline = _tagline_custom or f"Order {raw_category or 'products'} on WhatsApp"
    tagline     = _e(raw_tagline)
    # Logo uploaded in the website-generator settings wins over the business-level one.
    logo_url    = (settings or {}).get("logo_url") or biz.get("logo_url", "")

    # Translation fix: the hero tagline ("Order Barbershop on WhatsApp") and
    # the category badge ("Barbershop") are business-supplied/derived free
    # text, not fixed UI chrome — they were previously rendered once and
    # never touched by the language switcher (the most visible gap
    # reported: everything else on the page translated except these two).
    # Registered the same way the About description and product
    # descriptions already are.
    biz_id = biz.get("id")
    tagline_key = f"hero_tagline_{biz_id or 'x'}"
    # Owner-written text is in the site language; the auto-generated fallback is English.
    _register_dynamic_text(tagline_key, raw_tagline, biz_id, source_lang=None if _tagline_custom else "en")
    category_key = f"hero_category_{biz_id or 'x'}"
    if raw_category:
        _register_dynamic_text(category_key, raw_category, biz_id)

    logo_html = (
        f'<img src="{_e(_safe_logo_url(logo_url))}" alt="{name}" class="hero-logo">'
        if _safe_logo_url(logo_url) else
        f'<div class="hero-logo-placeholder">{name[0].upper() if name else "W"}</div>'
    )
    _title_attr = ""
    if _custom_title:
        _register_dynamic_text(f"hero_title_{biz_id or 'x'}", _custom_title, biz_id)
        _title_attr = f' data-i18n-dyn="hero_title_{biz_id or "x"}"'
    cat_badge = f'<span class="cat-badge" data-i18n-dyn="{category_key}">{category}</span>' if category else ""
    # Owner-typed headline / button / section title are free text too: register
    # them so they follow the language switcher (the business NAME, used when no
    # custom headline is set, stays protected and is never translated).
    _title_attr = ""
    if _custom_title:
        _register_dynamic_text(f"hero_title_{biz_id or 'x'}", _custom_title, biz_id)
        _title_attr = f' data-i18n-dyn="hero_title_{biz_id or "x"}"'

    chips = []
    if settings["show_hours"] and settings["business_hours"]:
        chips.append(f'<span class="info-chip">🕐 {_e(settings["business_hours"])}</span>')
    if settings["show_location"] and settings["location"]:
        chips.append(f'<span class="info-chip">📍 {_e(settings["location"])}</span>')
    chips_html = f'<div class="info-chips">{"".join(chips)}</div>' if chips else ""

    # Route hero CTA through /go/{slug} to track WhatsApp link clicks (acquisition analytics)
    _hero_slug = _name_to_slug(biz.get("name", ""))
    wa_href = f"/go/{_e(_hero_slug)}" if _hero_slug else _wa_url(wa_phone, f"Hi! I'd like to order from {biz.get('name','')}")
    if settings.get("cta_text"):
        _register_dynamic_text(f"cta_text_{biz_id or 'x'}", settings["cta_text"], biz_id)
    _cta_label = (
        f'<span data-i18n-dyn="cta_text_{biz_id or "x"}">{_e(settings["cta_text"])}</span>' if settings.get("cta_text")
        else f'<span data-i18n="hero_cta">{SITE_I18N["en"]["hero_cta"]}</span>'
    )
    cta = (
        f'<a class="hero-cta" href="{wa_href}" rel="noopener">'
        f'💬 {_cta_label}</a>'
    ) if settings["show_ordering"] else ""

    # Service businesses get an additional "Book an Appointment" CTA
    # linking straight to the native public booking page — only shown
    # when the business actually has bookings enabled, matching the
    # original spec's "If the business does not have bookings enabled,
    # do not display the CTA."
    if is_service and _hero_slug:
        cta += (
            f' <a class="hero-cta hero-cta-secondary" href="/book/{_e(_hero_slug)}" rel="noopener">'
            f'🗓️ <span data-i18n="book_appointment">{SITE_I18N["en"]["book_appointment"]}</span></a>'
        )

    return f"""
  <section class="hero" id="home">
    <div class="hero-inner">
      {logo_html}
      {cat_badge}
      <h1 class="hero-title"{_title_attr}>{hero_title}</h1>
      <p class="hero-tagline" data-i18n-dyn="{tagline_key}">{tagline}</p>
      {chips_html}
      {cta}
    </div>
  </section>"""


def _products_section_html(products: list, currency_sym: str, wa_phone: str = "", biz_name: str = "", business_id: int = 0, is_service: bool = False) -> str:
    cat_filter = _category_filter_html(products)
    cards      = "\n".join(_product_card_html(p, currency_sym, wa_phone, biz_name, business_id, is_service) for p in products) if products else (
        f'<p class="empty-msg" data-i18n="services_soon">{SITE_I18N["en"]["services_soon"]}</p>' if is_service else
        f'<p class="empty-msg" data-i18n="products_soon">{SITE_I18N["en"]["products_soon"]}</p>'
    )
    # Service businesses always show "Our Services" — checked first, since a
    # service business (salon, barbershop, consultant) offering items with
    # a food-adjacent category name would otherwise be mislabeled "Our Menu".
    if is_service:
        emoji, i18n_key = "💇", "our_services"
    elif any(
        (p.get("category") or "").lower() in ("meals","food","drinks","desserts","breakfast","lunch","dinner")
        for p in products
    ):
        emoji, i18n_key = "🍽", "our_menu"
    else:
        emoji, i18n_key = "🛍", "our_products"
    label = f'{emoji} <span data-i18n="{i18n_key}">{SITE_I18N["en"][i18n_key]}</span>'

    return f"""
  <section class="products-section" id="products">
    <div class="section-inner">
      <h2 class="section-title">{label}</h2>
      {cat_filter}
      <div class="products-grid">{cards}</div>
    </div>
  </section>"""


def _product_card_html(p: dict, currency_sym: str, wa_phone: str = "", biz_name: str = "", business_id: int = 0, is_service: bool = False) -> str:
    name      = _e(p.get("name", "Product"))  # NEVER translated — product/service names are protected content
    price     = float(p.get("price") or 0)
    raw_desc  = p.get("description") or ""
    desc      = _e(raw_desc)
    image_url = p.get("image_url", "")
    category  = p.get("category", "") or "other"
    stock     = p.get("stock")
    # Service businesses don't track stock — a service is always bookable,
    # regardless of what's stored (may be stale from before the business
    # switched from Products to Services mode). This also matters beyond
    # cosmetics: `available` also controls whether the Buy Now button is
    # disabled below, so this bug was blocking customers from actually
    # buying/booking services shown as "Out of stock".
    available = True if is_service else (stock is None or stock > 0)

    badge = (
        f'<span class="stock-badge in">✅ <span data-i18n="available">{SITE_I18N["en"]["available"]}</span></span>'
        if available else
        f'<span class="stock-badge out">❌ <span data-i18n="out_of_stock">{SITE_I18N["en"]["out_of_stock"]}</span></span>'
    )
    image_url = _safe_logo_url(image_url)          # http(s) only: no data:, javascript: or markup
    img_html = (
        f'<img src="{_e(image_url)}" alt="{name}" class="prod-img" loading="lazy">'
        if image_url else
        '<div class="prod-img-ph">📦</div>'
    )
    prod_desc_key = f"prod_desc_{_e(str(p.get('id','')))}"
    if raw_desc:
        # Product/service DESCRIPTIONS are free text and get translated —
        # unlike `name` above (a protected proper noun/brand-ish label,
        # never touched here).
        _register_dynamic_text(prod_desc_key, raw_desc, business_id)
    desc_html = f'<p class="prod-desc" data-i18n-dyn="{prod_desc_key}">{desc}</p>' if desc else ""
    _verb = "book" if is_service else "order"
    order_text = f"Hi! I'd like to {_verb} {p.get('name','')} from {biz_name}" if biz_name else f"Hi! I'd like to {_verb} {p.get('name','')}"

    # SECURITY/BUGFIX: build the JS call from RAW values with json.dumps (valid JS
    # string literals - quotes/backslashes/newlines escaped), then HTML-escape the
    # whole expression once for the attribute. The previous version put an
    # already-HTML-escaped name inside repr(): the browser decodes &#x27; back to
    # ' before running the handler, so a product name containing an apostrophe
    # broke the Buy Now button and a crafted name ("x',alert(1),'") ran script.
    buy_now_js = _e(
        f"wzBuyNow({int(business_id)},{json.dumps(str(p.get('id','')))},"
        f"{json.dumps(str(p.get('name','Product')))},{price},{json.dumps(str(currency_sym))})"
    ) if business_id else ""
    _buy_key = "pay_btn" if is_service else "buy_now"
    buy_label = f'💳 <span data-i18n="{_buy_key}">{SITE_I18N["en"][_buy_key]}</span>'
    buy_btn = (
        f'<button class="btn-buy" onclick="{buy_now_js}" {"" if available else "disabled"}>{buy_label}</button>'
        if business_id else ""
    )
    return (
        f'<div class="prod-card" data-category="{_e(category)}" data-id="{_e(str(p.get("id","")))}"'
        f' data-name="{_e(name)}" data-price="{price}" data-img="{_e(image_url)}"'
        f' data-desc="{_e(str(p.get("description",""))[:120])}">'
        f'{img_html}'
        f'<div class="prod-body">'
        f'<h3 class="prod-name">{name}</h3>'
        f'{desc_html}'
        f'<div class="prod-foot">'
        f'<span class="prod-price">{_e(currency_sym)}{price:.2f}</span>'
        f'{badge}'
        f'<a class="btn-order" href="{_wa_url(wa_phone, order_text)}" target="_blank" rel="noopener">💬 <span data-i18n="{"book_btn" if is_service else "order_btn"}">{SITE_I18N["en"]["book_btn" if is_service else "order_btn"]}</span></a>'
        f'{buy_btn}'
        f'</div></div></div>'
    )


def _category_filter_html(products: list) -> str:
    cats = sorted({p.get("category") for p in products if p.get("category")})
    if not cats:
        return ""
    pills = [f'<button class="cat-pill active" data-filter="all" onclick="_wzFilter(this,\'all\')"><span data-i18n="filter_all">{SITE_I18N["en"]["filter_all"]}</span></button>']
    for c in cats:
        # SECURITY: the category goes into a JS string inside an HTML attribute -
        # build it with json.dumps then attribute-escape the whole call (the old
        # _e()-inside-quotes form let a category like  x');alert(1);('  break out).
        pills.append(
            f'<button class="cat-pill" data-filter="{_e(c)}" onclick="{_e("_wzFilter(this," + json.dumps(str(c)) + ")")}">{_e(c)}</button>'
        )
    return f'<div class="cat-filters">{"".join(pills)}</div>'


def _about_html(biz: dict, settings: dict) -> str:
    name     = biz.get("name", "Our Business")
    category = biz.get("category", "")
    custom_desc = settings.get("description", "").strip()
    if custom_desc:
        raw_desc = custom_desc
    else:
        # Tasteful auto-generated fallback — no AI required. Still English
        # source text, so it still goes through the same translation path
        # below rather than being treated as "already localized".
        cat_phrase = f"high-quality {category.lower()}" if category else "exceptional products and services"
        raw_desc = (
            f"{name} is dedicated to delivering {cat_phrase} "
            f"with a focus on customer satisfaction. "
            f"We make it easy to order directly on WhatsApp — "
            f"no app downloads, no complicated checkout. "
            f"Just message us and we'll take care of the rest."
        )
    desc = _e(raw_desc)
    _about_src = None if custom_desc else "en"      # None → owner's site language

    # Translation fix: this "About" description is the single biggest
    # untranslated block the audit found (a free-text paragraph, not a
    # fixed UI label — SITE_I18N never covered it). Registered here for
    # server-side translation into every supported language; the client
    # switcher swaps it via data-i18n-dyn (see _i18n_script()).
    about_key = f"about_desc_{biz.get('id','x')}"
    _register_dynamic_text(about_key, raw_desc, biz.get("id"), source_lang=_about_src)

    location_html = ""
    if settings["show_location"] and settings["location"]:
        location_html = f'<p class="about-detail">📍 {_e(settings["location"])}</p>'
    hours_html = ""
    if settings["show_hours"] and settings["business_hours"]:
        hours_html = f'<p class="about-detail">🕐 {_e(settings["business_hours"])}</p>'

    return f"""
  <section class="about-section" id="about">
    <div class="section-inner about-grid">
      <div class="about-text">
        <h2 class="section-title"><span data-i18n="about_us">About Us</span></h2>
        <p class="about-desc" data-i18n-dyn="{about_key}">{desc}</p>
        {location_html}
        {hours_html}
      </div>
      <div class="about-visual">
        <div class="about-stat"><span class="stat-num">💬</span><span class="stat-label" data-i18n="whatsapp_ordering">WhatsApp Ordering</span></div>
        <div class="about-stat"><span class="stat-num">⚡</span><span class="stat-label" data-i18n="fast_delivery">Fast Delivery</span></div>
        <div class="about-stat"><span class="stat-num">🛡</span><span class="stat-label" data-i18n="trusted_secure">Trusted & Secure</span></div>
      </div>
    </div>
  </section>"""


def _reviews_html(reviews: list) -> str:
    if not reviews:
        return ""

    def _stars(rating_str: str) -> str:
        """Convert a rating string like '4', '4.5', '5/5', 'good' to star HTML."""
        s = str(rating_str).strip().lower()
        # Try to extract a number
        m = re.search(r"(\d+(?:\.\d+)?)", s)
        if m:
            score = float(m.group(1))
            # Normalise: if out of 10, bring to 5
            if score > 5:
                score = score / 2
            full  = int(score)
            half  = 1 if (score - full) >= 0.5 else 0
            empty = 5 - full - half
            return "⭐" * full + ("✨" if half else "") + "☆" * empty
        # Text sentiment
        if any(w in s for w in ("excellent","great","amazing","love","perfect")):
            return "⭐⭐⭐⭐⭐"
        if any(w in s for w in ("good","nice","happy","satisfied")):
            return "⭐⭐⭐⭐"
        return "⭐⭐⭐"

    cards = []
    for r in reviews[:6]:
        customer = _e(r.get("customer_name")) if r.get("customer_name") else \
            f'<span data-i18n="customer_fallback">{SITE_I18N["en"]["customer_fallback"]}</span>'
        rating   = r.get("last_rating", "")
        stars    = _stars(rating)
        orders   = r.get("order_count") or 1
        cards.append(
            f'<div class="review-card">'
            f'<div class="review-stars">{stars}</div>'
            f'<p class="review-text">"{_e(str(rating))}"</p>'
            f'<div class="review-author">{customer} · <span data-i18n="orders_label">{SITE_I18N["en"]["orders_label"]}</span>: {_e(str(orders))}</div>'
            f'</div>'
        )

    return f"""
  <section class="reviews-section" id="reviews">
    <div class="section-inner">
      <h2 class="section-title">⭐ <span data-i18n="customer_reviews">Customer Reviews</span></h2>
      <div class="reviews-grid">{"".join(cards)}</div>
    </div>
  </section>"""


def _gallery_html(products: list) -> str:
    imgs = [p for p in products if _safe_logo_url(p.get("image_url"))]
    if not imgs:
        return ""
    items = "".join(
        f'<div class="gallery-item">'
        f'<img src="{_e(p["image_url"])}" alt="{_e(p.get("name",""))}" loading="lazy">'
        f'</div>'
        for p in imgs[:12]
    )
    return f"""
  <section class="gallery-section" id="gallery">
    <div class="section-inner">
      <h2 class="section-title">📸 <span data-i18n="gallery">{SITE_I18N["en"]["gallery"]}</span></h2>
      <div class="gallery-grid">{items}</div>
    </div>
  </section>"""


def _contact_html(biz: dict, settings: dict, wa_phone: str) -> str:
    name  = biz.get("name", "Our Business")
    # Show real contact phone for display; WA button always routes to wa_phone
    # (which may be the shared number) so messages land in the right inbox.
    phone = biz.get("contact_phone", "") or ""

    items = []
    if phone:
        items.append(f'<div class="contact-item"><span class="ci-icon">📞</span><span>{_e(phone)}</span></div>')
    if settings["show_location"] and settings["location"]:
        items.append(f'<div class="contact-item"><span class="ci-icon">📍</span><span>{_e(settings["location"])}</span></div>')
    if settings["show_hours"] and settings["business_hours"]:
        items.append(f'<div class="contact-item"><span class="ci-icon">🕐</span><span>{_e(settings["business_hours"])}</span></div>')
    items_html = "".join(items) if items else '<p class="empty-msg" data-i18n="contact_below">Contact us on WhatsApp below.</p>'

    wa_href = _wa_url(wa_phone, f"Hi {name}! I'd like to get in touch.")

    # Optional embedded map — opt-in (show_map toggle), only rendered when a
    # location string is actually set. Uses Google's no-API-key basic embed
    # endpoint (maps?q=...&output=embed) — no billing/API key setup needed.
    map_html = ""
    if settings.get("show_map") and settings["location"]:
        map_query = quote(settings["location"])
        map_html = (
            f'<div class="contact-map">'
            f'<iframe src="https://www.google.com/maps?q={map_query}&output=embed" '
            f'width="100%" height="280" style="border:0;border-radius:var(--r);" '
            f'allowfullscreen="" loading="lazy" '
            f'referrerpolicy="no-referrer-when-downgrade" '
            f'data-i18n-title="map_title" title="{SITE_I18N["en"]["map_title"]}"></iframe>'
            f'</div>'
        )

    if settings.get("contact_title"):
        _register_dynamic_text(f"contact_title_{biz.get('id','x')}", settings["contact_title"], biz.get("id"))
    _contact_title = (
        f'<span data-i18n-dyn="contact_title_{biz.get("id","x")}">{_e(settings["contact_title"])}</span>' if settings.get("contact_title")
        else '<span data-i18n="get_in_touch">Get In Touch</span>'
    )
    return f"""
  <section class="contact-section" id="contact">
    <div class="section-inner contact-inner">
      <h2 class="section-title">📬 {_contact_title}</h2>
      <div class="contact-details">{items_html}</div>
      {_social_links_html(biz)}
      {map_html}
      <a class="wa-cta-big" href="{wa_href}" target="_blank" rel="noopener">
        💬 <span data-i18n="message_us">Message Us on WhatsApp</span>
      </a>
    </div>
  </section>"""


def _sticky_wa_btn(wa_phone: str, biz_name: str, slug: str = "") -> str:
    if not wa_phone:
        return ""
    # Route through /go/{slug} to track WhatsApp link clicks (acquisition analytics)
    href = f"/go/{_e(slug)}" if slug else _wa_url(wa_phone, f"Hi {biz_name}! I'd like to order.")
    return (
        f'<a class="wa-sticky" href="{href}" rel="noopener" '
        # Accessibility labels were previously hardcoded English and never
        # translated at all — data-i18n-aria/-title (handled in
        # _i18n_script()) swap these attributes along with everything else.
        f'data-i18n-aria="chat_whatsapp" aria-label="{SITE_I18N["en"]["chat_whatsapp"]}" '
        f'data-i18n-title="order_on_whatsapp" title="{SITE_I18N["en"]["order_on_whatsapp"]}">💬</a>'
    )


def _seo_tags(name: str, category: str, tagline: str, slug: str,
              lang: str = "en", logo_url: str = "", desc_key: str = "") -> str:
    title = f"{_e(name)} | {_e(category)}" if category else _e(name)
    desc  = _e(tagline[:160])
    url   = f"https://wazibothq.com/site/{slug}"
    image = logo_url if isinstance(logo_url, str) and re.match(r"^https://[^\s\"'<>]+$", logo_url) else ""
    # Structured data from KNOWN facts only, built with json.dumps (previously
    # hand-assembled: invalid JSON for names containing a backslash, HTML entities
    # inside JSON, and a duplicate "@type" key overriding LocalBusiness with the
    # free-text category). "</" is neutralised so it can never close the script.
    ld = {"@context": "https://schema.org", "@type": "LocalBusiness", "name": name,
          "description": tagline[:160], "url": url, "inLanguage": lang}
    if category:
        ld["additionalType"] = category
    if image:
        ld["image"] = image
    json_ld = json.dumps(ld, ensure_ascii=False).replace("<", "\\u003c")     # no raw "<" in script data
    dyn = f' data-i18n-dyn-content="{_e(desc_key)}"' if desc_key else ""
    img_tag = f'\n  <meta property="og:image" content="{_e(image)}">' if image else ""
    return f"""  <title>{title}</title>
  <meta name="description" content="{desc}"{dyn}>
  <meta property="og:title" content="{_e(name)}">
  <meta property="og:description" content="{desc}"{dyn}>
  <meta property="og:type" content="website">
  <meta property="og:url" content="{_e(url)}">
  <meta property="og:locale" content="{_e(lang)}">{img_tag}
  <link rel="canonical" href="{_e(url)}">
  <script type="application/ld+json">{json_ld}</script>"""


# ── CSS ───────────────────────────────────────────────────────────────────────

def _build_css(palette: dict, font_stack: str, layout: dict, theme: str, theme_dark: str) -> str:
    p = palette
    return f"""
*,*::before,*::after{{box-sizing:border-box;margin:0;padding:0}}
:root{{
  --brand:{theme};--brand-dark:{theme_dark};
  --bg:{p['bg']};--surface:{p['surface']};--surface2:{p['surface2']};
  --text:{p['text']};--muted:{p['muted']};--border:{p['border']};
  --header-bg:{p['header_bg']};--footer-bg:{p['footer_bg']};
  --nav-text:{p['nav_text']};--nav-active:{p['nav_active']};
  --shadow:{p['card_shadow']};
  --maxw:{layout['max_width']};--gridmin:{layout['grid_min']};
  --r:12px;--r2:8px;
}}
html{{scroll-behavior:smooth}}
body{{font-family:{font_stack};background:var(--bg);color:var(--text);line-height:1.6;min-height:100vh}}

/* ── Nav ── */
.site-nav{{background:var(--header-bg);border-bottom:1px solid var(--border);
           position:sticky;top:0;z-index:200;backdrop-filter:blur(12px)}}
.nav-inner{{max-width:var(--maxw);margin:0 auto;padding:0 24px;
            display:flex;align-items:center;height:60px;gap:24px}}
.nav-brand{{font-size:17px;font-weight:700;color:var(--nav-active);white-space:nowrap}}
.nav-links{{display:flex;align-items:center;gap:6px;margin-left:auto}}
.nav-link{{color:var(--nav-text);text-decoration:none;font-size:14px;font-weight:500;
           padding:6px 12px;border-radius:6px;transition:all .15s}}
.nav-link:hover{{color:var(--nav-active);background:var(--surface)}}
.nav-toggle{{display:none;background:none;border:none;color:var(--nav-active);
             font-size:22px;cursor:pointer;margin-left:auto}}
.i18n-switch{{background:var(--surface);color:var(--nav-text);border:1px solid var(--border);
              border-radius:6px;padding:5px 8px;font-size:13px;cursor:pointer;
              margin-left:8px;flex-shrink:0}}
.i18n-switch:hover{{border-color:var(--nav-active)}}

/* ── Hero ── */
.hero{{background:linear-gradient(135deg,var(--brand) 0%,var(--brand-dark) 100%);
       padding:80px 24px;text-align:center}}
.hero-inner{{max-width:680px;margin:0 auto}}
.hero-logo{{width:80px;height:80px;object-fit:contain;border-radius:16px;
            margin-bottom:20px;box-shadow:0 4px 24px rgba(0,0,0,.25)}}
.hero-logo-placeholder{{width:80px;height:80px;border-radius:16px;
  background:rgba(255,255,255,.2);display:inline-flex;align-items:center;
  justify-content:center;font-size:36px;font-weight:800;color:#fff;
  margin-bottom:20px}}
.cat-badge{{background:rgba(255,255,255,.2);color:#fff;padding:5px 14px;
            border-radius:20px;font-size:13px;display:inline-block;margin-bottom:14px}}
.hero-title{{font-size:clamp(30px,5vw,52px);font-weight:800;color:#fff;margin-bottom:12px}}
.hero-tagline{{font-size:clamp(15px,2vw,19px);color:rgba(255,255,255,.88);
               max-width:520px;margin:0 auto 24px}}
.info-chips{{display:flex;gap:10px;justify-content:center;flex-wrap:wrap;margin-bottom:24px}}
.info-chip{{background:rgba(255,255,255,.18);color:#fff;padding:6px 14px;
            border-radius:20px;font-size:13px;backdrop-filter:blur(4px)}}
.hero-cta{{display:inline-flex;align-items:center;gap:8px;
           background:#fff;color:var(--brand);padding:14px 28px;
           border-radius:50px;font-size:16px;font-weight:700;text-decoration:none;
           box-shadow:0 4px 24px rgba(0,0,0,.2);transition:transform .2s,box-shadow .2s}}
.hero-cta:hover{{transform:translateY(-2px);box-shadow:0 8px 32px rgba(0,0,0,.3)}}
.hero-cta-secondary{{background:transparent;color:#fff;border:2px solid rgba(255,255,255,.6);
                      box-shadow:none;margin-left:10px}}
.hero-cta-secondary:hover{{background:rgba(255,255,255,.12);border-color:#fff}}

/* ── Sections ── */
.section-inner{{max-width:var(--maxw);margin:0 auto;padding:0 24px}}
.section-title{{font-size:clamp(20px,3vw,28px);font-weight:700;
                border-left:4px solid var(--brand);padding-left:14px;margin-bottom:28px}}
.products-section,.about-section,.reviews-section,.gallery-section,.contact-section{{
  padding:64px 0}}
.products-section{{background:var(--bg)}}
.about-section{{background:var(--surface)}}
.reviews-section{{background:var(--bg)}}
.gallery-section{{background:var(--surface)}}
.contact-section{{background:var(--surface2)}}

/* ── Category filters ── */
.cat-filters{{display:flex;gap:8px;flex-wrap:wrap;margin-bottom:24px}}
.cat-pill{{background:var(--surface);border:1px solid var(--border);color:var(--muted);
           padding:7px 16px;border-radius:20px;font-size:13px;font-weight:600;
           cursor:pointer;transition:all .15s}}
.cat-pill.active,.cat-pill:hover{{background:var(--brand);color:#fff;border-color:var(--brand)}}

/* ── Product grid ── */
.products-grid{{display:grid;
  grid-template-columns:repeat(auto-fill,minmax(var(--gridmin),1fr));gap:20px}}
.prod-card{{background:var(--surface);border:1px solid var(--border);
            border-radius:var(--r);overflow:hidden;
            transition:transform .2s,box-shadow .2s}}
.prod-card:hover{{transform:translateY(-4px);
                  box-shadow:0 12px 40px var(--shadow)}}
.prod-card.hidden{{display:none!important}}
.social-links{{display:flex;flex-wrap:wrap;gap:10px;justify-content:center;margin:18px 0}}
.social-link{{padding:8px 14px;border:1px solid var(--surface2);border-radius:999px;color:inherit;text-decoration:none;font-size:14px;background:var(--surface2)}}
.social-link:hover{{border-color:var(--brand)}}
.prod-img{{width:100%;height:auto;aspect-ratio:4/3;max-height:320px;object-fit:contain;background:var(--surface2)}}
.prod-img-ph{{width:100%;height:200px;background:var(--surface2);
              display:flex;align-items:center;justify-content:center;font-size:48px}}
.prod-body{{padding:16px}}
.prod-name{{font-size:16px;font-weight:700;margin-bottom:6px}}
.prod-desc{{font-size:13px;color:var(--muted);margin-bottom:12px;line-height:1.5}}
.prod-foot{{display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin-top:auto}}
.prod-price{{font-size:18px;font-weight:700;color:var(--brand)}}
.stock-badge{{font-size:11px;padding:3px 8px;border-radius:4px}}
.stock-badge.in{{background:rgba(0,200,83,.15);color:#00c853}}
.stock-badge.out{{background:rgba(239,68,68,.15);color:#ef4444}}
.btn-order{{background:var(--surface2);color:var(--brand);border:1px solid var(--brand);
            padding:7px 12px;border-radius:var(--r2);font-size:12px;font-weight:600;
            text-decoration:none;white-space:nowrap;transition:all .15s}}
.btn-order:hover{{background:var(--brand);color:#fff}}
.btn-buy{{background:var(--brand);color:#fff;border:none;padding:8px 14px;
           border-radius:var(--r2);font-size:13px;font-weight:700;
           cursor:pointer;white-space:nowrap;transition:opacity .2s}}
.btn-buy:hover{{opacity:.85}}
.btn-buy:disabled{{opacity:.4;cursor:not-allowed}}

/* ── About ── */
.about-grid{{display:grid;grid-template-columns:1fr 1fr;gap:48px;align-items:center}}
.about-desc{{font-size:16px;color:var(--muted);line-height:1.8;margin-bottom:16px}}
.about-detail{{font-size:14px;color:var(--muted);margin-top:10px}}
.about-visual{{display:flex;flex-direction:column;gap:16px}}
.about-stat{{background:var(--surface2);border:1px solid var(--border);
             border-radius:var(--r);padding:20px;display:flex;
             align-items:center;gap:14px}}
.stat-num{{font-size:28px}}
.stat-label{{font-size:14px;font-weight:600}}

/* ── Reviews ── */
.reviews-grid{{display:grid;
  grid-template-columns:repeat(auto-fill,minmax(240px,1fr));gap:20px}}
.review-card{{background:var(--surface);border:1px solid var(--border);
              border-radius:var(--r);padding:20px}}
.review-stars{{font-size:18px;margin-bottom:10px}}
.review-text{{font-size:14px;color:var(--muted);font-style:italic;
              margin-bottom:12px;line-height:1.5}}
.review-author{{font-size:12px;font-weight:600;color:var(--brand)}}

/* ── Gallery ── */
.gallery-grid{{display:grid;
  grid-template-columns:repeat(auto-fill,minmax(200px,1fr));gap:12px}}
.gallery-item{{border-radius:var(--r);overflow:hidden;aspect-ratio:1;
               background:var(--surface2)}}
.gallery-item img{{width:100%;height:100%;object-fit:contain;background:var(--surface2);
                   transition:transform .3s}}
.gallery-item:hover img{{transform:scale(1.05)}}

/* ── Contact ── */
.contact-inner{{text-align:center}}
.contact-details{{display:inline-flex;flex-direction:column;gap:14px;
                  margin:0 auto 32px;text-align:left}}
.contact-item{{display:flex;align-items:center;gap:12px;font-size:15px}}
.ci-icon{{font-size:20px;width:32px;flex-shrink:0}}
.contact-map{{max-width:560px;margin:0 auto 28px;border-radius:var(--r);overflow:hidden;
              box-shadow:0 8px 24px rgba(0,0,0,.25)}}
.contact-map iframe{{display:block}}
.wa-cta-big{{display:inline-flex;align-items:center;gap:10px;
             background:#25D366;color:#fff;padding:16px 32px;
             border-radius:50px;font-size:17px;font-weight:700;
             text-decoration:none;box-shadow:0 4px 20px rgba(37,211,102,.35);
             transition:transform .2s,box-shadow .2s}}
.wa-cta-big:hover{{transform:translateY(-2px);box-shadow:0 8px 32px rgba(37,211,102,.45)}}

/* ── Sticky WA button ── */
.wa-sticky{{position:fixed;bottom:24px;right:24px;z-index:999;
            width:56px;height:56px;border-radius:50%;
            background:#25D366;color:#fff;font-size:26px;
            display:flex;align-items:center;justify-content:center;
            text-decoration:none;box-shadow:0 4px 20px rgba(37,211,102,.5);
            transition:transform .2s,box-shadow .2s}}
.wa-sticky:hover{{transform:scale(1.1);box-shadow:0 8px 32px rgba(37,211,102,.6)}}

/* ── Footer ── */
footer{{background:var(--footer-bg);border-top:1px solid var(--border);
        padding:28px 24px;text-align:center;color:var(--muted);font-size:13px}}
footer a{{color:var(--brand);text-decoration:none}}

/* ── Misc ── */
.empty-msg{{color:var(--muted);text-align:center;padding:48px;font-size:16px}}

/* ── Mobile ── */
@media(max-width:768px){{
  .nav-toggle{{display:block}}
  .nav-links{{display:none;position:absolute;top:60px;left:0;right:0;
              background:var(--header-bg);border-bottom:1px solid var(--border);
              flex-direction:column;padding:12px 24px 20px;gap:4px}}
  .nav-links.open{{display:flex}}
  .about-grid{{grid-template-columns:1fr}}
  .hero{{padding:56px 20px}}
  .products-grid,.reviews-grid{{grid-template-columns:1fr}}
  .gallery-grid{{grid-template-columns:repeat(2,1fr)}}
  .wa-sticky{{bottom:20px;right:20px}}
}}
@media(max-width:480px){{
  .gallery-grid{{grid-template-columns:1fr}}
  .products-section,.about-section,.reviews-section,.gallery-section,.contact-section{{
    padding:48px 0}}
}}
"""


# ── JS ────────────────────────────────────────────────────────────────────────

def _buy_now_html(biz_id: int, currency_sym: str, currency_code: str, palette: dict, theme: str) -> str:
    """Generate the Buy Now cart overlay + JS as a self-contained HTML block.
    Uses a plain Python f-string so no fragile .replace() chain is needed.
    All JS brace literals use {{ }} escaping.
    """
    p = palette
    bg     = p["surface"]
    muted  = p["muted"]
    border = p["border"]
    curr   = currency_code.lower()[:3] if currency_code else "usd"
    # Escape currency symbol for safe JS string embedding
    # JSON-escape (quotes, backslashes, newlines) and neutralise "</script>".
    sym_js = (json.dumps(str(currency_sym)[:8])[1:-1].replace("'", "\\'")
              .replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026"))
    return f"""
<div id="wz-cart-overlay" style="display:none;position:fixed;inset:0;background:rgba(0,0,0,.6);z-index:1000;align-items:center;justify-content:center">
  <div style="background:{bg};border-radius:16px;padding:28px;width:min(420px,94vw);max-height:90vh;overflow-y:auto;">
    <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:20px;">
      <h3 style="font-size:18px;font-weight:700;color:{p['text']}" data-i18n="checkout">Checkout</h3>
      <button onclick="document.getElementById('wz-cart-overlay').style.display='none'"
        style="background:none;border:none;font-size:22px;cursor:pointer;color:{muted}">&#x2715;</button>
    </div>
    <div id="wz-cart-items" style="margin-bottom:20px;border-bottom:1px solid {border};padding-bottom:16px;color:{p['text']}"></div>
    <div style="display:flex;justify-content:space-between;margin-bottom:20px;color:{p['text']}">
      <span style="font-weight:600" data-i18n="total">Total</span>
      <span id="wz-cart-total" style="font-weight:700;font-size:18px;color:{theme}"></span>
    </div>
    <button id="wz-checkout-btn" onclick="wzCheckout()"
      style="width:100%;background:{theme};color:#fff;border:none;padding:14px;border-radius:10px;font-size:16px;font-weight:700;cursor:pointer;">
      &#x1F4B3; <span data-i18n="pay_securely">Pay Securely</span>
    </button>
    <div style="text-align:center;margin-top:12px;font-size:11px;color:{muted};">
      &#x1F512; <span data-i18n="secure_payments">{SITE_I18N["en"]["secure_payments"]}</span>
    </div>
  </div>
</div>
<script>
var _wzBizId   = {biz_id};
var _wzCurrSym = '{sym_js}';
var _wzCurrCode= '{curr}';
var _wzCart    = [];

function _wzEsc(s) {{
  return String(s).replace(/[&<>"']/g, function(c) {{
    return {{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}}[c];
  }});
}}

function wzBuyNow(bizId, prodId, prodName, price, currSym) {{
  _wzCart = [{{ id: prodId, name: prodName, price: parseFloat(price), quantity: 1 }}];
  _wzShowCart(currSym || _wzCurrSym);
}}

function _wzShowCart(sym) {{
  var overlay  = document.getElementById('wz-cart-overlay');
  var itemsEl  = document.getElementById('wz-cart-items');
  var totalEl  = document.getElementById('wz-cart-total');
  if (!overlay) return;
  var total = 0;
  itemsEl.innerHTML = _wzCart.map(function(i) {{
    total += i.price * i.quantity;
    return '<div style="display:flex;justify-content:space-between;padding:8px 0;">'
      + '<span>' + _wzEsc(i.name) + '</span>'
      + '<span style="font-weight:600">' + _wzEsc(sym) + (i.price * i.quantity).toFixed(2) + '</span>'
      + '</div>';
  }}).join('');
  if (totalEl) totalEl.textContent = sym + total.toFixed(2);
  overlay.style.display = 'flex';
}}

function wzCheckout() {{
  var btn = document.getElementById('wz-checkout-btn');
  // Dynamic JS-generated text (was previously hardcoded English —
  // see _wzT()/WZ_I18N above) now follows whatever language the visitor
  // has selected, same as every other label on the page.
  var payLabel = '💳 ' + _wzT('pay_securely', 'Pay Securely');
  if (btn) {{ btn.disabled = true; btn.textContent = _wzT('redirecting_stripe', 'Redirecting to Stripe…'); }}
  fetch('/billing/product-checkout', {{
    method: 'POST',
    headers: {{ 'Content-Type': 'application/json' }},
    body: JSON.stringify({{
      business_id: _wzBizId,
      items:    _wzCart.map(function(i) {{ return {{ id: i.id, name: i.name, price: i.price, quantity: i.quantity }}; }}),
      currency: _wzCurrCode
    }})
  }})
  .then(function(r) {{ return r.json(); }})
  .then(function(data) {{
    if (data.url) {{
      window.location.href = data.url;
    }} else {{
      // data.detail/data.error come straight from our own backend, already
      // in English (API error strings, not customer-facing site copy) — not
      // translated, matching the rest of this dashboard's error handling.
      alert(_wzT('checkout_unavailable', 'Checkout unavailable') + ': ' + (data.detail || data.error || _wzT('checkout_connect_error')));
      if (btn) {{ btn.disabled = false; btn.textContent = payLabel; }}
    }}
  }})
  .catch(function() {{
    alert(_wzT('checkout_connect_error', 'Could not connect to checkout. Please use WhatsApp to order.'));
    if (btn) {{ btn.disabled = false; btn.textContent = payLabel; }}
  }});
}}
</script>
"""
_JS = """
<script>
function _wzFilter(btn,cat){
  document.querySelectorAll('.cat-pill').forEach(p=>p.classList.remove('active'));
  btn.classList.add('active');
  document.querySelectorAll('.prod-card').forEach(card=>{
    const c=card.getAttribute('data-category');
    card.classList.toggle('hidden',cat!=='all'&&c!==cat);
  });
}
function toggleMobileNav(){
  document.getElementById('nav-links').classList.toggle('open');
}
// Close nav when a link is clicked
document.querySelectorAll('.nav-link').forEach(a=>a.addEventListener('click',()=>{
  document.getElementById('nav-links').classList.remove('open');
}));
</script>
"""


# ── Main entry point ──────────────────────────────────────────────────────────

# ── Currency helper ────────────────────────────────────────────────────────────
# Maps currency symbols to ISO-4217 codes for the site generator.
# Mirrors _SYMBOL_TO_ISO in billing_routes.py — kept in sync manually.
_SG_SYM_TO_ISO: dict = {
    "$": "usd", "US$": "usd", "USD": "usd",
    "£": "gbp", "GBP": "gbp",
    "€": "eur", "EUR": "eur",
    "R": "zar", "ZAR": "zar",
    "ZWL$": "zwl", "ZWL": "zwl",
    "zł": "pln", "PLN": "pln", "zl": "pln",
    "₦": "ngn", "NGN": "ngn",
    "KSh": "kes", "KES": "kes",
    "GH₵": "ghs", "GHS": "ghs",
    "UGX": "ugx", "TZS": "tzs", "ZMW": "zmw",
    "₹": "inr", "INR": "inr",
    "PKR": "pkr", "BDT": "bdt",
    "A$": "aud", "AUD": "aud",
    "C$": "cad", "CAD": "cad",
    "AED": "aed", "SGD": "sgd",
    "RM": "myr", "MYR": "myr",
}


def _biz_currency_code(biz: dict) -> str:
    """
    Return the correct lowercase ISO-4217 currency code for a business.

    Priority:
      1. `currency` column — if it looks like a 3-letter ISO code
      2. `currency_symbol` — derived via _SG_SYM_TO_ISO
      3. "usd" fallback

    This prevents the site from embedding the wrong _wzCurrCode in the
    Buy Now JS, which caused Stripe to charge USD instead of PLN.
    """
    db_cur = (biz.get("currency") or "").strip().upper()
    if db_cur and len(db_cur) == 3 and db_cur.isalpha():
        return db_cur.lower()
    sym = (biz.get("currency_symbol") or "").strip()
    if sym:
        iso = _SG_SYM_TO_ISO.get(sym) or _SG_SYM_TO_ISO.get(sym.upper())
        if iso:
            return iso
    return "usd"


def generate_site_html(slug: str) -> str:
    """
    Generate a complete branded HTML website for a business.
    Fully self-contained single-file HTML.
    """
    biz, products = _get_business_and_products(slug)
    if not biz:
        return _fallback_html(slug)

    # Brackets this page's generation for the dynamic-content translation
    # registry (About description, product/service descriptions) — see the
    # module-level comment above _dyn_i18n_ctx for why a ContextVar and not
    # a plain module dict.
    settings   = _get_site_settings(biz.get("features_json"))
    site_lang  = _site_language(biz, settings)
    _dyn_i18n_start(site_lang)

    name         = biz.get("name", "Our Business")
    category     = biz.get("category", "")
    _settings0   = _get_site_settings(biz.get("features_json"))
    tagline      = (_settings0.get("hero_tagline") or biz.get("tagline") or _settings0.get("description")
                    or f"Order {category or 'products'} on WhatsApp")
    # theme and theme_dark derived below via palette.accent / accent_color override
    currency_sym = biz.get("currency_symbol", "$")
    # Resolve the correct WhatsApp number to link to:
    # - use_shared_number=True (or no dedicated number set): route to WaziBot shared inbox
    #   so messages land in the platform inbox and get routed to this business automatically.
    #   The pre-filled message MUST include the business name so the shared inbox can route it.
    # - use_shared_number=False AND contact_phone set: use the business's own dedicated line.
    SHARED_WA_NUMBER = "447774128484"  # WaziBot shared UK number (no + prefix for wa.me)
    use_shared       = biz.get("use_shared_number", True)
    dedicated_phone  = re.sub(r"[^\d]", "", biz.get("contact_phone") or "")
    wa_phone         = dedicated_phone if (not use_shared and dedicated_phone) else SHARED_WA_NUMBER

    palette    = THEME_PRESETS.get(settings["theme_style"], THEME_PRESETS["dark_modern"])
    font_stack = FONT_PRESETS.get(settings["font"], FONT_PRESETS.get("inter", "'Inter',sans-serif"))
    font_google= FONT_GOOGLE_FAMILIES.get(settings["font"], FONT_GOOGLE_FAMILIES.get("inter","Inter:wght@400;700"))
    # Visitors' addresses must not go to Google: only fonts we host ourselves are linked;
    # any other choice falls back to the font stack in the stylesheet.
    _font_css  = SELF_HOSTED_FONT_CSS.get(settings["font"])
    font_link  = f'<link href="{_font_css}" rel="stylesheet">' if _font_css else ""
    layout     = LAYOUT_PRESETS.get(settings["layout"],  LAYOUT_PRESETS["standard"])

    # Custom accent colour: user-picked hex overrides theme default.
    # Falls back to theme accent → business theme_colour → safe green.
    custom_accent = settings.get("accent_color", "").strip()
    if custom_accent and re.fullmatch(r"#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})", custom_accent):
        theme       = custom_accent
        theme_dark  = _hex_darken(custom_accent, 25)
    else:
        # Use theme's built-in accent (new themes have it; old themes fall back to theme_colour)
        theme       = palette.get("accent") or biz.get("theme_colour") or "#00c853"
        # theme_colour is tenant-controlled and lands in a <style> block: hex colours only.
        if not (isinstance(theme, str) and re.fullmatch(r"#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})", theme.strip())):
            theme = "#00c853"
        theme = theme.strip()
        theme_dark  = _hex_darken(theme, 25)

    # Fetch reviews if enabled
    reviews = []
    if settings["show_reviews"]:
        reviews = _get_reviews(biz["id"])

    # Decide which optional sections exist (drives nav)
    sections = {
        "about":   True,  # always — falls back to generated copy
        "reviews": bool(reviews),
        "gallery": settings["show_gallery"] and any(p.get("image_url") for p in products),
        "contact": True,
    }

    css           = _build_css(palette, font_stack, layout, theme, theme_dark)
    _seo_custom   = settings.get("hero_tagline") or biz.get("tagline") or settings.get("description") or ""
    _register_dynamic_text("meta_desc", tagline[:160], biz["id"], source_lang=None if _seo_custom else "en")
    seo           = _seo_tags(name, category, tagline, slug, lang=site_lang,
                              logo_url=biz.get("logo_url", ""), desc_key="meta_desc")
    nav           = _nav_html(sections, name)
    is_service    = bool(biz.get("is_service_business", False))
    hero          = _hero_html(biz, settings, wa_phone, is_service)
    products_sec  = _products_section_html(products, currency_sym, wa_phone, name, biz['id'], is_service)
    about_sec     = _about_html(biz, settings)
    reviews_sec   = _reviews_html(reviews)
    gallery_sec   = _gallery_html(products) if sections["gallery"] else ""
    contact_sec   = _contact_html(biz, settings, wa_phone)
    wa_sticky     = _sticky_wa_btn(wa_phone, name, slug=_name_to_slug(name))

    # Buy Now cart overlay — clean function call, no fragile string replacement
    buy_now_html = (
        _buy_now_html(
            biz_id        = biz["id"],
            currency_sym  = currency_sym,
            currency_code = _biz_currency_code(biz),
            palette       = palette,
            theme         = theme,
        )
    ) if settings["show_ordering"] else ""

    # Every _register_dynamic_text() call made by the section builders
    # above (about description, product/service descriptions) gets
    # translated here, once, into every supported language.
    dynamic_i18n = _dyn_i18n_collect_and_translate()
    _tstatus = _dyn_i18n_status()
    _dir = "rtl" if site_lang in SITE_I18N_RTL_LANGS else "ltr"

    return f"""<!DOCTYPE html>
<html lang="{site_lang}" dir="{_dir}">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <meta name="wz-translation-status" content="{_tstatus["status"]}">
  {seo}
  {font_link}
  <style>{css}</style>
</head>
<body>
{nav}
{buy_now_html}
{hero}
{products_sec}
{about_sec}
{reviews_sec}
{gallery_sec}
{contact_sec}
  <footer>
    <p><span data-i18n="powered_by">Powered by</span> <a href="https://wazibothq.com" target="_blank" rel="noopener">WaziBot</a>
       &mdash; <span data-i18n="footer_tagline">{SITE_I18N["en"]["footer_tagline"]}</span></p>
    <p style="margin-top:8px;font-size:11px;opacity:.6;">🔒 <span data-i18n="footer_secure">{SITE_I18N["en"]["footer_secure"]}</span></p>
    <p id="wz-translation-note" hidden style="margin-top:8px;font-size:11px;opacity:.8;" data-i18n="translation_partial">{SITE_I18N["en"]["translation_partial"]}</p>
  </footer>
{wa_sticky}
{_JS}
{_i18n_script(dynamic_i18n, site_lang, _tstatus["lang_ok"])}
</body>
</html>"""


def _fallback_html(slug: str) -> str:
    return (
        "<!DOCTYPE html><html><head><title>Store not found</title>"
        "<meta charset='UTF-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
        "<style>body{font-family:sans-serif;background:#0a0a0a;color:#f0f0f0;"
        "display:flex;align-items:center;justify-content:center;min-height:100vh;"
        "text-align:center;padding:24px}</style></head><body>"
        f"<div><h1 style='color:#00c853'>WaziBot</h1>"
        f"<p>Business <strong>{_e(slug)}</strong> not found or not yet public.</p>"
        "<a href='/directory' style='color:#00c853'>&#x2190; Browse all businesses</a>"
        "</div></body></html>"
    )