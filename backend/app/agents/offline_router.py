"""
Offline router: FedE without a model.

When no AI provider is configured or reachable, a deterministic keyword and
regex router keeps the essentials working: tracking, weather, safe dates,
reschedule to an explicit date, hold for pickup, preferences, delivery
commitments and handing over to a person.

Two rules keep it safe:

- It never guesses structured arguments from free text. When something is
  missing it asks for it.
- Every change goes through ``execute_tool``, the same governance pipeline
  the model path uses (tier check, verification, audit log). High-impact
  changes (redirect, cancel) are not offered here at all, because there is
  no way to hold a confirmation conversation without the planner.

``detect_intent`` is also the single definition of intent for the
understanding layer, so both paths label a message the same way.
"""
import re
from datetime import date, timedelta
from typing import Callable

from sqlalchemy.orm import Session

from app.agents.agent_tools import execute_tool
from app.core.logger import get_logger
from app.core.security import User
from app.services import shipment_ops

logger = get_logger()

_WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]

# Checked in order: the first bucket with a matching phrase wins, so the
# specific intents sit above the broad "track" bucket.
_INTENT_KEYWORDS = {
    "escalate": ["complain", "complaint", "damaged", "broken", "missing item", "lost package",
                 "refund", "escalate", "human agent", "speak to a person", "talk to a person",
                 "support case", "representative"],
    "preference": ["always deliver", "prefer", "preference", "evening delivery", "morning delivery"],
    "list": ["my packages", "my shipments", "all my package", "my orders", "my deliveries",
             "list my", "what are all"],
    "delivery_options": ["suggest", "delivery dates", "delivery options", "best date", "which day", "better date"],
    "reschedule": ["reschedule", "change date", "change delivery", "postpone"],
    "redirect": ["redirect", "change address", "different address", "send to"],
    "cancel": ["cancel", "stop shipment", "stop delivery"],
    "hold": ["hold", "pickup point", "pick it up", "not home", "collect it"],
    "notification": ["notify", "notification", "alert", "update me", "status update"],
    "weather": ["weather", "rain", "snow", "storm", "forecast", "wind"],
    "track": ["track", "where is", "shipment", "package", "delivery status", "locate", "find my"],
}

# Intents that change something. A message that tripped the injection screen
# is refused outright for these (see the planner).
CHANGE_INTENTS = frozenset({"reschedule", "hold", "redirect", "cancel", "commitment", "preference"})

_DEADLINE_WORD_RE = re.compile(r"\b(by|before|until)\b")
_OUTCOME_WORD_RE = re.compile(r"\b(need|deliver|delivered|arrive|arrives|must|latest)\b")
_ISO_DATE_RE = re.compile(r"\b(\d{4}-\d{2}-\d{2})\b")
_FX_ID_RE = re.compile(r"FX\d+", re.IGNORECASE)
_BARE_ID_RE = re.compile(r"\d{4,}")
_TIME_WINDOW_RE = re.compile(r"(after|before)\s+\d{1,2}\s*(am|pm)")
_DAY_PARTS = ("evening", "morning", "afternoon", "weekend", "weekday")


# ── Reading the message ────────────────────────────────────────────

def extract_tracking_id(query: str) -> str:
    """An FX tracking ID if there is one, otherwise a bare run of 4+ digits."""
    match = _FX_ID_RE.search(query)
    if match:
        return match.group(0).upper()
    match = _BARE_ID_RE.search(query)
    return match.group(0) if match else ""


def extract_deadline(query: str) -> str:
    """An ISO date, 'tomorrow', or the next occurrence of a weekday name."""
    q = query.lower()
    match = _ISO_DATE_RE.search(q)
    if match:
        return match.group(1)
    today = date.today()
    if "tomorrow" in q:
        return (today + timedelta(days=1)).isoformat()
    for index, day in enumerate(_WEEKDAYS):
        if day in q:
            ahead = (index - today.weekday()) % 7 or 7
            return (today + timedelta(days=ahead)).isoformat()
    return ""


def detect_intent(query: str) -> str:
    q = query.lower()
    # Outcome + deadline ("I need FX100001 before Friday") beats every
    # keyword bucket: it becomes a monitored commitment.
    if _DEADLINE_WORD_RE.search(q) and _OUTCOME_WORD_RE.search(q) and extract_deadline(q):
        return "commitment"
    for intent, keywords in _INTENT_KEYWORDS.items():
        if any(keyword in q for keyword in keywords):
            return intent
    if _BARE_ID_RE.search(q):
        return "track"
    return "general"


def _with_fx(tracking_id: str) -> str:
    """Customers often type the digits only; the ID on file starts with FX."""
    if tracking_id and not tracking_id.upper().startswith("FX"):
        return f"FX{tracking_id}"
    return tracking_id


