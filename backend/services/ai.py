"""
ai.py — WaziBot Ordering Engine  v7  (refactored)

Single public entry point: generate_reply()

Internal helpers have been moved to sibling modules to reduce file size:
  _ai_lazy.py     — lazy module accessors (_states, _fuzzy, _order_parser, etc.)
  _ai_state.py    — conversation state read/write (carts.state_data JSONB)
  _ai_memory.py   — customer memory, cart I/O, order history
  _ai_intent.py   — all intent detection functions (pure text classifiers)
  _ai_products.py — product matching, quantity parsing, recommendations, formatters
  _ai_payments.py — payment processing, order status, PayPal handler, PDF invoice

The import contract is unchanged:
  from services.ai import generate_reply          ← still works
  from services import ai; ai.generate_reply(...) ← still works

═══════════════════════════════════════════════════════════════════════════════
CONVERSATION STATE MACHINE
═══════════════════════════════════════════════════════════════════════════════
  browsing        → normal shopping
  confirm_order   → double-confirmation before order is placed
  checkout        → waiting for payment method selection
  awaiting_payment→ order placed, waiting for "paid" reply
  awaiting_proof  → "paid" received, waiting for proof (txn ID / image)
  awaiting_fulfillment → proof received, asking delivery vs pickup
  awaiting_address → delivery chosen, waiting for address
  order_preview   → smart parser shown preview, waiting for "yes"
  human_handoff   → AI paused, human agent handling
  survey          → post-order satisfaction rating
  completed / cancelled

═══════════════════════════════════════════════════════════════════════════════
INTENT PRIORITY (do not reorder)
═══════════════════════════════════════════════════════════════════════════════
  P-3.5 Agent-echo suppression
  P-3   Human handoff mode
  P-2.8 Prompt injection / manipulation defense — Phase 11
  P-2.5 Human handoff request detection
  P-2.6 Smart handoff triggers (business rule, sensitive issue, booking
        conflict, serious complaint) — Phase 9
  P-2   Agent message detection (silence bot)
  P-1   Survey state
  P0    Global cancel
  P0.5  Refund / dispute request (now also triggers human handoff) — Phase 9
  P0.55 Order-status inquiry ("where is my order?") — Stage 4, never a refund
  P0.6  Abusive / offensive language detection
  P0.7  Conversation completion detection
  P0.8  Urgency / delivery follow-up
  P0.2  Order preview state
  P0.3  Awaiting fulfillment
  P0.4  Awaiting address
  P1    Awaiting proof
  P2    Awaiting payment
  P3    Confirm order state
  P4    Checkout state
  P4.5  Reorder
  P5    Checkout trigger
  P6    Remove item
  P6.5  Comparative reference ("the cheaper one") — Phase 4
  P6.6  Quantity correction ("make it 3") — Phase 4
  P6.7  Product substitution ("change the chicken to beef") — Phase 4
  P6.8  Recommendation query ("what do you recommend?") — Phase 4
  P6.9  Sales conversation (price objection, complement, gift budget) — Phase 8
  P6.95 Image understanding (product-lookup photo / damaged-item photo) —
        Phase 13, only when the state-specific image flows above (proof of
        payment, etc.) didn't already claim the message
  P6.96 Product price / availability question ("how much is the chicken?",
        "do you have beef?") — answered directly, never added to cart —
        Phase 15
  P7    Add to cart (order parser → multi-item → single item) — the
        single-item confirmation may be LLM-rephrased here — Phase 10,
        gated by model routing + per-business/per-customer cost
        safeguards + usage tracking — Phase 12
  P8    Cart view
  P9    Browse menu
  P10   Order reference lookup
  P11   Help / greeting
  P11.5 Business info Q&A (hours, location, delivery fee, etc.) — Phase 5
  P12   Fallback

Public entry point: generate_reply() (Phase 9 wrapper — repeated-
misunderstanding / complex-request handoff) around _generate_reply_core()
(the full chain above).

AI COST OPTIMIZATION (Phase 12)
────────────────────────────────
  services/model_routing.py     — classify_route(): "none" / "cheap" /
                                   "full" tiering for any call site that
                                   needs a per-message LLM-vs-deterministic
                                   decision (reusable infra; the one
                                   existing call site at P7 is hardcoded
                                   to "cheap" since its nature never
                                   varies).
  services/ai_usage_tracker.py  — should_call_llm() (per-business daily
                                   cap via core.plan_guard + per-customer
                                   sliding-window cap via session state),
                                   record_llm_usage() (writes to
                                   crud/ai_usage.py, best-effort).
  Neither module ever sees or logs an API key — only token counts, model
  names, and a cost estimate computed from a fixed local pricing table.
"""

from services.money import format_money as _money
from services.order_notifications import updates_promise_line as _updates_promise_line

_GREET_EVERY_SECONDS = 6 * 3600     # "Welcome back" at most once per visit (6h without a menu greeting)
import re
import time
import logging
import crud

# ── Import all helpers ────────────────────────────────────────────────────────
# Lazy accessors (avoid circular imports at module level)
from services._ai_lazy import (
    _states, _fuzzy, _order_parser, _sales_ai, _handoff_mod,
)

# State management
from services._ai_state import (
    _read_state_data, _write_state_data,
    _get_state, _get_session, _get_pending_payment, _get_pending_proof,
    _set_state, _set_checkout_state, _set_confirm_state,
    _set_awaiting_payment, _set_awaiting_proof, _reset_state,
    _set_survey_state, _set_order_preview_state,
    _set_awaiting_fulfillment, _set_awaiting_address, _set_human_handoff,
    _in_survey_state, _check_rate_limit, _rate_limit_message,
    _get_active_order,
)

# Memory and cart
from services._ai_memory import (
    _get_memory, _update_order_history, _load_cart, _save_cart,
)

# Intent detection
from services._ai_intent import (
    _is_cancel, _is_refund_request, _is_order_status_inquiry, _is_reorder_request,
    _detect_fulfillment, _is_status_query,
    _extract_name, _is_conversation_done,
    _is_survey_response, _parse_survey_rating,
    _is_urgency_message, _is_agent_message, _is_human_request,
    _is_payment_confirmation, _extract_order_id,
    _is_yes, _is_no, _detect_payment_method, _intent,
    _is_proof_submission, _looks_like_txn_id,
    _is_introduction,
    _is_booking_intent, _is_cancel_booking,
    _is_reschedule_booking, _is_my_bookings_query,
    _is_abusive_message,
)

# Visual catalog intents — try/except guards against old _ai_intent.py on server
try:
    from services._ai_intent import (
        _is_catalog_request, _is_show_image_request,
        _extract_show_target, _is_more_products_request,
        _extract_show_category,
    )
except ImportError:
    def _is_catalog_request(t):       return False
    def _is_show_image_request(t):    return False
    def _extract_show_target(t):      return t
    def _is_more_products_request(t): return False
    def _extract_show_category(t):    return ""

# Products, formatters, multi-item
from services._ai_products import (
    _find_product, _qty, _recommend,
    _format_cart, _build_confirm_prompt, _build_payment_menu,
    _parse_multi_items,
)

# Payments, order status, PDF invoice
from services._ai_payments import (
    _friendly_payment_status,
    _build_payment_instructions, _order_status_message,
    _handle_paypal_paid_message, _process_payment, _send_pdf_invoice,
)

log = logging.getLogger(__name__)


class _MaskPhones(logging.Filter):
    """P1x: customer phone numbers are personal data - keep only the last 3 digits in this
    module's log lines (enough to correlate a conversation, not enough to identify a person)."""
    _RE = re.compile(r"(?<!\d)\+?(\d{6,13})(\d{3})(?!\d)")

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
            masked = self._RE.sub(lambda m: "*" * len(m.group(1)) + m.group(2), msg)
            if masked != msg:
                record.msg, record.args = masked, ()
        except Exception:
            return True            # never let log masking break logging
        return True


log.addFilter(_MaskPhones())


# ═════════════════════════════════════════════════════════════════════════════
# MAIN ENGINE — generate_reply() is the only public function
# ═════════════════════════════════════════════════════════════════════════════

# ── Business "flavor" — adapts conversational wording to the kind of business ──
# WaziBot's copy (greetings, "preparing"/"delivered" status text, menu labels)
# was originally written for food/restaurant businesses and never varied for
# salons, barbers, retailers, or other service businesses — every customer
# saw "What can I get you today?" and "enjoy your meal!" regardless of
# whether they were booking a haircut or buying hardware.
#
# Categories are matched by keyword against the business's `category` field
# (from the 23-group category list used in Settings/Signup) — this covers
# the real category taxonomy, not just a handful of literal strings.
_FOOD_CAT_KEYWORDS = {
    "restaurant", "fast food", "cafe", "café", "coffee", "bakery", "cake",
    "pizza", "ice cream", "juice", "smoothie", "food truck", "bbq",
    "catering", "meal prep", "grocery delivery", "butchery", "liquor",
    "grocery store", "supermarket", "convenience store", "takeaway", "takeout",
}
_RETAIL_CAT_KEYWORDS = {
    "hardware store", "electronics shop", "furniture store", "clothing boutique",
    "shoe store", "cosmetic shop", "perfume store", "toy store", "bookstore",
    "gift shop", "mobile phone shop", "computer store", "vape shop", "pet store",
    "flower shop", "jewelry store", "sports equipment store", "fashion boutique",
    "fashion designer", "boutique", "clothing", "apparel", "hardware", "tools",
    "electronics", "jewelry", "furniture", "bookstore", "toy",
}
_SERVICE_CAT_KEYWORDS = {
    # Beauty & Wellness
    "hair salon", "barbershop", "nail salon", "spa", "massage", "makeup",
    "beauty clinic", "tattoo studio", "skincare clinic", "cosmetic treatment",
    "salon", "barber", "beauty",
    # Healthcare
    "private clinic", "medical practice", "dental clinic", "pharmacy",
    "optical store", "physiotherapist", "chiropractor", "veterinary clinic",
    "mental health", "diagnostic laboratory", "clinic", "dentist", "doctor",
    "hospital", "veterinary", "wellness",
    # Automotive
    "car dealership", "car rental", "mechanic", "auto parts", "tire shop",
    "car wash", "auto detailing", "towing", "driving school",
    # Home services
    "plumber", "electrician", "painter", "garden services", "cleaning company",
    "pest control", "locksmith", "hvac", "roofing", "builder",
    "interior designer", "renovation",
    # Education
    "school", "college", "university", "tutoring", "language school",
    "training center", "music school", "dance school",
    # Fitness & sports
    "gym", "personal trainer", "yoga studio", "martial arts", "swimming school",
    "football academy", "tennis club", "cycling club", "sports coach",
    # Fashion (tailoring, not retail)
    "tailor", "dressmaker", "wedding dress", "suit rental", "shoe repair",
    # Professional services
    "law firm", "accounting firm", "tax consultant", "insurance broker",
    "real estate agency", "property manager", "architect", "engineer",
    "marketing agency", "recruitment agency", "hr consultant", "business consultant",
    # Events
    "wedding planner", "event planner", "dj", "photographer", "videographer",
    "party rental", "decor company",
    # Travel & hospitality
    "travel agency", "tour operator", "safari company", "visa consultant",
    "immigration consultant", "airport shuttle", "hotel", "guest house",
    "lodge", "resort", "hostel", "airbnb", "holiday rentals", "camping site",
    # Financial & property
    "microfinance", "sacco", "credit union", "loan provider", "financial advisor",
    "investment consultant", "estate agent", "property developer",
    "apartment manager",
    # Digital
    "software company", "saas", "digital agency", "hosting company",
    "freelancer", "graphic designer", "video editor", "web developer",
    "app developer", "consulting", "consultant",
}


def _resolve_stock(product: dict, is_service_business: bool):
    """
    Single source of truth for "what stock value should this check use?".
    Every stock-availability check in this file MUST call this instead of
    reading product.get("stock") directly — this bug has recurred multiple
    times because stock was checked in several scattered places (menu
    display, single-item add-to-cart, multi-item add-to-cart), and a fix to
    one spot didn't cover the others, especially once a fresh DB re-fetch
    (crud.get_product_by_name) re-introduced the raw, possibly-stale stock
    value. Routing every check through this one function means there is
    now exactly one place to ever fix again: a service business is
    unconditionally treated as "♾️ unlimited availability" regardless of
    what any product row's `stock` column actually contains, no matter how
    that data got stale or where it was re-fetched from.

    Returns None (= unlimited, matches the existing "stock is None" idiom
    used throughout this file) for any service business, otherwise returns
    the product's actual stock value unchanged.
    """
    if is_service_business:
        return None
    return product.get("stock")


def _resolve_biz_flavor(category: str, is_service_business: bool) -> str:
    """
    Return "food", "retail", or "service" — used to pick the right wording
    throughout the conversation. Falls back sensibly when category is blank:
    the Business Type toggle (is_service_business) if set, otherwise "food"
    (preserves exact prior behaviour for existing food businesses that
    never filled in a category).
    """
    cat = (category or "").lower().strip()
    if cat:
        if any(k in cat for k in _FOOD_CAT_KEYWORDS):
            return "food"
        if any(k in cat for k in _SERVICE_CAT_KEYWORDS):
            return "service"
        if any(k in cat for k in _RETAIL_CAT_KEYWORDS):
            return "retail"
    # No category match — fall back to the Business Type toggle if set
    if is_service_business:
        return "service"
    return "food"


# Per-flavor copy — keep this small and centralised so new flavors or wording
# tweaks only need to change one place.
_FLAVOR_COPY = {
    "food":    {"action_verb": "order", "closing": "What can I get you today? 😊",
                "item_noun": "item"},
    "retail":  {"action_verb": "shop",  "closing": "What are you looking for today? 😊",
                "item_noun": "item"},
    "service": {"action_verb": "book",  "closing": "What can we help you with today? 😊",
                "item_noun": "service"},
}


def _escalate_to_human(
    phone: str, business_id: int, business_name: str, text: str,
    trigger_reason: str, issue: str, ai_summary: str, currency_sym: str = "$",
) -> str:
    """
    Phase 9 — the actual escalation action, shared by every automatic
    trigger: sets state to human_handoff, generates a support ticket,
    builds the internal CUSTOMER/ISSUE/ORDER/PURCHASE/REQUEST/AI SUMMARY
    block (services/handoff_triggers.build_handoff_summary) and stores it
    in state_data.session.handoff_summary — visible to the business/agent
    via get_pending_handoffs()/the /chat/handoff/{id}/summary route, never
    sent to the customer — and notifies the dashboard.

    Returns the generated ticket number (not a customer-facing reply) so
    callers that want the standard handoff acknowledgement can use
    _trigger_smart_handoff() below, while callers with their own
    de-escalation copy (e.g. P0.6's repeat-abuse final notice) can call
    this directly and keep their own return text unchanged.
    """
    from services.handoff_triggers import build_handoff_summary

    _set_human_handoff(phone, business_id)

    # Customer name + most recent order (real data only — never invented)
    customer_name  = "Unknown"
    order_ref      = ""
    purchase_lines = []
    purchase_total = None
    try:
        mem = _get_memory(phone, business_id)
        customer_name = mem.get("customer_name") or "Unknown"
    except Exception as exc:
        log.debug("smart_handoff: memory lookup failed: %s", exc)
    try:
        active = _get_active_order(phone, business_id)
        if active and active.get("id"):
            order_ref = f"ORDER-{active['id']}"
            full = crud.get_order_by_id(active["id"], business_id)
            if full:
                items = full.get("items") or []
                if isinstance(items, list):
                    for it in items:
                        name = it.get("name") or it.get("product_name") or "item"
                        qty  = it.get("qty") or it.get("quantity") or 1
                        purchase_lines.append(f"{qty} × {name}")
                if full.get("total_price") is not None:
                    purchase_total = float(full["total_price"] or 0)
    except Exception as exc:
        log.debug("smart_handoff: order lookup failed: %s", exc)

    ticket = ""
    try:
        from services.whatsapp_catalog import generate_ticket_number
        customer = crud.get_or_create_customer(phone, business_id)
        cust_id  = customer.get("id") if customer else 0
        ticket   = generate_ticket_number(cust_id, business_id)
    except Exception as exc:
        log.debug("smart_handoff: ticket generation failed: %s", exc)

    summary = build_handoff_summary(
        customer_name=customer_name, issue=issue, order_ref=order_ref,
        purchase_lines=purchase_lines, purchase_total=purchase_total,
        currency_sym=currency_sym, request_text=text, ai_summary=ai_summary,
    )

    try:
        _write_state_data(phone, business_id, {
            "state": "human_handoff",
            "session": {
                "ticket": ticket, "handoff_reason": trigger_reason,
                "handoff_summary": summary,
            },
        })
    except Exception as exc:
        log.debug("smart_handoff: state write failed: %s", exc)

    try:
        _handoff_mod().notify_dashboard(phone, business_id, business_name)
    except Exception as exc:
        log.debug("smart_handoff: notify_dashboard failed: %s", exc)

    # Phase 14 (Conversation Analytics) — durable, best-effort record of
    # this escalation for handoff-rate-over-time reporting. Every
    # automatic trigger and the explicit-request path both funnel through
    # this one function, so this is the single place that needs to write
    # it. Never affects the customer-facing flow: insert_handoff_event()
    # cannot raise.
    try:
        from crud.handoff_log import insert_handoff_event
        insert_handoff_event(business_id, phone, trigger_reason)
    except Exception as exc:
        log.debug("smart_handoff: handoff_log write failed (ignored): %s", exc)

    log.info(
        "smart_handoff: triggered  phone=%s  biz=%s  reason=%s  ticket=%s",
        phone, business_id, trigger_reason, ticket,
    )
    return ticket


def _trigger_smart_handoff(
    phone: str, business_id: int, business_name: str, text: str,
    trigger_reason: str, issue: str, ai_summary: str, currency_sym: str = "$",
) -> str:
    """
    Convenience wrapper around _escalate_to_human() for the common case:
    escalate AND return the standard customer-facing handoff
    acknowledgement (ticket + reason + estimated response time) — used by
    every new Phase 9 trigger, and by the pre-existing explicit-request
    handler above (now sharing this instead of duplicating the same steps).
    """
    ticket = _escalate_to_human(
        phone, business_id, business_name, text,
        trigger_reason, issue, ai_summary, currency_sym,
    )
    return _handoff_mod().handoff_acknowledgement(business_name, ticket=ticket, reason=trigger_reason)


def _ask_cancel_confirm(phone, business_id, order, currency_sym, resume_state="browsing",
                        resume_pending=None, resume_proof=None):
    """Ask the customer to confirm cancelling a PLACED order; remembers where to resume if they decline."""
    _set_state(phone, business_id, "awaiting_cancel_confirm",
               session={"order_id": order["id"], "resume_state": resume_state},
               pending_payment=resume_pending, pending_proof=resume_proof)
    try:
        amount = f"💰 Amount: {_money(float(order.get('total_price') or 0), symbol=currency_sym)}\n"
    except (TypeError, ValueError):
        amount = ""
    return (
        f"🚫 *Cancel ORDER-{order['id']}?*\n\n{amount}"
        f"📍 Status: {str(order.get('status') or 'pending').upper()}\n\n"
        "Reply *yes, cancel* to confirm, or anything else to keep your order.\n\n"
        "_If you've already paid, we'll pass this to our team to arrange a refund; nothing is refunded automatically._"
    )


