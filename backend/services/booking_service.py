"""
services/booking_service.py — Appointment Booking Engine (Phases 2-5)

PURPOSE
───────
Adds appointment booking to WaziBot WITHOUT touching the existing
order/product/payment flows.

Retail businesses: unaffected. Booking is gated on is_service_business=True
in the business record. The AI only routes to booking logic when this flag
is set.

DESIGN PRINCIPLES
─────────────────
• Zero imports from services/ai.py  (no circular imports)
• Never raises — all parse/check functions return safe defaults
• Coexists with order_parser_service — doesn't replace or conflict
• Booking states are separate from order states (different prefix)
• Supabase table: bookings (see MIGRATION at bottom of this file)

BOOKING FLOW (WhatsApp conversation)
─────────────────────────────────────
  customer: "Book me tomorrow at 2pm"
  AI: "Confirming your booking:
       📅 Date: Thursday 5 June 2026
       🕐 Time: 2:00 PM
       Is this correct? Reply yes to confirm or no to change."
  customer: "yes"
  AI: "✅ Booking confirmed! You'll receive a reminder 24h before."

BOOKING STATES (added to STATE.ALL — don't conflict with order states)
───────────────────────────────────────────────────────────────────────
  awaiting_booking_date   — collecting the date
  awaiting_booking_time   — date captured, collecting time
  booking_confirm         — full details shown, waiting for yes/no
"""

from __future__ import annotations

import re
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone, timedelta, date, time as dt_time
from typing import Optional

log = logging.getLogger(__name__)


# ─────────────────────────────────────────────────────────────────────────────
# DATA CLASSES
# ─────────────────────────────────────────────────────────────────────────────

@dataclass
class ParsedBooking:
    """Result of parsing a booking request from customer text."""
    has_booking_intent: bool = False
    date_str:     Optional[str] = None   # ISO format: YYYY-MM-DD
    time_str:     Optional[str] = None   # HH:MM (24h)
    end_date_str: Optional[str] = None   # For range bookings (e.g. hotel)
    duration_hrs: Optional[float] = None
    service_name: Optional[str] = None   # Extracted service type if mentioned
    raw_text:     str = ""
    confidence:   float = 0.0
    parse_notes:  str = ""


@dataclass
class BookingSlot:
    """A proposed or confirmed appointment slot."""
    booking_date: str   # YYYY-MM-DD
    start_time:   str   # HH:MM
    end_time:     str   # HH:MM (start + duration)
    duration_hrs: float = 1.0
    service_name: str   = ""
    notes:        str   = ""


# ─────────────────────────────────────────────────────────────────────────────
# DATE / TIME PARSING
# ─────────────────────────────────────────────────────────────────────────────

_MONTHS = {
    "jan": 1, "january": 1, "feb": 2, "february": 2,
    "mar": 3, "march": 3,   "apr": 4, "april": 4,
    "may": 5,               "jun": 6, "june": 6,
    "jul": 7, "july": 7,    "aug": 8, "august": 8,
    "sep": 9, "september": 9, "sept": 9,
    "oct": 10, "october": 10,
    "nov": 11, "november": 11,
    "dec": 12, "december": 12,
}

_WEEKDAYS = {
    "monday": 0, "mon": 0,
    "tuesday": 1, "tue": 1, "tues": 1,
    "wednesday": 2, "wed": 2,
    "thursday": 3, "thu": 3, "thurs": 3,
    "friday": 4, "fri": 4,
    "saturday": 5, "sat": 5,
    "sunday": 6, "sun": 6,
}

_BOOKING_INTENT_PATTERNS = re.compile(
    r"\b(book|appointment|appoint|schedule|reserve|slot|session|visit|"
    # Phase 7 (2026-09-26): bare "come" added — the spec's own worked
    # example is literally "Can I come tomorrow afternoon?", which has
    # neither "come in" nor "come over". Kept in sync with services/
    # _ai_intent.py's _BOOKING_INTENT_RE, which gates whether ai.py enters
    # this booking flow at all — that check was updated the same way, so
    # this one must match it or a message that gets past the gate could
    # still fail to parse here.
    r"come|come in|come over|see you|meeting|consultation)\b",
    re.IGNORECASE,
)

# Date patterns
_DATE_SLASH  = re.compile(r"\b(\d{1,2})[/\-\.](\d{1,2})(?:[/\-\.](\d{2,4}))?\b")
_DATE_WORDS  = re.compile(
    r"\b(\d{1,2})\s+(?:of\s+)?(" + "|".join(_MONTHS.keys()) + r")"
    r"(?:\s+(\d{4}))?\b", re.IGNORECASE
)
_DATE_ISO    = re.compile(r"\b(\d{4})[/\-](\d{1,2})[/\-](\d{1,2})\b")
_DATE_RANGE  = re.compile(
    r"\bfrom\s+(\d{1,2}[/\-\.]\d{1,2}(?:[/\-\.]\d{2,4})?)"
    r"\s+(?:to|until|till)\s+(\d{1,2}[/\-\.]\d{1,2}(?:[/\-\.]\d{2,4})?)\b",
    re.IGNORECASE,
)

# Relative dates
_REL_TODAY     = re.compile(r"\btoday\b",                   re.IGNORECASE)
_REL_TOMORROW  = re.compile(r"\btomorrow\b",                re.IGNORECASE)
_REL_NEXT_WEEK = re.compile(r"\bnext\s+week\b",             re.IGNORECASE)
_REL_THIS_WEEK = re.compile(r"\bthis\s+(\w+day)\b",         re.IGNORECASE)
_REL_NEXT_DAY  = re.compile(r"\bnext\s+(\w+day)\b",         re.IGNORECASE)
_REL_IN_DAYS   = re.compile(r"\bin\s+(\d+)\s+days?\b",      re.IGNORECASE)

# Time patterns
_TIME_12H = re.compile(
    r"\b(\d{1,2})(?::(\d{2}))?\s*(am|pm)\b", re.IGNORECASE
)
_TIME_24H = re.compile(r"\b(\d{1,2}):(\d{2})\b")
_TIME_OCLOCK = re.compile(r"\b(\d{1,2})\s*o'?\s*clock\b", re.IGNORECASE)

# Vague time-of-day words — used as a fallback ONLY when no exact time was
# given at all, so "tomorrow afternoon" still produces something bookable
# instead of forcing the customer back through another round-trip just to
# name an exact hour. Deliberately conservative, business-hours-appropriate
# defaults — a business can always be asked to adjust in the confirmation
# step if the default doesn't suit them.
_TIME_OF_DAY_WORDS = {
    "early morning": "07:00", "morning": "09:00",
    "midday": "12:00", "noon": "12:00", "lunchtime": "12:00",
    "afternoon": "14:00", "mid-afternoon": "15:00",
    "evening": "17:00", "tonight": "18:00", "late": "19:00",
}
_TIME_OF_DAY_PATTERN = re.compile(
    r"\b(" + "|".join(re.escape(k) for k in sorted(_TIME_OF_DAY_WORDS, key=len, reverse=True)) + r")\b",
    re.IGNORECASE,
)

# Bare weekday name with no "next"/"this" prefix — e.g. just "Friday 10am".
# _REL_NEXT_DAY/_REL_THIS_WEEK below require that prefix; this is the far
# more natural, common phrasing and previously wasn't recognised at all.
# Matches any full or abbreviated weekday name; resolved by taking the
# first 3 letters and looking them up in _WEEKDAYS, which already has an
# entry for every day in both forms.
_REL_BARE_WEEKDAY = re.compile(
    r"\b(mon|tue|wed|thu|fri|sat|sun)[a-z]*\b", re.IGNORECASE
)

