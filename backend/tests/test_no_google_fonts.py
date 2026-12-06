"""Public pages must not make visitors' browsers call Google (their IP address would be sent)."""
import os
import re

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(HERE, "..")


def _source(*parts):
    with open(os.path.join(ROOT, *parts), encoding="utf8") as f:
        return f.read()


def test_booking_page_uses_our_own_fonts():
    src = _source("routes", "booking_routes.py")
    assert "fonts.googleapis.com" not in src
    assert "/static/fonts/syne-dm-mono.css" in src


def test_generated_sites_link_no_google_font():
    src = _source("services", "site_generator.py")
    assert "https://fonts.googleapis.com" not in src
    assert "fonts.gstatic.com" not in src
    for path in re.findall(r'"/static/fonts/[^"]+\.css"', src):
        assert os.path.exists(os.path.join(ROOT, "..", path.strip('"').lstrip("/"))), path
