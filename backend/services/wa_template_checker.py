"""
services/wa_template_checker.py: rule-based check of a WhatsApp message template draft.

Pure function: no network, database, LLM or logging, and nothing is stored. It flags common problems only.
It cannot promise approval; Meta decides. Rules come from Meta's template pages as read on RULES_DATE;
review them when those pages change. Messages never echo the caller's text.

"error" findings are rules Meta states. "warning" findings are documented risks without a precise number,
or WaziBot's own heuristics ("our threshold"). Every regex here is linear: no nested or overlapping repeats.
"""
from __future__ import annotations

import re
from typing import Optional

RULES_DATE = "2026-12-19"
DISCLAIMER = "This checks common rules only. It cannot promise approval; Meta decides."
ENGLISH_ONLY_NOTE = " Wording checks are English only and were not applied to this draft."

NAME_MAX = 512
BODY_MAX = 1024
HEADER_MAX = 60
FOOTER_MAX = 60
BUTTON_TEXT_MAX = 40
URL_MAX = 2000
BUTTONS_MAX = 10
BUTTON_TYPE_MAX = {"url": 2, "phone": 1, "copy_code": 1}
AUTH_VALUE_MAX = 15
MANY_EMOJI = 5                      # our threshold: more than this many across header, body and footer

_NAME = re.compile(r"[a-z0-9_]+")
_VAR = re.compile(r"\{\{([^{}]*)\}\}")
_POSITIONAL = re.compile(r"[0-9]+")
_NAMED = re.compile(r"[a-z_][a-z0-9_]*")
_URL_IN_TEXT = re.compile(
    r"https?://|www\.|(?<![a-z0-9-])[a-z0-9-]{1,63}\.(?:com|net|org|io|ly|co|me|app|africa|pl)(?![a-z0-9])", re.IGNORECASE)
_PROMO = re.compile(
    r"\b(?:discount(?:s|ed)?|sales?(?![ \t]receipt)|offers?|(?<!feel )free|promo(?:s|tion|tions|tional)?|deals?|coupons?"
    r"|limited time|buy now|shop now|percent off)\b|%[ \t]{0,3}off\b", re.IGNORECASE)
_SINGLE_BRACE = re.compile(r"\{[0-9]{1,6}\}")
_OPT_OUT = re.compile(r"\b(?:stop|unsubscribe|opt[ -]?out)\b", re.IGNORECASE)
_WORD = re.compile(r"[^\W_]+")
_GREETINGS = {"hi", "hello", "hey", "dear", "greetings", "there", "good", "morning", "afternoon", "evening"}


def _finding(code: str, severity: str, field: str, message: str) -> dict:
    return {"code": code, "severity": severity, "field": field, "message": message}


def _variables(text: str) -> list:
    """Variable names in order of first appearance."""
    return list(dict.fromkeys(m.group(1) for m in _VAR.finditer(text)))


def _bad_syntax(text: str) -> bool:
    names = [m.group(1) for m in _VAR.finditer(text)]
    if any(not (_POSITIONAL.fullmatch(n) or _NAMED.fullmatch(n)) for n in names):
        return True
    if len({bool(_POSITIONAL.fullmatch(n)) for n in names}) > 1:   # numbered and named mixed
        return True
    rest = _VAR.sub("\x00", text)
    if _SINGLE_BRACE.search(rest):                                  # {1} instead of {{1}}
        return True
    return any(token in rest for token in ("{{", "}}", "{\x00", "\x00}"))


def _bad_sequence(text: str) -> bool:
    numbers = {int(n) for n in _variables(text) if _POSITIONAL.fullmatch(n) and len(n) <= 6}
    too_big = any(_POSITIONAL.fullmatch(n) and len(n) > 6 for n in _variables(text))
    return too_big or numbers != set(range(1, len(numbers) + 1))


def _emoji_count(text: str) -> int:
    count = joiners = 0
    for ch in text:
        c = ord(ch)
        if c == 0x200D:
            joiners += 1
        elif (0x1F000 <= c <= 0x1FAFF and not 0x1F3FB <= c <= 0x1F3FF) or 0x2600 <= c <= 0x27BF \
                or 0x2B00 <= c <= 0x2BFF or 0x23E9 <= c <= 0x23FA or c in (0x231A, 0x231B):
            count += 1
    return max(count - joiners, 1 if count else 0)


