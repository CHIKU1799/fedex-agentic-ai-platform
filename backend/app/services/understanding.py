"""
Understanding layer: what does the customer want, how do they feel, how
urgent is it, and how sure are we?

Everything here is deterministic and rule-based on purpose. The signals feed
two things: the tone of the reply, and the escalation policy. Because the
policy decides when a person is offered and when changes are held back, it
lives in code that can be read and tested, not in a model's judgement.

No message text is stored by this module. Only the derived labels are kept
(see ``ConversationSignal``), so the analytics never hold what a customer said.
"""
import re
import time
from collections import OrderedDict
from dataclasses import dataclass, field, asdict
from typing import Optional

# Below this, FedE does not make changes on a guess: it asks first.
LOW_CONFIDENCE = 0.4

_INTENT_LABELS = {
    "track": "Find a package",
    "list": "List packages",
    "reschedule": "Change the delivery date",
    "redirect": "Change the delivery address",
    "cancel": "Cancel a shipment",
    "hold": "Hold for pickup",
    "weather": "Check weather risk",
    "delivery_options": "Suggest delivery dates",
    "notification": "Read alerts",
    "preference": "Remember a preference",
    "commitment": "Deliver by a deadline",
    "escalate": "Talk to a person",
    "confirmation": "Answer a confirmation",
    "answer": "Answer to FedE's question",
    "smalltalk": "Greeting",
    "general": "Not clear yet",
}
# Intents that make sense without a tracking ID.
_NO_ID_NEEDED = {"list", "notification", "preference", "escalate", "confirmation", "smalltalk", "answer"}
_CHANGE_INTENTS = {"reschedule", "redirect", "cancel", "hold"}

_TRACKING_RE = re.compile(r"\bFX\s?\d{3,}\b", re.I)
_SMALLTALK_RE = re.compile(r"^\W*(hi|hello|hey|namaste|good (morning|afternoon|evening)|thanks?|thank you|"
                           r"shukriya|dhanyavaad|ok(ay)?|great|bye)\W*$", re.I)
_REFERENCE_RE = re.compile(r"\b(it|that|this|same|the package|the parcel|woh|usko|isko)\b", re.I)
_HINDI_RE = re.compile(r"[ऀ-ॿ]|\b(mera|meri|kab|kahan|kaha|nahi|nahin|kya|hai|bhej|chahiye|"
                       r"karo|kar do|jaldi|abhi)\b", re.I)

# Words that show the customer is having a bad time. Weights are small
# integers so the scoring stays explainable.
_NEGATIVE = {
    3: [r"unacceptable", r"ridiculous", r"worst", r"terrible", r"horrible", r"disgust\w*", r"furious",
        r"useless", r"pathetic", r"fed up", r"sick of", r"scam", r"lawyer", r"sue\b", r"bakwas", r"bekaar?"],
    2: [r"angry", r"annoy\w*", r"frustrat\w*", r"upset", r"disappoint\w*", r"complain\w*", r"awful",
        r"never again", r"waste of", r"not happy", r"unhappy", r"still (not|no|waiting|hasn'?t)",
        r"gussa", r"pareshan", r"(third|3rd|fourth|4th|fifth|5th) time", r"how many times",
        r"no one (is )?(help|answer)\w*", r"nobody (is )?(help|answer)\w*"],
    1: [r"again", r"late", r"delay\w*", r"where the", r"why (is|has|hasn'?t|isn'?t)", r"damaged", r"broken",
        r"missing", r"lost", r"wrong", r"problem", r"issue", r"waiting", r"kept waiting", r"not (arrived|delivered|here)"],
}
_PROFANITY_RE = re.compile(r"\b(damn|hell|crap|bloody|wtf|bs|bullshit|f\*+k|fuck\w*|sh\*t|shit\w*)\b", re.I)
_URGENT_RE = re.compile(
    r"\b(urgent(ly)?|asap|a\.s\.a\.p|immediately|right now|right away|emergency|today itself|"
    r"by today|by tonight|tonight|within (an|the|1|one) hour|medicine|medication|prescription|insulin|"
    r"passport|visa|flight|hospital|surgery|deadline|cannot wait|can'?t wait|jaldi|turant|abhi|aaj hi)\b",
    re.I,
)
_HUMAN_RE = re.compile(
    r"\b(human|real person|a person|live agent|human agent|representative|supervisor|manager|"
    r"someone (real|from fedex)|talk to (an? )?(agent|person|someone)|speak (to|with) (an? )?(agent|person|someone)|"
    r"insaan|kisi se baat)\b",
    re.I,
)


