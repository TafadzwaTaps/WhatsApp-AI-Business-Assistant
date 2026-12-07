"""WaziBot marketing toolkit (standard library only, local files only).

Run from the project root:
  python marketing/tools/mkt.py utm --source instagram --medium organic_social --campaign restaurant_automation_202612 --content mkt-20261208-ig-1
  python marketing/tools/mkt.py lint [files...]          # check drafts (default: marketing/content/drafts/*.md)
  python marketing/tools/mkt.py status                   # queue and pipeline counts
  python marketing/tools/mkt.py approve MKT-... [MKT-... ...] --by founder [--note "..."]
  python marketing/tools/mkt.py reject  MKT-... --by founder --note "reason"
  python marketing/tools/mkt.py published MKT-... [--url https://...]
  python marketing/tools/mkt.py activation <export.csv>  # funnel + prioritised list (writes git-ignored report)
  python marketing/tools/mkt.py dashboard                # writes marketing/dashboard/index.html
  python marketing/tools/mkt.py job start|finish|log <job> # scheduled-job guard (STOP, dedupe, lock, missed runs, log)

Nothing here publishes, sends, or touches the network or the application.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import html
import json
import os
import re
import sys
from urllib.parse import parse_qs, urlencode, urlparse

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
MKT = os.path.join(ROOT, "marketing")

BASE_URL = "https://wazibothq.com"
SOURCES = {"instagram", "linkedin", "tiktok", "facebook", "youtube", "email", "google", "whatsapp"}
SOURCE_PREFIXES = ("partner-", "directory-")
MEDIUMS = {"organic_social", "paid_social", "email", "referral", "outreach", "directory", "bio_link", "qr"}
SLUG = re.compile(r"^[a-z0-9][a-z0-9_\-]*$")
CONTENT_ID = re.compile(r"\bMKT-\d{8}-[A-Z]{2,3}-[A-Za-z0-9]+\b")

BANNED_WORDS = [
    "revolutionary", "game-changer", "game changer", "unlock", "supercharge", "seamless",
    "leverage", "cutting-edge", "next-level", "skyrocket", "10x",
]
PROHIBITED_CLAIMS = [
    (r"thousands of (businesses|customers|users)", "unsupported user count"),
    (r"\bguarantee(d|s)?\b", "guarantee"),
    (r"never miss (a|an|another)? ?(message|order|customer|booking)", "'never miss' claim"),
    (r"\b\d+(\.\d+)?x (more|sales|revenue|orders)", "multiplier result claim"),
    (r"\b(tripled|doubled)\b", "result claim"),
    (r"\b\d{1,3}% (more|increase|growth)", "percentage result claim"),
    (r"free forever", "'free forever'"),
    (r"replaces? (your )?staff", "'replaces staff'"),
    (r"\d[\d,]*\+? (businesses|customers|users) (use|trust|love)", "user count"),
]
REQUIRED_FIELDS = ["Audience", "Objective", "Platform", "Hook", "Verified capability", "CTA"]


# ── UTM ──────────────────────────────────────────────────────────────────────
class UTMError(ValueError):
    pass


def _check_slug(name: str, value: str) -> str:
    v = (value or "").strip()
    if not v:
        raise UTMError(f"{name} is required")
    if v != v.lower() or not SLUG.match(v):
        raise UTMError(f"{name} '{value}' must be lowercase letters, digits, '_' or '-' only")
    if "@" in v or re.search(r"\d{9,}", v):
        raise UTMError(f"{name} looks like personal data; not allowed")
    return v


def build_utm(source: str, medium: str, campaign: str, content: str = "", term: str = "",
              path: str = "/signup") -> str:
    source = _check_slug("source", source)
    if source not in SOURCES and not source.startswith(SOURCE_PREFIXES):
        raise UTMError(f"source '{source}' not in {sorted(SOURCES)} or partner-/directory- prefix")
    medium = _check_slug("medium", medium)
    if medium not in MEDIUMS:
        raise UTMError(f"medium '{medium}' not in {sorted(MEDIUMS)}")
    campaign = _check_slug("campaign", campaign)
    params = {"utm_source": source, "utm_medium": medium, "utm_campaign": campaign}
    if content:
        params["utm_content"] = _check_slug("content", content.lower())
    if term:
        params["utm_term"] = _check_slug("term", term)
    if not path.startswith("/"):
        raise UTMError("path must start with /")
    return f"{BASE_URL}{path}?{urlencode(params)}"


def check_url(url: str) -> list[str]:
    """Problems with a marketing URL (empty list = fine)."""
    problems = []
    u = urlparse(url)
    host = (u.hostname or "").lower()
    if host in ("wazibot.com", "www.wazibot.com"):
        return ["links to wazibot.com, which WaziBot does not own; use wazibothq.com"]
    if host not in ("wazibothq.com", "www.wazibothq.com"):
        return problems
    if u.path.rstrip("/") in ("/signup", "/pricing", ""):
        q = parse_qs(u.query)
        for k in ("utm_source", "utm_medium", "utm_campaign"):
            if k not in q:
                problems.append(f"{url}: missing {k}")
        try:
            if not problems:
                build_utm(q["utm_source"][0], q["utm_medium"][0], q["utm_campaign"][0],
                          q.get("utm_content", [""])[0], q.get("utm_term", [""])[0], u.path or "/")
        except UTMError as exc:
            problems.append(f"{url}: {exc}")
    return problems


# ── Facts ────────────────────────────────────────────────────────────────────
def load_facts(path: str | None = None) -> dict[str, bool]:
    """Fact ID -> usable publicly (True only when the row's last column starts with Yes)."""
    path = path or os.path.join(MKT, "PRODUCT_FACTS.md")
    facts = {}
    if not os.path.exists(path):
        return facts
    for line in open(path, encoding="utf-8"):
        m = re.match(r"^\|\s*([A-H]\d+)\s*\|", line)
        if m:
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            facts[m.group(1)] = cells[-1].lower().startswith("yes")
    return facts


# ── Lint ─────────────────────────────────────────────────────────────────────
def _field(text: str, name: str) -> str:
    m = re.search(rf"^\s*[-*]\s*{re.escape(name)}[^:]*:\s*(.*)$", text, re.M | re.I)
    return m.group(1).strip() if m else ""


def _copy_section(text: str) -> str:
    m = re.search(r"^##\s*Copy\s*$(.*?)(?=^##\s|\Z)", text, re.M | re.S)
    return m.group(1) if m else text


def lint_text(text: str, facts: dict[str, bool] | None = None) -> tuple[list[str], list[str]]:
    """Return (blocking errors, warnings) for one content item."""
    facts = load_facts() if facts is None else facts
    errors, warnings = [], []
    for f in REQUIRED_FIELDS:
        if not _field(text, f):
            errors.append(f"missing field: {f}")
    if "[[NEEDS FACT" in text:
        errors.append("contains [[NEEDS FACT]] marker: blocked pending verification")
    ids = re.findall(r"\b([A-H]\d{1,2})\b", _field(text, "Verified capability"))
    for fid in ids:
        if fid not in facts:
            errors.append(f"capability {fid} not found in PRODUCT_FACTS")
        elif not facts[fid]:
            errors.append(f"capability {fid} is not approved for public use")
    copy = _copy_section(text)
    low = copy.lower()
    for pat, why in PROHIBITED_CLAIMS:
        if re.search(pat, low):
            errors.append(f"prohibited claim ({why})")
    for w in BANNED_WORDS:
        if re.search(rf"\b{re.escape(w)}\b", low):
            warnings.append(f"banned word: {w}")
    if "—" in copy:
        warnings.append("em dash in public copy")
    emoji = re.findall(r"[\U0001F300-\U0001FAFF☀-➿]", copy)
    if len(emoji) > 1:
        warnings.append(f"{len(emoji)} emoji in copy (max 1)")
    for url in re.findall(r"https?://[^\s)>\]\"'`]+", text):
        errors.extend(check_url(url.rstrip(".,;")))
    if not re.search(r"wazibothq\.com/(signup|pricing)\?[^\s]*utm_source", text):
        warnings.append("no tracked sign-up/pricing link found")
    return errors, warnings


def cmd_lint(paths: list[str]) -> int:
    if not paths:
        d = os.path.join(MKT, "content", "drafts")
        paths = sorted(os.path.join(d, p) for p in os.listdir(d) if p.endswith(".md"))
    facts = load_facts()
    bad = 0
    for p in paths:
        e, w = lint_text(open(p, encoding="utf-8").read(), facts)
        state = "BLOCK" if e else ("WARN" if w else "OK")
        bad += bool(e)
        print(f"[{state}] {os.path.relpath(p, ROOT)}")
        for x in e:
            print(f"   error: {x}")
        for x in w:
            print(f"   warn:  {x}")
    print(f"{len(paths)} checked, {bad} blocked")
    return 1 if bad else 0


# ── Queue ────────────────────────────────────────────────────────────────────
def read_queue(path: str | None = None) -> tuple[list[str], list[list[str]]]:
    path = path or os.path.join(MKT, "content", "QUEUE.md")
    lines = open(path, encoding="utf-8").read().splitlines()
    rows = []
    for ln in lines:
        if ln.startswith("| MKT-"):
            rows.append([c.strip() for c in ln.strip().strip("|").split("|")])
    return lines, rows


def _find_file(cid: str, folder: str) -> str | None:
    d = os.path.join(MKT, "content", folder)
    for name in os.listdir(d):
        if cid in name:
            return os.path.join(d, name)
    return None


def _move(src: str, folder: str) -> str:
    dst = os.path.join(MKT, "content", folder, os.path.basename(src))
    if os.path.exists(dst):
        raise SystemExit(f"refusing to overwrite {dst}")
    os.replace(src, dst)
    return dst


def _set_queue(cid: str, founder: str, file_path: str | None, path: str | None = None) -> None:
    path = path or os.path.join(MKT, "content", "QUEUE.md")
    lines, _ = read_queue(path)
    out, hit = [], False
    for ln in lines:
        if ln.startswith(f"| {cid} "):
            cells = [c.strip() for c in ln.strip().strip("|").split("|")]
            cells[6] = founder
            if file_path:
                cells[7] = os.path.relpath(file_path, ROOT).replace("\\", "/")
            ln = "| " + " | ".join(cells) + " |"
            hit = True
        out.append(ln)
    if not hit:
        raise SystemExit(f"{cid} is not in the queue")
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(out) + "\n")