def _candidates(tracking_id: str) -> list:
    """The ID as typed, then with an FX prefix when it was bare digits."""
    prefixed = _with_fx(tracking_id)
    return [tracking_id] if prefixed == tracking_id else [tracking_id, prefixed]


def _say(intent: str, message: str, **data) -> dict:
    return {"intent": intent, "data": {**data, "message": message}}


def _act(tool: str, arguments: dict, db: Session, user: User) -> dict:
    """Run a tool through the governance pipeline, attributed to the offline router."""
    return execute_tool(tool, arguments, db, user, provider="offline")


def _first_found(lookup: Callable, db: Session, user: User, tracking_id: str):
    """Try a read for each candidate ID; None when no candidate resolves."""
    for candidate in _candidates(tracking_id):
        try:
            return candidate, lookup(db, user, candidate)
        except Exception:
            continue
    return None, None


# ── One handler per intent ─────────────────────────────────────────

def _track(query: str, db: Session, user: User) -> dict:
    tracking_id = extract_tracking_id(query)
    if not tracking_id:
        return _say("track", "No tracking ID found in your query.")
    _, result = _first_found(shipment_ops.track, db, user, tracking_id)
    if result is None:
        return _say("track", f"No shipment found for {tracking_id}")
    return {"intent": "track", "data": result}


def _list(query: str, db: Session, user: User) -> dict:
    if not user.customer_id:
        return _say("list", "Please sign in and I'll list all your packages.")
    outcome = _act("list_customer_shipments", {"customer_id": user.customer_id}, db, user)
    if not outcome.get("ok"):
        return _say("list", "Could not list your shipments right now.")
    result = outcome["result"]
    count = len(result.get("shipments", []))
    return _say("list", f"You have {count} package{'s' if count != 1 else ''} on file. "
                        "Tap one in the Track tab to see its live map.", **result)


def _preference(query: str, db: Session, user: User) -> dict:
    if not user.customer_id:
        return _say("preference", "Please sign in so I can remember your preference.")
    q = query.lower()
    match = _TIME_WINDOW_RE.search(q)
    value = match.group(0) if match else next((part for part in _DAY_PARTS if part in q), "")
    if not value:
        return _say("preference", "Tell me the preference concretely, e.g. 'always deliver after 6pm' "
                                  "or 'prefer weekend delivery', and I'll remember it.")
    outcome = _act("save_customer_preference",
                   {"customer_id": user.customer_id, "preference": "delivery_window", "value": value}, db, user)
    if not outcome.get("ok"):
        return _say("preference", "Could not save that preference right now.")
    return _say("preference", f"Got it. I'll remember you prefer delivery {value}, "
                              "and every future plan will respect it.", **outcome["result"])


def _notification(query: str, db: Session, user: User) -> dict:
    if user.customer_id:
        outcome = _act("get_customer_notifications", {"customer_id": user.customer_id}, db, user)
        if outcome.get("ok"):
            result = outcome["result"]
            unread = sum(1 for n in result.get("notifications", []) if n.get("is_read") != "true")
            return _say("notification", f"You have {unread} unread notification{'s' if unread != 1 else ''}. "
                                        "The Notifications tab has the full list.", **result)
    return _say("notification", "Sign in and I'll read you your notifications, or open the Notifications tab.")


def _reschedule(query: str, db: Session, user: User) -> dict:
    # With an explicit date the router acts for real (reversible, verified);
    # without one it asks instead of guessing.
    tracking_id = _with_fx(extract_tracking_id(query))
    new_date = extract_deadline(query)
    if not (tracking_id and new_date):
        return _say("reschedule", "Tell me the tracking ID and the new date, "
                                  "e.g. 'reschedule FX100001 to friday' or a YYYY-MM-DD date.")
    outcome = _act("reschedule_delivery", {"tracking_id": tracking_id, "new_date": new_date}, db, user)
    if not outcome.get("ok"):
        return _say("reschedule", f"Could not reschedule {tracking_id}: {outcome.get('error', 'unknown error')}")
    return _say("reschedule", f"Done: {tracking_id} is rescheduled to {new_date}, "
                              "and I verified the change took effect.", **outcome["result"])


def _delivery_options(query: str, db: Session, user: User) -> dict:
    tracking_id = extract_tracking_id(query)
    if not tracking_id:
        return _say("delivery_options",
                    "Give me a tracking ID (e.g. FX100001) and I'll suggest weather-safe delivery dates.")
    _, result = _first_found(shipment_ops.suggest_delivery_dates, db, user, tracking_id)
    if result is None:
        return _say("delivery_options", f"Could not suggest dates for {tracking_id}")
    return {"intent": "delivery_options", "data": result}


