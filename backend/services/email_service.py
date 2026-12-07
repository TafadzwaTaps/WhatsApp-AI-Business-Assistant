"""
services/email_service.py
═════════════════════════
Transactional email via Resend API.

PLACEMENT: backend/services/email_service.py

SAFETY GUARANTEE:
  Every public function wraps its work in try/except and logs on failure.
  Email failure NEVER raises — callers treat email as best-effort.

Required env var:
  RESEND_API_KEY   — Resend API key (from resend.com)

Optional env vars:
  EMAIL_FROM       — sender address (default: noreply@wazibothq.com)
  WAZIBOT_URL      — base URL for links (default: https://wazibothq.com)

Usage (after successful signup):
    from services.email_service import send_welcome_email
    send_welcome_email(
        to_email="owner@example.com",
        business_name="Flavoury Foods",
        username="flavoury",
    )
"""
from __future__ import annotations

import hashlib
import hmac
import html as _html
import logging
import os
from typing import Optional

log = logging.getLogger("wazibot.email")

_RESEND_API_KEY = os.getenv("RESEND_API_KEY", "")
_EMAIL_FROM     = os.getenv("EMAIL_FROM", "WaziBot <noreply@wazibothq.com>")
_BASE_URL       = os.getenv("WAZIBOT_URL", "https://wazibothq.com")

# CAN-SPAM Act (15 U.S.C. § 7704) compliance: every commercial email needs a
# working unsubscribe mechanism and the sender's valid physical postal
# address in the body. The address below is a placeholder — set
# EMAIL_MAILING_ADDRESS in the environment to your actual registered
# business address before sending real marketing email at scale. This
# fails soft (a placeholder still renders, email still sends) rather than
# blocking send, matching this file's existing fail-soft design, but a
# placeholder address does NOT satisfy the legal requirement — this warning
# fires on every import until the env var is set for real.
_MAILING_ADDRESS = os.getenv("EMAIL_MAILING_ADDRESS", "")
if not _MAILING_ADDRESS:
    _MAILING_ADDRESS = "WaziBot — postal address not yet configured (set EMAIL_MAILING_ADDRESS)"
    log.warning(
        "email: EMAIL_MAILING_ADDRESS is not set — marketing emails are going "
        "out without a real physical postal address, which CAN-SPAM (15 U.S.C. "
        "§ 7704) requires. Set EMAIL_MAILING_ADDRESS in Render env vars."
    )

def _derive_unsub_secret() -> str:
    # Phase 4: use the EFFECTIVE signing key (core.auth replaces an unset or weak SECRET_KEY with a
    # random per-process one). The old fixed fallback string was readable in the source, so anyone
    # could forge an unsubscribe token for any business when SECRET_KEY was not configured. With a
    # real SECRET_KEY the value is unchanged, so links already sent keep working.
    try:
        from core.auth import SECRET_KEY as _effective
        if _effective:
            return _effective
    except Exception as exc:
        log.debug("email: effective key unavailable for unsubscribe tokens: %s", type(exc).__name__)
    return os.getenv("SECRET_KEY", "") or os.urandom(32).hex()


_UNSUB_SECRET = _derive_unsub_secret()


def _h(value) -> str:
    """HTML-escape a tenant/customer-controlled value before it goes into an email body."""
    return _html.escape("" if value is None else str(value), quote=True)


def _subj(value) -> str:
    """Plain-text (subject line) form of a possibly-escaped value: no entities, no newlines."""
    return " ".join(_html.unescape("" if value is None else str(value)).split())[:150]


def _unsubscribe_token(business_id: int) -> str:
    """Short HMAC token — no DB lookup needed to verify an unsubscribe link."""
    mac = hmac.new(_UNSUB_SECRET.encode(), str(business_id).encode(), hashlib.sha256)
    return mac.hexdigest()[:16]


def verify_unsubscribe_token(business_id: int, token: str) -> bool:
    return hmac.compare_digest(_unsubscribe_token(business_id), token or "")


def unsubscribe_url(business_id: int) -> str:
    return f"{_BASE_URL}/email/unsubscribe?business_id={business_id}&token={_unsubscribe_token(business_id)}"


