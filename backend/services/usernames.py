"""Rules for choosing a new username. Used by the availability check and the change itself.

These apply to a *changed* username only: names created at sign-up, which may contain spaces or
other characters, keep working.
"""
from __future__ import annotations

import re
from typing import Optional

MIN_LENGTH, MAX_LENGTH = 3, 50
_ALLOWED = re.compile(r"[a-z0-9_]+")
TAKEN = "Username already in use"


def normalise(username: str) -> str:
    """Sign-in lower-cases what is typed, so a stored username must be lower case."""
    return (username or "").strip().lower()


def format_problem(username: str) -> Optional[str]:
    if len(username) < MIN_LENGTH:
        return f"At least {MIN_LENGTH} characters required"
    if len(username) > MAX_LENGTH:
        return f"At most {MAX_LENGTH} characters allowed"
    if not _ALLOWED.fullmatch(username):
        return "Only letters, numbers and underscores allowed"
    return None


def is_taken(username: str, business_id: int) -> bool:
    """True if the Super Admin or another business uses this name, in any letter case.
    Raises if the database cannot be read: never report a name free without having looked."""
    from core.auth import SUPER_ADMIN_USERNAME
    from core.db import supabase
    if username == SUPER_ADMIN_USERNAME.lower():
        return True
    # "_" is a wildcard for ilike, so escape it and still compare the results exactly.
    pattern = username.replace("_", "\\_")
    res = (supabase.table("businesses").select("id, owner_username")
           .ilike("owner_username", pattern).neq("id", business_id).limit(10).execute())
    return any(normalise(row.get("owner_username")) == username for row in (res.data or []))