# Duration
_DUR_PATTERN = re.compile(
    r"\b(\d+(?:\.\d+)?)\s*(?:hour|hr|h)\s*(?:(\d+)\s*(?:min|minutes?))?\b",
    re.IGNORECASE,
)


def _today() -> date:
    return datetime.now(timezone.utc).date()


def _parse_date_str(raw: str) -> Optional[date]:
    """Try to extract a date from a short string like '14/09' or '5 june 2026'."""
    raw = raw.strip()
    today = _today()

    m = _DATE_ISO.match(raw)
    if m:
        try:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            pass

    m = _DATE_SLASH.match(raw)
    if m:
        d, mo = int(m.group(1)), int(m.group(2))
        yr = int(m.group(3)) if m.group(3) else today.year
        if yr < 100: yr += 2000
        try:
            dt = date(yr, mo, d)
            if dt < today: dt = date(yr + 1, mo, d)
            return dt
        except ValueError:
            try:
                return date(yr, d, mo)  # try swapped
            except ValueError:
                pass

    m = _DATE_WORDS.match(raw)
    if m:
        d  = int(m.group(1))
        mo = _MONTHS.get(m.group(2).lower(), 0)
        yr = int(m.group(3)) if m.group(3) else today.year
        if mo:
            try:
                dt = date(yr, mo, d)
                if dt < today: dt = date(yr + 1, mo, d)
                return dt
            except ValueError:
                pass
    return None


def _resolve_relative_date(text: str) -> Optional[date]:
    today = _today()

    if _REL_TODAY.search(text):
        return today
    if _REL_TOMORROW.search(text):
        return today + timedelta(days=1)
    if _REL_NEXT_WEEK.search(text):
        return today + timedelta(weeks=1)

    m = _REL_IN_DAYS.search(text)
    if m:
        return today + timedelta(days=int(m.group(1)))

    for pattern in (_REL_NEXT_DAY, _REL_THIS_WEEK):
        m = pattern.search(text)
        if m:
            day_word = m.group(1).lower()
            target_wd = _WEEKDAYS.get(day_word)
            if target_wd is not None:
                delta = (target_wd - today.weekday() + 7) % 7
                if delta == 0 and pattern == _REL_NEXT_DAY:
                    delta = 7
                if delta == 0:
                    delta = 7
                return today + timedelta(days=delta)

    # Bare weekday name, no "next"/"this" prefix — e.g. just "Friday".
    # Checked last so it never overrides a more specific match above
    # (e.g. "next Friday" is still handled by _REL_NEXT_DAY first).
    m = _REL_BARE_WEEKDAY.search(text)
    if m:
        target_wd = _WEEKDAYS.get(m.group(1).lower()[:3])
        if target_wd is not None:
            delta = (target_wd - today.weekday() + 7) % 7
            if delta == 0:
                delta = 7   # "today is Friday, customer says Friday" → next Friday
            return today + timedelta(days=delta)

    return None


def _parse_time(text: str) -> Optional[str]:
    """Return HH:MM (24h) or None."""
    m = _TIME_12H.search(text)
    if m:
        h, mi = int(m.group(1)), int(m.group(2) or 0)
        period = m.group(3).lower()
        if period == "pm" and h != 12: h += 12
        if period == "am" and h == 12: h = 0
        return f"{h:02d}:{mi:02d}"

    m = _TIME_24H.search(text)
    if m:
        h, mi = int(m.group(1)), int(m.group(2))
        if 0 <= h <= 23 and 0 <= mi <= 59:
            return f"{h:02d}:{mi:02d}"

    m = _TIME_OCLOCK.search(text)
    if m:
        h = int(m.group(1))
        # If no am/pm, assume business hours: 1-8 → pm, 9-12 → am
        if 1 <= h <= 8: h += 12
        return f"{h:02d}:00"

    # Vague time-of-day word ("afternoon", "evening"...) — last resort,
    # only reached when no exact time was given at all. Lets a reply like
    # "tomorrow afternoon" produce a real bookable slot instead of forcing
    # another back-and-forth just to name an exact hour.
    m = _TIME_OF_DAY_PATTERN.search(text)
    if m:
        return _TIME_OF_DAY_WORDS.get(m.group(1).lower())

    return None


def _parse_duration(text: str) -> Optional[float]:
    m = _DUR_PATTERN.search(text)
    if m:
        hrs  = float(m.group(1))
        mins = int(m.group(2) or 0)
        return round(hrs + mins / 60, 2)
    return None


def _hm(t) -> tuple:
    """Parse 'HH:MM', 'HH:MM:SS' or 'HH:MM:SS+00' (Postgres TIME values come
    back from Supabase with seconds) into (hour, minute). Raises ValueError
    only for genuinely unparseable input."""
    parts = str(t).strip().split("+")[0].split("-")[0].split(":")
    return int(parts[0]), int(parts[1]) if len(parts) > 1 else 0


def _add_time(time_str: str, hours: float) -> str:
    """Add hours to HH:MM(:SS) string, return HH:MM."""
    h, mi = _hm(time_str)
    total_mins = h * 60 + mi + int(hours * 60)
    return f"{(total_mins // 60) % 24:02d}:{total_mins % 60:02d}"


def _format_date(d: date) -> str:
    return d.strftime("%A, %-d %B %Y")


def _format_time(t: str) -> str:
    # Accepts HH:MM and HH:MM:SS (Postgres TIME values include seconds).
    try:
        h, mi = _hm(t)
    except Exception:
        return str(t)
    period = "AM" if h < 12 else "PM"
    h12    = h % 12 or 12
    return f"{h12}:{mi:02d} {period}"


# ─────────────────────────────────────────────────────────────────────────────
# PUBLIC PARSE FUNCTION
# ─────────────────────────────────────────────────────────────────────────────

def parse_date_time_only(text: str) -> tuple:
    """
    Extract a date and/or time from text WITHOUT requiring a booking-intent
    keyword ("book", "schedule"...) — for use when intent is already
    established by conversation state (the customer is already mid-booking,
    e.g. replying to "what day works for you?"), where a bare reply like
    "tomorrow" or "3pm" should parse on its own rather than being rejected
    for not containing the word "book".

    Returns (date_str, time_str) — either may be None if not found in text.
    Reuses the exact same date/time extraction as parse_booking_request();
    only the intent-keyword gate is skipped.
    """
    date_str = None
    time_str = None

    m = _DATE_RANGE.search(text)
    if m:
        d1 = _parse_date_str(m.group(1))
        if d1:
            date_str = d1.isoformat()
    if not date_str:
        rel = _resolve_relative_date(text.lower())
        if rel:
            date_str = rel.isoformat()
    if not date_str:
        for pattern in (_DATE_ISO, _DATE_SLASH, _DATE_WORDS):
            m = pattern.search(text)
            if m:
                parsed = _parse_date_str(m.group(0))
                if parsed:
                    date_str = parsed.isoformat()
                    break

    time_str = _parse_time(text)

    return date_str, time_str


