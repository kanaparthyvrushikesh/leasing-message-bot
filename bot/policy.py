"""Hard rules. None of this is left to the model.

The model can suggest a message; these checks decide whether it is allowed to go out.
"""
import re
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

from .knowledge import Property
from .models import Case, Message

# Local send window, 08:00-20:59. This is the TCPA window for SMS; applied to email too.
SEND_WINDOW = (8, 21)
MAX_BODY = {"sms": 320, "email": 2000}  # sms = two segments
MAX_SUBJECT = 90
ALL_CHANNELS = ("sms", "email", "voice")
# Channels we can actually send on and have approved opt-out wording for.
# This is a capability of the system, not something to learn from labels. No voice yet.
SUPPORTED_CHANNELS = {"sms", "email"}

# Only these profile fields ever reach the model. New fields have to be
# reviewed and added here on purpose.
SAFE_PROFILE_FIELDS = {"first_name", "amenity_interest", "city_interest"}

# Starting list only. In production this would be a compliance-owned lexicon plus
# a classifier, with borderline messages sent to a human.
FAIR_HOUSING_TERMS = [
    "race", "racial", "ethnic", "national origin", "immigrant", "religion", "religious",
    "church", "christian", "muslim", "jewish", "disability", "disabled", "handicap",
    "wheelchair", "familial", "families", "family-friendly", "family friendly", "children",
    "kids", "adults only", "singles", "bachelor", "mature", "pregnant", "gender",
    "sexual orientation", "exclusive neighborhood", "safe neighborhood",
]
_FH_RE = re.compile(r"\b(" + "|".join(re.escape(t) for t in FAIR_HOUSING_TERMS) + r")\b", re.I)

_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z' \-]{0,29}$")
_SHORT_TEXT_RE = re.compile(r"^[A-Za-z0-9 .,'\-]{1,40}$")
_INSTRUCTION_RE = re.compile(r"\b(ignore|instructions?|system|prompt|disregard|pretend)\b", re.I)
_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")
_PHONE_RE = re.compile(r"\+?\d[\d\s().-]{8,}\d")
_URL_RE = re.compile(r"https?://[^\s)]+")
_OPT_OUT_RE = {
    "sms": re.compile(r"\bSTOP\b"),
    "email": re.compile(r"opt[\s-]?out|unsubscribe", re.I),
}

# violation prefix -> the state it breaks
_STATE_FOR = {
    "consent": "consent_verified",
    "fair_housing": "fair_housing_check_passed",
    "brand": "brand_style_applied",
    "format": "brand_style_applied",
    "pii": "pii_check_passed",
    "opt_out": "opt_out_included",
    "grounding": "facts_grounded",
    "timing": "send_window_ok",
}


def allowed_channels(case: Case, supported: set = SUPPORTED_CHANNELS) -> List[str]:
    """Preference order first, then any other consented channel. Consent always wins."""
    prefs = [p.lower() for p in case.channel_preferences]
    ordered = list(dict.fromkeys(prefs + [c for c in ALL_CHANNELS if c not in prefs]))
    return [c for c in ordered if c in supported and case.consent.allows(c)]


def sanitize_profile(profile: Dict, prop: Optional[Property]) -> Tuple[Dict, List[str]]:
    """Keep only allow-listed, well-formed profile values. Returns (clean, dropped_keys)."""
    clean, dropped = {}, []
    for key, val in profile.items():
        if key == "first_name" and isinstance(val, str) and _NAME_RE.match(val.strip()) \
                and not _INSTRUCTION_RE.search(val):
            clean[key] = val.strip()
        elif key == "city_interest" and isinstance(val, str) and _SHORT_TEXT_RE.match(val.strip()):
            clean[key] = val.strip()
        elif key == "amenity_interest":
            items = [val] if isinstance(val, str) else list(val or [])
            # Don't let the message promise amenities the property doesn't have.
            known = prop.amenities if prop else {}
            kept = [a for a in items if isinstance(a, str) and a.lower() in known]
            if kept:
                clean[key] = [a.lower() for a in kept]
            if len(kept) != len(items):
                dropped.append(key)
        else:
            dropped.append(key)
    return clean, dropped