def _log_decision(text: str) -> None:
    with open(os.path.join(MKT, "DECISIONS.md"), "a", encoding="utf-8", newline="\n") as f:
        f.write(f"| {dt.date.today()} | {text} | Founder | via mkt.py |\n")


def cmd_decide(cid: str, decision: str, by: str, note: str) -> int:
    if by != "founder":
        raise SystemExit("only the founder can approve or reject (--by founder)")
    if not CONTENT_ID.fullmatch(cid):
        raise SystemExit("bad content ID")
    _, rows = read_queue()
    row = next((r for r in rows if r[0] == cid), None)
    if not row:
        raise SystemExit(f"{cid} is not in the queue")
    src = _find_file(cid, "drafts")
    if decision == "approve":
        if row[5].lower().startswith(("blocked", "rejected")):
            raise SystemExit(f"{cid} has QA status '{row[5]}'; it cannot be approved until QA passes")
        if src:
            e, _ = lint_text(open(src, encoding="utf-8").read())
            if e:
                raise SystemExit(f"{cid} fails the checker: {e[0]}")
        dst = _move(src, "approved") if src else None
        _set_queue(cid, "Approved" + (f": {note}" if note else ""), dst)
        _log_decision(f"Approved {cid}" + (f" ({note})" if note else ""))
    else:
        dst = _move(src, "rejected") if src else None
        _set_queue(cid, f"No: {note}", dst)
        _log_decision(f"Rejected {cid}: {note}")
    print(f"{cid}: {decision}d")
    return 0