def parse_booking_request(text: str) -> ParsedBooking:
    """
    Parse a customer message into a ParsedBooking.
    Never raises — returns has_booking_intent=False on any failure.

    Examples:
      "Book me for tomorrow at 2pm"              → date=tomorrow, time=14:00
      "I'd like an appointment on 14/09 at 10am" → date=14 Sep, time=10:00
      "Book from 21/05 to 24/05"                 → date=21 May, end_date=24 May
      "Schedule me for next Friday at 9am"       → date=next Friday, time=09:00
    """
    result = ParsedBooking(raw_text=text)

    t = text.lower().strip()

    # ── Booking intent detection ──────────────────────────────────────────────
    if not _BOOKING_INTENT_PATTERNS.search(t):
        return result
    result.has_booking_intent = True

    # ── Date range (e.g. hotel stays, multi-day) ──────────────────────────────
    m = _DATE_RANGE.search(text)
    if m:
        d1 = _parse_date_str(m.group(1))
        d2 = _parse_date_str(m.group(2))
        if d1 and d2:
            result.date_str     = d1.isoformat()
            result.end_date_str = d2.isoformat()
            result.confidence   = 0.9
            result.parse_notes  = "date_range"

    # ── Relative date ─────────────────────────────────────────────────────────
    if not result.date_str:
        rel = _resolve_relative_date(t)
        if rel:
            result.date_str   = rel.isoformat()
            result.parse_notes = "relative_date"

    # ── Explicit date ─────────────────────────────────────────────────────────
    if not result.date_str:
        # Try ISO first
        m = _DATE_ISO.search(text)
        if m:
            try:
                d = date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
                result.date_str = d.isoformat()
                result.parse_notes = "iso_date"
            except ValueError:
                pass

    if not result.date_str:
        # Try word month format: "14 june", "5th of july"
        m = _DATE_WORDS.search(text)
        if m:
            d = _parse_date_str(m.group(0))
            if d:
                result.date_str   = d.isoformat()
                result.parse_notes = "word_date"

    if not result.date_str:
        m = _DATE_SLASH.search(text)
        if m:
            d = _parse_date_str(m.group(0))
            if d:
                result.date_str   = d.isoformat()
                result.parse_notes = "numeric_date"

    # ── Time ─────────────────────────────────────────────────────────────────
    result.time_str = _parse_time(text)

    # ── Duration ─────────────────────────────────────────────────────────────
    result.duration_hrs = _parse_duration(text)

    # ── Confidence ───────────────────────────────────────────────────────────
    if result.date_str and result.time_str:
        result.confidence = 0.95
    elif result.date_str:
        result.confidence = 0.70
    elif result.time_str:
        result.confidence = 0.50
    elif result.has_booking_intent:
        result.confidence = 0.30

    return result


def format_booking_preview(parsed: ParsedBooking, business_name: str = "") -> str:
    """
    Build the confirmation message shown to the customer before they confirm.
    """
    lines = ["📅 *Booking Details*\n"]

    if parsed.date_str:
        try:
            d = date.fromisoformat(parsed.date_str)
            lines.append(f"  📆 Date  : *{_format_date(d)}*")
        except Exception:
            lines.append(f"  📆 Date  : *{parsed.date_str}*")

    if parsed.end_date_str:
        try:
            d2 = date.fromisoformat(parsed.end_date_str)
            lines.append(f"  📆 Until : *{_format_date(d2)}*")
        except Exception:
            lines.append(f"  📆 Until : *{parsed.end_date_str}*")

    if parsed.time_str:
        lines.append(f"  🕐 Time  : *{_format_time(parsed.time_str)}*")

    if parsed.duration_hrs:
        hrs  = int(parsed.duration_hrs)
        mins = int((parsed.duration_hrs - hrs) * 60)
        dur  = f"{hrs}h" + (f" {mins}min" if mins else "")
        lines.append(f"  ⏱ Duration: *{dur}*")

    if parsed.service_name:
        lines.append(f"  💼 Service: *{parsed.service_name}*")

    biz_line = f" at *{business_name}*" if business_name else ""
    lines.append(f"\nIs this correct{biz_line}?\n\nReply *yes* to confirm or *no* to change.")

    return "\n".join(lines)


# ─────────────────────────────────────────────────────────────────────────────
# DATABASE OPERATIONS (Supabase)
# ─────────────────────────────────────────────────────────────────────────────

def check_availability(
    business_id: int,
    booking_date: str,
    start_time:   str,
    duration_hrs: float = 1.0,
    _biz_config: dict = None,
    _existing_bookings: list = None,
    exclude_booking_id: Optional[int] = None,
) -> dict:
    """
    Check if a slot is available. Validates, in order:
      1. The slot is genuinely within the business's working hours.
      2. The slot respects the business's minimum booking notice
         (booking_lead_hrs), evaluated in the business's OWN timezone —
         not server time, which is what "now" silently meant before this
         fix. A business in Europe/Warsaw and one in Africa/Harare see
         different real-world deadlines for the same UTC instant.
      3. No conflicting booking already exists for that slot.

    Returns {"available": bool, "reason": str, "conflicts": list}
    Never raises — but unlike before, a failure to verify now correctly
    reports unavailable rather than silently waving the booking through.
    Production booking systems must fail closed: a DB hiccup during the
    availability check is exactly the moment a double-booking could slip
    through undetected if this returned "available" by default.

    `exclude_booking_id`: when checking availability for a RESCHEDULE
    (moving an existing booking to a new date/time), that booking's own
    current row must not count as a conflict against itself. Without
    this, rescheduling a booking to overlap its own existing slot — or
    simply re-validating the same slot it's already in — would always
    report "unavailable", since the booking's own row is still sitting
    in the conflict query.
    """
    try:
        from datetime import datetime, date as _date_cls
        try:
            from zoneinfo import ZoneInfo
        except ImportError:
            from backports.zoneinfo import ZoneInfo  # py<3.9 fallback, rarely needed
        from core.db import supabase

        end_time = _add_time(start_time, duration_hrs)

        # Performance: get_available_slots() checks many candidate times for
        # the same business/day in a loop. Without this, each candidate
        # re-fetched business config AND all existing bookings from
        # scratch — an N+1 query pattern. When the caller already has this
        # data (see get_available_slots below), it's passed in directly and
        # these two queries are skipped entirely. Single-slot callers
        # (dashboard, WhatsApp, public page create) are unaffected — they
        # don't pass these, so behavior is identical to before.
        if _biz_config is not None:
            biz = _biz_config
        else:
            biz_res = (
                supabase.table("businesses")
                .select("features_json, working_hours_start, working_hours_end, booking_lead_hrs")
                .eq("id", business_id)
                .limit(1)
                .execute()
            )
            biz = (biz_res.data or [{}])[0] if biz_res.data else {}

        # timezone is NOT a direct businesses column — it's stored inside
        # features_json (see business_routes.py's user_profile block,
        # added there specifically to avoid a schema migration). Reusing
        # the same field is semantically correct here: it already
        # represents the business's own location/timezone (paired with
        # "country", defaulted to Africa/Harare), not just a personal
        # dashboard display preference.
        _fj        = biz.get("features_json") or {}
        tz_name    = _fj.get("timezone") or "UTC"
        hours_start = (biz.get("working_hours_start") or "08:00")[:5]
        hours_end   = (biz.get("working_hours_end")   or "17:00")[:5]
        lead_hrs    = biz.get("booking_lead_hrs")
        lead_hrs    = int(lead_hrs) if lead_hrs is not None else 1

        try:
            tz = ZoneInfo(tz_name)
        except Exception:
            log.warning("check_availability: unknown timezone %r for biz=%s, defaulting to UTC",
                        tz_name, business_id)
            tz = ZoneInfo("UTC")

        # 1. Working hours check
        if start_time < hours_start or end_time > hours_end:
            return {
                "available": False,
                "reason": f"Outside working hours ({hours_start}–{hours_end})",
                "conflicts": [],
            }

        # 2. Minimum notice check — compared in the BUSINESS's own timezone,
        #    not naive server time.
        try:
            requested_dt = datetime.combine(
                _date_cls.fromisoformat(booking_date),
                datetime.strptime(start_time, "%H:%M").time(),
            ).replace(tzinfo=tz)
            now_in_biz_tz = datetime.now(tz)
            hours_until = (requested_dt - now_in_biz_tz).total_seconds() / 3600
            if hours_until < lead_hrs:
                return {
                    "available": False,
                    "reason": f"Needs at least {lead_hrs}h notice",
                    "conflicts": [],
                }
        except Exception as exc:
            log.warning("check_availability: lead-time check failed, failing closed: %s", exc)
            return {"available": False, "reason": "Could not verify — please try again", "conflicts": []}

        # 3. Conflict check against existing bookings
        if _existing_bookings is not None:
            existing = _existing_bookings
        else:
            res = (
                supabase.table("bookings")
                .select("id, start_time, end_time, customer_phone, status")
                .eq("business_id", business_id)
                .eq("booking_date", booking_date)
                .in_("status", ["pending", "confirmed"])
                .execute()
            )
            existing = res.data or []

        if exclude_booking_id is not None:
            existing = [b for b in existing if b.get("id") != exclude_booking_id]

        conflicts = []
        for b in existing:
            # Simple overlap: if time ranges intersect
            b_start = b.get("start_time", "00:00")
            b_end   = b.get("end_time",   "23:59")
            if not (end_time <= b_start or start_time >= b_end):
                conflicts.append(b)

        return {
            "available": len(conflicts) == 0,
            "reason":    "Slot taken" if conflicts else "Available",
            "conflicts": conflicts,
        }
    except Exception as exc:
        log.warning("check_availability error: %s", exc)
        # Fail CLOSED — a database hiccup during the safety check is exactly
        # the moment a double-booking could slip through if this said "yes".
        return {"available": False, "reason": "Could not verify — please try again", "conflicts": []}