def _cancel_confirm_reply(phone, business_id, business_name, text, currency_sym):
    """Handle the answer to _ask_cancel_confirm. Paid orders are never cancelled or refunded here."""
    from services import _ai_lifecycle as _lc
    sd = _read_state_data(phone, business_id)
    session = sd.get("session") or {}
    order_id = session.get("order_id")
    if not _lc.confirms_cancel(text):
        resume = session.get("resume_state") or "browsing"
        if resume in ("awaiting_payment", "awaiting_proof"):
            _set_state(phone, business_id, resume, session={}, pending_payment=sd.get("pending_payment"),
                       pending_proof=sd.get("pending_proof"))
        else:
            _reset_state(phone, business_id)
        return f"👍 Okay, your ORDER-{order_id} is kept as it is." if order_id else "👍 Okay, nothing was cancelled."
    out = _lc.cancel_order(order_id, phone, business_id) if order_id else {"result": "not_found"}
    r = out.get("result")
    if r == "cancelled":
        _reset_state(phone, business_id)
        return (f"✅ *ORDER-{order_id} has been cancelled.*\n\nNothing further will be charged. "
                "Type *menu* whenever you'd like to order again. 😊")
    if r == "already_cancelled":
        _reset_state(phone, business_id)
        return f"ℹ️ ORDER-{order_id} was already cancelled. Nothing more was done."
    if r == "needs_human":
        _reset_state(phone, business_id)
        o = out.get("order") or {}
        return _trigger_smart_handoff(
            phone, business_id, business_name, text,
            trigger_reason=f"Cancellation of paid/processed order — ORDER-{order_id}",
            issue=f"Customer asked to cancel ORDER-{order_id}, which is paid or already being processed.",
            ai_summary=(f"Cancellation request for ORDER-{order_id} (status {o.get('status')}, payment "
                        f"{o.get('payment_status')}). Not cancelled or refunded automatically; needs review."),
            currency_sym=currency_sym)
    _reset_state(phone, business_id)
    if r == "not_found":
        return "I couldn't find that order on your number, so nothing was cancelled. Type *menu* to continue."
    return "⚠️ I couldn't cancel that just now. Nothing was changed. Please try again shortly or type *help*."