def _weather(query: str, db: Session, user: User) -> dict:
    tracking_id = extract_tracking_id(query)
    if not tracking_id:
        return _say("weather",
                    "Give me a tracking ID (e.g. FX100001) and I'll check the forecast at its destination.")
    found, result = _first_found(shipment_ops.weather_impact, db, user, tracking_id)
    if result is None:
        return _say("weather", f"No shipment found for {tracking_id}")
    # Multi-step even offline: when risk is elevated, add the safe-date
    # outlook so the customer gets a plan, not just a warning.
    risk = (result.get("weather") or {}).get("risk")
    if risk in ("moderate", "high") and result.get("status") not in ("delivered", "cancelled"):
        try:
            options = shipment_ops.suggest_delivery_dates(db, user, found)
            result["outlook"] = options.get("outlook")
            result["recommended_date"] = options.get("recommended_date")
        except Exception:
            pass  # the warning alone is still useful
    return {"intent": "weather", "data": result}


def _commitment(query: str, db: Session, user: User) -> dict:
    tracking_id = _with_fx(extract_tracking_id(query))
    deadline = extract_deadline(query)
    if not tracking_id:
        return _say("commitment", "Tell me the tracking ID (e.g. FX100001) and I'll commit to that deadline.")
    if not user.customer_id:
        return _say("commitment", "Please log in so I can take on that delivery commitment for you.")
    outcome = _act("set_delivery_commitment",
                   {"customer_id": user.customer_id, "tracking_id": tracking_id, "target_date": deadline}, db, user)
    if not outcome.get("ok"):
        return _say("commitment", f"Could not create a commitment for {tracking_id}: "
                                  f"{outcome.get('error', 'unknown error')}")
    result = outcome["result"]
    return _say("commitment", f"Commitment {result['commitment_id']} created: I'm now watching {tracking_id} "
                              f"to arrive by {deadline}. {result['note']}", **result)


def _hold(query: str, db: Session, user: User) -> dict:
    # A hold needs nothing beyond the tracking ID, so the router can do it for real.
    tracking_id = extract_tracking_id(query)
    if not tracking_id:
        return _say("hold", "Give me a tracking ID (e.g. FX100001) and I'll arrange a hold for pickup.")
    for candidate in _candidates(tracking_id):
        outcome = _act("hold_at_location", {"tracking_id": candidate}, db, user)
        if outcome.get("ok"):
            result = outcome["result"]
            return _say("hold", f"Your package will be held for pickup at {result['pickup_location']}.", **result)
    return _say("hold", f"Could not arrange a hold for {tracking_id}. Please log in, or check the tracking ID.")


def _escalate(query: str, db: Session, user: User) -> dict:
    # Handing over to a person works even fully offline: the customer's own
    # words become the case summary.
    if user.customer_id:
        outcome = _act("create_support_case",
                       {"customer_id": user.customer_id, "summary": f"Customer reported: {query}",
                        "tracking_id": _with_fx(extract_tracking_id(query))}, db, user)
        if outcome.get("ok"):
            result = outcome["result"]
            return _say("escalate", f"I've opened support case {result['case_id']} for you. "
                                    "A FedEx representative will follow up shortly.", **result)
    return _say("escalate", "Please log in so I can open a support case for you, or call FedEx customer care.")


def _redirect(query: str, db: Session, user: User) -> dict:
    return _say("redirect", "Redirecting a package is a high-impact change, so I only do it after an "
                            "explicit confirmation. Use the Shipments screen to redirect, or ask again once "
                            "the AI planner is online.")


def _cancel(query: str, db: Session, user: User) -> dict:
    return _say("cancel", "Cancelling is a high-impact change, so I only do it after an explicit "
                          "confirmation. Use the Shipments screen to cancel, or ask again once the AI "
                          "planner is online.")


def _general(query: str, db: Session, user: User) -> dict:
    return {
        "intent": "general",
        "data": {"response": "I can track packages, show routes and weather risk, reschedule to a "
                             "date, hold for pickup, remember preferences, take delivery-deadline "
                             "commitments, and open support cases. Try 'where is FX100001?' or "
                             "'I need FX100001 before friday'."},
    }


_HANDLERS = {
    "track": _track,
    "list": _list,
    "preference": _preference,
    "notification": _notification,
    "reschedule": _reschedule,
    "delivery_options": _delivery_options,
    "weather": _weather,
    "commitment": _commitment,
    "hold": _hold,
    "escalate": _escalate,
    "redirect": _redirect,
    "cancel": _cancel,
}


def run(query: str, db: Session, user: User, intent: str = "") -> dict:
    """Answer one message without a model. ``intent`` may be passed in when
    the caller has already detected it."""
    intent = intent or detect_intent(query)
    logger.info(f"[offline] intent={intent} | query_chars={len(query)}")
    return _HANDLERS.get(intent, _general)(query, db, user)