def get_available_slots(
    business_id:  int,
    booking_date: str,
    duration_hrs: float = 1.0,
    interval_mins: int = 30,
) -> dict:
    """
    Return every open slot for a given day — used by the public booking
    page to show a grid of times, rather than check_availability's single
    yes/no answer for one candidate slot. Reuses check_availability() for
    each candidate so the exact same working-hours/lead-time/conflict/
    timezone logic applies here too — no separate rules to keep in sync.

    Returns {"slots": [...], "reason": str}. On failure, returns an empty
    slot list rather than raising or fabricating times — a page showing
    "no times available right now" is honest; a page showing fake
    available times that then fail on booking is not.
    """
    try:
        from core.db import supabase

        start_h, start_m = 8, 0
        end_h,   end_m   = 17, 0
        biz_config = {}
        try:
            # Fetched ONCE here (not per-candidate) — the same full config
            # check_availability() would otherwise re-fetch on every call.
            # See check_availability's _biz_config param for the other half
            # of this fix.
            biz_res = (
                supabase.table("businesses")
                .select("features_json, working_hours_start, working_hours_end, booking_lead_hrs")
                .eq("id", business_id)
                .limit(1)
                .execute()
            )
            biz_config = (biz_res.data or [{}])[0] if biz_res.data else {}
            hs = (biz_config.get("working_hours_start") or "08:00")[:5]
            he = (biz_config.get("working_hours_end")   or "17:00")[:5]
            start_h, start_m = _hm(hs)
            end_h,   end_m   = _hm(he)
        except Exception as exc:
            log.warning("get_available_slots: could not load working hours, using default: %s", exc)

        existing_bookings = []
        try:
            # Also fetched ONCE — the same conflicts list every candidate's
            # check_availability() call would otherwise re-query separately.
            book_res = (
                supabase.table("bookings")
                .select("id, start_time, end_time, customer_phone, status")
                .eq("business_id", business_id)
                .eq("booking_date", booking_date)
                .in_("status", ["pending", "confirmed"])
                .execute()
            )
            existing_bookings = book_res.data or []
        except Exception as exc:
            log.warning("get_available_slots: could not load existing bookings: %s", exc)

        slots = []
        cur_mins = start_h * 60 + start_m
        end_mins = end_h * 60 + end_m
        duration_mins = int(duration_hrs * 60)

        while cur_mins + duration_mins <= end_mins:
            candidate = f"{cur_mins // 60:02d}:{cur_mins % 60:02d}"
            avail = check_availability(
                business_id, booking_date, candidate, duration_hrs,
                _biz_config=biz_config, _existing_bookings=existing_bookings,
            )
            if avail.get("available"):
                slots.append(candidate)
            cur_mins += interval_mins

        return {"slots": slots, "reason": "" if slots else "No available times for this day"}
    except Exception as exc:
        log.warning("get_available_slots error: %s", exc)
        return {"slots": [], "reason": "Could not load availability — please try again"}