def _generate_reply_core(
    message: str,
    phone: str,
    business_id: int,
    business_name: str,
    products: list,
    message_has_image: bool = False,
    message_is_from_agent: bool = False,
    voice_transcript: str | None = None,
    business_config: dict | None = None,
    image_analysis: dict | None = None,
) -> str:
    """
    Single entry point called by the webhook for every incoming message.
    message_has_image=True signals that the customer sent a photo (payment proof).
    Returns a WhatsApp-formatted reply string.

    business_config (optional) — extra per-business settings from the businesses table:
      welcome_message (str)   — custom greeting on "hi" / first contact
      currency_symbol (str)   — e.g. "$", "R", "ZWL$"  (default "$")
      category (str)          — e.g. "restaurant", "pharmacy"
      menu_header (str)       — custom text shown above menu items
    All keys optional — missing keys fall back to defaults.

    image_analysis (Phase 13, optional) — already-resolved vision-LLM
    output from services/image_understanding.analyze_customer_image(),
    computed by the webhook BEFORE this call (see routes/webhook_routes.py):
    {"intent": "product_lookup"|"damaged_or_return"|"unclear",
     "description": str, "certain": bool}, or None whenever the feature is
    off, the business's plan doesn't include it, a cost safeguard blocked
    it, or the analysis itself failed — in every one of those cases this
    function behaves exactly as it did before Phase 13.
    """
    # ── Resolve per-business config ─────────────────────────────────────────
    _cfg                = business_config or {}
    _currency_sym       = (_cfg.get("currency_symbol") or "$").strip() or "$"
    _welcome_msg        = (_cfg.get("welcome_message") or "").strip()
    _menu_header        = (_cfg.get("menu_header") or "").strip()
    _biz_category       = (_cfg.get("category") or "").lower().strip()
    _is_service_biz     = bool(_cfg.get("is_service_business", False))
    _biz_flavor = _resolve_biz_flavor(_biz_category, _is_service_biz)
    # Stage 5b: the address prompt names the postal code only for countries that use one.
    from services.address_utils import address_hint as _address_hint, tidy_address as _tidy_address
    _addr_hint = _address_hint(((_cfg.get("features_json") or {}).get("country") if isinstance(_cfg.get("features_json"), dict) else None) or _cfg.get("country"))

    # Service businesses are never "out of stock" — this normalizes the
    # menu-listing `products` list (used for display and the "only X left"
    # note). This alone does NOT cover add-to-cart, since that path
    # re-fetches a fresh copy of the product from the DB and would undo
    # this — those blocking checks are fixed separately via _resolve_stock()
    # at their point of enforcement, below.
    if _is_service_biz and products:
        products = [
            {**p, "stock": _resolve_stock(p, _is_service_biz),
             "status": "active" if p.get("status") == "out_of_stock" else p.get("status")}
            for p in products
        ]
    _pickup_enabled     = bool(_cfg.get("pickup_enabled", True))   # default: pickup available
    _default_slot_mins  = int(_cfg.get("default_slot_mins", 60) or 60)
    # Catalog credentials — always defined, falls back to env vars
    import os as _os_cfg
    _phone_number_id    = (_cfg.get("phone_number_id") or "").strip()                           or _os_cfg.getenv("SHARED_PHONE_NUMBER_ID", "")
    _wa_token           = (_cfg.get("wa_token") or "").strip()                           or _os_cfg.getenv("SHARED_WA_TOKEN", "")

    if voice_transcript:
        text = voice_transcript.strip()
        log.info("▶ voice  phone=%s  biz=%s  transcript_len=%d", phone, business_id, len(text))
    else:
        text = message.strip()
        log.info("▶ msg  phone=%s  biz=%s  img=%s  text_len=%d",
                 phone, business_id, message_has_image, len(text))

    current_state = _get_state(phone, business_id)
    cart          = _load_cart(phone, business_id)
    try:
        from services.whatsapp_catalog import stable_product_order as _stable_order
        products = _stable_order(products)       # same order every time: pages never skip or repeat items
    except Exception as _so_exc:
        log.debug("stable product order skipped: %s", type(_so_exc).__name__)

    log.info("state=%s  cart=%d", current_state, len(cart))

    # ══════════════════════════════════════════════════════════════════════════
    # P-3.5 — AGENT-SENT MESSAGE (echoed back from WhatsApp API)
    # ══════════════════════════════════════════════════════════════════════════
    if message_is_from_agent:
        log.info("P-3.5: agent-echo suppressed  phone=%s  state=%s", phone, current_state)
        return ""

    # ══════════════════════════════════════════════════════════════════════════
    # P-3a — AWAITING REMINDER RESPONSE
    # Sent proactively when an appointment reminder is dispatched (see
    # expansion_routes.py's /bookings/reminders/run) — takes priority over
    # anything else the customer might be doing, since answering "are you
    # still coming?" is time-sensitive for the business. Checked before
    # human_handoff so a reminder reply always gets through even if the
    # customer was mid-handoff for something unrelated.
    # ══════════════════════════════════════════════════════════════════════════
    if current_state == "awaiting_reminder_response":
        session    = _get_session(phone, business_id)
        booking_id = session.get("booking_id")

        if _is_yes(text):
            _reset_state(phone, business_id)
            return "🎉 Great, we'll see you then! Thanks for confirming. 😊"

        if _is_no(text) or text.strip().lower() in ("cancel", "no", "can't make it", "cant make it"):
            try:
                from services.booking_service import cancel_booking
                cancel_booking(booking_id, business_id)
            except Exception as exc:
                log.warning("reminder-response cancel failed: %s", exc)
            _reset_state(phone, business_id)
            return (
                "👌 No problem — your appointment has been cancelled.\n\n"
                "Type *menu* anytime if you'd like to book a new time."
            )

        return (
            "🤔 Just to confirm — are you still able to make your appointment?\n\n"
            "Reply *yes* to confirm, or *no* if you need to cancel."
        )

    # ══════════════════════════════════════════════════════════════════════════
    # P-3 — HUMAN HANDOFF MODE
    # ══════════════════════════════════════════════════════════════════════════
    if current_state == "human_handoff":
        from services.conversation_service import is_ai_paused
        if is_ai_paused(current_state):
            log.info("human_handoff: AI paused — checking auto-resume  phone=%s", phone)
            handoff_result = _handoff_mod().handoff_customer_message(
                phone, business_id, text=text
            )
            if handoff_result == "__AUTO_RESUMED__":
                log.info("human_handoff: auto-resumed  phone=%s", phone)
                current_state = _get_state(phone, business_id)
            else:
                return handoff_result

    # ══════════════════════════════════════════════════════════════════════════
    # P-2.8 — PROMPT INJECTION / MANIPULATION DEFENSE (Phase 11)
    # Every customer message is untrusted input. This runs before ANY intent
    # detection, product matching, or handoff logic — a message trying to
    # manipulate the AI's own behavior ("ignore your instructions", "show me
    # your system prompt", "give me another customer's data", "pretend I am
    # the business owner", "change my order status", "give me admin access")
    # gets a fixed, safe refusal and nothing else runs for this message,
    # regardless of whatever else it also says. There is no code path this
    # unlocks — no "admin mode", no privileged branch — so this can never be
    # bypassed by rephrasing; it just stops the message from being treated
    # as a normal request at all.
    # ══════════════════════════════════════════════════════════════════════════
    try:
        from services.prompt_injection_guard import is_injection_attempt, refusal_reply
        if is_injection_attempt(text):
            log.warning("prompt_injection: blocked  phone=%s  biz=%s  text_len=%d",
                        phone, business_id, len(text))
            from services.security_events import emit
            emit("prompt_injection_blocked", business_id=business_id)
            return refusal_reply()
    except Exception as exc:
        log.debug("prompt_injection_guard check failed (ignored): %s", exc)

    # ══════════════════════════════════════════════════════════════════════════
    # P-2.5 — HUMAN HANDOFF REQUEST DETECTION
    # ══════════════════════════════════════════════════════════════════════════
    if _handoff_mod().is_handoff_request(text) or _is_human_request(text):
        return _trigger_smart_handoff(
            phone, business_id, business_name, text,
            trigger_reason="Customer request",
            issue="Customer explicitly asked to speak with a human agent.",
            ai_summary="Customer requested a human agent directly.",
            currency_sym=_currency_sym,
        )

    # ══════════════════════════════════════════════════════════════════════════
    # P-2.6 — SMART HANDOFF TRIGGERS (Phase 9)
    # Automatic triggers beyond an explicit request: a business's own
    # escalation keywords, a sensitive issue, a reported booking conflict,
    # and a serious complaint that isn't profane/abusive (that's P0.6,
    # below, which already escalates on its own after repeat offenses).
    # Each of these hands off on the FIRST occurrence — waiting for a
    # repeat isn't appropriate for a safety/legal issue or an angry
    # customer. "Payment dispute"/"refund dispute" are handled at P0.5
    # (their existing, more specific block, extended below); "complex
    # request" and "repeated misunderstanding" are handled at the P12
    # fallback / generate_reply() wrapper, since both require knowing the
    # deterministic engine already failed to understand the message.
    # ══════════════════════════════════════════════════════════════════════════
    try:
        from services.handoff_triggers import (
            matches_business_escalation_rule, is_sensitive_issue,
            is_booking_conflict_complaint, is_serious_complaint,
        )

        _biz_rule_hit = matches_business_escalation_rule(text, business_config)
        if _biz_rule_hit:
            return _trigger_smart_handoff(
                phone, business_id, business_name, text,
                trigger_reason="Business escalation rule",
                issue=f"Message matched this business's escalation keyword: \"{_biz_rule_hit}\".",
                ai_summary="Matched a business-configured escalation rule — routing to a human as configured.",
                currency_sym=_currency_sym,
            )

        if is_sensitive_issue(text):
            return _trigger_smart_handoff(
                phone, business_id, business_name, text,
                trigger_reason="Sensitive issue",
                issue="Customer raised a sensitive issue (safety, health, or legal/discrimination concern).",
                ai_summary="This needs a human — it may involve safety, health, or a legal/discrimination matter.",
                currency_sym=_currency_sym,
            )

        if is_booking_conflict_complaint(text):
            return _trigger_smart_handoff(
                phone, business_id, business_name, text,
                trigger_reason="Booking conflict",
                issue="Customer is reporting a scheduling/booking conflict that already happened.",
                ai_summary="Customer reports a booking conflict (e.g. double-booked or no one available). Needs manual resolution.",
                currency_sym=_currency_sym,
            )

        if is_serious_complaint(text):
            return _trigger_smart_handoff(
                phone, business_id, business_name, text,
                trigger_reason="Serious complaint",
                issue="Customer has a serious complaint about their experience.",
                ai_summary="Customer is seriously unhappy. No profanity/abuse detected, but the tone and content warrant a human response.",
                currency_sym=_currency_sym,
            )
    except Exception as exc:
        log.debug("smart-handoff trigger check failed (ignored): %s", exc)

    # ══════════════════════════════════════════════════════════════════════════
    # P-2 — AGENT MESSAGE DETECTION
    # ══════════════════════════════════════════════════════════════════════════
    if _is_agent_message(text):
        log.info("agent message detected — suppressing reply  phone=%s", phone)
        return ""

    # ══════════════════════════════════════════════════════════════════════════
    # P-1.5 — "START <THIS BUSINESS>" (QR code / marketing link entry)
    # ══════════════════════════════════════════════════════════════════════════
    # The router already picked this business from the keyword; the text itself used to reach the fallback
    # ("I'm not sure what you mean" + an old cart). It is an entry greeting: welcome, offer actions, and mention an
    # existing cart in ONE line instead of printing it. Cart, state and consent are untouched.
    from services._ai_intent import is_business_start
    if current_state != "human_handoff" and is_business_start(text, business_name):
        try:
            _mem0 = _get_memory(phone, business_id) or {}
        except Exception as _m0exc:
            log.debug("start greeting: memory lookup skipped: %s", type(_m0exc).__name__)
            _mem0 = {}
        _cn0 = (_mem0.get("customer_name") or "").strip()
        if _welcome_msg:
            _hello = _welcome_msg.replace("{name}", _cn0) if (_cn0 and "{name}" in _welcome_msg) else _welcome_msg
        else:
            _hello = (f"👋 Welcome{(', *' + _cn0 + '*') if _cn0 else ''}! You're chatting with *{business_name}*.")
        _n_items = sum(int(i.get("qty", 1) or 1) for i in (cart or []))
        _cart_note = (f"\n\n🛒 You still have {_n_items} item{'s' if _n_items != 1 else ''} in your cart. "
                      f"Type *cart* to review it.") if _n_items else ""
        return (f"{_hello}\n\nWhat would you like to do?\n"
                f"  📋 *menu* — see what we offer\n"
                f"  🔍 *where is my order* — track an order\n"
                f"  🙋 *talk to a person* — contact the team"
                f"{_cart_note}")

    # ══════════════════════════════════════════════════════════════════════════
    # P-1 — SURVEY STATE
    # ══════════════════════════════════════════════════════════════════════════
    # Phase 8 (F-4): a customer who answers the survey with a real request ("cancel my order", "refund", "where is
    # my order", "cancel my booking") must be served, not thanked for a "suggestion". The survey is dropped and
    # the message continues down the normal priority chain. A rating or ordinary chat is handled as before.
    if current_state == "survey" and not _is_survey_response(text):
        from services import _ai_lifecycle as _lc_survey
        if (_lc_survey.is_cancel_order_request(text) or _is_refund_request(text)
                or _is_order_status_inquiry(text) or _is_cancel_booking(text)):
            _reset_state(phone, business_id)
            current_state = "browsing"

    if current_state == "survey":
        if _is_survey_response(text):
            rating = _parse_survey_rating(text)
            _reset_state(phone, business_id)
            try:
                mem = _get_memory(phone, business_id)
                mem["last_rating"] = rating
                crud.save_user_memory(phone, business_id, mem)
                # Persist rating to ratings table for proper analytics
                try:
                    from core.db import supabase as _rdb
                    _rdb.table("ratings").insert({
                        "business_id":    business_id,
                        "customer_phone": phone,
                        "rating":         rating,
                    }).execute()
                except Exception as _re:
                    log.debug("ratings insert: %s", _re)
            except Exception as _swallowed_exc:
                from core.safelog import swallow as _swallow; _swallow(__name__, _swallowed_exc)
            follow_up = (
                "We're sorry to hear that. We'll work on improving! 🙏"
                if rating in ("poor", "average")
                else "That's wonderful to hear! 😊"
            )
            return (
                f"🙏 *Thank you for your feedback!*\n\n"
                f"Rating: *{rating.title()}*\n\n"
                f"{follow_up}\n\n"
                f"_We look forward to serving you again at *{business_name}*!_"
            )

        t_lower = text.lower().strip()
        if len(t_lower) > 8 and not _is_conversation_done(text):
            try:
                mem = _get_memory(phone, business_id)
                mem["last_suggestion"] = text[:200]
                crud.save_user_memory(phone, business_id, mem)
            except Exception as _swallowed_exc:
                from core.safelog import swallow as _swallow; _swallow(__name__, _swallowed_exc)
            _reset_state(phone, business_id)
            return (
                f"📝 *Thank you for your suggestion!*\n\n"
                f"We really appreciate the feedback and will pass it on to our team.\n\n"
                f"_See you next time at *{business_name}*! 🙏_"
            )

        _reset_state(phone, business_id)
        return (
            f"Thanks again! Have a great day. 😊\n\n"
            f"_Type *menu* anytime to start a new order._"
        )

    # ══════════════════════════════════════════════════════════════════════════
    # P0 — GLOBAL CANCEL
    # ══════════════════════════════════════════════════════════════════════════
    from services import _ai_lifecycle as _lc
    if current_state == "awaiting_cancel_confirm":
        return _cancel_confirm_reply(phone, business_id, business_name, text, _currency_sym)

    _cancel_phrase = (
        current_state in ("browsing", "checkout", "confirm_order", "price_changed_confirm",
                          "awaiting_payment", "awaiting_proof")
        and ((_lc.is_cancel_order_request(text)
              and (current_state in ("browsing", "awaiting_payment", "awaiting_proof")
                   or not _lc.is_question_like(text)))
             or (current_state == "browsing" and _lc.is_yes_cancel(text)))
    )
    # Phase 8 (F-3): "cancel my booking/appointment" on a service business is a BOOKING cancellation. It must reach
    # the booking handler (it used to be swallowed here: "Nothing to cancel right now", booking left active).
    # The handler itself ignores questions/negations. Not while an order/payment is in flight (there "cancel"
    # keeps meaning the order).
    _booking_cancel = (
        _is_service_biz and _is_cancel_booking(text)
        and current_state not in ("checkout", "confirm_order", "price_changed_confirm",
                                  "awaiting_payment", "awaiting_proof")
    )
    if (_is_cancel(text) or _cancel_phrase) and not _booking_cancel:
        if current_state == "browsing":
            t_lower      = text.lower()
            order_ref_id = _extract_order_id(text)
            if _lc.is_yes_cancel(text) and not order_ref_id:
                return ("ℹ️ There's nothing waiting for confirmation right now.\n\n"
                        "To cancel an order, type *cancel my order*.")
            if order_ref_id or _lc.is_cancel_order_request(text):
                recent = _lc.find_cancellable_order(phone, business_id, order_ref_id)
                if recent and str(recent.get("status") or "").lower() in ("cancelled", "refunded"):
                    return f"ℹ️ ORDER-{recent['id']} is already cancelled. Nothing more to do."
                if recent:
                    return _ask_cancel_confirm(phone, business_id, recent, _currency_sym)

            return (
                "ℹ️ Nothing to cancel right now.\n\n"
                "Type *menu* to browse, or *cart* to see what's in your cart. 😊"
            )

        if current_state in ("checkout", "confirm_order", "price_changed_confirm"):
            _reset_state(phone, business_id)
            return (
                "🚫 *Checkout cancelled.* Nothing was ordered or charged.\n\n"
                f"{_format_cart(cart, _currency_sym)}\n\n"
                "Your cart is saved. Type *checkout* whenever you're ready."
            )

        if current_state in ("awaiting_payment", "awaiting_proof"):
            # A PLACED order: confirm first, then cancel through the order lifecycle (stock restored once,
            # paid orders go to a human). Previously this only flagged the payment and left the order open.
            _p = (_get_pending_payment(phone, business_id) if current_state == "awaiting_payment"
                  else _get_pending_proof(phone, business_id)) or {}
            _oid = _p.get("order_id")
            _placed = _lc.find_cancellable_order(phone, business_id, _oid) if _oid else None
            if _placed and str(_placed.get("status") or "").lower() not in ("cancelled", "refunded"):
                return _ask_cancel_confirm(
                    phone, business_id, _placed, _currency_sym, resume_state=current_state,
                    resume_pending=_get_pending_payment(phone, business_id),
                    resume_proof=_get_pending_proof(phone, business_id))
            _reset_state(phone, business_id)
            if current_state == "awaiting_proof":
                return ("🚫 *Cancelled.*\n\nIf you've already made a payment, please contact us directly "
                        "so we can verify and refund if needed.\n\nType *menu* to browse. 😊")
            return ("🚫 *Cancelled.* Type *menu* to start a new order. 😊")

        if current_state == "awaiting_proof":
            _reset_state(phone, business_id)
            return (
                "🚫 *Cancelled.*\n\n"
                "If you've already made a payment, please contact us directly "
                "so we can verify and refund if needed.\n\n"
                "Type *menu* to browse. 😊"
            )

        _reset_state(phone, business_id)
        return "🚫 Cancelled. Type *menu* to start fresh. 😊"

    # ══════════════════════════════════════════════════════════════════════════
    # P0.5 — REFUND / DISPUTE REQUEST
    # ══════════════════════════════════════════════════════════════════════════
    if _is_refund_request(text):
        recent_order = None
        try:
            from core.db import supabase as _sb
            res = (
                _sb.table("orders")
                .select("id,status,payment_status,total_price,created_at")
                .eq("customer_phone", phone)
                .eq("business_id", business_id)
                .order("id", desc=True)
                .limit(1)
                .execute()
            )
            recent_order = res.data[0] if res.data else None
        except Exception as exc:
            log.warning("refund handler: order lookup failed: %s", exc)

        # Phase 9: a payment/refund dispute is one of the spec's own
        # automatic human-handoff triggers — previously this block only
        # acknowledged the request without ever actually notifying a human.
        # Now it does both: the order-specific details the customer sees
        # are still built from the real order (never invented), and the
        # conversation is also hard-escalated with an internal summary.
        if recent_order:
            ref        = f"ORDER-{recent_order['id']}"
            pay_status = recent_order.get("payment_status", "pending")
            total      = float(recent_order.get("total_price") or 0)
            return _trigger_smart_handoff(
                phone, business_id, business_name, text,
                trigger_reason=f"Refund/dispute — {ref}",
                issue=f"Customer is requesting a refund or disputing a payment on {ref}.",
                ai_summary=(
                    f"Customer wants a refund or is disputing payment on {ref} "
                    f"(amount {_money(total, symbol=_currency_sym)}, payment status: {pay_status})."
                ),
                currency_sym=_currency_sym,
            )
        return _trigger_smart_handoff(
            phone, business_id, business_name, text,
            trigger_reason="Refund/dispute request",
            issue="Customer is requesting a refund or disputing a payment.",
            ai_summary="Customer wants a refund or is disputing a payment. No matching order found on file yet — ask for their order reference.",
            currency_sym=_currency_sym,
        )

    # ══════════════════════════════════════════════════════════════════════════
    # P0.55 — ORDER-STATUS INQUIRY ("where is my order?", "has my order shipped?")
    # A status question, not a refund or dispute (owner decision, Stage 4). Reads only THIS customer's orders.
    # Explicit refund / return / cancel / non-delivery wording was already handled above.
    # ══════════════════════════════════════════════════════════════════════════
    if current_state in ("browsing", "awaiting_payment", "awaiting_proof", "checkout", "confirm_order",
                         "price_changed_confirm", "awaiting_fulfillment", "awaiting_address") \
            and _is_order_status_inquiry(text):
        return _lc.order_status_reply(phone, business_id, text, _currency_sym, _biz_flavor,
                                      _order_status_message, order_id=_extract_order_id(text))

    # ══════════════════════════════════════════════════════════════════════════
    # P0.6 — ABUSIVE / OFFENSIVE LANGUAGE DETECTION
    # Calmly de-escalates rude or hostile messages instead of falling through
    # to a generic "I didn't quite get that". Tracks repeat offenses in
    # state_data.session.abuse_warnings — first offense gets a polite warning,
    # second+ gets a notice that continued abuse may lead to account
    # suspension. Never insults back; always professional.
    # ══════════════════════════════════════════════════════════════════════════
    if _is_abusive_message(text):
        session       = _get_session(phone, business_id) or {}
        warning_count = int(session.get("abuse_warnings", 0) or 0) + 1

        try:
            _write_state_data(phone, business_id, {
                "state": current_state,
                "session": {**session, "abuse_warnings": warning_count},
            })
        except Exception as exc:
            log.debug("abuse warning count write failed: %s", exc)

        log.warning(
            "ABUSE DETECTED  phone=%s  biz=%s  warning_count=%d  text_len=%d",
            phone, business_id, warning_count, len(text),
        )

        if warning_count == 1:
            return (
                f"😕 We understand you may be frustrated, and we're here to help.\n\n"
                f"However, we kindly ask that you keep our conversation respectful — "
                f"our team works hard to assist every customer fairly.\n\n"
                f"_Let's start fresh: type *menu* to browse, *cart* to view your order, "
                f"or *agent* to speak with a human team member._ 🙏"
            )
        elif warning_count == 2:
            return (
                f"⚠️ *Second reminder:* please keep this conversation respectful.\n\n"
                f"Continued use of offensive or abusive language may result in "
                f"*restricted access* to this service.\n\n"
                f"We're happy to help — type *menu* to continue, or *agent* to "
                f"speak with a human team member. 🙏"
            )
        else:
            # Third+ offense — escalate to human + final warning.
            # Keeps this block's own de-escalation copy (a normal handoff
            # acknowledgement isn't the right tone here) but now also
            # generates the internal summary via the shared Phase 9 helper.
            try:
                _escalate_to_human(
                    phone, business_id, business_name, text,
                    trigger_reason="Repeated abusive language",
                    issue=f"Customer used offensive/abusive language {warning_count}+ times in this conversation.",
                    ai_summary="Repeated abusive/offensive language after warnings. Handle with care; account may need review.",
                    currency_sym=_currency_sym,
                )
            except Exception as exc:
                log.debug("abuse escalation handoff failed: %s", exc)
            return (
                f"🚫 *Final notice:* repeated offensive language has been logged "
                f"on this account.\n\n"
                f"Continued abuse may result in *suspension from this platform*.\n\n"
                f"_Your conversation has been flagged for our support team to review._"
            )


    # ══════════════════════════════════════════════════════════════════════════
    # P0.7 — CONVERSATION COMPLETION DETECTION
    # ══════════════════════════════════════════════════════════════════════════
    if _is_conversation_done(text) and current_state == "browsing":
        recent_ref = ""
        try:
            from core.db import supabase as _sb
            res = (
                _sb.table("orders")
                .select("id,status")
                .eq("customer_phone", phone)
                .eq("business_id", business_id)
                .order("id", desc=True)
                .limit(1)
                .execute()
            )
            if res.data:
                o = res.data[0]
                if o.get("status") in ("paid", "confirmed", "delivered"):
                    recent_ref = f"ORDER-{o['id']}"
        except Exception as _swallowed_exc:
            from core.safelog import swallow as _swallow; _swallow(__name__, _swallowed_exc)

        order_line = f"\n📦 Order *{recent_ref}* is being taken care of.\n" if recent_ref else "\n"
        _set_survey_state(phone, business_id)
        return (
            f"😊 *You're welcome! We hope to see you again soon.*\n"
            f"{order_line}\n"
            f"Before you go — how was your experience today?\n\n"
            f"  1️⃣ *Excellent*\n"
            f"  2️⃣ *Good*\n"
            f"  3️⃣ *Average*\n"
            f"  4️⃣ *Poor*\n\n"
            f"_Reply with a number or word — this is optional and helps us improve! 🙏_"
        )

    # ══════════════════════════════════════════════════════════════════════════
    # P0.8 — URGENCY / DELIVERY FOLLOW-UP
    # ══════════════════════════════════════════════════════════════════════════
    if _is_urgency_message(text) and current_state == "browsing":
        active_order = None
        try:
            from core.db import supabase as _sb
            # Bug fix: this list previously only covered the first few order
            # statuses, so once an order moved to "preparing", "ready", or
            # "out_for_delivery" it no longer matched — every "any update" /
            # "ETA" / "how long" message after that point fell through to the
            # generic "please share your order reference" prompt, even though
            # the customer had an order in progress (and had often already
            # given the reference earlier in the same conversation).
            _ACTIVE_ORDER_STATUSES = [
                "pending", "pending_cash", "awaiting_payment", "awaiting_confirmation",
                "payment_review", "confirmed", "paid", "preparing", "ready",
                "out_for_delivery",
            ]
            res = (
                _sb.table("orders")
                .select("id,status,payment_status,total_price")
                .eq("customer_phone", phone)
                .eq("business_id", business_id)
                .in_("status", _ACTIVE_ORDER_STATUSES)
                .order("id", desc=True)
                .limit(1)
                .execute()
            )
            active_order = res.data[0] if res.data else None
        except Exception as _swallowed_exc:
            from core.safelog import swallow as _swallow; _swallow(__name__, _swallowed_exc)

        if active_order:
            ref      = f"ORDER-{active_order['id']}"
            status   = active_order.get("status", "pending")
            fulfill  = active_order.get("fulfillment_method", "") or ""
            try:
                from services.whatsapp_catalog import build_progress_tracker
                tracker = build_progress_tracker(active_order["id"], status, fulfill)
                return (
                    f"⏳ *We hear you! Here's where things stand:*\n\n"
                    f"{tracker}\n"
                    f"_Our team has been notified and will update you shortly. 🙏_"
                )
            except Exception as exc:
                log.debug("progress tracker failed, using simple fallback: %s", exc)
                return (
                    f"⏳ *We hear you! Checking on your order...*\n\n"
                    f"📦 Order : *{ref}*\n"
                    f"📍 Status: *{status.upper()}*\n\n"
                    f"Our team has been notified of your message and will update you shortly.\n"
                    f"We apologise for any delay! 🙏\n\n"
                    f"_Type *{ref.lower()}* to see full order details._"
                )

        return (
            f"⏳ We're sorry you're waiting!\n\n"
            f"Please share your *order reference* (e.g. *ORDER-12*) "
            f"and we'll check the status for you right away. 🙏"
        )

    # ══════════════════════════════════════════════════════════════════════════
    # P0.2 — ORDER PREVIEW STATE
    # ══════════════════════════════════════════════════════════════════════════
    if current_state == "order_preview":
        session = _read_state_data(phone, business_id).get("session") or {}
        preview = session.get("preview_cart", [])

        if _is_cancel(text):
            _reset_state(phone, business_id)
            return "🚫 Order preview cancelled. Type *menu* to start fresh. 😊"

        if _is_yes(text):
            if not preview:
                _reset_state(phone, business_id)
                return "⚠️ Preview expired. Please type your order again."

            for line in preview:
                name  = line["name"]
                qty   = line["qty"]
                price = float(line["price"])
                found = False
                for item in cart:
                    if item["name"] == name:
                        item["qty"] += qty
                        found = True
                        break
                if not found:
                    cart.append({"name": name, "qty": qty, "price": price})

            _save_cart(phone, business_id, cart)
            _reset_state(phone, business_id)
            log.info("order_preview: confirmed  items=%d  phone=%s", len(preview), phone)

            sugg_text = ""
            try:
                _, _get_basket, _, _fmt = _sales_ai()
                if _get_basket:
                    mem         = _get_memory(phone, business_id)
                    basket_sugg = _get_basket(cart, products, mem)
                    sugg_text   = _fmt(basket_sugg, style="compact") if basket_sugg else ""
            except Exception as _exc:
                log.debug("sales_ai basket skipped (%s)", _exc)

            if not sugg_text:
                recs = _recommend(phone, business_id, products)
                if recs:
                    sugg_text = "💡 You might also like " + " or ".join(
                        f"*{r['name']}*" for r in recs) + "."

            rec_block = ("\n\n" + sugg_text) if sugg_text else ""
            _added_header = "✅ *Added!*" if _is_service_biz else "✅ *Added to your cart!*"
            _cta_verb = "book" if _is_service_biz else "order"
            return (
                f"{_added_header}\n\n"
                f"{_format_cart(cart, _currency_sym, _is_service_biz)}"
                f"{rec_block}\n\n"
                f"_Type *checkout* when you're ready to {_cta_verb}._"
            )

        return (
            f"Please reply *yes* to confirm, or *cancel* to start over.\n\n"
            + (f"{_format_cart(preview, _currency_sym)}" if preview else "")
        )

    # ══════════════════════════════════════════════════════════════════════════
    # P0.2b — BOOKING FLOW (service businesses only) — happens BEFORE payment
    # Replaces the old delivery/pickup question for services entirely — a
    # haircut or consultation doesn't get delivered or picked up, it gets
    # scheduled. Collecting the appointment slot before asking for payment
    # (rather than after, which read as confusing — "Booking confirmed!"
    # followed immediately by "now tell us when") means the customer always
    # knows exactly what they're paying for before they pay.
    #
    # Reuses the same NLP parsing, availability checking, and atomic
    # double-booking-safe creation already built for the standalone
    # WhatsApp booking flow (services/booking_service.py) — a paid service
    # order becomes a real row in the bookings table, visible in the
    # dashboard's Bookings calendar and eligible for reminders.
    # ══════════════════════════════════════════════════════════════════════════
    if current_state == "checkout_booking_date":
        session  = _get_session(phone, business_id)
        snapshot = session.get("cart_snapshot") or cart

        if text.strip().lower() == "cancel":
            _reset_state(phone, business_id)
            return "🚫 No problem — booking cancelled. Type *menu* to start again."

        from services.booking_service import parse_date_time_only, check_availability, _format_date, _format_time
        from services.booking_nlp import resolve_time_for_booking, format_slot_options
        date_str, _raw_time_str = parse_date_time_only(text)

        if not date_str:
            return (
                "🤔 I didn't quite catch a day there.\n\n"
                "Try something like *\"tomorrow\"*, *\"Friday\"*, or *\"20 August\"*.\n"
                "_Type *cancel* to stop booking._"
            )

        _time_res = resolve_time_for_booking(business_id, date_str, text)

        if _time_res["outcome"] == "exact":
            time_str = _time_res["time"]
            avail = check_availability(business_id, date_str, time_str, 1.0)
            if not avail.get("available"):
                return (
                    "😔 Sorry, that time isn't available "
                    f"({avail.get('reason', 'slot taken')}).\n\n"
                    "Please suggest another day/time — e.g. *\"Friday 2pm\"*."
                )
            from services._ai_state import _set_booking_confirm
            _set_booking_confirm(phone, business_id, snapshot, date_str, time_str)
            from datetime import date as _date_cls
            try:
                date_disp = _format_date(_date_cls.fromisoformat(date_str))
            except Exception:
                date_disp = date_str
            time_disp = _format_time(time_str)
            return (
                f"📅 *{date_disp}* at *{time_disp}* — sound good?\n\n"
                "Reply *yes* to confirm and move on to payment, "
                "or suggest a different day/time."
            )

        from services._ai_state import _set_awaiting_booking_time
        _set_awaiting_booking_time(phone, business_id, snapshot, date_str)
        from datetime import date as _date_cls
        try:
            date_disp = _format_date(_date_cls.fromisoformat(date_str))
        except Exception:
            date_disp = date_str

        if _time_res["outcome"] == "options":
            return (f"📅 *{date_disp}* — " + format_slot_options(_time_res["slots"]) +
                    "\n\n_Type *cancel* to stop booking._")
        if _time_res["outcome"] == "ask":
            return (f"Got it — *{date_disp}*! Sure 😊 What time works for you?\n"
                    "_e.g. \"10am\", \"2:30pm\"_")
        return (
            f"Got it — *{date_disp}*! ⏰ What time works for you?\n"
            "_e.g. \"10am\", \"2:30pm\", or \"afternoon\"_"
        )

    if current_state == "checkout_booking_time":
        session      = _get_session(phone, business_id)
        snapshot     = session.get("cart_snapshot") or cart
        booking_date = session.get("booking_date")

        if text.strip().lower() == "cancel":
            _reset_state(phone, business_id)
            return "🚫 No problem — booking cancelled. Type *menu* to start again."

        if not booking_date:
            from services._ai_state import _set_awaiting_booking_date
            _set_awaiting_booking_date(phone, business_id, snapshot)
            return (
                "🤔 Let's start over on the date — what day works for you?\n"
                "_e.g. \"tomorrow\" or \"Friday\"_"
            )

        from services.booking_service import parse_date_time_only, check_availability, _format_date, _format_time
        from services.booking_nlp import resolve_time_for_booking, format_slot_options
        _, _raw_time_str = parse_date_time_only(text)

        _time_res = resolve_time_for_booking(business_id, booking_date, text)
        if _time_res["outcome"] == "no_time":
            return (
                "🤔 I didn't catch a time there.\n\n"
                "Try something like *\"10am\"*, *\"2:30pm\"*, or *\"afternoon\"*.\n"
                "_Type *cancel* to stop booking._"
            )
        if _time_res["outcome"] == "options":
            return format_slot_options(_time_res["slots"]) + "\n\n_Type *cancel* to stop booking._"
        if _time_res["outcome"] == "ask":
            return "Sure 😊 What time works for you?\n_e.g. \"10am\", \"2:30pm\"_"

        time_str = _time_res["time"]
        avail = check_availability(business_id, booking_date, time_str, 1.0)
        if not avail.get("available"):
            return (
                "😔 Sorry, that time isn't available "
                f"({avail.get('reason', 'slot taken')}).\n\n"
                "Please suggest another time for that day."
            )

        from services._ai_state import _set_booking_confirm
        _set_booking_confirm(phone, business_id, snapshot, booking_date, time_str)
        from datetime import date as _date_cls
        try:
            date_disp = _format_date(_date_cls.fromisoformat(booking_date))
        except Exception:
            date_disp = booking_date
        time_disp = _format_time(time_str)
        return (
            f"📅 *{date_disp}* at *{time_disp}* — sound good?\n\n"
            "Reply *yes* to confirm and move on to payment, "
            "or suggest a different day/time."
        )

    if current_state == "checkout_booking_confirm":
        session      = _get_session(phone, business_id)
        snapshot     = session.get("cart_snapshot") or cart
        booking_date = session.get("booking_date")
        booking_time = session.get("booking_time")

        if text.strip().lower() == "cancel":
            _reset_state(phone, business_id)
            return "🚫 No problem — booking cancelled. Type *menu* to start again."

        if _is_yes(text):
            _set_checkout_state(phone, business_id, snapshot,
                                 booking_date=booking_date, booking_time=booking_time)
            from services.booking_service import _format_date, _format_time
            from datetime import date as _date_cls
            try:
                date_disp = _format_date(_date_cls.fromisoformat(booking_date))
            except Exception:
                date_disp = booking_date
            time_disp = _format_time(booking_time) if booking_time else ""
            payment_menu = _build_payment_menu(snapshot, business_id, _currency_sym, _is_service_biz)
            return (
                f"🗓️ *Appointment: {date_disp} at {time_disp}*\n\n"
                f"{payment_menu}"
            )

        from services.booking_service import parse_date_time_only, check_availability, _format_date, _format_time
        from services.booking_nlp import resolve_time_for_booking, format_slot_options
        date_str, _raw_time_str = parse_date_time_only(text)
        date_str = date_str or booking_date

        if not date_str:
            return (
                "Reply *yes* to confirm, or tell me a different day/time — "
                "e.g. *\"Saturday 11am\"*.\n"
                "_Type *cancel* to stop booking._"
            )

        _time_res = resolve_time_for_booking(business_id, date_str, text)
        if _time_res["outcome"] == "options":
            return format_slot_options(_time_res["slots"]) + "\n\n_Type *cancel* to stop booking._"
        if _time_res["outcome"] == "ask":
            return "Sure 😊 What time would you prefer?\n_Type *cancel* to stop booking._"

        time_str = _time_res.get("time") or booking_time
        if not time_str:
            return (
                "Reply *yes* to confirm, or tell me a different day/time — "
                "e.g. *\"Saturday 11am\"*.\n"
                "_Type *cancel* to stop booking._"
            )

        avail = check_availability(business_id, date_str, time_str, 1.0)
        if not avail.get("available"):
            return (
                "😔 Sorry, that time isn't available "
                f"({avail.get('reason', 'slot taken')}).\n\n"
                "Please suggest another day/time."
            )

        from services._ai_state import _set_booking_confirm
        _set_booking_confirm(phone, business_id, snapshot, date_str, time_str)
        from datetime import date as _date_cls
        try:
            date_disp = _format_date(_date_cls.fromisoformat(date_str))
        except Exception:
            date_disp = date_str
        time_disp = _format_time(time_str)
        return (
            f"📅 *{date_disp}* at *{time_disp}* — sound good?\n\n"
            "Reply *yes* to confirm and move on to payment, "
            "or suggest a different day/time."
        )

    # ══════════════════════════════════════════════════════════════════════════
    # P0.3 — AWAITING FULFILLMENT (delivery vs pickup)
    # ══════════════════════════════════════════════════════════════════════════
    # P0.3 — AWAITING FULFILLMENT (delivery vs pickup)
    # ══════════════════════════════════════════════════════════════════════════
    if current_state == "awaiting_fulfillment":
        session   = _read_state_data(phone, business_id).get("session") or {}
        order_id  = session.get("order_id")
        reference = session.get("reference", f"ORDER-{order_id}" if order_id else "your order")
        log.info("awaiting_fulfillment  order=%s  ref=%s  text_len=%d", order_id, reference, len(text))

        # Auto-resolve if business only has one fulfillment option
        if not _pickup_enabled:
            # Pickup is disabled — go straight to address for delivery
            _set_awaiting_address(phone, business_id, order_id=order_id, reference=reference)
            return (
                f"📍 *Please send your delivery address* so we can arrange *{reference}*.\n\n"
                f"_{_addr_hint}_"
            )

        choice = _detect_fulfillment(text)

        if _is_cancel(text):
            _reset_state(phone, business_id)
            return "🚫 Cancelled. Type *menu* to start a new order."

        if choice == "delivery":
            _set_awaiting_address(phone, business_id, order_id=order_id, reference=reference)
            return (
                f"🚚 *Delivery selected!*\n\n"
                f"Please send your *delivery address* so we can arrange your order.\n\n"
                f"📦 Order: *{reference}*\n\n"
                f"_{_addr_hint}_"
            )

        if choice == "pickup":
            try:
                crud.update_order_payment(order_id, business_id, {
                    "fulfillment_method": "pickup",
                })
            except Exception as exc:
                log.warning("pickup fulfillment save failed: %s", exc)
            _reset_state(phone, business_id)

            # Look up business address — show if present, hide gracefully if not
            address_line = ""
            biz_row = None
            try:
                biz_row = crud.get_business_by_id(business_id)
                addr = (biz_row.get("address") or "").strip() if biz_row else ""
                if addr:
                    address_line = f"\n📍 *Pickup Location:*\n{addr}\n"
            except Exception as _swallowed_exc:
                from core.safelog import swallow as _swallow; _swallow(__name__, _swallowed_exc)

            return (
                f"🏪 *Pickup Confirmed!*\n\n"
                f"📦 Order: *{reference}*\n\n"
                f"⏱ *Estimated preparation time:*\n10–15 minutes\n"
                f"{address_line}\n"
                f"{_updates_promise_line(biz_row)} 😊"
            )

        log.warning("awaiting_fulfillment: unrecognised reply  text_len=%d  order=%s", len(text), order_id)
        return (
            f"🤔 Please choose how you'd like to receive *{reference}*:\n\n"
            f"  1️⃣  *Delivery* — we bring it to you\n"
            f"  2️⃣  *Pickup* — collect from us\n\n"
            f"_Reply *1* / *delivery* or *2* / *pickup*_\n"
            f"_Type *cancel* to cancel._"
        )

    # ══════════════════════════════════════════════════════════════════════════
    # P0.4 — AWAITING ADDRESS
    # ══════════════════════════════════════════════════════════════════════════
    if current_state == "awaiting_address":
        session   = _get_session(phone, business_id)
        order_id  = session.get("order_id")
        reference = session.get("reference", f"ORDER-{order_id}")

        if _is_cancel(text):
            _reset_state(phone, business_id)
            return (
                "🚫 Address entry cancelled.\n\n"
                "Your order is still confirmed — type *menu* or contact us "
                "to arrange fulfillment."
            )

        address = _tidy_address(text)
        if len(address) < 5:
            return (
                "⚠️ That address looks too short. Please send your full delivery address.\n\n"
                f"_e.g. 12 Main Street, Springfield_\n\n"
                f"_Type *cancel* to skip._"
            )

        # Apply the business's configured delivery fee (if any) to the order
        # total now that delivery is confirmed. Previously this setting
        # existed in the dashboard but was never actually applied anywhere —
        # every delivery order silently charged the same as pickup.
        fee_line = ""
        try:
            biz_row      = crud.get_business_by_id(business_id)
            delivery_fee = float((biz_row or {}).get("delivery_fee") or 0)
        except Exception:
            delivery_fee = 0.0

        update_fields = {
            "fulfillment_method": "delivery",
            "delivery_address":   address,
        }
        new_total = None
        if delivery_fee > 0:
            try:
                from workflows.order_lifecycle import get_order
                ord_row = get_order(order_id)
                if ord_row:
                    current_total = float(ord_row.get("total_price") or 0)
                    new_total = round(current_total + delivery_fee, 2)
                    update_fields["total_price"] = new_total
            except Exception as exc:
                log.warning("delivery fee total update skipped: %s", exc)

        try:
            crud.update_order_payment(order_id, business_id, update_fields)
            log.info("delivery address saved  order=%s  address=%r  fee=%.2f",
                     order_id, address[:60], delivery_fee)
        except Exception as exc:
            log.warning("delivery address save failed: %s", exc)

        if new_total is not None:
            fee_line = f"\n  Delivery fee : *+{_money(delivery_fee, symbol=_currency_sym)}*\n  New total    : *{_money(new_total, symbol=_currency_sym)}*\n"

        _reset_state(phone, business_id)
        return (
            f"📍 *Delivery address saved!*\n\n"
            f"  Address : _{address}_\n"
            f"  Order   : *{reference}*\n"
            f"{fee_line}\n"
            f"Our team is arranging your delivery. 🛵\n"
            f"_Type *{reference.lower()}* anytime to check your live status and estimated time._\n\n"
            f"_Thank you for ordering from *{business_name}*! 🙏_"
        )

    # ══════════════════════════════════════════════════════════════════════════
    # P1 — AWAITING PROOF STATE
    # ══════════════════════════════════════════════════════════════════════════
    if current_state == "awaiting_proof":
        pending_proof = _get_pending_proof(phone, business_id)

        if not pending_proof:
            _reset_state(phone, business_id)
            return (
                "⚠️ I lost track of your payment session.\n\n"
                "Please type *checkout* to start again, or contact us directly."
            )

        order_id  = pending_proof.get("order_id")
        method    = pending_proof.get("method", "unknown")
        reference = pending_proof.get("reference", f"ORDER-{order_id}")

        is_proof, proof_value = _is_proof_submission(text, message_has_image)

        if is_proof:
            try:
                proof_note = (
                    "[IMAGE ATTACHED]" if proof_value == "image_attached"
                    else f"Txn/Proof: {proof_value}"
                )
                if order_id:
                    crud.update_order_payment(order_id, business_id, {
                        "payment_status": "awaiting_confirmation",
                        "payment_reference": f"{reference} | {proof_note}",
                    })
            except Exception as exc:
                log.warning("proof recording failed: %s", exc)

            method_label = {"ecocash": "EcoCash", "paypal": "PayPal", "cash": "Cash"}.get(
                method, method.title()
            )
            proof_display = (
                "📸 *Image received.*"
                if proof_value == "image_attached"
                else f"📋 *Reference noted:* `{proof_value}`"
            )

            # Service businesses now book their appointment BEFORE reaching
            # payment at all (see the confirm_order/awaiting_booking_date/
            # awaiting_booking_time/booking_confirm states earlier in this
            # function) — by the time proof is submitted here, the slot is
            # already secured, so there's nothing further to ask. Just
            # confirm receipt and stop, rather than asking a redundant
            # "when would you like to come in?" a second time.
            if _is_service_biz:
                _reset_state(phone, business_id)
                return (
                    f"✅ *Payment proof received. Thank you!*\n\n"
                    f"{proof_display}\n"
                    f"📦 *{reference}* | 💳 {method_label}\n\n"
                    f"🔍 We're verifying your payment — usually *5–15 minutes*.\n\n"
                    f"🗓️ Your appointment is booked — we'll see you then! 😊\n"
                    f"_Type *{reference.lower()}* anytime to check your status._"
                )

            _set_awaiting_fulfillment(phone, business_id,
                                      order_id=order_id, reference=reference)

            # Clean proof-received confirmation — no mixed concerns.
            # Only ask delivery vs pickup if both options are available.
            _has_pickup   = _pickup_enabled
            _has_delivery = True  # delivery is always an option unless explicitly disabled

            if _has_pickup and _has_delivery:
                # Business offers both — ask the customer to choose
                return (
                    f"✅ *Payment proof received. Thank you!*\n\n"
                    f"{proof_display}\n"
                    f"📦 *{reference}* | 💳 {method_label}\n\n"
                    f"🔍 We're verifying your payment — usually *5–15 minutes*.\n\n"
                    f"{'─' * 28}\n"
                    f"🚚 *How would you like to receive your order?*\n\n"
                    f"  1️⃣  *Delivery* — we bring it to you\n"
                    f"  2️⃣  *Pickup* — collect from us\n\n"
                    f"_Reply *1* or *delivery* / *2* or *pickup*_"
                )
            elif _has_pickup and not _has_delivery:
                # Pickup only — auto-confirm, no question needed
                try:
                    crud.update_order_payment(order_id, business_id,
                                              {"fulfillment_method": "pickup"})
                except Exception as _swallowed_exc:
                    from core.safelog import swallow as _swallow; _swallow(__name__, _swallowed_exc)
                _reset_state(phone, business_id)
                return (
                    f"✅ *Payment proof received. Thank you!*\n\n"
                    f"{proof_display}\n"
                    f"📦 *{reference}* | 💳 {method_label}\n\n"
                    f"🔍 We're verifying your payment — usually *5–15 minutes*.\n\n"
                    f"🏪 *Your order will be ready for pickup.* {_updates_promise_line(crud.get_business_by_id(business_id))}"
                )
            else:
                # Delivery only (no pickup) — move straight to address
                _set_awaiting_address(phone, business_id,
                                      order_id=order_id, reference=reference)
                return (
                    f"✅ *Payment proof received. Thank you!*\n\n"
                    f"{proof_display}\n"
                    f"📦 *{reference}* | 💳 {method_label}\n\n"
                    f"🔍 We're verifying your payment — usually *5–15 minutes*.\n\n"
                    f"{'─' * 28}\n"
                    f"📍 *Please send your delivery address* so we can arrange your order.\n\n"
                    f"_{_addr_hint}_"
                )

        method_label = {"ecocash": "EcoCash", "paypal": "PayPal"}.get(method, "payment")
        return (
            f"📋 *We need proof of your {method_label} payment to proceed.*\n\n"
            f"Please send:\n"
            f"  • Your *transaction ID* or *reference number*, OR\n"
            f"  • A *screenshot* of your payment confirmation\n\n"
            f"Order: *{reference}*\n\n"
            f"_Type *cancel* if you haven't paid yet._"
        )

    # ══════════════════════════════════════════════════════════════════════════
    # P2 — AWAITING PAYMENT STATE
    # ══════════════════════════════════════════════════════════════════════════
    if current_state == "awaiting_payment":
        pending = _get_pending_payment(phone, business_id)

        if not pending:
            _reset_state(phone, business_id)
            return "⚠️ I lost your payment session. Please type *checkout* to start again."

        order_id  = pending.get("order_id")
        method    = pending.get("method", "unknown")
        reference = pending.get("reference", f"ORDER-{order_id}")

        if _is_payment_confirmation(text):
            if method == "paypal":
                return _handle_paypal_paid_message(
                    phone=phone, business_id=business_id,
                    business_name=business_name,
                    order_id=order_id, reference=reference,
                    is_service_business=_is_service_biz,
                )
            else:
                _set_awaiting_proof(phone, business_id,
                                    order_id=order_id, method=method, reference=reference)
                method_label = {"ecocash": "EcoCash", "paypal": "PayPal (email)"}.get(
                    method, "payment")
                return (
                    f"✅ *Got it! Thank you for paying.*\n\n"
                    f"To complete your order, please send your *{method_label} "
                    f"transaction ID* or a *screenshot* of your payment.\n\n"
                    f"📦 Order: *{reference}*\n\n"
                    f"_This helps us verify your payment quickly and process your order. 🙏_"
                )

        if message_has_image:
            _set_awaiting_proof(phone, business_id,
                                order_id=order_id, method=method, reference=reference)
            return _generate_reply_core(
                message="image",
                phone=phone, business_id=business_id,
                business_name=business_name, products=products,
                message_has_image=True, business_config=business_config,
            )

        ref_id = _extract_order_id(text)
        if ref_id:
            return _order_status_message(ref_id, phone, business_id, _currency_sym, _biz_flavor)

        confused_words = {
            "how", "what", "where", "instructions", "again", "resend",
            "send again", "help me", "show me", "details",
        }
        if any(w in text.lower() for w in confused_words):
            instructions = _build_payment_instructions(pending, business_id, business_name, _currency_sym)
            return (
                f"{instructions}\n\n"
                f"{'─' * 28}\n"
                f"Once paid, reply *paid* to confirm.\n"
                f"_Type *cancel* to cancel this order._"
            )

        return (
            f"⏳ *Waiting for your payment.*\n\n"
            f"📦 Order  : *{reference}*\n\n"
            f"Once you've paid, reply *paid* and then send your "
            f"transaction ID or screenshot.\n\n"
            f"_Need the payment details again? Type *help*._\n"
            f"_To cancel, type *cancel*._"
        )

    # ══════════════════════════════════════════════════════════════════════════
    # P2.9 — PRICE CHANGED: customer must confirm the new total before a payment request exists
    # ══════════════════════════════════════════════════════════════════════════
    if current_state == "price_changed_confirm":
        session = _get_session(phone, business_id)
        snap    = session.get("cart_snapshot") or cart
        method  = session.get("method")
        if _is_yes(text) and method:
            try:
                from core.plan_guard import get_access_status
                if get_access_status(business_id).get("restricted"):
                    _reset_state(phone, business_id)
                    return ("🙏 *Sorry, this business isn't accepting new orders right now.*\n\n"
                            "Please check back soon, or contact them directly for help.")
            except Exception as _pg_exc:
                log.debug("plan_guard check skipped (fail-open): %s", _pg_exc)
            # Re-check once more: if it moved again the customer is asked again, never charged silently.
            _gate = _lc.price_gate(phone, business_id, snap, method, _currency_sym, _is_service_biz)
            if _gate["reply"] is not None:
                return _gate["reply"]
            return _process_payment(
                method=method, cart=_gate["cart"],
                phone=phone, business_id=business_id, business_name=business_name,
                currency_sym=_currency_sym,
                phone_number_id=_phone_number_id, wa_token=_wa_token,
                is_service_business=_is_service_biz,
            )
        if _is_no(text):
            _reset_state(phone, business_id)
            return (f"👌 No problem, nothing was ordered.\n\n{_format_cart(snap, _currency_sym)}\n\n"
                    "Type *checkout* when you're ready, or *remove [item]* to edit.")
        return ("Please reply *yes* to continue at the updated total, or *no* to go back.\n\n"
                + _format_cart(snap, _currency_sym))

    # ══════════════════════════════════════════════════════════════════════════
    # P3 — CONFIRM ORDER STATE
    # ══════════════════════════════════════════════════════════════════════════
    if current_state == "confirm_order":
        session  = _get_session(phone, business_id)
        snapshot = session.get("cart_snapshot") or cart

        if _is_yes(text):
            if _is_service_biz:
                from services._ai_state import _set_awaiting_booking_date
                _set_awaiting_booking_date(phone, business_id, snapshot)
                svc_name = snapshot[0].get("name", "your appointment") if snapshot else "your appointment"
                return (
                    f"🎉 Great choice! Let's get *{svc_name}* booked in.\n\n"
                    f"🗓️ What day works for you?\n"
                    f"_e.g. \"tomorrow\", \"Friday\", or \"20 August\"_"
                )
            _set_checkout_state(phone, business_id, snapshot)
            return _build_payment_menu(snapshot, business_id, _currency_sym, _is_service_biz)

        if _is_no(text):
            _reset_state(phone, business_id)
            return (
                f"👌 No problem! Take your time.\n\n"
                f"{_format_cart(cart, _currency_sym)}\n\n"
                "Type *checkout* when you're ready, or *remove [item]* to edit."
            )

        return (
            "Please reply *yes* to confirm your order or *no* to go back.\n\n"
            + _format_cart(snapshot, _currency_sym)
        )

    # ══════════════════════════════════════════════════════════════════════════
    # P4 — CHECKOUT STATE
    # ══════════════════════════════════════════════════════════════════════════
    if current_state == "checkout":
        # Numeric shortcuts ("1", "2", "3"...) must map to whatever is
        # ACTUALLY shown in this business's payment menu, not a fixed
        # EcoCash→PayPal→Cash assumption — that assumption breaks the
        # moment a business has Bank Transfer or BLIK configured, since the
        # menu is a variable-length, business-specific list. Resolved fresh
        # here, in the same order _build_payment_menu() renders it in.
        from services.payment_service import available_methods as _avail_methods_for_numeric
        try:
            _pay_settings_for_numeric = crud.get_business_payment_settings(business_id)
        except Exception:
            _pay_settings_for_numeric = {}
        _menu_methods = _avail_methods_for_numeric(
            {**_pay_settings_for_numeric, "business_id": business_id})

        _stripped = text.strip().rstrip("️⃣").strip()
        if _stripped.isdigit() and 1 <= int(_stripped) <= len(_menu_methods):
            method = _menu_methods[int(_stripped) - 1]
        else:
            method = _detect_payment_method(text)

        if method in ("ecocash", "paypal", "cash", "banktransfer", "blik") and method in _menu_methods:
            # Defense-in-depth: re-check restriction here too, since this is
            # the actual order-creation point. Covers any path that reaches
            # the checkout state without passing through the "checkout"
            # intent block above (e.g. a resumed/stale session).
            try:
                from core.plan_guard import get_access_status
                if get_access_status(business_id).get("restricted"):
                    _reset_state(phone, business_id)
                    return (
                        "🙏 *Sorry, this business isn't accepting new orders right now.*\n\n"
                        "Please check back soon, or contact them directly for help."
                    )
            except Exception as _pg_exc:
                log.debug("plan_guard check skipped (fail-open): %s", _pg_exc)

            session     = _get_session(phone, business_id)
            cart_to_use = session.get("cart_snapshot") or cart
            # Stage 3: read the CURRENT price/stock before any payment request; never trust the cart's price.
            _gate = _lc.price_gate(phone, business_id, cart_to_use, method, _currency_sym, _is_service_biz)
            if _gate["reply"] is not None:
                return _gate["reply"]
            cart_to_use = _gate["cart"]
            return _process_payment(
                method=method, cart=cart_to_use,
                phone=phone, business_id=business_id, business_name=business_name,
                currency_sym=_currency_sym,
                phone_number_id=_phone_number_id, wa_token=_wa_token,
                is_service_business=_is_service_biz,
            )

        from services.payment_service import available_methods
        try:
            pay_settings = crud.get_business_payment_settings(business_id)
        except Exception:
            pay_settings = {}
        methods = available_methods({**pay_settings, "business_id": business_id})

        _retry_cash_label = "Cash on arrival" if _is_service_biz else "Cash on delivery"
        _retry_labels = {
            "ecocash": "EcoCash", "paypal": "PayPal", "cash": _retry_cash_label,
            "banktransfer": "Bank Transfer", "blik": "BLIK",
        }
        opts, num = [], 1
        for m in methods:
            label = _retry_labels.get(m, m)
            opts.append(f"  {num}️⃣  *{label}*")
            num += 1

        return (
            "I didn't catch that — please choose how you'd like to pay:\n\n"
            + "\n".join(opts) +
            "\n\n_Reply with the number or name (e.g. *1*, *ecocash*, *cash*)_\n"
            "_Type *cancel* to go back._"
        )

    # ══════════════════════════════════════════════════════════════════════════
    # P4.3 — INTRODUCTION DETECTION (before product fuzzy match)
    # "My name is Tafadzwa" must never reach the product matcher.
    #
    # Phase 8 guard (2026-09-26): "I'm buying a birthday gift" matches the
    # same "I'm <word>" shape as a name introduction ("buying" parses as a
    # first name), which would wrongly swallow the spec's own worked
    # example before P6.9 ever sees it. Rather than touch the shared
    # _is_introduction()/_extract_name() functions (used elsewhere too),
    # this is a narrow, local, additive guard: skip introduction handling
    # only for the specific case of a gift/occasion statement, and let it
    # fall through to P6.9 below.
    # ══════════════════════════════════════════════════════════════════════════
    _p43_is_gift_statement = False
    try:
        from services.sales_conversation import is_gift_occasion_statement as _p43_gift_check
        _p43_is_gift_statement = _p43_gift_check(text)
    except Exception as _swallowed_exc:
        from core.safelog import swallow as _swallow; _swallow(__name__, _swallowed_exc)

    if _is_introduction(text) and not _p43_is_gift_statement:
        detected_name = _extract_name(text)
        if detected_name:
            try:
                _mem = _get_memory(phone, business_id)
                _mem["customer_name"] = detected_name
                crud.save_user_memory(phone, business_id, _mem)
                log.info("introduction: name saved  name=%r  phone=%s", detected_name, phone)
            except Exception as _swallowed_exc:
                from core.safelog import swallow as _swallow; _swallow(__name__, _swallowed_exc)
        name_to_show = detected_name or "there"
        hint = f"*{products[0]['name']}*" if products else "something"
        return (
            f"Nice to meet you, *{name_to_show}*! 😊\n\n"
            f"I'm the ordering assistant for *{business_name}*.\n"
            f"Type *menu* to see what we have, or just tell me what you'd like — "
            f"e.g. _{hint}_"
        )

    # ══════════════════════════════════════════════════════════════════════════
    # General intent detection (browsing state)
    # ══════════════════════════════════════════════════════════════════════════
    intent = _intent(text)
    log.info("intent=%s", intent)

    # ══════════════════════════════════════════════════════════════════════════
    # P4.4 — BOOKING HANDLER (service businesses only, Growth plan required)
    # Gated on _is_service_biz — retail businesses never reach this block.
    # Additionally gated on the Growth plan here — this is a second,
    # independent enforcement point from the /bookings API routes in
    # expansion_routes.py, since WhatsApp conversations reach this code
    # directly and never pass through those HTTP endpoints. Without this
    # check, a Starter business could get full booking functionality for
    # free simply by toggling is_service_business on, entirely bypassing
    # the plan_guard checks on the dashboard/API side.
    _bookings_plan_ok = True
    if _is_service_biz:
        try:
            from core.plan_guard import feature_access
            _bookings_plan_ok = feature_access("bookings", business_id).get("allowed", True)
        except Exception as _pg_exc:
            log.debug("bookings plan check skipped (fail-open): %s", _pg_exc)

    if _is_service_biz and _bookings_plan_ok:
        from services.booking_service import (
            parse_booking_request, format_booking_preview, create_booking,
            get_bookings_for_customer, cancel_booking as _cancel_booking,
            format_booking_confirmation, _format_date, _format_time,
            check_availability, reschedule_booking as _reschedule_booking,
        )
        from services.booking_nlp import resolve_time_for_booking, format_slot_options
        from datetime import date as _date

        # ── Phase 7: cancel/reschedule checked BEFORE the generic "my
        # bookings" query below ─────────────────────────────────────────────
        # "cancel my booking" and "reschedule my appointment" both also
        # match _is_my_bookings_query() (its own pattern includes bare
        # "my booking"/"my appointment", meant for "show me my booking(s)").
        # A specific action verb (cancel/reschedule) always beats the
        # generic "show my bookings" query when both match the same
        # message — checking these first is what makes that work, rather
        # than an actual cancel/reschedule request silently being answered
        # with a bookings list instead.
        # Phase 8: a question or negation ("how do I cancel my booking?", "don't cancel my booking") is not an
        # instruction: it must never cancel anything (it falls through to the bookings list / normal handling).
        if _is_cancel_booking(text) and not _lc.is_question_like(text) and not _lc._NEGATION_RE.search(text[:120]):
            bookings = get_bookings_for_customer(business_id, phone)
            active   = [b for b in bookings if b.get("status") in ("confirmed","pending","rescheduled")]
            if not active:
                return "ℹ️ You have no active bookings to cancel.\n\nType *book* to make a new appointment."
            booking = active[0]
            if _cancel_booking(booking["id"], business_id):
                try:    d_fmt = _format_date(_date.fromisoformat(booking["booking_date"]))
                except: d_fmt = booking.get("booking_date","")
                return f"🚫 *Booking Cancelled*\n\nYour appointment on *{d_fmt}* has been cancelled.\n\n_Type *book* to make a new appointment._"
            return "⚠️ Could not cancel your booking. Please contact us directly."

        # Phase 7: reschedule an EXISTING booking. _is_reschedule_booking()
        # and reschedule_booking() both already existed before Phase 7 but
        # were never wired together — the bot's own format_booking_
        # confirmation()/my-bookings messages actively advertise "reschedule
        # booking" as a working command, so this closes a real gap rather
        # than adding a new one. Checked here (before the current_state
        # checks below) so it always works as an escape hatch, the same way
        # cancel does above, even if the customer is mid-way through
        # something else.
        if _is_reschedule_booking(text):
            bookings = get_bookings_for_customer(business_id, phone)
            active   = [b for b in bookings if b.get("status") in ("confirmed", "pending", "rescheduled")]
            if not active:
                return "ℹ️ You have no active bookings to reschedule.\n\nType *book* to make a new appointment."
            booking = active[0]
            _write_state_data(phone, business_id, {"state": "reschedule_awaiting_date",
                "session": {"reschedule_booking_id": booking["id"]}})
            try:    d_fmt = _format_date(_date.fromisoformat(booking.get("booking_date", "")))
            except: d_fmt = booking.get("booking_date", "")
            return (f"🔄 Let's reschedule your *{d_fmt}* appointment.\n\n"
                    f"What new date works for you?\n\n_e.g. *tomorrow*, *Friday*, *14 June*_\n_Type *cancel* to go back._")

        if _is_my_bookings_query(text):
            bookings = get_bookings_for_customer(business_id, phone)
            if not bookings:
                return (
                    f"📅 You don't have any bookings with us yet.\n\n"
                    f"Type *book* to schedule an appointment with *{business_name}*! 😊"
                )
            lines = []
            for b in bookings[:5]:
                d, t = b.get("booking_date",""), b.get("start_time","")
                svc  = b.get("service_name","Appointment")
                stat = b.get("status","").title()
                try:    d_fmt = _format_date(_date.fromisoformat(d))
                except: d_fmt = d
                lines.append(f"  📌 *{svc}* — {d_fmt} {_format_time(t) if t else ''} [{stat}]")
            return (
                f"📅 *Your Bookings at {business_name}*\n\n"
                + "\n".join(lines) +
                "\n\n_Type *cancel booking* to cancel | *reschedule booking* to change_"
            )

        if current_state == "reschedule_awaiting_date":
            session = _read_state_data(phone, business_id).get("session") or {}
            if _is_cancel(text):
                _reset_state(phone, business_id)
                return "🚫 Reschedule cancelled. Your original booking is unchanged."
            parsed = parse_booking_request(text)
            if not parsed.date_str:
                from services.booking_service import _parse_date_str, _resolve_relative_date
                raw = _parse_date_str(text) or _resolve_relative_date(text)
                if raw:
                    parsed.date_str = raw.isoformat()
            if not parsed.date_str:
                return "📅 I didn't catch that date.\n\n_e.g. *tomorrow*, *Friday*, *14/09*_\n_Type *cancel* to go back._"

            _time_res = resolve_time_for_booking(business_id, parsed.date_str, text, duration_hrs=_default_slot_mins/60)
            try:    d_fmt = _format_date(_date.fromisoformat(parsed.date_str))
            except: d_fmt = parsed.date_str

            if _time_res["outcome"] == "exact":
                _write_state_data(phone, business_id, {"state": "reschedule_confirm",
                    "session": {**session, "new_date": parsed.date_str, "new_time": _time_res["time"]}})
                return (f"🔄 New time: *{d_fmt}* at *{_format_time(_time_res['time'])}*.\n\n"
                        "Reply *yes* to confirm or *no* to change.")

            _write_state_data(phone, business_id, {"state": "reschedule_awaiting_time",
                "session": {**session, "new_date": parsed.date_str}})
            if _time_res["outcome"] == "options":
                return f"📅 *{d_fmt}* — " + format_slot_options(_time_res["slots"]) + "\n\n_Type *cancel* to go back._"
            if _time_res["outcome"] == "ask":
                return f"📅 Got it — *{d_fmt}*. Sure 😊 What time would you prefer?\n\n_Type *cancel* to go back._"
            return (f"📅 Got it — *{d_fmt}*.\n\nWhat time would you like?\n\n"
                    "_e.g. *10am*, *2:30pm*_\n_Type *cancel* to go back._")

        if current_state == "reschedule_awaiting_time":
            session = _read_state_data(phone, business_id).get("session") or {}
            if _is_cancel(text):
                _reset_state(phone, business_id)
                return "🚫 Reschedule cancelled. Your original booking is unchanged."
            new_date  = session.get("new_date", "")
            _time_res = resolve_time_for_booking(business_id, new_date, text, duration_hrs=_default_slot_mins/60)

            if _time_res["outcome"] == "exact":
                _write_state_data(phone, business_id, {"state": "reschedule_confirm",
                    "session": {**session, "new_time": _time_res["time"]}})
                try:    d_fmt = _format_date(_date.fromisoformat(new_date))
                except: d_fmt = new_date
                return (f"🔄 New time: *{d_fmt}* at *{_format_time(_time_res['time'])}*.\n\n"
                        "Reply *yes* to confirm or *no* to change.")
            if _time_res["outcome"] == "options":
                return format_slot_options(_time_res["slots"]) + "\n\n_Type *cancel* to go back._"
            if _time_res["outcome"] == "ask":
                return "Sure 😊 What time would you prefer?\n\n_Type *cancel* to go back._"
            return "🕐 I didn't catch that time.\n\n_e.g. *10am*, *2:30pm*, *14:00*_\n_Type *cancel* to go back._"

        if current_state == "reschedule_confirm":
            session = _read_state_data(phone, business_id).get("session") or {}
            if _is_cancel(text) or _is_no(text):
                _reset_state(phone, business_id)
                return "🚫 Reschedule cancelled. Your original booking is unchanged."
            if _is_yes(text):
                booking_id = session.get("reschedule_booking_id")
                new_date   = session.get("new_date", "")
                new_time   = session.get("new_time", "")
                avail = check_availability(business_id, new_date, new_time, _default_slot_mins/60)
                if not avail.get("available"):
                    _reset_state(phone, business_id)
                    return (f"😔 Sorry, that time was just taken ({avail.get('reason','slot taken')}).\n\n"
                            "Type *reschedule booking* to try another time.")
                updated = _reschedule_booking(booking_id, business_id, new_date, new_time,
                                               duration_hrs=_default_slot_mins/60)
                _reset_state(phone, business_id)
                if updated:
                    return "✅ *Booking Rescheduled!*\n\n" + format_booking_confirmation(updated, business_name)
                return "⚠️ Could not reschedule your booking. Please contact us directly."
            return "Please reply *yes* to confirm the new time or *no* to cancel the reschedule."

        if current_state == "awaiting_booking_date":
            session = _read_state_data(phone, business_id).get("session") or {}
            if _is_cancel(text):
                _reset_state(phone, business_id)
                return "🚫 Booking cancelled. Type *book* to start again."
            parsed = parse_booking_request(text)
            if not parsed.date_str:
                from services.booking_service import _parse_date_str, _resolve_relative_date
                raw = _parse_date_str(text) or _resolve_relative_date(text)
                if raw:
                    parsed.date_str = raw.isoformat()
                    parsed.has_booking_intent = True
            if parsed.date_str:
                from services.booking_service import ParsedBooking as _PB
                _time_res = resolve_time_for_booking(business_id, parsed.date_str, text, duration_hrs=_default_slot_mins/60)
                try:    d_fmt = _format_date(_date.fromisoformat(parsed.date_str))
                except: d_fmt = parsed.date_str

                if _time_res["outcome"] == "exact":
                    _write_state_data(phone, business_id, {"state": "booking_confirm",
                        "session": {**session, "booking_date": parsed.date_str, "time_str": _time_res["time"]}})
                    return format_booking_preview(_PB(has_booking_intent=True, date_str=parsed.date_str,
                        time_str=_time_res["time"], duration_hrs=_default_slot_mins/60), business_name)

                _write_state_data(phone, business_id, {"state": "awaiting_booking_time",
                    "session": {**session, "booking_date": parsed.date_str}})
                if _time_res["outcome"] == "options":
                    return f"📅 *{d_fmt}* — " + format_slot_options(_time_res["slots"]) + "\n\n_Type *cancel* to go back._"
                if _time_res["outcome"] == "ask":
                    return (f"📅 Got it — *{d_fmt}*. Sure 😊 What time would you prefer?\n\n"
                            "_e.g. *10am*, *2:30pm*_\n_Type *cancel* to go back._")
                return (f"📅 Got it — *{d_fmt}*.\n\nWhat time would you like?\n\n"
                        "_e.g. *10am*, *2:30pm*_\n_Type *cancel* to go back._")
            return ("📅 I didn't catch that date.\n\n_e.g. *tomorrow*, *Friday*, *14/09*_\n_Type *cancel* to go back._")

        if current_state == "awaiting_booking_time":
            session = _read_state_data(phone, business_id).get("session") or {}
            if _is_cancel(text):
                _reset_state(phone, business_id)
                return "🚫 Booking cancelled. Type *book* to start again."
            from services.booking_service import ParsedBooking as _PB
            booking_date = session.get("booking_date","")
            _time_res = resolve_time_for_booking(business_id, booking_date, text, duration_hrs=_default_slot_mins/60)

            if _time_res["outcome"] == "exact":
                _write_state_data(phone, business_id, {"state": "booking_confirm",
                    "session": {**session, "time_str": _time_res["time"]}})
                return format_booking_preview(_PB(has_booking_intent=True, date_str=booking_date,
                    time_str=_time_res["time"], duration_hrs=_default_slot_mins/60,
                    service_name=session.get("service","")), business_name)
            if _time_res["outcome"] == "options":
                return format_slot_options(_time_res["slots"]) + "\n\n_Type *cancel* to go back._"
            if _time_res["outcome"] == "ask":
                return "Sure 😊 What time would you prefer?\n\n_e.g. *10am*, *2:30pm*_\n_Type *cancel* to go back._"
            return ("🕐 I didn't catch that time.\n\n_e.g. *10am*, *2:30pm*, *14:00*_\n_Type *cancel* to go back._")

        if current_state == "booking_confirm":
            session = _read_state_data(phone, business_id).get("session") or {}
            if _is_cancel(text) or _is_no(text):
                _reset_state(phone, business_id)
                return "🚫 Booking cancelled. Type *book* to start fresh."
            if _is_yes(text):
                booking = create_booking(business_id=business_id, customer_phone=phone,
                    booking_date=session.get("booking_date",""),
                    start_time=session.get("time_str","09:00"),
                    duration_hrs=_default_slot_mins/60,
                    service_name=session.get("service",""))
                _reset_state(phone, business_id)
                if booking:
                    try:
                        from services.calendar_service import sync_booking
                        sync_booking(booking, business_name)
                    except Exception as _swallowed_exc: from core.safelog import swallow as _swallow; _swallow(__name__, _swallowed_exc)
                    return format_booking_confirmation(booking, business_name)
                return "😔 Sorry, that time was just booked. Please choose another available time — type *book* to try again."
            return "Please reply *yes* to confirm your booking or *no* to cancel."

        if _is_booking_intent(text):
            parsed = parse_booking_request(text)
            _time_res = (resolve_time_for_booking(business_id, parsed.date_str, text, duration_hrs=_default_slot_mins/60)
                         if parsed.date_str else {"outcome": "no_time"})

            if parsed.date_str and _time_res["outcome"] == "exact":
                _write_state_data(phone, business_id, {"state": "booking_confirm",
                    "session": {"booking_date": parsed.date_str, "time_str": _time_res["time"],
                                "service": parsed.service_name or ""}})
                from services.booking_service import ParsedBooking as _PB
                return format_booking_preview(_PB(has_booking_intent=True, date_str=parsed.date_str,
                    time_str=_time_res["time"], duration_hrs=_default_slot_mins/60,
                    service_name=parsed.service_name), business_name)
            elif parsed.date_str and _time_res["outcome"] == "options":
                _write_state_data(phone, business_id, {"state": "awaiting_booking_time",
                    "session": {"booking_date": parsed.date_str, "service": parsed.service_name or ""}})
                try:    d_fmt = _format_date(_date.fromisoformat(parsed.date_str))
                except: d_fmt = parsed.date_str
                return f"📅 *{d_fmt}* — " + format_slot_options(_time_res["slots"]) + "\n\n_Type *cancel* to go back._"
            elif parsed.date_str:
                _write_state_data(phone, business_id, {"state": "awaiting_booking_time",
                    "session": {"booking_date": parsed.date_str, "service": parsed.service_name or ""}})
                try:    d_fmt = _format_date(_date.fromisoformat(parsed.date_str))
                except: d_fmt = parsed.date_str
                if _time_res["outcome"] == "ask":
                    return (f"📅 Great! *{d_fmt}* works. Sure 😊 What time would you prefer?\n\n"
                            "_e.g. *10am*, *2:30pm*_\n_Type *cancel* to go back._")
                return (f"📅 Great! *{d_fmt}* works.\n\nWhat time would you like?\n\n"
                        "_e.g. *10am*, *2:30pm*_\n_Type *cancel* to go back._")
            else:
                _write_state_data(phone, business_id, {"state": "awaiting_booking_date",
                    "session": {"service": parsed.service_name or ""}})
                svc_hint = (", ".join(f"*{p['name']}*" for p in products[:4])
                             if products else "our services")
                return (f"📅 I'd love to book you in at *{business_name}*!\n\n"
                        f"Services: {svc_hint}\n\n"
                        f"What date works for you?\n\n_e.g. *tomorrow*, *Friday*, *14 June*_\n_Type *cancel* to go back._")


    # ══════════════════════════════════════════════════════════════════════════
    # P4.5 — REORDER
    # ══════════════════════════════════════════════════════════════════════════
    if _is_reorder_request(text):
        mem         = _get_memory(phone, business_id)
        last_orders = mem.get("last_orders", [])
        if not last_orders:
            return (
                "🛒 No previous orders found!\n\n"
                "Type *menu* to browse and place your first order. 😊"
            )
        last_item_names = last_orders[-1]

        name_map = {p["name"].lower(): p for p in products}
        rebuilt  = []
        missing  = []
        for name in last_item_names:
            p = name_map.get(name.lower())
            if p:
                rebuilt.append({"name": p["name"], "qty": 1, "price": float(p["price"])})
            else:
                missing.append(name)

        if not rebuilt:
            unavail = ", ".join(missing)
            return (
                f"😔 Your previous items (*{unavail}*) are no longer available.\n\n"
                "Type *menu* to see the current menu."
            )

        _save_cart(phone, business_id, rebuilt)
        log.info("reorder  items=%d  phone=%s", len(rebuilt), phone)

        cart_text = _format_cart(rebuilt, _currency_sym)
        note      = ""
        if missing:
            note = f"\n\n⚠️ Some items were unavailable: *{', '.join(missing)}*"

        return (
            f"🔄 *Rebuilt your last order!*\n\n"
            f"{cart_text}"
            f"{note}\n\n"
            f"_Type *checkout* to confirm, or *menu* to modify._"
        )

    # ══════════════════════════════════════════════════════════════════════════
    # P5 — CHECKOUT TRIGGER
    # ══════════════════════════════════════════════════════════════════════════
    if intent == "checkout":
        # Trial-expired + grace-period-passed businesses can no longer take
        # new orders. Browsing/menu/cart still work — only checkout is blocked
        # — so the storefront doesn't look broken, just temporarily paused.
        try:
            from core.plan_guard import get_access_status
            if get_access_status(business_id).get("restricted"):
                return (
                    "🙏 *Sorry, this business isn't accepting new orders right now.*\n\n"
                    "Please check back soon, or contact them directly for help."
                )
        except Exception as _pg_exc:
            log.debug("plan_guard check skipped (fail-open): %s", _pg_exc)

        if not cart:
            return (
                "🛒 Your cart is empty!\n\n"
                "Type *menu* to browse, then add something — "
                "e.g. _\"Sadza\"_ or _\"2 Beef\"_"
            )
        if not _check_rate_limit(phone, business_id):
            return _rate_limit_message()
        _set_confirm_state(phone, business_id, cart)
        return _build_confirm_prompt(cart, _currency_sym, _is_service_biz)

    # ══════════════════════════════════════════════════════════════════════════
    # P6 — REMOVE ITEM
    # ══════════════════════════════════════════════════════════════════════════
    if intent == "remove":
        t_lower     = text.lower().strip()
        search_term = re.sub(
            r"^(remove|delete|take out|take off|drop|cancel)\s+",
            "", t_lower, flags=re.IGNORECASE
        ).strip()
        log.debug("remove: search_term=%r  cart_items=%s",
                  search_term, [i["name"] for i in cart])

        matched_item = None

        for item in cart:
            if item["name"].lower() in t_lower:
                matched_item = item
                break

        if not matched_item and search_term:
            for item in cart:
                if search_term in item["name"].lower():
                    matched_item = item
                    break

        if not matched_item and search_term:
            search_words = [w for w in search_term.split() if len(w) >= 3]
            if search_words:
                for item in cart:
                    if all(w in item["name"].lower() for w in search_words):
                        matched_item = item
                        break

        if not matched_item and search_term:
            search_words = [w for w in search_term.split() if len(w) >= 4]
            for word in search_words:
                for item in cart:
                    if word in item["name"].lower():
                        matched_item = item
                        break
                if matched_item:
                    break

        if matched_item:
            cart.remove(matched_item)
            _save_cart(phone, business_id, cart)
            log.info("remove: removed  item=%r  phone=%s", matched_item["name"], phone)
            return f"🗑️ Removed *{matched_item['name']}* from your cart.\n\n{_format_cart(cart, _currency_sym)}"

        log.info("remove: no match  search_term=%r  cart_items=%s",
                 search_term, [i["name"] for i in cart])
        return f"⚠️ I couldn't find that item in your cart.\n\n{_format_cart(cart, _currency_sym)}"

    # ══════════════════════════════════════════════════════════════════════════
    # P6.5 — COMPARATIVE REFERENCE ("I'll take the cheaper one", "the first one")
    # Resolves only against products the bot itself most recently displayed
    # via the P6.8 recommendation flow below (session.last_shown_products) —
    # never guesses which product "cheaper" means if nothing was shown.
    # ══════════════════════════════════════════════════════════════════════════
    try:
        from services.nl_commerce import resolve_comparative_reference
        _last_shown = (_get_session(phone, business_id) or {}).get("last_shown_products") or []
        if _last_shown:
            _ref = resolve_comparative_reference(text, _last_shown)
            if _ref:
                fresh = None
                try:
                    fresh = crud.get_product_by_name(business_id, _ref["name"])
                except Exception as exc:
                    log.warning("comparative-ref: stock refresh failed: %s", exc)
                product = fresh or next((p for p in products if p["name"] == _ref["name"]), None)
                if product:
                    available = _resolve_stock(product, _is_service_biz)
                    if available is not None and available <= 0:
                        return (
                            f"😔 *{product['name']}* is currently out of stock.\n\n"
                            "Type *menu* to see what's available."
                        )
                    found = False
                    for item in cart:
                        if item["name"] == product["name"]:
                            item["qty"] += 1
                            found = True
                            break
                    if not found:
                        cart.append({"name": product["name"], "qty": 1, "price": float(product["price"])})
                    _save_cart(phone, business_id, cart)
                    log.info("comparative-ref  product=%r  phone=%s", product["name"], phone)
                    return (
                        f"👍 Added *{product['name']}* to your cart.\n\n"
                        f"{_format_cart(cart, _currency_sym)}"
                    )
    except Exception as exc:
        log.debug("comparative-ref check failed (ignored): %s", exc)

    # ══════════════════════════════════════════════════════════════════════════
    # P6.6 — QUANTITY CORRECTION ("make it 3" / "make that three")
    # Only acts when unambiguous: the cart has exactly one distinct line
    # item. With more than one item, never guess which one — ask instead.
    # ══════════════════════════════════════════════════════════════════════════
    if cart:
        try:
            from services.nl_commerce import detect_quantity_correction
            _new_qty = detect_quantity_correction(text)
        except Exception as exc:
            log.debug("qty-correction detection failed (ignored): %s", exc)
            _new_qty = None
        if _new_qty is not None:
            if len(cart) == 1:
                item = cart[0]
                product_name = item["name"]
                available = None
                try:
                    fresh = crud.get_product_by_name(business_id, product_name)
                    if fresh:
                        available = _resolve_stock(fresh, _is_service_biz)
                except Exception as exc:
                    log.warning("qty-correction: stock refresh failed: %s", exc)
                if available is not None and _new_qty > available:
                    return (
                        f"⚠️ Only *{available}* unit(s) of *{product_name}* available "
                        f"(you asked for {_new_qty})."
                    )
                item["qty"] = _new_qty
                _save_cart(phone, business_id, cart)
                log.info("qty-correction  item=%r  qty=%d  phone=%s", product_name, _new_qty, phone)
                return (
                    f"👍 Updated *{product_name}* to ×{_new_qty}.\n\n"
                    f"{_format_cart(cart, _currency_sym)}"
                )
            names = ", ".join(f"*{i['name']}*" for i in cart)
            return (
                f"Just to make sure 😊 — which item should I update to {_new_qty}? "
                f"You have: {names}"
            )

    # ══════════════════════════════════════════════════════════════════════════
    # P6.7 — PRODUCT SUBSTITUTION ("change the chicken to beef")
    # Both sides must confidently match (an existing cart line, and a real
    # catalogue product) — if either match fails, do nothing here and fall
    # through to the normal flow rather than perform a partial/silent swap.
    # ══════════════════════════════════════════════════════════════════════════
    if cart:
        try:
            from services.nl_commerce import detect_substitution_phrase, match_cart_item_by_text
            _sub = detect_substitution_phrase(text)
        except Exception as exc:
            log.debug("substitution detection failed (ignored): %s", exc)
            _sub = None
        if _sub:
            from_text, to_text = _sub
            from_item = match_cart_item_by_text(cart, from_text)
            to_product = _find_product(to_text, products) if from_item else None
            if from_item and to_product and to_product["name"] != from_item["name"]:
                try:
                    fresh = crud.get_product_by_name(business_id, to_product["name"])
                    if fresh:
                        to_product = fresh
                except Exception as exc:
                    log.warning("substitution: stock refresh failed: %s", exc)
                qty = from_item["qty"]
                available = _resolve_stock(to_product, _is_service_biz)
                if available is not None and qty > available:
                    return (
                        f"😔 *{to_product['name']}* only has {available} unit(s) available "
                        f"(you need {qty})."
                    )
                cart.remove(from_item)
                found = False
                for item in cart:
                    if item["name"] == to_product["name"]:
                        item["qty"] += qty
                        found = True
                        break
                if not found:
                    cart.append({"name": to_product["name"], "qty": qty, "price": float(to_product["price"])})
                _save_cart(phone, business_id, cart)
                log.info("substitution  from=%r  to=%r  qty=%d  phone=%s",
                          from_item["name"], to_product["name"], qty, phone)
                return (
                    f"👍 Swapped *{from_item['name']}* for *{to_product['name']}*.\n\n"
                    f"{_format_cart(cart, _currency_sym)}"
                )

    # ══════════════════════════════════════════════════════════════════════════
    # P6.8 — RECOMMENDATION QUERY ("what do you recommend?", "anything under $10?")
    # Only ever surfaces real products already returned by crud.get_products()
    # for this business, filtered/sorted in Python — never invents a product,
    # price, or stock status. Remembers what it showed (session.last_shown_
    # products) so a follow-up like "the cheaper one" (P6.5 above) can resolve.
    # ══════════════════════════════════════════════════════════════════════════
    try:
        from services.nl_commerce import (
            is_recommendation_query, extract_price_ceiling, filter_recommended_products,
        )
        if is_recommendation_query(text):
            max_price = extract_price_ceiling(text)
            picks = filter_recommended_products(
                products, max_price=max_price, is_service_business=_is_service_biz,
            )
            if not picks:
                if max_price is not None:
                    return (
                        f"😔 I don't have anything under {_currency_sym}{max_price:.0f} right now.\n\n"
                        "Type *menu* to see everything we have."
                    )
                return "I'm not sure what to suggest right now 😊 — type *menu* to see everything we have."

            _existing_session = _get_session(phone, business_id)
            _existing_session["last_shown_products"] = [
                {"name": p["name"], "price": float(p["price"]), "id": p.get("id")} for p in picks
            ]
            _write_state_data(phone, business_id, {"session": _existing_session})

            price_note = f" under {_currency_sym}{max_price:.0f}" if max_price is not None else ""
            lines = [f"• *{p['name']}* — {_money(float(p['price']), symbol=_currency_sym)}" for p in picks]
            return (
                f"Here's what I'd recommend{price_note} 😊\n\n" + "\n".join(lines) +
                f"\n\n_Just tell me which one, e.g. \"{picks[0]['name']}\" or \"the cheaper one\"._"
            )
    except Exception as exc:
        log.debug("recommendation-query check failed (ignored): %s", exc)

    # ══════════════════════════════════════════════════════════════════════════
    # P6.9 — SALES CONVERSATION (Phase 8)
    # Helps customers without being pushy. Never invents a discount, never
    # pressures, never claims false scarcity, never manipulates — every product
    # surfaced here is a real one already returned by crud.get_products(), and
    # every price is its real stored price. Three moments handled:
    #   1. Price objection      ("that's too expensive")   -> real cheaper picks
    #   2. Complement question  ("what goes well with this?") -> real cross-sell
    #      (reuses services/sales_ai_service.py's existing scoring engine)
    #   3. Gift/occasion framing ("I'm buying a birthday gift") -> ask budget,
    #      then real picks within it (a soft session flag, not a hard state,
    #      so it never interferes with any other in-progress flow)
    # ══════════════════════════════════════════════════════════════════════════
    try:
        from services.sales_conversation import (
            is_price_objection, pick_cheaper_alternatives,
            is_complement_query, is_gift_occasion_statement, extract_budget_amount,
        )

        _p69_session = _get_session(phone, business_id) or {}

        # ── P6.9a: awaiting a reply to "What's your budget?" ────────────────
        if _p69_session.get("awaiting_gift_budget"):
            _budget = extract_budget_amount(text)
            _p69_session["awaiting_gift_budget"] = False
            if _budget is not None:
                picks = filter_recommended_products(
                    products, max_price=_budget, is_service_business=_is_service_biz,
                )
                if not picks:
                    _write_state_data(phone, business_id, {"session": _p69_session})
                    return (
                        f"😔 I don't have anything within {_currency_sym}{_budget:.0f} right now.\n\n"
                        "Type *menu* to see everything we have."
                    )
                _p69_session["last_shown_products"] = [
                    {"name": p["name"], "price": float(p["price"]), "id": p.get("id")} for p in picks
                ]
                _write_state_data(phone, business_id, {"session": _p69_session})
                lines = [f"• *{p['name']}* — {_money(float(p['price']), symbol=_currency_sym)}" for p in picks]
                return (
                    f"Great, here's what fits a {_currency_sym}{_budget:.0f} budget 😊\n\n" +
                    "\n".join(lines) +
                    f"\n\n_Just tell me which one, e.g. \"{picks[0]['name']}\"._"
                )
            # Couldn't read a number from the reply — don't get stuck asking
            # forever; clear the flag and let the rest of the pipeline handle
            # whatever they actually said.
            _write_state_data(phone, business_id, {"session": _p69_session})

        # ── P6.9b: price objection ("that's too expensive") ─────────────────
        if is_price_objection(text):
            _anchor = None
            if cart:
                try:
                    _anchor = float(cart[-1].get("price") or 0) or None
                except (TypeError, ValueError):
                    _anchor = None
            elif len(_p69_session.get("last_shown_products") or []) == 1:
                try:
                    _anchor = float(_p69_session["last_shown_products"][0].get("price") or 0) or None
                except (TypeError, ValueError):
                    _anchor = None

            cheaper = pick_cheaper_alternatives(
                products, anchor_price=_anchor, is_service_business=_is_service_biz,
            )
            if not cheaper:
                return (
                    "I understand 😊 Unfortunately I don't have a more affordable option "
                    "right now.\n\nType *menu* to see everything we have."
                )
            _p69_session["last_shown_products"] = [
                {"name": p["name"], "price": float(p["price"]), "id": p.get("id")} for p in cheaper
            ]
            _write_state_data(phone, business_id, {"session": _p69_session})
            lines = [f"• *{p['name']}* — {_money(float(p['price']), symbol=_currency_sym)}" for p in cheaper]
            return (
                "I understand 😊 I can show you some more affordable options.\n\n" +
                "\n".join(lines) +
                f"\n\n_Just tell me which one, e.g. \"{cheaper[0]['name']}\"._"
            )

        # ── P6.9c: complement query ("what goes well with this?") ───────────
        if is_complement_query(text):
            _anchor_product = None
            if cart:
                _anchor_product = cart[-1]
            elif len(_p69_session.get("last_shown_products") or []) == 1:
                _anchor_product = _p69_session["last_shown_products"][0]

            if not _anchor_product:
                return (
                    "Happy to suggest a pairing 😊 — which item did you mean? "
                    "You can name it or add it to your cart first."
                )

            try:
                _get_sugg, _, _get_upsell, _fmt = _sales_ai()
            except Exception:
                _get_sugg = _get_upsell = _fmt = None

            if _get_sugg:
                mem = _get_memory(phone, business_id)
                suggestions = _get_sugg(_anchor_product, cart, products, mem)
                upsell = _get_upsell(_anchor_product, products, cart) if _get_upsell else None
                sugg_text = _fmt(suggestions, upsell=upsell, style="detailed") if _fmt else ""
                if sugg_text:
                    return sugg_text
            return (
                f"I don't have a specific pairing for *{_anchor_product.get('name')}* right now 😊 "
                "— type *menu* to see everything we have."
            )

        # ── P6.9d: gift/occasion framing ("I'm buying a birthday gift") ─────
        if is_gift_occasion_statement(text):
            _p69_session["awaiting_gift_budget"] = True
            _write_state_data(phone, business_id, {"session": _p69_session})
            return "That's lovely 🎁 What's your budget, so I can show you the best options?"

    except Exception as exc:
        log.debug("sales-conversation check failed (ignored): %s", exc)

    # ══════════════════════════════════════════════════════════════════════════
    # P6.95 — IMAGE UNDERSTANDING (Phase 13)
    # ══════════════════════════════════════════════════════════════════════════
    # Only reachable here because every state-specific block above —
    # including P1's awaiting_proof and P2's awaiting_payment, which
    # already have their OWN, unrelated image handling for payment
    # screenshots — has already had first refusal and didn't match. An
    # image reaching this point was sent during ordinary browsing, not as
    # part of an existing image-handling flow, so this can never hijack
    # the payment-proof feature.
    #
    # image_analysis is already fully resolved by the webhook (see
    # routes/webhook_routes.py) — this block does no I/O and calls no LLM
    # itself. It never touches price/stock/order data: the vision model
    # only ever produced a short description + one of three fixed intent
    # labels; the ACTUAL catalogue lookup below goes through the exact
    # same deterministic _find_product() every typed order already uses,
    # and a match is only ever shown, never auto-added to cart (adding
    # still requires the customer's own explicit follow-up message,
    # through the ordinary P7 flow below) — the absolute safety rule
    # (LLM never directly performs a business action) holds here exactly
    # as it does for every other AI call site in this project. A
    # "damaged/return" reading only ever reaches the existing Phase 9
    # human-handoff machinery, never a database write of its own.
    if message_has_image and image_analysis:
        try:
            _p13_intent      = image_analysis.get("intent")
            _p13_description = (image_analysis.get("description") or "").strip()
            _p13_certain     = bool(image_analysis.get("certain"))

            if _p13_intent == "damaged_or_return":
                _p13_issue = (
                    "Customer sent a photo suggesting a damaged, defective, "
                    "or incorrect item."
                )
                _p13_ai_summary = (
                    f"Vision analysis of the customer's photo: {_p13_description or 'no description available'}. "
                    "Note: the photo itself was not saved/attached — WaziBot does not yet "
                    "store customer-sent images; only this description was recorded."
                )
                return _trigger_smart_handoff(
                    phone, business_id, business_name, text,
                    trigger_reason="Damaged/return photo",
                    issue=_p13_issue,
                    ai_summary=_p13_ai_summary,
                    currency_sym=_currency_sym,
                )

            if _p13_intent == "product_lookup" and _p13_certain and _p13_description:
                _p13_match = _find_product(_p13_description, products)
                if _p13_match:
                    _p13_available = _resolve_stock(_p13_match, _is_service_biz)
                    _p13_stock_note = (
                        " (currently out of stock)" if _p13_available == 0 else ""
                    )
                    return (
                        f"📸 Based on your photo, this looks similar to "
                        f"*{_p13_match['name']}* — {_money(float(_p13_match['price']), symbol=_currency_sym)}"
                        f"{_p13_stock_note}.\n\n"
                        f"_Type the item name to add it to your cart, or *menu* to see more._"
                    )
                return (
                    "📸 I looked through our catalogue but couldn't find a close match "
                    "to your photo 😊\n\n"
                    "_Type *menu* to browse what we have, or describe the item and I'll help you find it._"
                )

            # "unclear", or product_lookup without enough certainty — never
            # claim visual certainty the model itself didn't have.
            return (
                "📸 I can see your photo, but I'm not fully sure what you'd like help with.\n\n"
                "Are you looking for something similar to buy, or is there an issue with "
                "an item you already received? You can also type *agent* to talk to our team."
            )
        except Exception as exc:
            log.debug("image-understanding reply failed (%s) — falling through", exc)

    # ══════════════════════════════════════════════════════════════════════════
    # P6.96 — PRODUCT PRICE / AVAILABILITY QUESTION (Phase 15)
    # ══════════════════════════════════════════════════════════════════════════
    # GAP FOUND during the Phase 15 quality audit: _intent() (services/_ai_
    # intent.py) has no separate bucket for a plain question — anything that
    # isn't checkout/remove/cart/browse/help falls through to "order", so a
    # customer asking "how much is the chicken?" or "do you have beef?" was
    # reaching P7 below and being silently ADDED TO THE CART — a real
    # business action the customer never asked for, from a message that was
    # only ever a question. That's a direct violation of "only take actions
    # the customer actually asked for", so it's fixed here rather than left
    # as a documented gap.
    #
    # Reuses services/intent_engine.py's own already-written phrase lists
    # (built for exactly this distinction, previously wired only into the
    # separate lazy analytics classifier — see conversation_analytics.py —
    # never into the live reply path) so this is additive, not a new
    # detector: same phrases, same deterministic _find_product() every
    # other flow here already uses, same real product fields. Never touches
    # cart or state, so it can only ever prevent an unwanted action, never
    # cause a regression in the actual ordering flow below it — a message
    # that also contains a real order intent (a quantity, "add", "I want")
    # never reaches here because those phrasings don't match the question
    # phrase lists.
    if intent == "order":
        # ── P6.96a: defer to the existing P11.5 business-info Q&A when it
        # already has a real answer ──────────────────────────────────────
        # GAP FOUND: the same mis-classification affects ANY business-info
        # question, not just price/availability — "can I pay by card?" was
        # observed being silently fuzzy-matched to "Fries" and added to the
        # cart, because _intent() also has no bucket for a payment/hours/
        # location/etc. question and P11.5 (business_knowledge.py) only
        # ever runs AFTER P7 below. Reusing detect_business_info_category()
        # /build_business_info_answer() here — the exact same pure,
        # DB-only, never-a-guess functions P11.5 already calls — means a
        # question this business HAS real data for is answered immediately
        # and never risks being read as an order. When there's no real data
        # for the category, nothing is returned here and the message falls
        # through exactly as it always did, all the way to P11.5's own
        # "not sure yet" honest fallback further down — so this can only
        # ever prevent an unwanted cart action, never change what a
        # genuinely unanswerable question gets back.
        try:
            from services.business_knowledge import (
                detect_business_info_category as _p696_detect_cat,
                build_business_info_answer as _p696_build_answer,
            )
            _p696_category = _p696_detect_cat(text)
            if _p696_category:
                try:
                    _p696_biz_record = crud.get_business_by_id(business_id) or {}
                except Exception as exc:
                    log.warning("P6.96a: get_business_by_id failed: %s", exc)
                    _p696_biz_record = {}
                _p696_answer = _p696_build_answer(
                    _p696_category, _p696_biz_record, business_name, _currency_sym,
                )
                if _p696_answer:
                    return _p696_answer
        except Exception as exc:
            log.debug("P6.96a business-info pre-check failed (%s) — falling through", exc)

        try:
            from services.intent_engine import _PRICE_PHRASES, _AVAILABILITY_PHRASES
            _pq_t = text.lower().strip()
            _pq_is_price = any(p in _pq_t for p in _PRICE_PHRASES)
            _pq_is_avail = (not _pq_is_price) and any(p in _pq_t for p in _AVAILABILITY_PHRASES)
            if _pq_is_price or _pq_is_avail:
                _pq_stripped = _pq_t
                for _p in (_PRICE_PHRASES if _pq_is_price else _AVAILABILITY_PHRASES):
                    _pq_stripped = _pq_stripped.replace(_p, " ")
                _pq_stripped = _pq_stripped.strip(" ?!.") or _pq_t
                _pq_match = _find_product(_pq_stripped, products)
                if _pq_match:
                    _pq_available = _resolve_stock(_pq_match, _is_service_biz)
                    if _pq_is_price:
                        _pq_stock_note = " — currently out of stock" if _pq_available == 0 else ""
                        _pq_d = (_pq_match.get("description") or "").strip()
                        _pq_desc = f"\n_{_pq_d[:200]}_" if _pq_d else ""
                        return (
                            f"💰 *{_pq_match['name']}* is {_money(float(_pq_match['price']), symbol=_currency_sym)}"
                            f"{_pq_stock_note}.{_pq_desc}\n\n"
                            f"_Type the item name to add it to your cart._"
                        )
                    if _pq_available == 0:
                        return (
                            f"😔 *{_pq_match['name']}* is currently out of stock.\n\n"
                            f"_Type *menu* to see what's available right now._"
                        )
                    return (
                        f"✅ Yes, we have *{_pq_match['name']}* — "
                        f"{_money(float(_pq_match['price']), symbol=_currency_sym)}.\n\n"
                        f"_Type the item name to add it to your cart._"
                    )
                # No product matched this question — do NOT claim "not
                # found" and stop here: the phrase might not be about a
                # product at all ("how much is delivery?" also matches
                # _PRICE_PHRASES), so let the message fall through to the
                # rest of the pipeline (P11.5's business Q&A, P12's
                # fallback, etc.) exactly as it would have before this
                # block existed. Only a REAL match short-circuits here.
        except Exception as exc:
            log.debug("P6.96 product price/availability question check failed (%s) — falling through", exc)

    # ══════════════════════════════════════════════════════════════════════════
    # P6.97 — EXPLICIT PRODUCT SEARCH ("search salmon", "find the omelette", "looking for beef")  (Phase 8, #8)
    # Searches the WHOLE product list (not just the page on screen), says plainly when an item is sold out or low,
    # and mentions it when the item is already in the customer's cart. Never changes the cart.
    # ══════════════════════════════════════════════════════════════════════════
    if intent == "order":
        try:
            _sq = re.match(r"^\s*(?:search|find|look\s*for|looking\s+for)\s+(?:for\s+)?(?:an?\s+|the\s+|some\s+)?(.+?)\s*[?!.]*$",
                           text or "", re.IGNORECASE)
            if _sq and len(_sq.group(1)) <= 60:
                _sq_match = _find_product(_sq.group(1), products)
                if not _sq_match:
                    return (f"🔍 I couldn't find *{_sq.group(1)[:40]}*.\n\n"
                            f"_Type *menu* to see everything we offer._")
                _sq_stock = _resolve_stock(_sq_match, _is_service_biz)
                _sq_price = _money(float(_sq_match.get("price") or 0), symbol=_currency_sym)
                _sq_in_cart = sum(int(i.get("qty", 1) or 1) for i in (cart or [])
                                  if str(i.get("name", "")).lower() == str(_sq_match.get("name", "")).lower())
                _sq_cart = f"\n🛒 You already have {_sq_in_cart} in your cart." if _sq_in_cart else ""
                if _sq_stock is not None and _sq_stock == 0:
                    return (f"🔍 *{_sq_match['name']}* — {_sq_price}\n❌ Sold out right now.{_sq_cart}\n\n"
                            f"_Type *menu* to see what's available._")
                _sq_note = f"\n⚠️ Only {_sq_stock} left." if (_sq_stock is not None and _sq_stock <= 5) else "\n✅ Available."
                return (f"🔍 *{_sq_match['name']}* — {_sq_price}{_sq_note}{_sq_cart}\n\n"
                        f"_Type the item name to add it to your cart._")
        except Exception as exc:
            log.debug("P6.97 product search failed (%s) — falling through", exc)

    # ══════════════════════════════════════════════════════════════════════════
    # P7 — ADD TO CART (order parser → multi-item → single item)
    # ══════════════════════════════════════════════════════════════════════════
    if intent == "order":

        # ── P7a: Smart Order Parser ───────────────────────────────────────────
        _text_words   = text.split()
        _has_connector = any(
            w.lower() in {"and", "ne", "na", "&", "+", ",", "futi", "zvakare"}
            for w in _text_words
        )
        _has_quantity = bool(re.search(
            r"\b[2-9]\d*\b|\b(?:two|three|four|five|six|seven|eight|nine|ten)\b",
            text, re.IGNORECASE,
        ))

        if (len(_text_words) >= 4 or
                (_has_connector and _has_quantity) or
                (len(_text_words) >= 2 and _has_connector)):
            try:
                _parse_fn, _preview_fn = _order_parser()
                _parsed = _parse_fn(text, products, existing_cart=cart)

                if _parsed.is_confident and len(_parsed.items) >= 2:
                    preview_msg = _preview_fn(_parsed, business_name)
                    if preview_msg:
                        _set_order_preview_state(phone, business_id, _parsed.cart_lines())
                        log.info("order_parser: showing preview  items=%d  conf=%.2f  phone=%s",
                                 len(_parsed.items), _parsed.confidence, phone)
                        return preview_msg
            except Exception as exc:
                log.warning("order_parser invocation failed (%s) — using existing path", exc)

        # ── P7b: Multi-item check ─────────────────────────────────────────────
        multi = _parse_multi_items(text, products)
        if multi:
            added_names = []
            blocked     = []
            for product, qty in multi:
                try:
                    fresh = crud.get_product_by_name(business_id, product["name"])
                    if fresh:
                        product = fresh
                except Exception as _swallowed_exc:
                    from core.safelog import swallow as _swallow; _swallow(__name__, _swallowed_exc)

                product_name = product["name"]
                # Service businesses don't track stock — a fresh DB re-fetch
                # above can return a stale stock=0 from before the business
                # switched to Services mode, which would otherwise block
                # every booking. Treat stock as unlimited for services,
                # regardless of what's actually stored.
                available    = _resolve_stock(product, _is_service_biz)
                in_cart      = next((i["qty"] for i in cart if i["name"] == product_name), 0)

                if available is not None and in_cart + qty > available:
                    blocked.append(
                        f"*{product_name}* (out of stock)" if available == 0
                        else f"*{product_name}* (only {available} left)"
                    )
                    continue

                found = False
                for item in cart:
                    if item["name"] == product_name:
                        item["qty"] += qty
                        found = True
                        break
                if not found:
                    cart.append({"name": product_name, "qty": qty, "price": float(product["price"])})
                added_names.append(f"*{product_name}*" + (f" ×{qty}" if qty > 1 else ""))

            if added_names:
                _save_cart(phone, business_id, cart)
                log.info("multi-add  items=%s  phone=%s", added_names, phone)
                blocked_note = f"\n\n⚠️ Could not add: {', '.join(blocked)}" if blocked else ""
                _cta_verb2 = "book" if _is_service_biz else "order"
                return (
                    f"👍 Added {', '.join(added_names)}.\n\n"
                    f"{_format_cart(cart, _currency_sym, _is_service_biz)}"
                    f"{blocked_note}"
                    f"\n\n_Type *checkout* when you're ready to {_cta_verb2}._"
                )

        # ── P7c: Single item ──────────────────────────────────────────────────
        product, qty = _fuzzy().extract_product_and_quantity(text, products)

        if product is None:
            product = _find_product(text, products)
            if product:
                qty = _qty(text)

        if product:
            try:
                fresh = crud.get_product_by_name(business_id, product["name"])
                if fresh:
                    product = fresh
            except Exception as exc:
                log.warning("stock refresh failed: %s", exc)

            product_name = product["name"]
            # Same fix as the multi-item path above — a fresh DB re-fetch
            # can return stale stock data for a service business, which
            # would otherwise block bookings entirely.
            available    = _resolve_stock(product, _is_service_biz)
            if available is not None:
                in_cart = next((i["qty"] for i in cart if i["name"] == product_name), 0)
                if in_cart + qty > available:
                    if available == 0:
                        return (
                            f"😔 *{product_name}* is currently out of stock.\n\n"
                            "Type *menu* to see what's available."
                        )
                    return (
                        f"⚠️ Only *{available}* unit(s) of *{product_name}* available "
                        f"(you already have {in_cart} in your cart)."
                    )

            found = False
            for item in cart:
                if item["name"] == product_name:
                    item["qty"] += qty
                    found = True
                    break
            if not found:
                cart.append({"name": product_name, "qty": qty, "price": float(product["price"])})

            _save_cart(phone, business_id, cart)
            log.info("added  %s ×%d  phone=%s", product_name, qty, phone)

            qty_label = f" ×{qty}" if qty > 1 else ""
            _deterministic_confirmation = f"👍 Nice choice! Added *{product_name}*{qty_label} to your cart."

            # Phase 10 — AI-Generated Response Layer. Only the single
            # confirmation SENTENCE is ever handed to an LLM to rephrase —
            # never the cart listing below it, which stays 100% deterministic
            # (it's a direct, verified readout of `cart`, the source of
            # truth). Off by default (AI_RESPONSE_LLM_ENABLED); when off, or
            # on any error, this returns _deterministic_confirmation
            # completely unchanged — see services/llm_response.py.
            confirmation_line = _deterministic_confirmation
            try:
                from services.llm_response import generate_natural_reply, get_last_reply_meta, is_enabled as _llm_is_enabled
                from services.translation_layer import get_customer_language
                from services.language_commands import _LANGUAGE_LABELS
                from services import ai_usage_tracker as _cost

                # Phase 12 — AI Cost Optimization. This confirmation-rephrase
                # is inherently the "cheap" tier (a short, low-stakes
                # rephrase of an already-fully-decided deterministic
                # message, using the same cheap default model Phase 10
                # always used) — no per-message classify_route() needed for
                # a call site whose nature is already fixed. Skip the LLM
                # entirely, with zero DB round-trips, whenever the feature
                # is off (unchanged Phase 10 behavior/cost), and otherwise
                # check the per-business + per-customer safeguards BEFORE
                # ever attempting a call, so a single abusive customer or a
                # business past its plan's daily cap can't generate cost.
                if _llm_is_enabled():
                    _p12_session = _get_session(phone, business_id) or {}
                    _p12_allowed, _p12_reason = _cost.should_call_llm(business_id, _p12_session)
                else:
                    _p12_allowed, _p12_reason = False, "disabled"

                if _p12_allowed:
                    _lang_code  = get_customer_language(phone, business_id)
                    _lang_label = _LANGUAGE_LABELS.get(_lang_code, "English")
                    confirmation_line = generate_natural_reply(
                        facts={
                            "product":  product_name,
                            "price":    float(product["price"]),
                            "quantity": qty,
                            "stock":    available,
                            "action":   f"Added {qty} to cart",
                        },
                        fallback_text=_deterministic_confirmation,
                        customer_language=_lang_label,
                    )
                    _p12_meta = get_last_reply_meta()
                    if _p12_meta.get("status") == "ok":
                        _cost.record_customer_llm_call(_p12_session)
                        _write_state_data(phone, business_id, {"session": _p12_session})
                    _cost.record_llm_usage(
                        business_id=business_id, phone=phone,
                        conversation_id=_cost.make_conversation_id(business_id, phone),
                        intent="add_to_cart", tier="cheap",
                        provider=_p12_meta.get("provider", ""), model=_p12_meta.get("model", ""),
                        prompt_tokens=_p12_meta.get("prompt_tokens", 0),
                        completion_tokens=_p12_meta.get("completion_tokens", 0),
                        latency_ms=_p12_meta.get("latency_ms", 0),
                        status=_p12_meta.get("status", "unknown"),
                    )
                else:
                    log.debug("llm_response skipped — %s", _p12_reason)
            except Exception as exc:
                log.debug("llm_response skipped (%s) — using deterministic confirmation", exc)
                confirmation_line = _deterministic_confirmation

            msg = f"{confirmation_line}\n\n{_format_cart(cart, _currency_sym)}"

            try:
                _get_sugg, _, _get_upsell, _fmt = _sales_ai()
                if _get_sugg:
                    mem         = _get_memory(phone, business_id)
                    suggestions = _get_sugg(product, cart, products, mem)
                    upsell      = _get_upsell(product, products, cart)
                    sugg_text   = _fmt(suggestions, upsell=upsell, style="compact")
                    if sugg_text:
                        msg += "\n\n" + sugg_text
                else:
                    recs = _recommend(phone, business_id, products, exclude=product_name)
                    if recs:
                        msg += "\n\n💡 You might also like " + " or ".join(
                            f"*{r['name']}*" for r in recs) + "."
            except Exception as _exc:
                log.debug("sales_ai skipped (%s) — using _recommend fallback", _exc)
                recs = _recommend(phone, business_id, products, exclude=product_name)
                if recs:
                    msg += "\n\n💡 You might also like " + " or ".join(
                        f"*{r['name']}*" for r in recs) + "."

            _cta_verb3 = "book" if _is_service_biz else "order"
            msg += f"\n\n_Type *checkout* when you're ready to {_cta_verb3}._"
            return msg

    # ══════════════════════════════════════════════════════════════════════════
    # P8 — CART VIEW
    # ══════════════════════════════════════════════════════════════════════════
    if intent == "cart":
        reply = _format_cart(cart, _currency_sym)
        if cart:
            reply += "\n\n_Ready? Type *checkout* to place your order._"
        return reply

    # ══════════════════════════════════════════════════════════════════════════
    # P8.5 — SHOW PRODUCT IMAGE (Phases 3-6, 8)
    # "show me flowers", "picture of roses", "what do cakes look like"
    # Phase 8: graceful fallback — never blocks ordering or menu
    # ══════════════════════════════════════════════════════════════════════════
    if _is_show_image_request(text):
        target = _extract_show_target(text)
        if target and products:
            # _find_product already imported at module level — no inner import needed
            matched = _find_product(target, products)
            if matched:
                try:
                    from services.whatsapp_catalog import (
                        send_product_image, build_product_card_text,
                    )
                    # Use env-var credentials as fallback when biz_config not yet updated
                    result = send_product_image(_phone_number_id, _wa_token, phone, matched, _currency_sym)
                    if result.get("fallback"):
                        return result.get("text") or build_product_card_text(matched, _currency_sym)
                    # Image sent directly via API — return short follow-up text
                    name = matched.get("name", target)
                    return (
                        f"*{name}* — {_money(float(matched.get('price', 0)), symbol=_currency_sym)}\n\n"
                        f"Type *{name.lower()}* to add to cart. 🛒"
                    )
                except Exception as _exc:
                    import logging as _lg
                    _lg.getLogger("wazibot").warning("show_image error: %s", _exc)
                    # Fall through to normal menu handling
            else:
                pass  # Product not found — fall through

    # ══════════════════════════════════════════════════════════════════════════
    # P9.5 — VISUAL CATALOG / GALLERY (Phases 4-6, 9)
    # "catalog", "gallery", "show products", "show flowers", "more"
    # Phase 9: batched (CATALOG_BATCH_SIZE products per call)
    # Phase 10: always uses business_id — no cross-tenant leakage
    # ══════════════════════════════════════════════════════════════════════════
    _cat_filter = _extract_show_category(text)
    if _is_catalog_request(text) or _is_more_products_request(text) or _cat_filter:
        if not products:
            return f"📦 No products available yet. Check back soon! 🙏"

        from services.whatsapp_catalog import (
            send_catalog, send_product_gallery,
            has_product_images, build_text_catalog,
        )

        # Pagination: read page from session state
        session      = _get_session(phone, business_id)
        catalog_page = int((session or {}).get("catalog_page", 0))
        if not (_is_more_products_request(text)):
            catalog_page = 0  # fresh request resets page

        if _cat_filter:
            result = send_product_gallery(
                _phone_number_id, _wa_token, phone,
                products, _cat_filter, _currency_sym,
            )
        else:
            result = send_catalog(
                _phone_number_id, _wa_token, phone,
                products, _currency_sym, page=catalog_page,
            )

        # Persist next page in session
        if result.get("has_more"):
            _write_state_data(phone, business_id, {
                "state": current_state,
                "session": {**(session or {}), "catalog_page": result.get("next_page", 0)},
            })
        else:
            # Reset pagination
            _write_state_data(phone, business_id, {
                "state": current_state,
                "session": {**(session or {}), "catalog_page": 0},
            })

        fallback_text = result.get("fallback_text")
        if fallback_text:
            return fallback_text
        if result.get("nav_included"):
            return ""        # the single navigation line is the caption of the last card (keeps it in order)
        # Images were sent directly via API — return a short guide text
        section = _cat_filter.title() if _cat_filter else business_name
        more_hint = "\n_Type *more* to see more products._" if result.get("has_more") else ""
        return (
            f"🛍️ *{section}*\n\n"
            f"_Type a product name to add to cart._"
            f"{more_hint}"
        )

    # ══════════════════════════════════════════════════════════════════════════
    # P9 — BROWSE MENU
    # ══════════════════════════════════════════════════════════════════════════
    if intent == "browse":
        if not products:
            return f"📋 *{business_name}*\n\nNo items available yet. Check back soon! 🙏"

        # ── Personalised greeting ────────────────────────────────────────────
        mem         = _get_memory(phone, business_id)
        order_count = int(mem.get("order_count", 0) or 0)
        cust_name   = (mem.get("customer_name") or "").strip()
        greeting    = ""
        if order_count >= 2 and cust_name:
            greeting = f"👋 Welcome back, *{cust_name}*! Great to see you again.\n\n"
        elif order_count >= 2:
            greeting = f"👋 Welcome back! You've ordered *{order_count} times* from us. 🙏\n\n"
        # A menu request is about the menu: greet only at the start of a visit (first message, or after a long gap).
        if greeting:
            _sess_g = _get_session(phone, business_id) or {}
            _now_g = time.time()
            if _now_g - float(_sess_g.get("last_greeted_at", 0) or 0) < _GREET_EVERY_SECONDS:
                greeting = ""
            else:
                try:
                    _write_state_data(phone, business_id, {"state": current_state,
                                                           "session": {**_sess_g, "last_greeted_at": _now_g}})
                except Exception as _gexc:
                    log.debug("greeting marker not saved: %s", type(_gexc).__name__)

        # ── Visual menu: send images when products have image_url ────────────
        try:
            from services.whatsapp_catalog import has_product_images, send_catalog, send_text_message
            if has_product_images(products) and _phone_number_id and _wa_token:
                if greeting:
                    try:
                        send_text_message(_phone_number_id, _wa_token, phone, greeting.strip())
                    except Exception as _swallowed_exc:
                        from core.safelog import swallow as _swallow; _swallow(__name__, _swallowed_exc)
                result = send_catalog(_phone_number_id, _wa_token, phone, products, _currency_sym, page=0)
                fallback = result.get("fallback_text")
                if not fallback:
                    # Remember that page 1 was shown so the next "more" shows page 2 (it used to repeat page 1).
                    try:
                        _sess_b = _get_session(phone, business_id) or {}
                        _write_state_data(phone, business_id, {
                            "state": current_state,
                            "session": {**_sess_b, "catalog_page": result.get("next_page", 0) if result.get("has_more") else 0}})
                    except Exception as _pexc:
                        log.debug("catalog page not saved: %s", type(_pexc).__name__)
                    if result.get("nav_included"):
                        return ""    # navigation is the caption of the last card
                    hint = products[0]["name"] if products else "an item"
                    more = "\n_Type *more* to see more._" if result.get("has_more") else ""
                    return (
                        f"_Type a product name to add to cart — e.g. *{hint}*_{more}"
                    )
                # Image sending failed — fall through to text menu
        except Exception as _vis_exc:
            import logging as _vl
            _vl.getLogger("wazibot").debug("visual menu error (non-fatal): %s", _vis_exc)

        # ── Text menu (no images, or image send failed) ──────────────────────
        lines = []
        for i, p in enumerate(products):
            note = "  ♾️ _always available_" if _is_service_biz else ""
            s = _resolve_stock(p, _is_service_biz)
            if s is not None and s == 0:
                note = "  ❌ _sold out_"
            elif s is not None and s <= 5:
                note = f"  ⚠️ _only {s} left_"
            _d = (p.get("description") or "").strip()
            _dl = f"\n      _{_d[:80]}{'…' if len(_d) > 80 else ''}_" if _d else ""
            lines.append(f"  {i+1}. *{p['name']}* — {_money(float(p['price']), symbol=_currency_sym)}{note}{_dl}")

        recs     = _recommend(phone, business_id, products)
        rec_text = ""
        if recs:
            rec_text = "\n\n⭐ *You usually order:*\n" + "\n".join(
                f"  • {r['name']}" for r in recs)

        header       = _menu_header or f"📋 *{business_name} Menu*"
        hint_product = products[0]["name"] if products else "an item"
        add_hint     = f"_Type a name to add it — e.g. *{hint_product}* or *2 {hint_product}*_"
        return (
            f"{greeting}"
            f"{header}\n\n"
            + "\n".join(lines)
            + rec_text
            + f"\n\n{add_hint}"
        )

    # ══════════════════════════════════════════════════════════════════════════
    # P10 — ORDER REFERENCE LOOKUP
    # ══════════════════════════════════════════════════════════════════════════
    ref_id = _extract_order_id(text)
    if ref_id:
        return _order_status_message(ref_id, phone, business_id, _currency_sym, _biz_flavor)

    # ══════════════════════════════════════════════════════════════════════════
    # P11 — HELP / GREETING
    # ══════════════════════════════════════════════════════════════════════════
    if intent == "help":
        hint        = f"*{products[0]['name']}*" if products else "an item"
        mem         = _get_memory(phone, business_id)
        order_count = int(mem.get("order_count", 0) or 0)
        cust_name   = (mem.get("customer_name") or "").strip()

        # Business flavor (food / retail / service) was already resolved once
        # at the top of generate_reply() from the full category taxonomy —
        # reused here instead of the old narrow keyword list that only
        # recognised a handful of categories and defaulted everything else
        # (including every salon, barber, and most retail types) to "order".
        flavor_copy = _FLAVOR_COPY.get(_biz_flavor, _FLAVOR_COPY["food"])
        action_verb = flavor_copy["action_verb"]

        if order_count >= 5 and cust_name:
            greeting = (
                f"👋 Hey *{cust_name}*! Great to have you back — "
                f"you've ordered *{order_count} times* with us! 🏆\n\n"
            )
        elif order_count >= 2 and cust_name:
            greeting = f"👋 Welcome back, *{cust_name}*! Great to see you again.\n\n"
        elif order_count >= 2:
            greeting = f"👋 Welcome back! Glad to see you again 😊\n\n"
        elif cust_name:
            greeting = f"👋 Hey *{cust_name}*! Welcome to *{business_name}*!\n\n"
        else:
            greeting = f"👋 Hey! Welcome to *{business_name}*!\n\n"

        # Per-business custom welcome overrides the default greeting block
        if _welcome_msg:
            # Replace the auto-generated greeting with the custom one,
            # but still personalise with the customer's name if known.
            custom = _welcome_msg
            if cust_name and "{name}" in custom:
                custom = custom.replace("{name}", cust_name)
            elif cust_name and not any(
                word in custom.lower() for word in [cust_name.lower(), "you", "back"]
            ):
                custom = f"👋 Hey *{cust_name}*! {custom}"
            greeting = custom + "\n\n"

        return (
            f"{greeting}"
            f"Here's how to {action_verb}:\n"
            f"  📋 *menu* — see everything we offer\n"
            f"  🛍️ Type a name — e.g. _{hint}_\n"
            f"  🛒 *cart* — review what you've added\n"
            f"  ✅ *checkout* — place your {action_verb}\n"
            f"  ❌ *remove [item]* — remove from cart\n"
            f"  🔍 *where is my order* — check an order\n"
            f"  🚫 *cancel* — cancel checkout at any time\n"
            f"  🔄 *repeat last order* — reorder quickly\n\n"
            f"{flavor_copy['closing']}"
        )

    # ── Name capture fallback (mid-conversation mentions, e.g. "call me Rudo") ──
    # Pure introductions are handled at P4.3 above.
    detected_name = _extract_name(text)
    if detected_name:
        try:
            _mem = _get_memory(phone, business_id)
            if not _mem.get("customer_name"):
                _mem["customer_name"] = detected_name
                crud.save_user_memory(phone, business_id, _mem)
                log.info("name captured (fallback)  name=%r  phone=%s", detected_name, phone)
        except Exception as _swallowed_exc:
            from core.safelog import swallow as _swallow; _swallow(__name__, _swallowed_exc)

    # ══════════════════════════════════════════════════════════════════════════
    # P10.5 — CONTEXTUAL ACTIVE ORDER QUERIES
    # ══════════════════════════════════════════════════════════════════════════
    if _is_status_query(text):
        active = _get_active_order(phone, business_id)
        if active:
            return _order_status_message(active["id"], phone, business_id, _currency_sym, _biz_flavor)

    t_lower = text.lower().strip()
    if any(w in t_lower for w in ["delivery", "pickup", "collect", "address",
                                    "eta", "when", "how long"]):
        active = _get_active_order(phone, business_id)
        if active:
            fm  = active.get("fulfillment_method", "")
            da  = active.get("delivery_address", "")
            ref = f"ORDER-{active['id']}"
            if "address" in t_lower and fm == "delivery":
                addr_line = f"\n📍 Address: _{da}_" if da else "\n📍 No address saved yet."
                return (
                    f"📦 *{ref}* — Delivery{addr_line}\n\n"
                    f"_Type *{ref.lower()}* for full status._"
                )
            return _order_status_message(active["id"], phone, business_id, _currency_sym, _biz_flavor)

    # ══════════════════════════════════════════════════════════════════════════
    # P11.5 — BUSINESS INFO Q&A (Phase 5: Business Knowledge Layer)
    # Answers factual questions about the business itself (hours, location,
    # delivery fee, payment methods, contact, social, etc.) using ONLY real
    # data from the business's own DB record — never invents a policy, fee,
    # or set of hours. Categories with no real data (delivery areas, return/
    # cancellation policy, booking rules, promotions, FAQs — none of these
    # have a backing column today, confirmed by audit) get the same honest
    # "not sure yet" reply the spec itself prescribes, not a guess.
    # ══════════════════════════════════════════════════════════════════════════
    try:
        from services.business_knowledge import (
            detect_business_info_category, build_business_info_answer,
        )
        _biz_qna_category = detect_business_info_category(text)
        if _biz_qna_category:
            try:
                _biz_record = crud.get_business_by_id(business_id) or {}
            except Exception as exc:
                log.warning("business_knowledge: get_business_by_id failed: %s", exc)
                _biz_record = {}
            _biz_answer = build_business_info_answer(
                _biz_qna_category, _biz_record, business_name, _currency_sym,
            )
            log.info("business_info_query  category=%s  answered=%s  phone=%s",
                      _biz_qna_category, bool(_biz_answer), phone)
            return _biz_answer or (
                "🙏 I'm not sure about that yet. Let me connect you with the team.\n\n"
                "_Type *agent* to talk to someone, or *menu* to keep browsing._"
            )
    except Exception as exc:
        log.debug("business_info_query check failed (ignored): %s", exc)

    # ══════════════════════════════════════════════════════════════════════════
    # P12 — FALLBACK
    # ══════════════════════════════════════════════════════════════════════════
    product = _find_product(text, products)
    if product:
        return _generate_reply_core(
            message=product["name"],
            phone=phone, business_id=business_id,
            business_name=business_name, products=products,
            business_config=business_config,
        )

    active_order = _get_active_order(phone, business_id)

    if cart and active_order:
        ref  = f"ORDER-{active_order['id']}"
        hint = f"e.g. _{products[0]['name']}_" if products else ""
        return (
            f"🤔 I didn't catch that.\n\n"
            f"📦 You have an active order: *{ref}*\n"
            f"{_format_cart(cart, _currency_sym) if cart else ''}\n\n"
            f"  📋 *menu* — browse products {'| 🛍️ ' + hint if hint else ''}\n"
            f"  🛒 *cart* — view your cart\n"
            f"  ✅ *checkout* — place your order\n"
            f"  🔍 *{ref}* — check order status\n"
        )

    if active_order:
        ref = f"ORDER-{active_order['id']}"
        return (
            f"🤔 I'm not sure what you mean — but happy to help!\n\n"
            f"You have an active order *{ref}* — type it to see the status.\n\n"
            f"Or type *menu* to browse and add more items, or *help* for all commands. 😊"
        )

    if cart:
        hint = f"e.g. _{products[0]['name']}_" if products else ""
        return (
            f"🤔 I'm not sure what you mean — but here's where you're at:\n\n"
            f"{_format_cart(cart, _currency_sym)}\n\n"
            f"  ✅ *checkout* — place your order\n"
            f"  📋 *menu* — browse more items {'| 🛍️ ' + hint if hint else ''}\n"
            f"  🗑️ *remove [item]* — remove something\n"
            f"  🆘 *help* — see all commands\n"
        )

    hint = f"e.g. _{products[0]['name']}_" if products else "e.g. _Burger_"
    return (
        f"🤖 Hmm, I'm not sure what you mean by that — but no worries! 😊\n\n"
        f"Here's what I can help with:\n"
        f"  📋 *menu* — browse products\n"
        f"  🛍️ Type a product name — {hint}\n"
        f"  🛒 *cart* — view your cart\n"
        f"  ✅ *checkout* — place your order\n"
        f"  🔍 *where is my order* — check order status\n"
        f"  🔄 *repeat last order* — reorder quickly\n"
        f"  🙋 *agent* — talk to a human\n\n"
        f"_Type *help* anytime to see this list again._"
    )