def _address_token(email: str) -> str:
    """HMAC token for an email-address-scoped unsubscribe link."""
    norm = (email or "").strip().lower()
    return hmac.new(_UNSUB_SECRET.encode(), b"addr:" + norm.encode(), hashlib.sha256).hexdigest()[:24]


def verify_address_token(email: str, token: str) -> bool:
    return hmac.compare_digest(_address_token(email), token or "")


def unsubscribe_address_url(email: str) -> str:
    from urllib.parse import quote
    e = (email or "").strip().lower()
    return f"{_BASE_URL}/email/unsubscribe-address?email={quote(e)}&token={_address_token(e)}"


def _with_unsubscribe(html: str, to: str) -> str:
    """Guarantee an unsubscribe link in the HTML (no duplicates)."""
    if "/email/unsubscribe" in html:
        return html
    link = unsubscribe_address_url(to)
    block = (
        '<div style="font-size:12px;color:#6b8f71;text-align:center;margin:18px auto 0;'
        'max-width:580px;font-family:Arial,sans-serif;padding:0 20px 24px">'
        f'Don\'t want these emails? <a href="{link}" style="color:#22c55e">Unsubscribe</a>'
        f'<br/>{_MAILING_ADDRESS}</div>'
    )
    if "</body>" in html:
        return html.replace("</body>", block + "</body>", 1)
    return html + block


def _is_opted_out(business_id: Optional[int]) -> bool:
    """
    Best-effort marketing opt-out check (features_json.marketing_emails_opt_out).
    Fails open like the rest of this module — a transient DB error must not
    silently break trial/referral notifications for everyone; the honored,
    durable opt-out signal is the unsubscribe link itself, checked here on
    a best-effort basis as a second layer.
    """
    if business_id is None:
        return False
    try:
        from core.db import supabase
        res = (
            supabase.table("businesses")
            .select("features_json")
            .eq("id", business_id)
            .limit(1)
            .execute()
        )
        fj = (res.data[0].get("features_json") if res.data else None) or {}
        return bool(fj.get("marketing_emails_opt_out"))
    except Exception as exc:
        log.debug("email: opt-out check failed (non-fatal) business_id=%s: %s", business_id, exc)
        return False


def _send(to: str, subject: str, html: str) -> bool:
    """
    Low-level send via Resend REST API.
    Returns True on success, False on any failure (never raises).
    """
    if not _RESEND_API_KEY:
        log.warning("email: RESEND_API_KEY not set — skipping email to %s", to)
        return False
    if not to or "@" not in to:
        log.warning("email: invalid recipient %r — skipping", to)
        return False
    try:
        import requests as _req
        resp = _req.post(
            "https://api.resend.com/emails",
            headers={
                "Authorization": f"Bearer {_RESEND_API_KEY}",
                "Content-Type":  "application/json",
            },
            json={
                "from": _EMAIL_FROM, "to": [to], "subject": subject,
                "html": _with_unsubscribe(html, to),
                # RFC 8058 one-click unsubscribe (Gmail/Yahoo bulk-sender rules)
                "headers": {
                    "List-Unsubscribe": f"<{unsubscribe_address_url(to)}>",
                    "List-Unsubscribe-Post": "List-Unsubscribe=One-Click",
                },
            },
            timeout=8,
        )
        if resp.status_code in (200, 201):
            log.info("email: sent to=%s subject=%r", to, subject)
            return True
        log.warning("email: Resend %d — %s", resp.status_code, resp.text[:200])
        return False
    except Exception as exc:
        log.warning("email: send failed to=%s: %s", to, exc)
        return False