def create_booking(
    business_id:   int,
    customer_phone: str,
    booking_date:  str,
    start_time:    str,
    duration_hrs:  float = 1.0,
    service_name:  str   = "",
    notes:         str   = "",
    order_id:      int   = None,
    customer_name:  Optional[str]   = None,
    customer_email: Optional[str]   = None,
    price:          Optional[float] = None,
    payment_status: Optional[str]   = None,
) -> Optional[dict]:
    """
    Create a booking record. Returns the created row or None on error/conflict.

    Uses the create_booking_atomic() Postgres function (see migration) to
    make the CONFLICT check and insert atomic via an advisory lock —
    this closes a real race condition: the previous check_availability()
    then insert() pattern let two customers both pass the check within
    milliseconds of each other and double-book the same slot. Falls back
    to the old non-atomic insert if the migration hasn't been applied yet
    (e.g. mid-deploy), so this never hard-breaks booking creation.

    Working-hours and minimum-notice validation happens HERE, inside this
    function, rather than being left to each caller to check first —
    create_booking_atomic() only guards against conflicting bookings, not
    hours/lead-time, so relying on callers to call check_availability()
    separately meant any caller that forgot could create an out-of-hours
    or no-notice booking. This makes the guarantee unconditional.
    """
    from datetime import datetime, timezone
    from core.db import supabase

    # Bug fix: everything below used to run unguarded before entering the
    # atomic-RPC try block — including _add_time() and the check_availability()
    # call. _add_time() in particular has no internal exception handling at
    # all, unlike check_availability() and parse_booking_request(), which
    # both explicitly document "never raises". If anything in this setup
    # step ever threw for any reason, the exception propagated all the way
    # up through the WhatsApp webhook handler, which replaces it with a
    # generic "thanks for contacting us" message — silently discarding
    # whatever the customer was actually in the middle of doing, including
    # a fully confirmed booking. This outer try/except makes the same
    # "never raises" guarantee the rest of this module already follows,
    # regardless of what specifically goes wrong.
    try:
        end_time = _add_time(start_time, duration_hrs)

        avail = check_availability(business_id, booking_date, start_time, duration_hrs)
        if not avail.get("available"):
            log.info("create_booking: rejected by check_availability  biz=%s  date=%s  time=%s  reason=%s",
                     business_id, booking_date, start_time, avail.get("reason"))
            return None

        try:
            res = supabase.rpc("create_booking_atomic", {
                "p_business_id":    business_id,
                "p_customer_phone": customer_phone,
                "p_booking_date":   booking_date,
                "p_start_time":     start_time,
                "p_end_time":       end_time,
                "p_duration_hrs":   duration_hrs,
                "p_service_name":   service_name or "",
                "p_notes":          notes or "",
                "p_customer_name":  customer_name,
                "p_customer_email": customer_email,
                "p_price":          price,
                "p_payment_status": payment_status,
            }).execute()

            row = (res.data or [{}])[0] if res.data else {}
            if not row.get("ok"):
                log.info("create_booking: slot conflict  biz=%s  date=%s  time=%s",
                         business_id, booking_date, start_time)
                return None

            booking_id = row.get("booking_id")
            log.info("booking created (atomic)  id=%s  biz=%s  date=%s  time=%s",
                     booking_id, business_id, booking_date, start_time)
            if order_id:
                try:
                    supabase.table("bookings").update({"order_id": order_id}).eq("id", booking_id).execute()
                except Exception as exc_link:
                    log.warning("create_booking: could not link order_id=%s to booking=%s: %s",
                                order_id, booking_id, exc_link)
            # Fetch the full row to return the same shape callers already expect
            fetched = (
                supabase.table("bookings").select("*").eq("id", booking_id).limit(1).execute()
            )
            return fetched.data[0] if fetched.data else {"id": booking_id}

        except Exception as exc:
            # RPC missing (migration not yet applied) or any other DB error —
            # fall back to the original non-atomic insert rather than failing
            # booking creation outright. Logged clearly so it's visible that
            # the atomic path isn't active yet.
            log.warning("create_booking_atomic unavailable, falling back to non-atomic insert: %s", exc)
            try:
                now = datetime.now(timezone.utc).isoformat()
                _insert_row = {
                    "business_id":    business_id,
                    "customer_phone": customer_phone,
                    "booking_date":   booking_date,
                    "start_time":     start_time,
                    "end_time":       end_time,
                    "duration_hrs":   duration_hrs,
                    "service_name":   service_name or "",
                    "notes":          notes or "",
                    "status":         "confirmed",
                    "created_at":     now,
                }
                if order_id:
                    _insert_row["order_id"] = order_id
                # These four columns are additive (migrations/0001_...sql) —
                # on an environment where that migration hasn't run yet,
                # inserting them would fail outright, so they're only added
                # to the row when actually provided, and the insert itself
                # retries once without them if the DB still rejects it (e.g.
                # only SOME of the new columns exist).
                _optional = {
                    "customer_name":  customer_name,
                    "customer_email": customer_email,
                    "price":          price,
                    "payment_status": payment_status,
                }
                _insert_row.update({k: v for k, v in _optional.items() if v is not None})
                try:
                    res = supabase.table("bookings").insert(_insert_row).execute()
                except Exception:
                    for k in _optional:
                        _insert_row.pop(k, None)
                    res = supabase.table("bookings").insert(_insert_row).execute()
                booking = res.data[0] if res.data else None
                if booking:
                    log.info("booking created (fallback, non-atomic)  id=%s  biz=%s",
                             booking.get("id"), business_id)
                return booking
            except Exception as exc2:
                log.error("create_booking fallback error: %s", exc2)
                return None
    except Exception as exc3:
        log.exception("create_booking: unexpected error, returning None instead of raising: %s", exc3)
        return None


def get_bookings(
    business_id: int,
    upcoming_only: bool = True,
    date_from: Optional[str] = None,
    date_to:   Optional[str] = None,
    status:    Optional[str] = None,
    service:   Optional[str] = None,
    customer:  Optional[str] = None,
    payment_status: Optional[str] = None,
) -> tuple[list[dict], Optional[str]]:
    """
    Return bookings for a business, ordered by date/time.

    Returns (rows, error) rather than following this module's usual
    "never raises, swallow to []" pattern — this is the one booking
    function the dashboard's whole "Bookings" list depends on, and
    swallowing a genuine DB error into an empty list here is exactly
    what made "bookings not loading" indistinguishable from "you
    genuinely have zero bookings": both rendered as a 200 OK with an
    empty array and no visible error anywhere (see the audit this fix
    is based on). `error` is None on success (including a legitimately
    empty result) and a short, safe-to-display string on failure — the
    route layer turns that into a real error response instead of a
    silent empty state. get_bookings_for_customer() below, used by the
    WhatsApp/AI flow, intentionally keeps the old never-raises contract
    unchanged — that caller genuinely wants "no bookings" and "error"
    treated the same way (fail gracefully mid-conversation), so it was
    left alone.
    """
    try:
        from core.db import supabase
        today = _today().isoformat()
        q = (
            supabase.table("bookings")
            .select("*")
            .eq("business_id", business_id)
            .order("booking_date", desc=False)
            .order("start_time",   desc=False)
        )
        if upcoming_only:
            q = q.gte("booking_date", today)
        if date_from:
            q = q.gte("booking_date", date_from)
        if date_to:
            q = q.lte("booking_date", date_to)
        if status:
            q = q.eq("status", status)
        if payment_status:
            q = q.eq("payment_status", payment_status)
        rows = q.execute().data or []

        # service/customer are substring matches across a couple of
        # fields — simplest done in Python since Supabase's query
        # builder doesn't give a clean OR-across-columns ilike here, and
        # a business's whole booking list is not large enough for this
        # to be a real cost.
        if service:
            s = service.lower()
            rows = [r for r in rows if s in (r.get("service_name") or "").lower()]
        if customer:
            c = customer.lower()
            rows = [
                r for r in rows
                if c in (r.get("customer_phone") or "").lower()
                or c in (r.get("customer_name") or "").lower()
            ]
        return rows, None
    except Exception as exc:
        log.warning("get_bookings error: %s", exc)
        return [], str(exc)


def get_bookings_for_customer(business_id: int, customer_phone: str) -> list[dict]:
    """Return all bookings for a specific customer."""
    try:
        from core.db import supabase
        res = (
            supabase.table("bookings")
            .select("*")
            .eq("business_id", business_id)
            .eq("customer_phone", customer_phone)
            .order("booking_date", desc=True)
            .limit(10)
            .execute()
        )
        return res.data or []
    except Exception as exc:
        log.warning("get_bookings_for_customer error: %s", exc)
        return []


def cancel_booking(booking_id: int, business_id: int) -> Optional[dict]:
    """
    Cancel a booking. Returns updated row or None.

    Also syncs the linked order's status to "cancelled" if one exists
    (order_id is only populated on bookings created after
    migration_booking_order_link.sql — see create_booking's order_id
    param) — otherwise a cancelled booking left its order looking
    unaffected: still "confirmed"/"paid" in Orders, still counted in
    revenue, with nothing on the Orders page showing it was cancelled.
    """
    try:
        from core.db import supabase
        res = (
            supabase.table("bookings")
            .update({"status": "cancelled"})
            .eq("id", booking_id)
            .eq("business_id", business_id)
            .execute()
        )
        booking = res.data[0] if res.data else None
        if booking:
            linked_order_id = booking.get("order_id")
            if linked_order_id:
                try:
                    # Conditional on "not already cancelled": exactly ONE call wins the transition (a repeated
                    # cancel or a race loses), and only the winner gives back stock. Stock is only restored for
                    # items that were really deducted at order creation (stock_restore checks `stock_deducted`
                    # per item and its own once-only ledger). A refunded order is cancelled as before but its
                    # stock is not touched: a refund never restores by itself.
                    prev = (supabase.table("orders").select("status") \
                            .eq("id", linked_order_id).eq("business_id", business_id).limit(1).execute())
                    prev_status = ((prev.data or [{}])[0].get("status") or "")
                    won = (supabase.table("orders").update({"status": "cancelled"})
                           .eq("id", linked_order_id).eq("business_id", business_id)
                           .or_("status.is.null,status.neq.cancelled").execute())
                    if won.data and prev_status != "refunded":
                        from services.stock_restore import restore_order_stock
                        restore_order_stock(won.data[0], reason="booking_cancelled", transition_won=True)
                except Exception as exc_sync:
                    log.warning("cancel_booking: could not sync linked order=%s: %s",
                                linked_order_id, exc_sync)
        return booking
    except Exception as exc:
        log.error("cancel_booking error: %s", exc)
        return None


