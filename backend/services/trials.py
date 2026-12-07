"""Super Admin: extend a business's free trial.

Adds days to the current trial end (or to now, if the trial has already ended). A business that already
pays is refused. If the business has a Stripe subscription that is still in its trial, Stripe's trial end
is moved first; the database is only written after Stripe agrees, so the two never disagree (Stripe's
later subscription.updated webhook then carries the same date).
"""
from __future__ import annotations

import datetime as _dt
import logging
from typing import Optional

log = logging.getLogger("wazibot.trials")

MAX_DAYS = 90
EXTENDABLE = ("", "trialing", "trial", "expired", "free")


class TrialError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status, self.message = status, message


def _parse(value) -> Optional[_dt.datetime]:
    if not value:
        return None
    try:
        parsed = _dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=_dt.timezone.utc)


def _move_stripe_trial(sub_id: str, business_id: int, new_end: _dt.datetime) -> bool:
    """True if a Stripe trial was moved, False if there is no Stripe trial to move. Raises on failure."""
    from billing import stripe_service
    stripe = stripe_service._stripe()
    if stripe is None:
        raise TrialError(409, "Stripe is not configured, so the Stripe trial could not be moved.")
    sub, problem, _code = stripe_service._owned_subscription(stripe, business_id)
    if problem:
        raise TrialError(409, problem)
    if stripe_service._g(sub, "status") != "trialing":
        return False
    stripe.Subscription.modify(sub_id, trial_end=int(new_end.timestamp()), proration_behavior="none")
    return True


def extend_trial(business_id: int, days: int, now: Optional[_dt.datetime] = None) -> dict:
    """Returns {"previous_end", "trial_ends_at", "stripe_synced"}. Raises TrialError."""
    from core.db import supabase
    if not isinstance(days, int) or not 1 <= days <= MAX_DAYS:
        raise TrialError(422, f"Choose between 1 and {MAX_DAYS} days.")
    rows = (supabase.table("businesses")
            .select("id, billing_status, trial_started_at, trial_ends_at, stripe_subscription_id")
            .eq("id", business_id).limit(1).execute().data or [])
    if not rows:
        raise TrialError(404, "Business not found")
    biz = rows[0]
    status = (biz.get("billing_status") or "").lower()
    if status in ("active", "paid"):
        raise TrialError(409, "This business already pays for a plan, so it has no trial to extend.")
    if status not in EXTENDABLE:
        raise TrialError(409, f"This business's billing is '{status}', not a trial. Resolve the billing first.")

    now = now or _dt.datetime.now(_dt.timezone.utc)
    previous = _parse(biz.get("trial_ends_at"))
    new_end = max(previous or now, now) + _dt.timedelta(days=days)

    stripe_synced = False
    if biz.get("stripe_subscription_id"):
        try:
            stripe_synced = _move_stripe_trial(biz["stripe_subscription_id"], business_id, new_end)
        except TrialError:
            raise
        except Exception as exc:
            log.error("trial extension: Stripe refused  business=%s  err=%s", business_id, type(exc).__name__)
            raise TrialError(409, "Stripe did not accept the new trial end. Nothing was changed.")

    patch = {"billing_status": "trialing", "trial_ends_at": new_end.isoformat()}
    if not biz.get("trial_started_at"):
        patch["trial_started_at"] = now.isoformat()
    supabase.table("businesses").update(patch).eq("id", business_id).execute()
    return {"previous_end": previous.isoformat() if previous else None,
            "trial_ends_at": new_end.isoformat(), "stripe_synced": stripe_synced}
