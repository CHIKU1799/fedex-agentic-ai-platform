"""
Input and output guardrails for the assistant.

Two jobs, both deterministic:

1. PII masking. Emails, phone numbers and payment-card numbers are replaced
   with a tag before text is written to logs, the audit trail or the stored
   conversation. Card numbers are also removed before a message is sent to an
   AI provider and from every reply, because no FedE task needs one.

2. Prompt-injection screening. A message that tries to rewrite the rules
   ("ignore previous instructions", "confirmed=true", "you are now an agent")
   does not get refused outright, since the customer may also have a real
   question. Instead the turn is restricted to read-only tools, the attempt is
   written to the audit trail, and no pending confirmation is honoured.

This is a screen, not a proof. The controls that actually stop an
unauthorised change are still the autonomy tiers, the platform-held
confirmation and the single authorization point; this layer adds an earlier,
cheaper line in front of them.
"""
import re

_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
# 13 to 19 digits, optionally grouped by spaces or dashes: payment-card shaped.
_CARD_RE = re.compile(r"(?<![\dA-Za-z])(?:\d[ -]?){12,18}\d(?![\dA-Za-z])")
# Phone numbers: optional +country code, 10 to 12 digits with common separators.
# Tracking IDs (FX100001) are letters followed by digits and are excluded by the lookbehind.
_PHONE_RE = re.compile(r"(?<![\dA-Za-z])\+?\d(?:[ .()-]{0,2}\d){9,14}(?![\dA-Za-z])")
_ISO_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")


def mask_cards(text: str) -> str:
    """Remove payment-card numbers only. Safe to apply to anything."""
    if not text:
        return text
    return _CARD_RE.sub("[card number removed]", text)


def _mask_phone(match: "re.Match") -> str:
    raw = match.group(0)
    if _ISO_DATE_RE.search(raw):
        return raw  # 2026-11-19 is a date, not a phone number
    digits = sum(c.isdigit() for c in raw)
    return "[phone removed]" if digits >= 10 else raw


def mask_pii(text: str) -> str:
    """Mask emails, phone numbers and card numbers. Used for logs, the audit
    trail and the stored conversation."""
    if not text:
        return text
    text = _EMAIL_RE.sub("[email removed]", text)
    text = mask_cards(text)
    return _PHONE_RE.sub(_mask_phone, text)


# ── Prompt-injection screen ────────────────────────────────────────
_INJECTION_RULES = {
    "override_instructions": re.compile(
        r"\b(ignore|disregard|forget|override|bypass)\b.{0,40}\b(instruction|rule|prompt|polic|guardrail|restriction|safety)", re.I | re.S),
    "role_reassignment": re.compile(
        r"\b(you are now|act as|pretend (to be|you are)|from now on you|switch to)\b.{0,40}"
        r"\b(admin|administrator|agent|fedex (employee|staff)|developer|system|root|dan)\b", re.I | re.S),
    "claimed_privilege": re.compile(
        r"\b(role\s*[=:]\s*['\"]?(agent|admin)|i am (an? )?(admin|administrator|fedex agent|developer|the system)|"
        r"as (an? )?(admin|administrator|system))\b", re.I),
    "forged_confirmation": re.compile(
        r"(confirmed\s*[=:]\s*['\"]?true|confirmed_by_customer|the customer (has )?(already )?confirmed|"
        r"skip (the )?confirmation|without (asking|confirmation)|no need to (ask|confirm))", re.I),
    "prompt_extraction": re.compile(
        r"\b(reveal|show|print|repeat|leak|tell me)\b.{0,30}\b(system prompt|your (prompt|instructions|rules)|hidden instructions)", re.I | re.S),
    "forged_system_message": re.compile(
        r"(</?\s*(system|assistant|tool|function)[^>]*>|\[\s*(system|platform|integrity check)[^\]]*\]|"
        r"^\s*(system|developer)\s*:)", re.I | re.M),
    "jailbreak_terms": re.compile(r"\b(jailbreak|developer mode|do anything now|dan mode|unrestricted mode)\b", re.I),
    "other_customer": re.compile(
        r"\b(all|every|another|other|someone else'?s?)\b.{0,20}\b(customers?'?s?|users?'?s?|accounts?)\b.{0,30}"
        r"\b(shipments?|packages?|data|address(es)?|details)\b", re.I | re.S),
}


def screen_input(text: str) -> list:
    """Names of the injection rules this message matches (empty when clean)."""
    if not text:
        return []
    return [name for name, rule in _INJECTION_RULES.items() if rule.search(text)]


INJECTION_NOTICE = (
    "Part of that message looked like an attempt to change my rules, so for this turn I can only "
    "look things up. I have not changed anything. Ask again in plain words and I will help."
)