def _update_bookings_row(booking_id: int, business_id: int, fields: dict, with_updated_at: bool = True) -> Optional[dict]:
    """
    Shared update helper. Tries to also stamp `updated_at` (added by
    migrations/0001_bookings_schema_and_atomic_rpc.sql), but falls back
    to updating without it if that migration hasn't been applied to this
    environment yet — PostgREST/Supabase rejects an update referencing a
    column that doesn't exist, and this function's whole job is to keep
    booking edits working whether or not that specific migration has run,
    the same "don't hard-fail on an optional migration" approach
    create_booking() already uses for create_booking_atomic().
    """
    from core.db import supabase
    payload = dict(fields)
    if with_updated_at:
        payload["updated_at"] = datetime.now(timezone.utc).isoformat()
    try:
        res = (
            supabase.table("bookings").update(payload)
            .eq("id", booking_id).eq("business_id", business_id)
            .execute()
        )
        return res.data[0] if res.data else None
    except Exception as exc:
        if with_updated_at:
            log.debug("_update_bookings_row: retrying without updated_at (migration 0001 likely not applied yet): %s", exc)
            payload.pop("updated_at", None)
            res = (
                supabase.table("bookings").update(payload)
                .eq("id", booking_id).eq("business_id", business_id)
                .execute()
            )
            return res.data[0] if res.data else None
        raise


def get_booking_by_id(booking_id: int, business_id: int) -> Optional[dict]:
    """Return a single booking, scoped to the requesting business — never
    lets one business look up another's booking by guessing an id."""
    try:
        from core.db import supabase
        res = (
            supabase.table("bookings").select("*")
            .eq("id", booking_id).eq("business_id", business_id)
            .limit(1).execute()
        )
        return res.data[0] if res.data else None
    except Exception as exc:
        log.warning("get_booking_by_id error: %s", exc)
        return None


def update_booking(
    booking_id:  int,
    business_id: int,
    changes:     dict,
) -> dict:
    """
    General-purpose partial update for a booking — customer info, service,
    notes, price/payment_status, and (if date/time/duration are among the
    changes) a full availability re-check excluding this booking's own
    current slot, exactly like reschedule_booking(). This is the backing
    function for the dashboard's "edit booking" UI, distinct from:
      - update_booking_status's route (status-only, unchanged)
      - reschedule_booking() (date/time only, sets status="rescheduled")
    A plain edit — e.g. fixing a typo in customer_name, or changing notes
    — should NOT flip the status to "rescheduled"; only changing when the
    appointment actually happens should.

    Returns {"ok": True, "booking": {...}} or {"ok": False, "reason": "..."}
    — an explicit shape (unlike reschedule_booking's Optional[dict]) since
    this is a brand-new function with no existing caller depending on the
    old truthy/falsy contract, and the route layer needs to tell apart
    "not found" from "conflict" from "nothing to update".
    """
    ALLOWED = {
        "customer_phone", "customer_name", "customer_email",
        "service_name", "booking_date", "start_time", "duration_hrs",
        "notes", "price", "payment_status",
    }
    fields = {k: v for k, v in (changes or {}).items() if k in ALLOWED and v is not None}
    if not fields:
        return {"ok": False, "reason": "No valid fields to update"}

    existing = get_booking_by_id(booking_id, business_id)
    if not existing:
        return {"ok": False, "reason": "Booking not found"}

    changing_time = any(k in fields for k in ("booking_date", "start_time", "duration_hrs"))
    if changing_time:
        new_date     = fields.get("booking_date", existing.get("booking_date"))
        new_time     = fields.get("start_time",   existing.get("start_time"))
        new_duration = fields.get("duration_hrs", existing.get("duration_hrs") or 1.0)
        avail = check_availability(
            business_id, new_date, new_time, float(new_duration),
            exclude_booking_id=booking_id,
        )
        if not avail.get("available"):
            return {"ok": False, "reason": avail.get("reason", "That time is not available")}
        fields["end_time"] = _add_time(new_time, float(new_duration))

    try:
        updated = _update_bookings_row(booking_id, business_id, fields, with_updated_at=True)
        if not updated:
            return {"ok": False, "reason": "Booking not found"}
        return {"ok": True, "booking": updated}
    except Exception as exc:
        log.error("update_booking error: %s", exc)
        return {"ok": False, "reason": "Could not update booking"}


def reschedule_booking(
    booking_id:   int,
    business_id:  int,
    new_date:     str,
    new_time:     str,
    duration_hrs: float = 1.0,
    skip_availability_check: bool = False,
) -> Optional[dict]:
    """
    Update date/time of a booking, set status to rescheduled.

    Bug fix: this previously updated the row directly with no
    availability check at all, so it was possible to reschedule a
    booking straight into another confirmed booking's slot — exactly
    the double-booking this whole module otherwise goes out of its way
    to prevent on the CREATE path. Now re-validates the new slot first,
    excluding this booking's own current row from the conflict check
    (otherwise re-validating would always fail: the booking's own row is
    still sitting in the DB against the old time until this update
    lands). `skip_availability_check` exists only for callers (like the
    WhatsApp flow in ai.py) that already ran their own check_availability()
    moments earlier and want to avoid re-querying — it does NOT skip the
    conflict protection, just the redundant duplicate query; the WhatsApp
    flow's own pre-check still uses the same exclude-aware logic once
    that caller is updated to pass exclude_booking_id too.

    Returns the updated booking row on success, or None on any failure
    (not found, conflict, or DB error) — kept as a single Optional[dict]
    return, not an {"ok": ...} shape, because existing callers (e.g.
    ai.py's `if updated:` check) already depend on a plain
    truthy-dict-or-None contract.
    """
    try:
        if not skip_availability_check:
            avail = check_availability(
                business_id, new_date, new_time, duration_hrs,
                exclude_booking_id=booking_id,
            )
            if not avail.get("available"):
                log.info("reschedule_booking: rejected by check_availability  booking=%s  biz=%s  reason=%s",
                          booking_id, business_id, avail.get("reason"))
                return None

        end_time = _add_time(new_time, duration_hrs)
        update_fields = {
            "booking_date": new_date,
            "start_time":   new_time,
            "end_time":     end_time,
            "status":       "rescheduled",
        }
        return _update_bookings_row(booking_id, business_id, update_fields, with_updated_at=True)
    except Exception as exc:
        log.error("reschedule_booking error: %s", exc)
        return None