@dataclass
class Understanding:
    intent: str = "general"
    intent_label: str = _INTENT_LABELS["general"]
    tracking_id: str = ""
    sentiment: str = "calm"        # calm | frustrated | upset
    urgency: str = "normal"        # normal | urgent
    confidence: float = 0.5        # how sure the rules are about the request, 0 to 1
    language: str = "en"           # en | hi
    wants_human: bool = False
    signals: list = field(default_factory=list)  # short reasons, never message text

    @property
    def low_confidence(self) -> bool:
        return self.confidence < LOW_CONFIDENCE

    def public(self) -> dict:
        d = asdict(self)
        d["low_confidence"] = self.low_confidence
        d["basis"] = "rules"
        return d


def _sentiment(text: str) -> tuple:
    score = 0
    reasons = []
    low = text.lower()
    weak = 0
    for weight, patterns in _NEGATIVE.items():
        for p in patterns:
            if re.search(rf"\b{p}", low):
                if weight == 1:
                    weak = 1  # mild words ("late", "again") count once, however many there are
                    continue
                score += weight
                if "strong negative wording" not in reasons:
                    reasons.append("strong negative wording")
    score += weak
    if score and "strong negative wording" not in reasons:
        reasons.append("negative wording")
    if _PROFANITY_RE.search(low):
        score += 3
        reasons.append("profanity")
    if re.search(r"[!?]{2,}", text):
        score += 1
        reasons.append("repeated punctuation")
    letters = [c for c in text if c.isalpha()]
    # Shouting: mostly capitals in a message long enough for it to mean something.
    if len(letters) >= 12 and sum(1 for c in letters if c.isupper()) / len(letters) > 0.7:
        score += 2
        reasons.append("written in capitals")
    label = "upset" if score >= 4 else "frustrated" if score >= 2 else "calm"
    return label, reasons


def analyse(query: str, intent: str, *, has_history: bool = False,
            answering_confirmation: bool = False, answering_followup: bool = False) -> Understanding:
    """Derive the understanding signals for one customer message.

    ``intent`` comes from the planner's own intent router so there is one
    definition of intent in the codebase. ``answering_confirmation`` is true
    when the platform is holding a yes/no question for this session, in which
    case a short "yes" is perfectly clear and must not read as low confidence.
    """
    text = (query or "").strip()
    u = Understanding()
    m = _TRACKING_RE.search(text)
    u.tracking_id = m.group(0).replace(" ", "").upper() if m else ""
    u.language = "hi" if _HINDI_RE.search(text) else "en"
    u.wants_human = bool(_HUMAN_RE.search(text))

    if answering_confirmation:
        intent = "confirmation"
    elif u.wants_human:
        intent = "escalate"
    elif intent == "general" and _SMALLTALK_RE.match(text):
        intent = "smalltalk"
    u.intent = intent
    u.intent_label = _INTENT_LABELS.get(intent, intent)

    u.sentiment, reasons = _sentiment(text)
    u.signals.extend(reasons)
    if _URGENT_RE.search(text):
        u.urgency = "urgent"
        u.signals.append("time pressure")

    # Confidence: explainable arithmetic, not a model score.
    words = len(text.split())
    conf = 0.45
    if intent != "general":
        conf += 0.30
    if u.tracking_id or intent in _NO_ID_NEEDED:
        conf += 0.15
    elif has_history and _REFERENCE_RE.search(text):
        conf += 0.10
    if answering_followup and intent in ("general", "smalltalk"):
        # FedE asked a question last turn, so a short reply ("Friday works",
        # "the first one") is an answer in context, not an unclear request.
        u.intent, u.intent_label = "answer", "Answer to FedE's question"
        conf = max(conf, 0.65)
    elif intent == "general" and not u.tracking_id and words < 3:
        conf -= 0.20
        u.signals.append("very short request")
    low = text.lower()
    asked_changes = [i for i, kws in (("reschedule", ("reschedule", "postpone")), ("redirect", ("redirect",)),
                                      ("cancel", ("cancel",)), ("hold", ("hold",)))
                     if any(k in low for k in kws)]
    if len(asked_changes) > 1 and intent != "confirmation":
        conf -= 0.15
        u.signals.append("more than one change asked at once")
    if intent in _CHANGE_INTENTS and not u.tracking_id and not has_history:
        conf -= 0.10
        u.signals.append("no package named")
    u.confidence = round(max(0.05, min(0.99, conf)), 2)
    if u.low_confidence:
        u.signals.append("request not clear")
    return u