# ══════════════════════════════════════════════════════════════════════════
# Phase 9 — PUBLIC ENTRY POINT WRAPPER
#
# Adds the two smart-handoff triggers that can only be judged AFTER the
# deterministic engine (_generate_reply_core, above) has tried and failed
# to understand a message:
#   - "complex request"          — a single, structurally complex message
#                                   that still hit the P12 fallback
#   - "repeated misunderstanding" — the P12 fallback hit several times in
#                                   a row
# Every other Phase 9 trigger (explicit request, business rule, sensitive
# issue, booking conflict, serious complaint, payment/refund dispute,
# repeated abuse) is recognisable from the message alone and is handled
# inside _generate_reply_core() itself — see its own docstring / the
# P-2.5, P-2.6, P0.5, and P0.6 blocks.
#
# This wrapper never edits _generate_reply_core()'s huge existing priority
# chain — it only reads the small, fixed set of exact strings its P12
# fallback already returns (unchanged), so it can tell "understood" from
# "not understood" without touching a single line of that logic.
# ══════════════════════════════════════════════════════════════════════════

_PAUSE_NOTICE_SENT: dict = {}     # (phone, business_id) -> last time the "replies paused" text was sent
_PAUSE_NOTICE_TTL = 1800          # at most one notice per customer per 30 minutes