def cmd_published(cid: str, url: str) -> int:
    src = _find_file(cid, "approved")
    if not src:
        if _find_file(cid, "published"):
            raise SystemExit(f"{cid} is already marked published (duplicate prevented)")
        raise SystemExit(f"{cid} is not in content/approved/; only approved content can be published")
    dst = _move(src, "published")
    _set_queue(cid, "Approved; published" + (f" {url}" if url else ""), dst)
    with open(os.path.join(MKT, "ACTION_LOG.md"), "a", encoding="utf-8", newline="\n") as f:
        f.write(f"| {dt.datetime.now(dt.timezone.utc):%Y-%m-%d %H:%M} | {cid} | manual | published by founder | done | founder | QUEUE.md |\n")
    print(f"{cid}: published")
    return 0


def pipeline_counts() -> dict:
    c = {}
    for folder in ("drafts", "approved", "scheduled", "published", "rejected"):
        d = os.path.join(MKT, "content", folder)
        c[folder] = len([p for p in os.listdir(d) if p.endswith(".md")]) if os.path.isdir(d) else 0
    _, rows = read_queue()
    c["waiting_founder"] = sum(1 for r in rows if not r[6])
    c["blocked"] = sum(1 for r in rows if r[5].lower().startswith("blocked"))
    return c


def cmd_status() -> int:
    stop = os.path.exists(os.path.join(MKT, "STOP"))
    print("PAUSED (marketing/STOP exists)" if stop else "Running (draft-only)")
    for k, v in pipeline_counts().items():
        print(f"  {k:16} {v}")
    return 0


# ── Activation ───────────────────────────────────────────────────────────────
ACT_COLUMNS = ["business_ref", "industry", "country", "signup_date", "onboarding_done",
               "products", "whatsapp_configured", "customer_convos_7d", "customer_convos_30d",
               "orders_or_bookings_30d", "trial_ends", "plan", "is_test"]
STAGES = ["Registered", "Onboarding completed", "Products added", "WhatsApp configured",
          "First customer conversation", "First order/booking", "Weekly active", "Paying"]
HELP = {
    "Registered": "Finish onboarding: a 10-minute guided call or a step-by-step message.",
    "Onboarding completed": "Add first products or services; offer an industry starter list.",
    "Products added": "Set up WhatsApp: share the shared-number link and QR so customers can start a chat.",
    "WhatsApp configured": "Get a first customer chat: a ready-made status post and QR for the counter.",
    "First customer conversation": "Turn chats into orders: check prices, delivery and payment options are set.",
    "First order/booking": "Build the habit: weekly check-in, show the dashboard and live inbox.",
    "Weekly active": "Conversion: show what Starter/Growth keep after trial; offer help choosing.",
    "Paying": "Retention: ask for feedback; testimonial request only with permission.",
}


def _yes(v: str) -> bool:
    return str(v).strip().lower() in ("1", "true", "yes", "y")


def _int(v) -> int:
    try:
        return int(float(str(v).strip() or 0))
    except ValueError:
        return 0


def stage_of(r: dict) -> str:
    if (r.get("plan") or "").strip().lower() in ("starter", "growth", "enterprise", "pro", "business"):
        return "Paying"
    if _int(r.get("customer_convos_7d")) > 0 and _int(r.get("orders_or_bookings_30d")) > 0:
        return "Weekly active"
    if _int(r.get("orders_or_bookings_30d")) > 0:
        return "First order/booking"
    if _int(r.get("customer_convos_30d")) > 0:
        return "First customer conversation"
    if _yes(r.get("whatsapp_configured", "")):
        return "WhatsApp configured"
    if _int(r.get("products")) > 0:
        return "Products added"
    if _yes(r.get("onboarding_done", "")):
        return "Onboarding completed"
    return "Registered"