def _is_english(language: str) -> bool:
    lang = language.strip().lower().replace("-", "_")
    return not lang or lang == "en" or lang.startswith("en_")


def _check_body(body: str, english: bool, authentication: bool = False) -> list:
    out = []
    if not body.strip():
        return [_finding("body_required", "error", "body", "The message body is required.")]
    if len(body) > BODY_MAX:
        out.append(_finding("body_length", "error", "body", f"The body can be at most {BODY_MAX} characters."))

    stripped = body.strip()
    matches = list(_VAR.finditer(stripped))
    if not matches:
        words = [w.lower() for w in _WORD.findall(stripped)]
        if english and words and all(w in _GREETINGS for w in words):
            out.append(_finding("unclear_content", "warning", "body",
                                "The body is only a greeting. Say what the message is about."))
        return out

    # Meta's preset authentication wording starts with the code variable, so that category is exempt.
    if not authentication and (matches[0].start() == 0 or matches[-1].end() == len(stripped)):
        out.append(_finding("variable_at_edge", "error", "body", "The body cannot start or end with a variable."))
    if any(not stripped[a.end():b.start()].strip() for a, b in zip(matches, matches[1:])):
        out.append(_finding("adjacent_variables", "warning", "body",
                            "Two variables sit next to each other. Put some fixed text between them."))
    if english:
        words = [w.lower() for w in _WORD.findall(_VAR.sub(" ", stripped))]
        count = len(matches)
        if len(words) < 2 * count + 1:
            out.append(_finding("many_variables_for_length", "warning", "body",
                                "There are many variables for this much text. Our threshold is at least "
                                "2 fixed words per variable, plus 1."))
        if len(words) <= count or all(w in _GREETINGS for w in words):
            out.append(_finding("unclear_content", "warning", "body",
                                "The body is mostly variables or a bare greeting. Say what the message is about."))
    return out


def _check_buttons(buttons: list) -> list:
    out = []
    types = [b.get("type") for b in buttons]
    if any(len(b.get("text") or "") > BUTTON_TEXT_MAX for b in buttons):
        out.append(_finding("button_text_length", "error", "buttons",
                            f"Button text can be at most {BUTTON_TEXT_MAX} characters."))
    if len(buttons) > BUTTONS_MAX or any(types.count(kind) > limit for kind, limit in BUTTON_TYPE_MAX.items()):
        out.append(_finding("button_counts", "error", "buttons",
                            "Too many buttons. The limits are 10 in total, 2 URL, 1 phone and 1 copy code."))
    quick = [i for i, kind in enumerate(types) if kind == "quick_reply"]
    if quick and quick[-1] - quick[0] + 1 != len(quick):
        out.append(_finding("button_grouping", "error", "buttons", "Keep all quick reply buttons together."))
    for button in buttons:
        kind = button.get("type")
        url = button.get("url") or ""
        if (kind != "copy_code" and not (button.get("text") or "").strip()) or (
                kind == "url" and not url.lower().startswith(("https://", "http://"))):
            out.append(_finding("button_incomplete", "error", "buttons",
                                "Every button needs text, and a URL button needs a link starting with https://."))
            break
    for button in buttons:
        url = button.get("url") or ""
        if button.get("type") != "url" or not url:
            continue
        found = list(_VAR.finditer(url))
        if len(url) > URL_MAX or len(found) > 1 or (found and found[0].end() != len(url)):
            out.append(_finding("url_variable", "error", "buttons",
                                f"A button URL can be at most {URL_MAX} characters, with at most one variable, "
                                "placed at the very end."))
            break
    return out