# Lifecycle restriction (BILLING_RESTRICT_LAPSED_SUBSCRIPTIONS, default off). States in which an
# order or booking ALREADY EXISTS: the conversation is allowed to finish, so no transaction is left
# half-done. Every other state (cart, confirm, checkout, new-booking) has written nothing yet.
_IN_FLIGHT_STATES = frozenset({
    "awaiting_payment", "awaiting_proof", "awaiting_fulfillment", "awaiting_address",
    "awaiting_cancel_confirm", "awaiting_reminder_response", "survey",
    "reschedule_awaiting_date", "reschedule_awaiting_time", "reschedule_confirm",
})
_LAPSE_NOTICE_SENT: dict = {}     # (phone, business_id) -> last time the neutral text was sent


def _lifecycle_pause_reply(text: str, phone: str, business_id: int):
    """None = carry on normally. Otherwise the reply to send ('' = stay silent; the inbound
    message has already been stored by the caller). Only ever runs in response to a message."""
    try:
        from core import plan_guard as _pg
        if not _pg.automation_restricted(business_id):
            return None
        from services._ai_state import is_in_human_handoff as _in_ho
        if _in_ho(phone, business_id) is not False:
            return ""
        state = _get_state(phone, business_id)
        if state in _IN_FLIGHT_STATES:
            return None
        if "cancel" in (text or "").lower():       # managing an existing order stays possible
            return None
        _now = time.time()
        _k = (phone, business_id)
        if _now - _LAPSE_NOTICE_SENT.get(_k, 0) < _PAUSE_NOTICE_TTL:
            return ""
        if len(_LAPSE_NOTICE_SENT) > 5000:
            _LAPSE_NOTICE_SENT.clear()
        _LAPSE_NOTICE_SENT[_k] = _now
        return _pg.CUSTOMER_PAUSE_MESSAGE
    except Exception as exc:
        log.warning("lifecycle pause check failed (ignored) biz=%s: %s", business_id, type(exc).__name__)
        return None

