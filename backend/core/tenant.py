"""
core/tenant.py - small, additive helpers for tenant-scoped data access.

WHY: the backend talks to Supabase with the service-role key, which BYPASSES Row Level Security.
Tenant isolation therefore depends entirely on every query carrying `business_id = <authenticated
business>`. These helpers make the safe form the short form.

RULES (enforced here):
  * The business id comes ONLY from the authenticated context (`require_business_id(user)`), never
    from a request body, query string or path parameter.
  * A row that exists under another business is indistinguishable from a row that does not exist
    (same 404), so ids cannot be probed.
  * `business_id` / `id` can never be changed through `scoped_update`.

Nothing in this module imports the database client: callers pass it in, which keeps it trivially
testable and avoids import-time side effects.
"""

from typing import Any, Optional

from fastapi import HTTPException

# Columns a tenant-scoped update may never write.
_PROTECTED_COLUMNS = ("id", "business_id")


def require_business_id(user: Optional[dict]) -> int:
    """Return the authenticated business id from the auth context (the dict produced by
    core.auth.get_current_user). Raises 403 when there is none (for example a superadmin session
    that has not selected a business). Never accepts an id from anywhere else."""
    bid = (user or {}).get("business_id")
    if isinstance(bid, bool) or not isinstance(bid, int) or bid <= 0:
        raise HTTPException(403, "Business account required")
    return bid


def scope(query: Any, business_id: int) -> Any:
    """Apply the tenant filter to a postgrest select/update/delete builder."""
    if isinstance(business_id, bool) or not isinstance(business_id, int) or business_id <= 0:
        raise ValueError("business_id must be a positive integer")
    return query.eq("business_id", business_id)


def get_owned_row(client: Any, table: str, row_id: Any, business_id: int,
                  columns: str = "*", id_column: str = "id") -> dict:
    """Fetch one row by id, scoped to the business, or raise 404."""
    res = scope(client.table(table).select(columns).eq(id_column, row_id), business_id).limit(1).execute()
    rows = getattr(res, "data", None) or []
    if not rows:
        raise HTTPException(404, "Not found")
    return rows[0]


def scoped_update(client: Any, table: str, row_id: Any, business_id: int, patch: dict,
                  id_column: str = "id") -> dict:
    """Update one row by id, scoped to the business; returns the updated row or raises 404.
    The id and business_id columns are stripped from the patch."""
    safe = {k: v for k, v in (patch or {}).items() if k not in _PROTECTED_COLUMNS}
    if not safe:
        raise HTTPException(422, "No fields to update")
    res = scope(client.table(table).update(safe).eq(id_column, row_id), business_id).execute()
    rows = getattr(res, "data", None) or []
    if not rows:
        raise HTTPException(404, "Not found")
    return rows[0]


def scoped_delete(client: Any, table: str, row_id: Any, business_id: int,
                  id_column: str = "id") -> dict:
    """Delete one row by id, scoped to the business; returns the deleted row or raises 404."""
    res = scope(client.table(table).delete().eq(id_column, row_id), business_id).execute()
    rows = getattr(res, "data", None) or []
    if not rows:
        raise HTTPException(404, "Not found")
    return rows[0]