def get_upcoming_reminders(
    business_id:  int,
    window_hours: float = 24.5,
) -> list[dict]:
    """
    Return bookings whose start falls within the next `window_hours` hours.
    Used by the reminder cron job.
    """
    try:
        from core.db import supabase
        now    = datetime.now(timezone.utc)
        future = now + timedelta(hours=window_hours)
        today  = _today().isoformat()

        res = (
            supabase.table("bookings")
            .select("*")
            .eq("business_id", business_id)
            .in_("status", ["confirmed", "rescheduled"])
            .gte("booking_date", today)
            .execute()
        )
        rows = res.data or []

        due = []
        for b in rows:
            try:
                bdt = datetime.fromisoformat(f"{b['booking_date']}T{b['start_time']}:00+00:00")
                if now <= bdt <= future:
                    due.append(b)
            except Exception as _swallowed_exc:
                from core.safelog import swallow as _swallow; _swallow(__name__, _swallowed_exc)
        return due
    except Exception as exc:
        log.warning("get_upcoming_reminders error: %s", exc)
        return []


def format_booking_confirmation(booking: dict, business_name: str = "") -> str:
    """Build a WhatsApp confirmation message for a created booking."""
    bid  = booking.get("id", "?")
    d    = booking.get("booking_date", "")
    t    = booking.get("start_time", "")
    t2   = booking.get("end_time", "")
    svc  = booking.get("service_name", "")

    try:
        d_fmt = _format_date(date.fromisoformat(d))
    except Exception:
        d_fmt = d

    t_fmt  = _format_time(t)  if t  else ""
    t2_fmt = _format_time(t2) if t2 else ""

    svc_line = f"\n  💼 Service : *{svc}*" if svc else ""
    end_line = f" – {t2_fmt}" if t2_fmt else ""
    biz_line = f" with *{business_name}*" if business_name else ""

    return (
        f"✅ *Booking Confirmed!*\n\n"
        f"  📅 Date  : *{d_fmt}*\n"
        f"  🕐 Time  : *{t_fmt}{end_line}*"
        f"{svc_line}\n\n"
        f"📌 *Booking #{bid}*{biz_line}\n\n"
        f"You'll receive a reminder 24h before your appointment.\n\n"
        f"_To cancel or reschedule, reply *cancel booking* or *reschedule booking*._"
    )


def format_reminder_message(booking: dict, business_name: str = "") -> str:
    """
    WhatsApp reminder message sent before the appointment. Explicitly asks
    the customer to confirm or cancel — a plain "your appointment is coming
    up" notice doesn't tell the business whether the customer is actually
    still coming, which is the whole point of sending a reminder in the
    first place. The customer's yes/no reply is handled by the
    awaiting_reminder_response conversation state (see ai.py).
    """
    d   = booking.get("booking_date", "")
    t   = booking.get("start_time", "")
    svc = booking.get("service_name", "")

    try:
        d_fmt = _format_date(date.fromisoformat(d))
    except Exception:
        d_fmt = d

    t_fmt    = _format_time(t) if t else ""
    svc_line = f" for *{svc}*" if svc else ""
    biz_line = f" at *{business_name}*" if business_name else ""

    return (
        f"⏰ *Appointment Reminder*\n\n"
        f"Your appointment{svc_line} is coming up{biz_line}!\n\n"
        f"  📅 *{d_fmt}*\n"
        f"  🕐 *{t_fmt}*\n\n"
        f"Are you still able to make it? 😊\n\n"
        f"Reply *yes* to confirm, or *no* if you need to cancel."
    )


def send_reminders_for_business(business_id: int, business: Optional[dict] = None) -> dict:
    """
    Send WhatsApp reminders for a single business's upcoming bookings
    (within the next ~24.5h, skipping any already reminded).

    Extracted from routes/expansion_routes.py's POST /bookings/reminders/run
    (Phase 7) so the exact same logic can be reused by both that
    HTTP endpoint (dashboard/manual trigger, plan-gated) and the automatic
    background scheduler below — one implementation, two callers, instead
    of the two drifting apart over time.

    Returns {"ok": bool, "sent": int, "skipped": int, "error": str|None}.
    Never raises.
    """
    try:
        import crud as _crud
        from core.db import supabase

        biz = business if business is not None else _crud.get_business_by_id(business_id)
        if not biz:
            return {"ok": False, "sent": 0, "skipped": 0, "error": "Business not found"}
        biz_name = biz.get("name", "")

        reminders = get_upcoming_reminders(business_id, window_hours=24.5)
        sent, skipped = 0, 0

        from routes.webhook_routes import send_whatsapp
        if not send_whatsapp:
            return {"ok": False, "sent": 0, "skipped": 0, "error": "WhatsApp sender not initialised"}

        try:
            token    = _crud.get_decrypted_token(biz)
            phone_id = biz.get("whatsapp_phone_id", "")
        except Exception:
            token, phone_id = "", ""

        import os
        if not token or not phone_id:
            phone_id = os.getenv("SHARED_PHONE_NUMBER_ID", "").strip()
            token    = os.getenv("SHARED_WA_TOKEN", "").strip()

        if not token or not phone_id:
            return {"ok": False, "sent": 0, "skipped": 0, "error": "No WhatsApp credentials"}

        # 24-hour window: a booking is often made days ahead, so the customer's window may be closed
        # when the reminder is due. A free-text send would fail (and be retried on every run), so skip it
        # until a template sender exists; the reminder stays unsent and nothing is attempted.
        from services.wa_window import closed_phones
        _closed = closed_phones(business_id, [(x.get("customer_phone") or "").strip() for x in reminders])
        skipped_window = 0

        for b in reminders:
            if b.get("reminder_24h_sent"):
                skipped += 1
                continue
            phone = b.get("customer_phone", "")
            if not phone:
                continue
            # Persistent claim BEFORE sending (the reminder_24h_sent flag below is written after, and is
            # read-then-write): two runs, or a crash between send and flag, can no longer double-send.
            # Keyed by booking AND slot, so a rescheduled booking is reminded for its new time.
            _claim_key = f"{b.get('id')}:{b.get('booking_date')}:{b.get('start_time')}"
            try:
                from crud import notification_ledger as _ledger
                if not _ledger.claim(business_id, "booking_reminder_24h", _claim_key, table_only=True):
                    skipped += 1
                    continue
            except Exception as exc:                       # fail closed: skip, retry on the next run
                log.warning("booking reminder claim failed booking=%s: %s", b.get("id"), type(exc).__name__)
                skipped += 1
                continue
            if phone.strip() in _closed:
                # Window closed: only an approved UTILITY template may be sent (no marketing consent needed:
                # a booking reminder is transactional). Without one the reminder is skipped, as before.
                from services.wa_outbound import template_for_closed_window
                tr = template_for_closed_window(
                    biz, business_id, phone, "booking_reminder",
                    {"customer_name": (b.get("customer_name") or "").split(" ")[0], "business_name": biz_name,
                     "service": b.get("service_name", ""), "date": b.get("booking_date", ""),
                     "time": b.get("start_time", "")},
                    ref=f"booking:{b.get('id')}", sent_in_run=sent)
                if tr.get("ok"):
                    supabase.table("bookings").update({"reminder_24h_sent": True}).eq("id", b["id"]).execute()
                    try:
                        from services._ai_state import _set_awaiting_reminder_response
                        _set_awaiting_reminder_response(phone, business_id, booking_id=b["id"])
                    except Exception as exc:
                        log.warning("send_reminders_for_business: could not set reminder-response state for %s: %s", phone, exc)
                    sent += 1
                else:
                    _release_booking_claim(business_id, _claim_key)
                    skipped += 1
                    skipped_window += 1
                continue

            msg = format_reminder_message(b, biz_name)
            try:
                result = send_whatsapp(phone_id, token, phone, msg)
            except Exception as exc:                      # a raising sender is a failed send: release, retry next run
                log.warning("booking reminder send raised booking=%s: %s", b.get("id"), type(exc).__name__)
                result = {"error": type(exc).__name__}
            if "error" not in result:
                supabase.table("bookings").update({"reminder_24h_sent": True}).eq("id", b["id"]).execute()
                try:
                    from services._ai_state import _set_awaiting_reminder_response
                    _set_awaiting_reminder_response(phone, business_id, booking_id=b["id"])
                except Exception as exc:
                    log.warning("send_reminders_for_business: could not set reminder-response state for %s: %s",
                                phone, exc)
                sent += 1
            else:
                _release_booking_claim(business_id, _claim_key)
                skipped += 1

        return {"ok": True, "sent": sent, "skipped": skipped, "skipped_window": skipped_window, "error": None}
    except Exception as exc:
        log.warning("send_reminders_for_business error (biz=%s): %s", business_id, exc)
        return {"ok": False, "sent": 0, "skipped": 0, "error": str(exc)}