def check_template(category: str, body: str, name: Optional[str] = None, language: Optional[str] = None,
                   header: Optional[str] = None, footer: Optional[str] = None,
                   buttons: Optional[list] = None, samples: Optional[list] = None,
                   header_sample: Optional[str] = None) -> dict:
    """`buttons` are dicts {type, text, url?}. `samples` follow the body variables' order of first appearance."""
    body = (body or "").replace("\r\n", "\n")
    header = (header or "").replace("\r\n", "\n")
    footer = (footer or "").replace("\r\n", "\n")
    buttons = buttons or []
    samples = samples or []
    english = _is_english(language or "")
    texts = (("header", header), ("body", body), ("footer", footer))
    urls = [b.get("url") or "" for b in buttons if b.get("type") == "url"]
    findings = []

    if name and (len(name) > NAME_MAX or not _NAME.fullmatch(name)):
        findings.append(_finding("name_format", "error", "name",
                                 f"Use only lowercase letters, digits and underscores, at most {NAME_MAX} characters."))
    findings += _check_body(body, english, category == "authentication")

    if len(header) > HEADER_MAX:
        findings.append(_finding("header_length", "error", "header",
                                 f"The header can be at most {HEADER_MAX} characters."))
    if len(_VAR.findall(header)) > 1:
        findings.append(_finding("header_variables", "error", "header", "The header can have at most 1 variable."))
    if len(footer) > FOOTER_MAX:
        findings.append(_finding("footer_length", "error", "footer",
                                 f"The footer can be at most {FOOTER_MAX} characters."))
    if _VAR.search(footer):
        findings.append(_finding("footer_variables", "error", "footer", "The footer cannot have variables."))

    findings += _check_buttons(buttons)

    for field, text in texts + tuple(("buttons", u) for u in urls):
        if _bad_syntax(text):
            findings.append(_finding("variable_syntax", "error", field,
                                     "Write variables as {{1}} or {{lower_case}}, with matching braces, "
                                     "and do not mix numbered and named variables."))
    for field, text in texts[:2]:
        if _bad_sequence(text):
            findings.append(_finding("variable_sequence", "error", field,
                                     "Numbered variables must run 1, 2, 3 with no gaps."))

    if any(i >= len(samples) or not samples[i].strip() for i in range(len(_variables(body)))):
        findings.append(_finding("sample_missing", "error", "samples", "Add a sample value for every body variable."))
    header_sample = (header_sample or "").strip()
    if _VAR.search(header) and not header_sample:
        findings.append(_finding("sample_missing", "error", "header_sample", "Add a sample value for the header variable."))
    if any(ch in value for value in samples + [header_sample] for ch in "#$%"):
        findings.append(_finding("sample_characters", "error", "samples",
                                 "Sample values cannot contain #, $ or %."))

    emoji = sum(_emoji_count(text) for _, text in texts)
    if category == "authentication":
        visible = [text for _, text in texts] + [b.get("text") or "" for b in buttons]
        problems = (
            (urls or any(_URL_IN_TEXT.search(t) for t in visible + samples), "no links"),
            (any(_emoji_count(t) for t in visible + samples), "no emoji"),
            (any(len(v) > AUTH_VALUE_MAX for v in samples), f"values of at most {AUTH_VALUE_MAX} characters"),
        )
        broken = [label for bad, label in problems if bad]
        if broken:
            findings.append(_finding("auth_content", "error", "category",
                                     "Authentication templates allow " + ", ".join(broken) + "."))
    if emoji > MANY_EMOJI:
        findings.append(_finding("many_emoji", "warning", "body",
                                 f"There are many emoji. Our threshold is {MANY_EMOJI} per template."))

    if english:
        wording = " \n".join([header, body, footer] + [b.get("text") or "" for b in buttons])
        if category == "utility" and _PROMO.search(wording):
            findings.append(_finding("utility_looks_promotional", "warning", "category",
                                     "This reads like a promotion (our English word list). Meta may treat it as "
                                     "marketing rather than utility."))
        if category == "marketing" and body.strip() and not _OPT_OUT.search(wording):
            findings.append(_finding("marketing_note", "warning", "footer",
                                     "Our suggestion, not a Meta approval rule: tell customers how to opt out, "
                                     "for example \"Reply STOP to opt out\"."))

    return {
        "result": "likely_issues" if any(f["severity"] == "error" for f in findings) else "no_common_issues_found",
        "findings": findings,
        "rules_date": RULES_DATE,
        "disclaimer": DISCLAIMER if english else DISCLAIMER + ENGLISH_ONLY_NOTE,
    }