def _base_template(title: str, body_html: str, business_id: Optional[int] = None) -> str:
    """
    Minimal branded email shell matching WaziBot's dark-green design language.

    business_id (optional): when given, the footer gets an "Unsubscribe"
    link scoped to that business (CAN-SPAM requirement for commercial/
    marketing email). Transactional sends (receipts, password resets,
    payment confirmations) can omit it — those aren't "commercial" email
    under CAN-SPAM and don't need an unsubscribe link, though every send
    still carries the physical mailing address below.
    """
    unsub_html = ""
    if business_id is not None:
        unsub_html = (
            f' &nbsp;·&nbsp; <a href="{unsubscribe_url(business_id)}">Unsubscribe</a>'
        )
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="UTF-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1.0"/>
<title>{title}</title>
<style>
  body {{ margin:0; padding:0; background:#0a0f0d; font-family:'Helvetica Neue',Arial,sans-serif; }}
  .wrap {{ max-width:580px; margin:0 auto; padding:40px 20px; }}
  .card {{ background:#111a15; border:1px solid #1f3025; border-radius:14px; padding:40px 36px; }}
  .logo {{ font-size:22px; font-weight:800; color:#22c55e; margin-bottom:32px; }}
  h1 {{ font-size:24px; font-weight:700; color:#e8f5e9; margin-bottom:12px; }}
  p  {{ font-size:14px; color:#6b8f71; line-height:1.7; margin-bottom:16px; }}
  .btn {{ display:inline-block; background:#22c55e; color:#000 !important; font-weight:800;
          font-size:14px; padding:14px 28px; border-radius:9px; text-decoration:none; margin:8px 4px; }}
  .btn-ghost {{ display:inline-block; background:transparent; color:#e8f5e9 !important; font-size:14px;
                padding:14px 24px; border-radius:9px; text-decoration:none; border:1px solid #1f3025; margin:8px 4px; }}
  .divider {{ border:none; border-top:1px solid #1f3025; margin:28px 0; }}
  .footer {{ font-size:12px; color:#6b8f71; margin-top:24px; text-align:center; }}
  .footer a {{ color:#22c55e; text-decoration:none; }}
</style>
</head>
<body>
<div class="wrap">
  <div class="card">
    <div class="logo">WaziBot</div>
    {body_html}
    <hr class="divider"/>
    <div class="footer">
      <a href="{_BASE_URL}">wazibot.com</a> &nbsp;·&nbsp;
      <a href="{_BASE_URL}/privacy">Privacy</a> &nbsp;·&nbsp;
      <a href="{_BASE_URL}/terms">Terms</a>{unsub_html}<br/><br/>
      © 2026 WaziBot. The AI employee for WhatsApp businesses 🌍 — built for businesses worldwide.<br/>
      {_MAILING_ADDRESS}
    </div>
  </div>
</div>
</body></html>"""


# ─────────────────────────────────────────────────────────────────────────────
# Public email functions
# ─────────────────────────────────────────────────────────────────────────────

def send_welcome_email(
    to_email: str,
    business_name: str,
    username: str,
    owner_name: Optional[str] = None,
) -> bool:
    business_name = _h(business_name) if business_name is not None else business_name   # escaped once, at the template boundary
    username = _h(username) if username is not None else username   # escaped once, at the template boundary
    owner_name = _h(owner_name) if owner_name is not None else owner_name   # escaped once, at the template boundary
    """
    Welcome email sent immediately after successful registration.

    Contains:
    - Personalised greeting
    - Link to the setup wizard
    - Link to the dashboard
    - Quick-start tips
    """
    display_name = owner_name or business_name
    dash_url     = f"{_BASE_URL}/static/dashboard.html"
    pricing_url  = f"{_BASE_URL}/static/pricing.html"
    support_url  = f"mailto:hello@wazibothq.com"

    body = f"""
<h1>Welcome to WaziBot, {display_name}! 🎉</h1>
<p>Your 30-day free trial has started. Your AI WhatsApp employee is ready for
<strong>{business_name}</strong> — no setup required.</p>
<p>
  <a href="{dash_url}" class="btn">🚀 Open My Dashboard</a>
</p>
<hr class="divider"/>
<h1 style="font-size:16px;margin-bottom:8px;">Get started in 3 steps</h1>
<p>
  <strong style="color:#e8f5e9;">1. Add your products</strong> — names, prices, and optional photos.<br/>
  <strong style="color:#e8f5e9;">2. Share your store link</strong> — print the QR code and put it anywhere customers can scan it.<br/>
  <strong style="color:#e8f5e9;">3. Watch orders come in</strong> — WaziBot handles replies, orders, and payments automatically.
</p>
<hr class="divider"/>
<p>Your username is <strong style="color:#e8f5e9;">@{username}</strong>.</p>
<p>Your trial gives you full access for <strong style="color:#22c55e;">30 days</strong>.
   After that, plans start from <strong style="color:#22c55e;">$4.99/month</strong>.</p>
<p>Questions? <a href="{support_url}" style="color:#22c55e;">hello@wazibothq.com</a></p>
"""
    return _send(
        to=to_email,
        subject=f"Welcome to WaziBot — your AI employee is ready 🤖",
        html=_base_template(f"Welcome to WaziBot — {business_name}", body),
    )


def send_wizard_resume_email(
    to_email: str,
    business_name: str,
    current_step: int,
    business_id: Optional[int] = None,
) -> bool:
    business_name = _h(business_name) if business_name is not None else business_name   # escaped once, at the template boundary
    """
    Reminder email when a business hasn't completed the setup wizard.
    Sent by a scheduled job or admin trigger — not on signup.

    business_id (optional): promotional nudge, so when given this honors
    the business's marketing-email opt-out and adds an unsubscribe link.
    """
    if _is_opted_out(business_id):
        log.info("email: skipping wizard-resume send, business_id=%s opted out", business_id)
        return False
    wizard_url = f"{_BASE_URL}/onboarding"
    step_labels = {
        1: "Business info", 2: "Branding", 3: "Products",
        4: "WhatsApp connection", 5: "AI config", 6: "Test order", 7: "Go live",
    }
    step_label = step_labels.get(current_step, f"Step {current_step}")

    body = f"""
<h1>Finish setting up {business_name} 🔧</h1>
<p>You started your WaziBot setup but haven't gone live yet.</p>
<p>You left off at: <strong style="color:#22c55e;">{step_label}</strong></p>
<p>It only takes a few more minutes to complete — and your AI employee will be live on WhatsApp immediately.</p>
<p><a href="{wizard_url}" class="btn">Resume Setup Wizard →</a></p>
<p>Your bot will handle customer enquiries, orders, and payments automatically — 24/7, even while you sleep.</p>
"""
    return _send(
        to=to_email,
        subject=f"Finish setting up your WaziBot — you're almost live! 🚀",
        html=_base_template(f"Resume Setup — {business_name}", body, business_id=business_id),
    )


def send_login_link_email(
    to_email: str,
    business_name: str,
) -> bool:
    business_name = _h(business_name) if business_name is not None else business_name   # escaped once, at the template boundary
    """Magic login link / password recovery helper email."""
    dash_url = f"{_BASE_URL}/dashboard"
    body = f"""
<h1>Sign in to WaziBot</h1>
<p>You requested a sign-in link for <strong>{business_name}</strong>.</p>
<p><a href="{dash_url}" class="btn">Go to Dashboard →</a></p>
<p style="font-size:12px;">If you didn't request this, you can safely ignore this email.</p>
"""
    return _send(
        to=to_email,
        subject="WaziBot — sign in to your dashboard",
        html=_base_template(f"Sign in — {business_name}", body),
    )


# ─────────────────────────────────────────────────────────────────────────────
# Trial lifecycle emails
# ─────────────────────────────────────────────────────────────────────────────

def send_trial_expiry_warning(
    to_email:      str,
    business_name: str,
    days_left:     int,
    business_id:   Optional[int] = None,
) -> bool:
    business_name = _h(business_name) if business_name is not None else business_name   # escaped once, at the template boundary
    """
    Warning email sent at 7 days, 3 days, and 1 day before trial ends.
    Called by the scheduled job in growth_service.py.

    business_id (optional): promotional nudge, so when given this honors
    the business's marketing-email opt-out and adds an unsubscribe link.
    """
    if _is_opted_out(business_id):
        log.info("email: skipping trial-expiry send, business_id=%s opted out", business_id)
        return False
    if days_left <= 1:
        urgency    = "⚠️ Last day"
        subject    = f"⚠️ Your WaziBot trial ends tomorrow — don't lose access"
        headline   = "Your trial ends tomorrow"
        cta_text   = "Upgrade Now — Keep Everything →"
        tone       = "Upgrade today to keep taking new orders and keep your customers and automations running."
    elif days_left <= 3:
        urgency    = "⏳ 3 days left"
        subject    = f"3 days left on your WaziBot trial — keep the momentum going"
        headline   = f"3 days left on your trial"
        cta_text   = "Choose a Plan →"
        tone       = "Your business has been running on autopilot. Keep it that way."
    else:
        urgency    = "🗓 7 days left"
        subject    = f"Your WaziBot trial ends in 7 days — here's what to do next"
        headline   = "7 days left on your free trial"
        cta_text   = "See Pricing Plans →"
        tone       = "You've had a full week with WaziBot. Here's how to keep it going."

    pricing_url = f"{_BASE_URL}/static/pricing.html"
    dash_url    = f"{_BASE_URL}/static/dashboard.html"

    body = f"""
<h1>{headline} for {business_name}</h1>
<p>{tone}</p>
<p>
  Plans start from <strong style="color:#22c55e;">$4.99/month</strong> — less than a cup of coffee a week.
  No setup fees. Cancel anytime.
</p>
<p><a href="{pricing_url}" class="btn">{cta_text}</a></p>
<hr class="divider"/>
<h1 style="font-size:16px;margin-bottom:8px;">What you keep when you upgrade</h1>
<p>
  ✅ All your products and prices<br/>
  ✅ All your customers and order history<br/>
  ✅ Your WhatsApp automations<br/>
  ✅ Your public store and QR code<br/>
  ✅ Your referral earnings
</p>
<hr class="divider"/>
<p style="font-size:12px;">
  If you choose not to upgrade, new WhatsApp orders and paid features (such as broadcasts and campaigns)
  are paused shortly after your trial ends. Your data is safe — you can upgrade at any time to restore full access.<br/><br/>
  <a href="{dash_url}" style="color:#22c55e;">Go to your dashboard</a>
</p>
"""
    return _send(
        to=to_email,
        subject=subject,
        html=_base_template(headline, body, business_id=business_id),
    )


def send_trial_expired(
    to_email:      str,
    business_name: str,
) -> bool:
    business_name = _h(business_name) if business_name is not None else business_name   # escaped once, at the template boundary
    """Sent on the day the trial expires — new orders and paid features pause until upgrade."""
    pricing_url = f"{_BASE_URL}/static/pricing.html"
    body = f"""
<h1>Your WaziBot trial has ended</h1>
<p>Your 30-day free trial for <strong>{business_name}</strong> has ended.</p>
<p>You can still sign in and view your dashboard, products, customers, and orders,
   but new WhatsApp orders and paid features (such as broadcasts and campaigns) are paused until you upgrade.</p>
<p><strong style="color:#e8f5e9;">All your data is safe.</strong>
   Nothing has been deleted. Upgrading restores full access instantly.</p>
<p><a href="{pricing_url}" class="btn">Choose a Plan — Restore Access →</a></p>
<hr class="divider"/>
<p style="font-size:13px;color:#6b8f71;">
  Plans start from <strong style="color:#22c55e;">$4.99/month</strong>.
  Cancel anytime. No setup fees.
</p>
"""
    return _send(
        to=to_email,
        subject="Your WaziBot trial has ended — restore access",
        html=_base_template("Trial ended", body),
    )


# ─────────────────────────────────────────────────────────────────────────────
# Subscription lifecycle emails
# ─────────────────────────────────────────────────────────────────────────────

def send_subscription_confirmed(
    to_email:      str,
    business_name: str,
    plan_name:     str,           # "Starter" | "Growth" | "Enterprise"
    amount:        str,           # e.g. "$4.99/month"
    next_billing:  str,           # e.g. "8 August 2026"
) -> bool:
    business_name = _h(business_name) if business_name is not None else business_name   # escaped once, at the template boundary
    plan_name = _h(plan_name) if plan_name is not None else plan_name   # escaped once, at the template boundary
    """Confirmation email sent after a successful subscription payment."""
    dash_url = f"{_BASE_URL}/static/dashboard.html"
    body = f"""
<h1>You're subscribed! 🎉</h1>
<p>Payment confirmed for <strong>{business_name}</strong>.</p>
<table style="width:100%;border-collapse:collapse;margin:20px 0;">
  <tr><td style="padding:10px 0;color:#6b8f71;font-size:13px;border-bottom:1px solid #1f3025;">Plan</td>
      <td style="padding:10px 0;font-size:13px;color:#e8f5e9;text-align:right;border-bottom:1px solid #1f3025;">
        <strong>{plan_name}</strong></td></tr>
  <tr><td style="padding:10px 0;color:#6b8f71;font-size:13px;border-bottom:1px solid #1f3025;">Amount</td>
      <td style="padding:10px 0;font-size:13px;color:#22c55e;text-align:right;border-bottom:1px solid #1f3025;">
        <strong>{amount}</strong></td></tr>
  <tr><td style="padding:10px 0;color:#6b8f71;font-size:13px;">Next billing date</td>
      <td style="padding:10px 0;font-size:13px;color:#e8f5e9;text-align:right;">
        {next_billing}</td></tr>
</table>
<p>All premium features are now active. Your AI employee is back at full capacity.</p>
<p><a href="{dash_url}" class="btn">Open Dashboard →</a></p>
<hr class="divider"/>
<p style="font-size:12px;">
  You can manage your subscription, view invoices, or cancel anytime from
  <strong>Settings → Payments → Manage Subscription</strong>.
</p>
"""
    return _send(
        to=to_email,
        subject=f"Payment confirmed — {_subj(plan_name)} plan activated",
        html=_base_template("Subscription confirmed", body),
    )


def send_purchase_receipt(
    to_email:        str,
    customer_name:   str,
    business_name:   str,
    items:           list,   # [{"name": str, "qty": int, "price": float}, ...]
    total:           float,
    currency_symbol: str = "$",
    is_service:      bool = False,
) -> bool:
    business_name = _h(business_name) if business_name is not None else business_name   # escaped once, at the template boundary
    customer_name = _h(customer_name) if customer_name is not None else customer_name   # escaped once, at the template boundary
    currency_symbol = _h(currency_symbol) if currency_symbol is not None else currency_symbol   # escaped once, at the template boundary
    """
    Receipt email sent to a customer after a storefront purchase (the "Pay"
    button on a business's public site). This is the one receipt channel
    guaranteed to work every time — Stripe always collects an email on
    checkout, unlike a WhatsApp phone number which is optional there.
    """
    noun = "Booking" if is_service else "Order"
    rows = "".join(
        f'<tr><td style="padding:8px 0;font-size:13px;color:#e8f5e9;'
        f'border-bottom:1px solid #1f3025;">{_h(i.get("name","Item"))} × {_h(i.get("qty",1))}</td>'
        f'<td style="padding:8px 0;font-size:13px;color:#e8f5e9;text-align:right;'
        f'border-bottom:1px solid #1f3025;">{currency_symbol}{float(i.get("price",0)) * int(i.get("qty",1)):.2f}</td></tr>'
        for i in (items or [])
    ) or (
        f'<tr><td colspan="2" style="padding:8px 0;font-size:13px;color:#6b8f71;">'
        f'{currency_symbol}{total:.2f} paid</td></tr>'
    )
    body = f"""
<h1>{noun} confirmed! 🎉</h1>
<p>Thanks {customer_name or "there"} — your payment to <strong>{business_name}</strong> was successful.</p>
<table style="width:100%;border-collapse:collapse;margin:20px 0;">
  {rows}
  <tr><td style="padding:12px 0 0;font-size:14px;font-weight:700;color:#e8f5e9;">Total</td>
      <td style="padding:12px 0 0;font-size:14px;font-weight:700;color:#22c55e;text-align:right;">
        {currency_symbol}{total:.2f}</td></tr>
</table>
<p>{business_name} has been notified and will be in touch shortly to confirm your
   {"appointment" if is_service else "delivery/pickup"} details.</p>
<hr class="divider"/>
<p style="font-size:12px;">
  This receipt was generated automatically by WaziBot on behalf of {business_name}.
  Please contact them directly with any questions about your {noun.lower()}.
</p>
"""
    return _send(
        to=to_email,
        subject=f"Receipt — {noun} from {_subj(business_name)}",
        html=_base_template(f"{noun} confirmed", body),
    )


def send_payment_failed(
    to_email:      str,
    business_name: str,
    plan_name:     str,
    amount:        str,
    retry_date:    str,           # e.g. "3 August 2026"
) -> bool:
    business_name = _h(business_name) if business_name is not None else business_name   # escaped once, at the template boundary
    plan_name = _h(plan_name) if plan_name is not None else plan_name   # escaped once, at the template boundary
    """
    Sent when a recurring subscription payment fails.
    Stripe retries automatically — this email asks the user to update their card.
    """
    manage_url = f"{_BASE_URL}/static/dashboard.html"
    body = f"""
<h1>Payment failed for {business_name}</h1>
<p>We couldn't process your <strong>{plan_name}</strong> subscription payment of
   <strong style="color:#ef4444;">{amount}</strong>.</p>
<p>Stripe will automatically retry on <strong>{retry_date}</strong>.
   To avoid any interruption to your service, please update your payment method now.</p>
<p><a href="{manage_url}" class="btn" style="background:#ef4444;">Update Payment Method →</a></p>
<hr class="divider"/>
<p>To update your card: go to your dashboard → <strong>Settings → Payments → Manage Subscription</strong>.</p>
<p style="font-size:12px;color:#6b8f71;">
  If payment continues to fail after retries, your account will move to the Free plan and paid features will stop.
  Your data will not be deleted.
</p>
"""
    return _send(
        to=to_email,
        subject=f"⚠️ Payment failed — action required for {_subj(business_name)}",
        html=_base_template("Payment failed", body),
    )


def send_subscription_cancelled(
    to_email:       str,
    business_name:  str,
    plan_name:      str,
    access_ends:    str,          # e.g. "31 August 2026"
) -> bool:
    business_name = _h(business_name) if business_name is not None else business_name   # escaped once, at the template boundary
    plan_name = _h(plan_name)
    access_ends_plain = _subj(access_ends)
    access_ends = _h(access_ends)
    """Confirmation that a subscription has been cancelled (end-of-period)."""
    pricing_url = f"{_BASE_URL}/static/pricing.html"
    body = f"""
<h1>Subscription cancelled</h1>
<p>Your <strong>{plan_name}</strong> subscription for <strong>{business_name}</strong>
   has been cancelled.</p>
<p>You keep full access until <strong style="color:#22c55e;">{access_ends}</strong>.
   After that, your account moves to the Free plan.</p>
<p>Changed your mind? You can reactivate anytime — all your data will be exactly as you left it.</p>
<p><a href="{pricing_url}" class="btn-ghost">Reactivate →</a></p>
<hr class="divider"/>
<p style="font-size:12px;color:#6b8f71;">
  We'd love to know why you cancelled — reply to this email and tell us.
  Your feedback directly shapes how WaziBot improves.
</p>
"""
    return _send(
        to=to_email,
        subject=f"Subscription cancelled — access continues until {access_ends_plain}",
        html=_base_template("Subscription cancelled", body),
    )


def send_referral_credited(
    to_email:      str,
    business_name: str,
    amount:        str,           # e.g. "$0.20"
    new_balance:   str,           # e.g. "$2.40"
    referrals_to_withdraw: int,   # how many more to reach $5
    business_id:   Optional[int] = None,
) -> bool:
    """
    Notification when a referral earns a credit.

    business_id (optional): promotional nudge, so when given this honors
    the business's marketing-email opt-out and adds an unsubscribe link.
    """
    if _is_opted_out(business_id):
        log.info("email: skipping referral-credit send, business_id=%s opted out", business_id)
        return False
    dash_url = f"{_BASE_URL}/static/dashboard.html#settings-referrals"
    body = f"""
<h1>You earned {amount}! 💸</h1>
<p>Someone signed up using your WaziBot referral link — thank you!</p>
<table style="width:100%;border-collapse:collapse;margin:20px 0;">
  <tr><td style="padding:10px 0;color:#6b8f71;font-size:13px;border-bottom:1px solid #1f3025;">Credit earned</td>
      <td style="padding:10px 0;font-size:13px;color:#22c55e;text-align:right;border-bottom:1px solid #1f3025;">
        <strong>+{amount}</strong></td></tr>
  <tr><td style="padding:10px 0;color:#6b8f71;font-size:13px;">Current balance</td>
      <td style="padding:10px 0;font-size:13px;color:#e8f5e9;text-align:right;">
        <strong>{new_balance}</strong></td></tr>
</table>
{"<p>You can now <strong style='color:#22c55e;'>withdraw your earnings</strong> via PayPal. Minimum withdrawal is $5.00.</p>" if referrals_to_withdraw <= 0 else f"<p>You need <strong style='color:#22c55e;'>{referrals_to_withdraw} more referral{'s' if referrals_to_withdraw != 1 else ''}</strong> to reach the $5.00 withdrawal minimum.</p>"}
<p><a href="{dash_url}" class="btn">View Referral Earnings →</a></p>
"""
    return _send(
        to=to_email,
        subject=f"You earned {amount} — referral credit added to your account",
        html=_base_template("Referral credit", body, business_id=business_id),
    )