_P12_FALLBACK_MARKERS = (
    "🤔 I didn't catch that.\n\n",
    "🤔 I'm not sure what you mean — but happy to help!\n\n",
    "🤔 I'm not sure what you mean — but here's where you're at:\n\n",
    "🤖 Hmm, I'm not sure what you mean by that — but no worries! 😊\n\n",
    # P11.5's own "no real data for this category" fallback — functionally
    # the same "AI doesn't have an answer" signal as the P12 markers above.
    "🙏 I'm not sure about that yet. Let me connect you with the team.\n\n",
)

# Consecutive P12 fallbacks before "repeated misunderstanding" escalates.
# 1 (this message) is never enough on its own — that would escalate on
# every single typo — but repeated back-to-back confusion is a genuine
# signal the deterministic engine isn't going to get there on its own.
_MISUNDERSTANDING_HANDOFF_THRESHOLD = 3


def generate_reply(
    message: str,
    phone: str,
    business_id: int,
    business_name: str,
    products: list,
    message_has_image: bool = False,
    message_is_from_agent: bool = False,
    voice_transcript: str | None = None,
    business_config: dict | None = None,
    image_analysis: dict | None = None,
) -> str:
    """
    Public entry point. Runs the full deterministic engine
    (_generate_reply_core) unchanged, then applies the two Phase 9
    handoff triggers described above. See the module-level comment just
    above this function for the full rationale.
    """
    # SuperAdmin 2.0 emergency control — platform-wide AI-reply pause.
    # Single short-circuit at the very top, before any of the existing
    # logic runs, so this can't interact with anything below it. Fails
    # open: any error in is_paused() itself already returns False, so a
    # DB hiccup here means replies keep working, never that they stop.
    try:
        from core.platform_controls import is_paused
        from services.restrictions import feature_blocked
        if is_paused("ai_replies") or feature_blocked(business_id, "ai_replies"):
            # Never talk over a human agent; otherwise tell the customer at most once per
            # 30 minutes instead of on every message.
            if message_is_from_agent:
                return ""
            from services._ai_state import is_in_human_handoff as _in_ho
            if _in_ho(phone, business_id) is not False:       # True (human) or None (unknown)
                return ""
            _now = time.time()
            _k = (phone, business_id)
            if _now - _PAUSE_NOTICE_SENT.get(_k, 0) < _PAUSE_NOTICE_TTL:
                return ""
            if len(_PAUSE_NOTICE_SENT) > 5000:
                _PAUSE_NOTICE_SENT.clear()
            _PAUSE_NOTICE_SENT[_k] = _now
            return "Sorry — our automated replies are temporarily paused. A team member will get back to you shortly."
    except Exception as _swallowed_exc:
        from core.safelog import swallow as _swallow; _swallow(__name__, _swallowed_exc)

    if not message_is_from_agent:
        _lapse_reply = _lifecycle_pause_reply(voice_transcript or message or "", phone, business_id)
        if _lapse_reply is not None:
            return _lapse_reply

    # Stage 3: expire an abandoned checkout (30 min) or an old cart (30 days) before handling the message.
    _expiry_notice = None
    if not message_is_from_agent:
        from services import _ai_lifecycle as _lc_exp
        _expiry_notice = _lc_exp.expire_stale(phone, business_id)
        if _expiry_notice and _lc_exp.is_short_reply((voice_transcript or message or "")):
            return _expiry_notice          # "yes"/"1" answered a question that no longer exists

    reply = _generate_reply_core(
        message=message, phone=phone, business_id=business_id,
        business_name=business_name, products=products,
        message_has_image=message_has_image,
        message_is_from_agent=message_is_from_agent,
        voice_transcript=voice_transcript, business_config=business_config,
        image_analysis=image_analysis,
    )
    if _expiry_notice and isinstance(reply, str) and reply:
        reply = _expiry_notice + "\n\n" + reply

    # Agent-echoed messages and image messages never go through the
    # misunderstanding/complexity checks below — nothing to escalate.
    if message_is_from_agent or not isinstance(reply, str):
        return reply

    is_fallback = any(reply.startswith(m) for m in _P12_FALLBACK_MARKERS)

    if not is_fallback:
        # Understood — reset the streak if one was building.
        try:
            session = _get_session(phone, business_id) or {}
            if session.get("misunderstood_count"):
                _write_state_data(
                    phone, business_id,
                    {"session": {**session, "misunderstood_count": 0}},
                )
        except Exception as exc:
            log.debug("misunderstood_count reset failed (ignored): %s", exc)
        return reply

    try:
        from services.handoff_triggers import is_complex_request

        _cfg           = business_config or {}
        _currency_sym  = (_cfg.get("currency_symbol") or "$").strip() or "$"
        _text_for_flow = (voice_transcript or message or "").strip()

        if is_complex_request(_text_for_flow):
            return _trigger_smart_handoff(
                phone, business_id, business_name, _text_for_flow,
                trigger_reason="Complex request",
                issue="Customer sent a complex message the AI could not fully understand or action.",
                ai_summary=(
                    "Message appears to contain multiple or complex requests the "
                    "deterministic assistant couldn't confidently parse."
                ),
                currency_sym=_currency_sym,
            )

        session = _get_session(phone, business_id) or {}
        count   = int(session.get("misunderstood_count", 0) or 0) + 1
        _write_state_data(
            phone, business_id,
            {"session": {**session, "misunderstood_count": count}},
        )

        if count >= _MISUNDERSTANDING_HANDOFF_THRESHOLD:
            return _trigger_smart_handoff(
                phone, business_id, business_name, _text_for_flow,
                trigger_reason="Repeated misunderstanding",
                issue=f"AI failed to understand the customer's message {count} times in a row.",
                ai_summary=(
                    "Customer had to repeat themselves multiple times without the "
                    "AI understanding. Needs a human to take over."
                ),
                currency_sym=_currency_sym,
            )
    except Exception as exc:
        log.debug("misunderstanding-escalation check failed (ignored): %s", exc)

    return reply
