"""
Internal (staff-only) notes on a customer.

Kept in their own table, not in user_memory: the bot rewrites user_memory on every
conversation, and nothing here may ever reach an AI prompt or a WhatsApp message.
Every query is scoped by business_id.
"""
from core.db import supabase

TABLE = "customer_notes"
_MISSING_TABLE_CODES = ("42P01", "PGRST205")


class NotesUnavailable(Exception):
    """The customer_notes migration has not been applied to this database."""


def _run(query):
    try:
        return query.execute()
    except Exception as exc:
        if str(getattr(exc, "code", "")) in _MISSING_TABLE_CODES:
            raise NotesUnavailable() from exc
        raise


def list_notes(customer_id: int, business_id: int, limit: int = 20) -> list[dict]:
    """The newest `limit` notes, oldest first, in the shape the dashboard and app read."""
    res = _run(
        supabase.table(TABLE)
        .select("body, author_username, created_at, id")
        .eq("business_id", business_id)
        .eq("customer_id", customer_id)
        .order("id", desc=True)
        .limit(limit)
    )
    return [
        {"text": r.get("body", ""), "agent": r.get("author_username") or "agent", "timestamp": r.get("created_at")}
        for r in reversed(res.data or [])
    ]


def add_note(customer_id: int, business_id: int, body: str, author: str) -> None:
    res = _run(
        supabase.table(TABLE).insert(
            {"business_id": business_id, "customer_id": customer_id, "body": body, "author_username": author}
        )
    )
    if not res.data:
        raise RuntimeError("note insert returned no row")