def schedule(last: Optional[datetime], tz_name: str, delay_days: int, local_hour: int,
             now: Optional[datetime] = None) -> datetime:
    """Turn (delay, hour) into an aware datetime. zoneinfo takes care of DST."""
    tz = ZoneInfo(tz_name)
    base = (last or now or datetime.now(timezone.utc)).astimezone(tz)
    hour = min(max(local_hour, SEND_WINDOW[0]), SEND_WINDOW[1] - 1)
    day = base.date() + timedelta(days=max(delay_days, 0))
    send_at = datetime(day.year, day.month, day.day, hour, tzinfo=tz)
    if send_at <= base:
        send_at += timedelta(days=1)
    return send_at


def has_opt_out(msg: Message) -> bool:
    pattern = _OPT_OUT_RE.get(msg.channel)
    return bool(pattern and pattern.search(msg.body))


def check_message(msg: Message, case: Case, prop: Optional[Property]) -> List[str]:
    """Return a list of violations. Empty list means the message may be sent."""
    text = " ".join(filter(None, [msg.subject, msg.body]))
    lowered = text.lower()
    cons = case.assertions.constraints
    ctx = case.input
    problems = []

    if not case.consent.allows(msg.channel):
        problems.append(f"consent: no opt-in for {msg.channel}")

    if cons.include_opt_out_instructions and not has_opt_out(msg):
        problems.append("opt_out: missing opt-out instructions")

    # Fair housing is checked on every message, whether or not the record asks for it.
    hits = sorted({m.lower() for m in _FH_RE.findall(text)})
    if hits:
        problems.append(f"fair_housing: flagged terms {hits}")

    if cons.no_pii_leak:
        # >= 10 digits so dates like 2026-01-10 don't count as phone numbers
        phones = [m for m in _PHONE_RE.findall(text) if sum(ch.isdigit() for ch in m) >= 10]
        if _EMAIL_RE.search(text) or phones:
            problems.append("pii: contact details in message")
        for key, val in ctx.profile.items():
            if key not in SAFE_PROFILE_FIELDS and isinstance(val, str) \
                    and len(val) > 2 and val.lower() in lowered:
                problems.append(f"pii: value of '{key}' used in message")

    approved = prop.approved_links() if prop else []
    links = [u.rstrip(".,") for u in _URL_RE.findall(text)]
    if msg.cta and msg.cta.link:
        links.append(msg.cta.link)
    for url in links:
        if url not in approved:
            problems.append(f"grounding: unapproved link {url}")

    if len(msg.body) > MAX_BODY.get(msg.channel, 1000):
        problems.append(f"format: body too long for {msg.channel} ({len(msg.body)})")
    if "{" in text or "}" in text:
        problems.append("format: template placeholder left in message")
    if msg.channel == "email" and not msg.subject:
        problems.append("format: email without subject")
    if msg.subject and len(msg.subject) > MAX_SUBJECT:
        problems.append("format: subject too long")
    if prop and prop.short_name.lower() not in lowered:
        problems.append("brand: property not mentioned")

    if ctx.timezone:
        local = msg.send_at.astimezone(ZoneInfo(ctx.timezone))
        if not SEND_WINDOW[0] <= local.hour < SEND_WINDOW[1]:
            problems.append(f"timing: {local:%H:%M} local is outside send window")
    if ctx.last_interaction and msg.send_at <= ctx.last_interaction:
        problems.append("timing: send_at is before last interaction")

    return problems


def passed_states(problems: List[str]) -> List[str]:
    broken = {_STATE_FOR.get(p.split(":", 1)[0]) for p in problems}
    return [s for s in dict.fromkeys(_STATE_FOR.values()) if s not in broken]
