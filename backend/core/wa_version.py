"""core/wa_version.py: the ONE place the WhatsApp / Meta Graph API version is configured.

WA_GRAPH_VERSION (environment) selects the version for every Graph call WaziBot makes. The default is
"v25.0" (usable until 29 Jul 2028 per Meta's version table). Rollback: set WA_GRAPH_VERSION to the old
value. An existing environment override wins over the default, so it can also keep an old version pinned.
See docs/ai-development/P0_GRAPH_API.md for sources, staged rollout and rollback.
"""
from __future__ import annotations

import os
import re

DEFAULT_GRAPH_VERSION = "v25.0"
_PATTERN = re.compile(r"^v\d{1,3}\.\d{1,2}$")


def graph_version() -> str:
    """Configured version, read on every call (so it can be changed without a deploy). An invalid
    value falls back to the default instead of producing a broken URL."""
    v = (os.getenv("WA_GRAPH_VERSION") or "").strip()
    return v if _PATTERN.match(v) else DEFAULT_GRAPH_VERSION


def graph_url(path: str = "") -> str:
    """https://graph.facebook.com/<version>/<path>"""
    return f"https://graph.facebook.com/{graph_version()}/{str(path).lstrip('/')}"