# ── Per-session state for the escalation policy ───────────────────
# Counters only, keyed by user + session, bounded like the conversation store.
_MAX_SESSIONS = 500
_TTL_SECONDS = 60 * 60
_state: "OrderedDict[str, dict]" = OrderedDict()


def _session(key: str) -> dict:
    s = _state.get(key)
    if not s or time.time() - s["at"] > _TTL_SECONDS:
        s = {"low_streak": 0, "failed_streak": 0, "auto_case": "", "at": time.time()}
    s["at"] = time.time()
    _state[key] = s
    _state.move_to_end(key)
    while len(_state) > _MAX_SESSIONS:
        _state.popitem(last=False)
    return s


def reset() -> None:
    _state.clear()


def decide_escalation(key: str, u: Understanding, *, turn_failed: bool, signed_in: bool,
                      case_opened_this_turn: bool = False) -> dict:
    """The escalation policy. Returns ``{"action": none|offer|auto, "reason": ...}``.

    offer: the reply carries a clear way to reach a person.
    auto:  the platform opens a high-priority support case itself, so an upset
           customer who is stuck never has to ask twice. Signed-in customers
           only, once per session.
    """
    s = _session(key)
    s["low_streak"] = s["low_streak"] + 1 if u.low_confidence else 0
    s["failed_streak"] = s["failed_streak"] + 1 if turn_failed else 0
    stuck = s["low_streak"] >= 2 or s["failed_streak"] >= 2

    if case_opened_this_turn or u.intent == "escalate":
        # The customer asked, and the assistant path already handles it.
        return {"action": "none", "reason": ""}
    if u.sentiment == "upset" and (stuck or u.urgency == "urgent"):
        if signed_in and not s["auto_case"]:
            return {"action": "auto",
                    "reason": "upset and urgent" if u.urgency == "urgent" else "upset and not getting anywhere"}
        return {"action": "offer", "reason": "upset"}
    if u.sentiment in ("frustrated", "upset"):
        return {"action": "offer", "reason": f"sounds {u.sentiment}"}
    if s["low_streak"] >= 2:
        return {"action": "offer", "reason": "FedE could not understand the request twice"}
    if s["failed_streak"] >= 2:
        return {"action": "offer", "reason": "two attempts did not work"}
    return {"action": "none", "reason": ""}


def remember_auto_case(key: str, case_id: str) -> None:
    _session(key)["auto_case"] = case_id


def tone_guidance(u: Understanding) -> str:
    """Extra system-prompt guidance derived from the signals."""
    parts = []
    if u.sentiment == "upset":
        parts.append("The customer is upset. Open with one short, sincere apology, skip pleasantries, "
                     "give the fastest fix in as few steps as possible, and say that a person can take over.")
    elif u.sentiment == "frustrated":
        parts.append("The customer sounds frustrated. Acknowledge it in one short sentence, stay calm and "
                     "direct, and keep the reply short.")
    if u.urgency == "urgent":
        parts.append("This is time-critical. Lead with the fastest option, and use priority 'high' if you "
                     "open a support case.")
    if u.low_confidence:
        parts.append("The request is not clear. Ask one short clarifying question and do not change "
                     "anything on a guess; the platform will refuse changes in this turn.")
    return (" " + " ".join(parts)) if parts else ""


_ACK = {
    ("upset", "en"): "I am sorry about this, and I understand it is frustrating. ",
    ("frustrated", "en"): "I am sorry for the trouble. ",
    ("upset", "hi"): "Iske liye maafi chahta hoon, main samajhta hoon yeh pareshani ki baat hai. ",
    ("frustrated", "hi"): "Asuvidha ke liye maafi. ",
}


def acknowledgement(u: Understanding) -> str:
    """A short opening line for the offline router, which has no model to set the tone."""
    return _ACK.get((u.sentiment, u.language), _ACK.get((u.sentiment, "en"), ""))