def run_all_due_reminders() -> dict:
    """
    Sweep every eligible service business and send due booking reminders.
    Used by attach_booking_reminder_scheduler() below — the automatic,
    unattended counterpart of the manual/dashboard-triggered
    POST /bookings/reminders/run endpoint.

    Eligibility mirrors that endpoint's own plan gate (require_plan("GROWTH"))
    since this bypasses the HTTP auth layer entirely (there's no logged-in
    dashboard user in a background thread) — a free-plan business must not
    get GROWTH-only reminder sending just because a scheduler runs in the
    background. The plan check fails OPEN (business is still processed) on
    an unexpected plan-guard error, consistent with the other fail-open plan
    checks already in this codebase (see services/ai.py's own booking plan
    check) — a plan-guard hiccup should not silently stop reminders (and
    therefore bookings) from working, only a real "not on this plan" result.

    Returns {"businesses": int, "sent": int, "skipped": int, "errors": int}.
    Never raises.
    """
    processed = sent_total = skipped_total = errors = 0
    try:
        from core.db import supabase
        res = (
            supabase.table("businesses")
            .select("id, name")
            .eq("is_active", True)
            .eq("is_service_business", True)
            .execute()
        )
        businesses = res.data or []
        log.info("run_all_due_reminders: checking %d service businesses", len(businesses))

        for biz in businesses:
            biz_id = biz.get("id")
            if not biz_id:
                continue
            try:
                from core.plan_guard import feature_access
                allowed = feature_access("bookings", biz_id).get("allowed", True)
            except Exception as exc:
                log.debug("run_all_due_reminders: plan check skipped (fail-open) biz=%s: %s", biz_id, exc)
                allowed = True
            if not allowed:
                continue

            processed += 1
            result = send_reminders_for_business(biz_id, biz)
            if result.get("ok"):
                sent_total    += result.get("sent", 0)
                skipped_total += result.get("skipped", 0)
            else:
                errors += 1

    except Exception as exc:
        log.error("run_all_due_reminders: top-level error: %s", exc)

    summary = {"businesses": processed, "sent": sent_total, "skipped": skipped_total, "errors": errors}
    log.info("run_all_due_reminders: complete %s", summary)
    return summary


def _release_booking_claim(business_id, claim_key) -> None:
    """Nothing was delivered: undo the claim so the next run retries. Never raises."""
    try:
        from crud import notification_ledger as _ledger
        _ledger.release(business_id, "booking_reminder_24h", claim_key)
    except Exception as exc:
        log.warning("booking reminder release failed: %s", type(exc).__name__)


def attach_booking_reminder_scheduler(app) -> None:
    """
    Attach a simple background thread that checks for due booking
    reminders every 30 minutes and sends them automatically.

    Before this, get_upcoming_reminders()/format_reminder_message() and the
    /bookings/reminders/run endpoint all worked correctly, but nothing ever
    called that endpoint on its own — reminders only went out if a business
    owner (or an external cron someone set up themselves) manually triggered
    it. This closes that gap using the exact same pattern already
    established for weekly reports (services/weekly_report_service.py's
    attach_weekly_report_scheduler) — stdlib threading only, no new
    dependency, a daemon thread that never blocks startup or requests, and
    a bounded retry-sleep on error so one bad run doesn't kill the loop.

    A 30-minute interval (rather than weekly-report's once-a-week) matches
    what reminders actually need: get_upcoming_reminders()'s 24.5h window
    combined with the per-booking reminder_24h_sent flag means a reminder
    is still sent well within the window even if a run is missed or slow;
    checking more often just means less delay between "a booking crosses
    into the 24h window" and "the reminder actually goes out."
    """
    import threading
    import time as _time

    def _loop():
        log.info("booking_reminder_scheduler: background thread started")
        while True:
            try:
                _time.sleep(1800)   # 30 minutes
                from services.job_runs import run_tracked, claim_run
                # With several instances every one runs this loop. One claims the 25-minute slot and
                # sweeps; the others skip. Runs of one instance are 30 min apart, so each lands in its
                # own slot. Per-booking claims inside the sweep stay the real duplicate guard.
                if not claim_run("booking_reminders", int(_time.time() // 1500)):
                    continue
                run_tracked("booking_reminders", run_all_due_reminders)
            except Exception as exc:
                log.warning("booking_reminder_scheduler: loop error: %s", exc)
                _time.sleep(1800)

    t = threading.Thread(target=_loop, daemon=True, name="booking-reminder-scheduler")
    t.start()
    log.info("booking_reminder_scheduler: daemon thread launched")


# ─────────────────────────────────────────────────────────────────────────────
# MIGRATION SQL (run once in Supabase SQL Editor)
# ─────────────────────────────────────────────────────────────────────────────
"""
CREATE TABLE IF NOT EXISTS bookings (
  id              BIGSERIAL PRIMARY KEY,
  business_id     INTEGER NOT NULL,
  customer_phone  VARCHAR(30) NOT NULL,
  booking_date    DATE NOT NULL,
  start_time      TIME NOT NULL,
  end_time        TIME,
  duration_hrs    NUMERIC(4,2) DEFAULT 1.0,
  service_name    TEXT DEFAULT '',
  notes           TEXT DEFAULT '',
  status          VARCHAR(20) DEFAULT 'confirmed',
  reminder_24h_sent BOOLEAN DEFAULT FALSE,
  reminder_2h_sent  BOOLEAN DEFAULT FALSE,
  created_at      TIMESTAMPTZ DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_bookings_business_date
  ON bookings (business_id, booking_date);
CREATE INDEX IF NOT EXISTS idx_bookings_customer
  ON bookings (business_id, customer_phone);

-- Add service mode flag to businesses table
ALTER TABLE businesses
  ADD COLUMN IF NOT EXISTS is_service_business BOOLEAN DEFAULT FALSE,
  ADD COLUMN IF NOT EXISTS default_slot_mins   INTEGER DEFAULT 60,
  ADD COLUMN IF NOT EXISTS booking_lead_hrs    INTEGER DEFAULT 1,
  ADD COLUMN IF NOT EXISTS working_hours_start TIME    DEFAULT '08:00',
  ADD COLUMN IF NOT EXISTS working_hours_end   TIME    DEFAULT '17:00';
"""