def analyse_activation(rows: list[dict], today: dt.date | None = None) -> dict:
    today = today or dt.date.today()
    genuine = [r for r in rows if not _yes(r.get("is_test", ""))]
    funnel = {s: 0 for s in STAGES}
    items = []
    for r in genuine:
        s = stage_of(r)
        idx = STAGES.index(s)
        for k in STAGES[: idx + 1]:
            funnel[k] += 1
        days_left = None
        try:
            days_left = (dt.date.fromisoformat(str(r.get("trial_ends", ""))[:10]) - today).days
        except ValueError:
            pass
        # priority: further along + trial ending soon = higher
        urgency = 0 if days_left is None else (3 if 0 <= days_left <= 7 else 1 if days_left > 7 else 0)
        score = idx * 2 + urgency if s != "Paying" else -1
        items.append({"ref": r.get("business_ref", "?"), "industry": r.get("industry", ""),
                      "country": r.get("country", ""), "stage": s, "trial_days_left": days_left,
                      "next_help": HELP[s], "priority": score})
    items.sort(key=lambda x: -x["priority"])
    return {"genuine": len(genuine), "excluded_test": len(rows) - len(genuine),
            "funnel": funnel, "priorities": items}


def cmd_activation(path: str) -> int:
    with open(path, encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    missing = [c for c in ACT_COLUMNS if rows and c not in rows[0]]
    if missing:
        print("warning: columns missing (treated as empty): " + ", ".join(missing))
    res = analyse_activation(rows)
    out_dir = os.path.join(MKT, "customer-success", "activation", "records")
    os.makedirs(out_dir, exist_ok=True)
    out = os.path.join(out_dir, f"{dt.date.today()}-activation.md")
    with open(out, "w", encoding="utf-8", newline="\n") as f:
        f.write(f"# Activation analysis {dt.date.today()} (PRIVATE, git-ignored)\n\nSource: {os.path.basename(path)}\n")
        f.write(f"Genuine businesses: {res['genuine']} (excluded test: {res['excluded_test']})\n\n## Funnel\n| Stage | Businesses |\n|---|---|\n")
        for s, n in res["funnel"].items():
            f.write(f"| {s} | {n} |\n")
        f.write("\n## Priority list\n| Ref | Industry | Country | Stage | Trial days left | Next help |\n|---|---|---|---|---|---|\n")
        for i in res["priorities"]:
            f.write(f"| {i['ref']} | {i['industry']} | {i['country']} | {i['stage']} | {i['trial_days_left'] if i['trial_days_left'] is not None else 'unknown'} | {i['next_help']} |\n")
    agg = os.path.join(MKT, "analytics", "activation-latest.json")
    with open(agg, "w", encoding="utf-8") as f:
        json.dump({"date": str(dt.date.today()), "genuine": res["genuine"], "funnel": res["funnel"]}, f, indent=2)
    print(f"Funnel: {res['funnel']}")
    print(f"Private report: {os.path.relpath(out, ROOT)}  Aggregate: {os.path.relpath(agg, ROOT)}")
    return 0


# ── Activation messages (drafts only; the founder sends them personally) ──────
INDUSTRY_TIPS = [
    (("bakery", "cake", "pastry"), "adding your cakes and bakes with prices, so customers can pre-order on WhatsApp"),
    (("restaurant", "takeaway", "food", "cafe", "café", "grill", "kitchen"), "adding your menu with prices, so customers can order on WhatsApp"),
    (("salon", "barber", "beauty", "spa", "nail", "hair"), "adding your services and prices, so customers can ask and book on WhatsApp"),
    (("boutique", "clothing", "fashion", "retail", "shop", "store", "grocery"), "adding your products with prices and stock, so customers can ask and order on WhatsApp"),
]
STAGE_MESSAGES = {
    "Registered": "Hi {name}, it's Tafadzwa, founder of WaziBot. Thanks for signing up {biz}. I noticed setup isn't finished yet. Happy to walk you through it on a short call or here in chat, whichever suits you. The first step is {tip}. Just reply if you'd like a hand.",
    "Onboarding completed": "Hi {name}, Tafadzwa from WaziBot here. You've finished setup for {biz}, nice one. The next step is {tip}. If it helps, send me your price list and I'll show you the quickest way to add it.",
    "Products added": "Hi {name}, Tafadzwa from WaziBot. Your products are in for {biz}. The next step is sharing your WhatsApp link or QR code with customers so they can start a chat. Want me to send you a ready-made message you can post on your status?",
    "WhatsApp configured": "Hi {name}, Tafadzwa from WaziBot. {biz} is set up and ready for customers. Have you had a first customer chat yet? A quick status post with your WhatsApp link or QR usually gets the first one. Happy to help you word it.",
    "First customer conversation": "Hi {name}, Tafadzwa from WaziBot. I can see customers have started chatting with {biz}. Is everything answering the way you want? If you'd like, I can check your prices, delivery and payment options with you so chats turn into orders.",
    "First order/booking": "Hi {name}, Tafadzwa from WaziBot. Congratulations on your first orders through WaziBot. How has it been so far? I'd love to hear what works and what doesn't, so I can keep improving it for {biz}.",
    "Weekly active": "Hi {name}, Tafadzwa from WaziBot. Thanks for using WaziBot every week at {biz}. Is there anything slowing you down or anything you wish it did? Your feedback goes straight into what I build next.",
}
TRIAL_LINE = " Your free trial ends on {date}; if you'd like help choosing what's next, just ask."


def _tip(industry: str) -> str:
    low = (industry or "").lower()
    for keys, tip in INDUSTRY_TIPS:
        if any(k in low for k in keys):
            return tip
    return "adding your main products or services with prices"


def _norm_contact(v: str) -> str:
    v = (v or "").strip().lower()
    digits = re.sub(r"\D", "", v)
    return digits[-9:] if len(digits) >= 9 else v


def prepare_activation_messages(rows: list[dict], today: dt.date | None = None, limit: int = 25) -> dict:
    today = today or dt.date.today()
    excluded = {"test": 0, "opted_out": 0, "duplicate": 0, "paying": 0, "over_limit": 0}
    seen, msgs = set(), []
    scored = analyse_activation(rows, today)["priorities"]
    by_ref = {r.get("business_ref", "?"): r for r in rows}
    test_refs = {r.get("business_ref") for r in rows if _yes(r.get("is_test", ""))}
    excluded["test"] = len(test_refs)
    for item in scored:
        r = by_ref.get(item["ref"], {})
        if _yes(r.get("marketing_opt_out", "")) or _yes(r.get("do_not_contact", "")):
            excluded["opted_out"] += 1
            continue
        key = _norm_contact(r.get("contact", "")) or None
        if (r.get("duplicate_of") or "").strip() or (key and key in seen):
            excluded["duplicate"] += 1
            continue
        if item["stage"] == "Paying":
            excluded["paying"] += 1
            continue
        if len(msgs) >= limit:
            excluded["over_limit"] += 1
            continue
        if key:
            seen.add(key)
        name = (r.get("owner_first_name") or "").strip() or "there"
        biz = (r.get("business_name") or "").strip()
        text = STAGE_MESSAGES[item["stage"]].format(name=name, biz=(f"for {biz}" if item["stage"] == "Registered" and biz else biz or "your business"), tip=_tip(r.get("industry", "")))
        text = text.replace("Thanks for signing up your business", "Thanks for signing up")
        if item["trial_days_left"] is not None and 0 <= item["trial_days_left"] <= 7:
            text += TRIAL_LINE.format(date=str(r.get("trial_ends", ""))[:10])
        msgs.append({"ref": item["ref"], "segment": item["stage"], "channel": r.get("preferred_channel", "") or "WhatsApp or email (founder chooses)", "message": text})
    segments = {}
    for m in msgs:
        segments[m["segment"]] = segments.get(m["segment"], 0) + 1
    return {"messages": msgs, "excluded": excluded, "segments": segments}


def cmd_activation_messages(path: str, limit: int) -> int:
    with open(path, encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    res = prepare_activation_messages(rows, limit=limit)
    out_dir = os.path.join(MKT, "customer-success", "activation", "records")
    os.makedirs(out_dir, exist_ok=True)
    out = os.path.join(out_dir, f"{dt.date.today()}-activation-messages.md")
    with open(out, "w", encoding="utf-8", newline="\n") as f:
        f.write(f"# Activation messages {dt.date.today()} (PRIVATE, git-ignored, DRAFTS: the founder sends each one personally)\n\n")
        f.write(f"Prepared: {len(res['messages'])} · Excluded: {res['excluded']}\n\nSegments: {res['segments']}\n\n")
        f.write("Send from your own WhatsApp (Super Admin outreach page opens a pre-filled wa.me link) or the portal support email. Edit freely. Nothing here is sent automatically.\n\n")
        for m in res["messages"]:
            f.write(f"## {m['ref']} · {m['segment']}\nChannel: {m['channel']}\n\n> {m['message']}\n\n- [ ] sent (date: ) · reply: \n\n")
    print(f"{len(res['messages'])} drafts; excluded {res['excluded']}; segments {res['segments']}")
    print(f"Private file: {os.path.relpath(out, ROOT)}")
    return 0


# ── Dashboard ────────────────────────────────────────────────────────────────
def _baseline() -> list[list[str]]:
    p = os.path.join(MKT, "analytics", "BASELINE.md")
    rows = []
    if os.path.exists(p):
        for ln in open(p, encoding="utf-8"):
            if ln.startswith("|") and not ln.startswith("|---") and not ln.startswith("| Metric"):
                rows.append([c.strip() for c in ln.strip().strip("|").split("|")])
    return rows


def render_dashboard() -> str:
    e = html.escape
    counts = pipeline_counts()
    act = {}
    ap = os.path.join(MKT, "analytics", "activation-latest.json")
    if os.path.exists(ap):
        act = json.load(open(ap, encoding="utf-8"))
    base = _baseline()
    _, qrows = read_queue()
    stop = os.path.exists(os.path.join(MKT, "STOP"))

    def val(v: str) -> str:
        v = v or "unavailable"
        cls = "na" if v.lower().startswith("unavailable") else ""
        return f'<span class="{cls}">{e(v)}</span>'

    base_html = "".join(f"<tr><td>{e(r[0])}</td><td>{val(r[1] if len(r) > 1 else '')}</td><td>{e(r[2] if len(r) > 2 else '')}</td><td>{e(r[3] if len(r) > 3 else '')}</td></tr>" for r in base)
    funnel_html = "".join(f"<tr><td>{e(k)}</td><td>{v}</td></tr>" for k, v in act.get("funnel", {}).items()) or '<tr><td colspan="2" class="na">unavailable: run mkt.py activation with a fresh export</td></tr>'
    queue_html = "".join(f"<tr><td>{e(r[0])}</td><td>{e(r[1])}</td><td>{e(r[2])}</td><td>{e(r[3])}</td><td>{e(r[4])}</td><td>{e(r[5])}</td><td>{e(r[6]) or '<b>waiting</b>'}</td></tr>" for r in qrows) or '<tr><td colspan="7" class="na">queue empty</td></tr>'
    cards = "".join(f'<div class="card"><div class="n">{v}</div><div class="l">{e(k.replace("_", " "))}</div></div>' for k, v in counts.items())
    unavailable = ["Website visitors (no web analytics)", "Registrations by source (no UTM capture: ENG-REQ-002)",
                   "Cost per registration", "Followers / reach / engagement (paste insights)", "Trial-to-paid conversion", "MRR (needs Stripe figure)"]
    return f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>WaziBot marketing dashboard</title>
<meta name="viewport" content="width=device-width,initial-scale=1">
<style>body{{font-family:'DM Sans',system-ui,sans-serif;background:#0a0f0d;color:#e8f5e9;margin:0;padding:24px;}}
h1{{font-family:Syne,system-ui,sans-serif;margin:0 0 4px}}h2{{font-size:16px;margin:28px 0 8px;color:#22c55e}}
.sub{{color:#6b8f71;font-size:13px}}.cards{{display:flex;flex-wrap:wrap;gap:12px}}.card{{background:#111a15;border:1px solid #1f3025;border-radius:12px;padding:14px 18px;min-width:120px}}
.n{{font-size:26px;font-weight:800}}.l{{color:#6b8f71;font-size:12px}}table{{border-collapse:collapse;width:100%;font-size:13px}}
td,th{{border-bottom:1px solid #1f3025;padding:6px 8px;text-align:left}}.na{{color:#f59e0b}}.stop{{background:#ef4444;color:#fff;padding:8px 12px;border-radius:8px;display:inline-block}}</style></head><body>
<h1>WaziBot marketing</h1><div class="sub">Generated {dt.datetime.now():%Y-%m-%d %H:%M} from files in marketing/. Unknown numbers show as unavailable, never 0.</div>
{'<p class="stop">PAUSED: marketing/STOP exists</p>' if stop else ''}
<h2>Content operations</h2><div class="cards">{cards}</div>
<h2>Activation funnel {e(act.get('date', ''))}</h2><table><tr><th>Stage</th><th>Businesses</th></tr>{funnel_html}</table>
<h2>Baseline and conversion</h2><table><tr><th>Metric</th><th>Value</th><th>As of</th><th>Source</th></tr>{base_html}</table>
<h2>Not yet measurable</h2><ul>{''.join(f'<li class="na">{e(u)}</li>' for u in unavailable)}</ul>
<h2>Approval queue</h2><table><tr><th>ID</th><th>Title</th><th>Channel</th><th>Date</th><th>Score</th><th>QA</th><th>Founder</th></tr>{queue_html}</table>
</body></html>"""


def cmd_dashboard() -> int:
    out_dir = os.path.join(MKT, "dashboard")
    os.makedirs(out_dir, exist_ok=True)
    out = os.path.join(out_dir, "index.html")
    with open(out, "w", encoding="utf-8", newline="\n") as f:
        f.write(render_dashboard())
    print(f"wrote {os.path.relpath(out, ROOT)}")
    return 0


# ── Approval pack ────────────────────────────────────────────────────────────
def _week_index_times() -> dict[str, tuple[str, str, str]]:
    """Content ID -> (date, CAT / Warsaw time, format) from content/scheduled/*week-index.md."""
    out = {}
    d = os.path.join(MKT, "content", "scheduled")
    if not os.path.isdir(d):
        return out
    for name in sorted(os.listdir(d)):
        if not name.endswith("week-index.md"):
            continue
        for ln in open(os.path.join(d, name), encoding="utf-8"):
            cells = [c.strip() for c in ln.strip().strip("|").split("|")]
            if len(cells) >= 5 and CONTENT_ID.fullmatch(cells[4]):
                out[cells[4]] = (cells[0], cells[1], cells[3])
    return out


def _find_brief(cid: str, draft_text: str) -> str:
    adir = os.path.join(MKT, "assets")
    hits = []
    for root, _, files in os.walk(adir):
        for f in files:
            if f.endswith(".md") and f.startswith(cid):
                hits.append(os.path.join(root, f))
    if not hits:  # reuse items (TikTok) and Stories point at another brief
        for root, _, files in os.walk(adir):
            for f in files:
                if not f.endswith("BRIEF.md"):
                    continue
                p = os.path.join(root, f)
                body = open(p, encoding="utf-8").read()
                if cid in body:
                    hits.append(p)
        m = re.search(r"\bMKT-\d{8}-IG-1\b", _field(draft_text, "Suggested visual") + _field(draft_text, "Platform"))
        if not hits and m:
            hits = [p for p in (os.path.join(r, f) for r, _, fs in os.walk(adir) for f in fs) if os.path.basename(p).startswith(m.group(0))]
        if not hits and "stor" in _field(draft_text, "Platform").lower():
            p = os.path.join(adir, "images", "STORIES-TEMPLATE-BRIEF.md")
            hits = [p] if os.path.exists(p) else []
    return os.path.relpath(hits[0], ROOT).replace("\\", "/") if hits else "no brief (text-only item)"


def build_pack(statuses=("approved", "approved with corrections")) -> tuple[str, list[str]]:
    _, rows = read_queue()
    times = _week_index_times()
    ids, parts = [], []
    for r in rows:
        if not r[5].lower() in statuses or r[6]:
            continue
        cid = r[0]
        src = _find_file(cid, "drafts")
        if not src:
            continue
        text = open(src, encoding="utf-8").read()
        errors, _ = lint_text(text)
        if errors:
            continue  # never offer an item that fails the checker
        ids.append(cid)
        date, when, fmt = times.get(cid, (r[3], "time not set", ""))
        link = (re.search(r"https://wazibothq\.com/[^\s)>\]`\"']+", text) or [None])[0] or "no link"
        copy = _copy_section(text).strip()
        parts.append(
            f"## {cid}: {r[1]}\n\n"
            f"| | |\n|---|---|\n| When | {date}, {when} (CAT / Warsaw) |\n| Channel / format | {r[2]} · {fmt or _field(text, 'Platform')} |\n"
            f"| Audience | {_field(text, 'Audience')} |\n| Call to action | {_field(text, 'CTA')} |\n| Tracking link | {link} |\n"
            f"| Visual / video brief | {_find_brief(cid, text)} |\n| QA | {r[5]}, score {r[4]} |\n| Draft file | {os.path.relpath(src, ROOT).replace(chr(92), '/')} |\n\n"
            f"### Final copy\n\n{copy}\n")
    head = (f"# Approval pack: {len(ids)} items ({dt.date.today()})\n\n"
            "Only QA-approved items that also pass the automatic checker are listed. Blocked items and items needing your review are not included.\n\n"
            "**Approve all of them in one go** (PowerShell, from the project folder):\n\n```powershell\n"
            f"python marketing/tools/mkt.py approve {' '.join(ids)} --by founder\n```\n\n"
            "To approve only some, delete the IDs you don't want from that line, or tell Claude e.g. \"approve all except MKT-20261213-TT-1\".\n\n---\n\n")
    return head + "\n---\n\n".join(parts), ids


def cmd_pack() -> int:
    text, ids = build_pack()
    out_dir = os.path.join(MKT, "reports", "approval")
    os.makedirs(out_dir, exist_ok=True)
    out = os.path.join(out_dir, f"{dt.date.today()}-approval-pack.md")
    with open(out, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    print(f"{len(ids)} items -> {os.path.relpath(out, ROOT)}")
    return 0


# ── Scheduled-job guard ──────────────────────────────────────────────────────
JOBS = {"weekly-content", "weekly-report"}
LOCK_STALE_HOURS = 6
RUN_LOG_HEADER = ("# Scheduled job run log\n\n"
                  "| Time (local) | Job | Week | Event | Note |\n|---|---|---|---|---|\n")


def _auto_dir() -> str:
    d = os.path.join(MKT, "automation")
    os.makedirs(os.path.join(d, "locks"), exist_ok=True)
    return d


def _log_run(job: str, week: str, event: str, note: str = "", now: dt.datetime | None = None) -> None:
    p = os.path.join(_auto_dir(), "RUN_LOG.md")
    if not os.path.exists(p):
        with open(p, "w", encoding="utf-8", newline="\n") as f:
            f.write(RUN_LOG_HEADER)
    now = now or dt.datetime.now()
    note = note.replace("|", "/").replace("\n", " ")[:200]
    with open(p, "a", encoding="utf-8", newline="\n") as f:
        f.write(f"| {now:%Y-%m-%d %H:%M} | {job} | {week} | {event} | {note} |\n")


def _done_weeks(job: str) -> set[str]:
    p = os.path.join(_auto_dir(), "RUN_LOG.md")
    done = set()
    if os.path.exists(p):
        for ln in open(p, encoding="utf-8"):
            cells = [c.strip() for c in ln.strip().strip("|").split("|")]
            if len(cells) >= 4 and cells[1] == job and cells[3] == "done":
                done.add(cells[2])
    return done


def job_target(job: str, now: dt.datetime) -> tuple[str | None, str]:
    """(week key or None if the run is too late to be useful, explanation)."""
    d = now.date()
    wd = d.weekday()  # Mon=0 … Sun=6
    if job == "weekly-content":
        # Scheduled Sunday 17:00 for the week starting the next day.
        if wd == 6:
            monday = d + dt.timedelta(days=1)
        elif wd in (0, 1):  # missed run caught up Mon/Tue: plan the rest of the current week
            monday = d - dt.timedelta(days=wd)
        else:
            return None, "missed: too late to plan this week (Wed–Sat); next run is Sunday, or run /marketing-weekly by hand"
        return f"{monday.isocalendar()[0]}-W{monday.isocalendar()[1]:02d}", f"plan week starting {monday}"
    if job == "weekly-report":
        # Scheduled Friday 16:00 for the current week; late runs on Sat/Sun still cover it; Mon–Thu covers last week.
        ref = d if wd >= 4 else d - dt.timedelta(days=7)
        iso = ref.isocalendar()
        return f"{iso[0]}-W{iso[1]:02d}", f"report on week {iso[0]}-W{iso[1]:02d}"
    raise SystemExit(f"unknown job {job}")


def job_start(job: str, now: dt.datetime | None = None, force: bool = False) -> dict:
    if job not in JOBS:
        raise SystemExit(f"unknown job {job}; known: {sorted(JOBS)}")
    now = now or dt.datetime.now()
    if os.path.exists(os.path.join(MKT, "STOP")):
        _log_run(job, "-", "skipped", "marketing/STOP exists", now)
        return {"action": "skip", "reason": "paused: marketing/STOP exists"}
    week, why = job_target(job, now)
    if week is None and not force:
        _log_run(job, "-", "skipped", why, now)
        return {"action": "skip", "reason": why}
    if week is None:
        iso = now.date().isocalendar()
        week, why = f"{iso[0]}-W{iso[1]:02d}", "forced run for current week"
    if week in _done_weeks(job) and not force:
        _log_run(job, week, "skipped", "already done for this week (duplicate prevented)", now)
        return {"action": "skip", "reason": f"already done for {week}", "week": week}
    lock = os.path.join(_auto_dir(), "locks", f"{job}-{week}.lock")
    if os.path.exists(lock):
        age_h = (now.timestamp() - os.path.getmtime(lock)) / 3600
        if 0 <= age_h < LOCK_STALE_HOURS:
            _log_run(job, week, "skipped", f"another run started {age_h:.1f}h ago (lock)", now)
            return {"action": "skip", "reason": "another run is in progress", "week": week}
        _log_run(job, week, "stale-lock", f"previous run left a {age_h:.1f}h-old lock; treated as failed", now)
    with open(lock, "w", encoding="utf-8") as f:
        f.write(now.isoformat())
    os.utime(lock, (now.timestamp(), now.timestamp()))
    _log_run(job, week, "started", why, now)
    return {"action": "run", "week": week, "reason": why}


def job_finish(job: str, week: str, status: str, note: str = "", now: dt.datetime | None = None) -> None:
    if status not in ("done", "failed"):
        raise SystemExit("status must be done or failed")
    _log_run(job, week, status, note, now)
    lock = os.path.join(_auto_dir(), "locks", f"{job}-{week}.lock")
    if os.path.exists(lock):
        os.remove(lock)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="mkt")
    sub = ap.add_subparsers(dest="cmd", required=True)
    u = sub.add_parser("utm")
    for a in ("source", "medium", "campaign"):
        u.add_argument(f"--{a}", required=True)
    u.add_argument("--content", default="")
    u.add_argument("--term", default="")
    u.add_argument("--path", default="/signup")
    sub.add_parser("lint").add_argument("files", nargs="*")
    sub.add_parser("status")
    for d in ("approve", "reject"):
        p = sub.add_parser(d)
        p.add_argument("ids", nargs="+")
        p.add_argument("--by", required=True)
        p.add_argument("--note", default="")
    p = sub.add_parser("published")
    p.add_argument("id")
    p.add_argument("--url", default="")
    sub.add_parser("activation").add_argument("csv")
    sub.add_parser("dashboard")
    sub.add_parser("pack")
    am = sub.add_parser("activation-messages")
    am.add_argument("csv")
    am.add_argument("--max", type=int, default=25)
    j = sub.add_parser("job")
    j.add_argument("op", choices=["start", "finish", "log"])
    j.add_argument("job", nargs="?", default="")
    j.add_argument("--week", default="")
    j.add_argument("--status", default="")
    j.add_argument("--note", default="")
    j.add_argument("--force", action="store_true")
    a = ap.parse_args(argv)
    if a.cmd == "job":
        if a.op == "log":
            p = os.path.join(_auto_dir(), "RUN_LOG.md")
            print(open(p, encoding="utf-8").read() if os.path.exists(p) else "no runs yet")
            return 0
        if a.op == "start":
            res = job_start(a.job, force=a.force)
            print(json.dumps(res))
            return 0 if res["action"] == "run" else 3
        if not a.week:
            raise SystemExit("--week is required for finish")
        job_finish(a.job, a.week, a.status, a.note)
        print(f"{a.job} {a.week}: {a.status}")
        return 0
    if a.cmd == "utm":
        try:
            print(build_utm(a.source, a.medium, a.campaign, a.content, a.term, a.path))
            return 0
        except UTMError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
    if a.cmd == "lint":
        return cmd_lint(a.files)
    if a.cmd == "status":
        return cmd_status()
    if a.cmd in ("approve", "reject"):
        if a.cmd == "reject" and not a.note:
            raise SystemExit("a reason (--note) is required to reject")
        failed = 0
        for cid in a.ids:
            try:
                cmd_decide(cid, a.cmd, a.by, a.note)
            except SystemExit as exc:
                failed += 1
                print(f"{cid}: not {a.cmd}d ({exc})")
        print(f"{len(a.ids) - failed} {a.cmd}d, {failed} refused")
        return 1 if failed else 0
    if a.cmd == "published":
        return cmd_published(a.id, a.url)
    if a.cmd == "activation":
        return cmd_activation(a.csv)
    if a.cmd == "dashboard":
        return cmd_dashboard()
    if a.cmd == "pack":
        return cmd_pack()
    if a.cmd == "activation-messages":
        return cmd_activation_messages(a.csv, min(a.max, 25))
    return 1


if __name__ == "__main__":
    sys.exit(main())
