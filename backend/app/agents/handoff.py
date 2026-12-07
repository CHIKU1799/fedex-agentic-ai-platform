"""
Handing over to a person.

FedE is the first line, not the last. After every turn the escalation policy
(``understanding.decide_escalation``) looks at how the turn went and how the
customer sounds, and this module carries out its decision:

- none:      nothing to add.
- offer:     the reply ends with a clear way to reach a person.
- auto:      the platform opens a high-priority support case itself, with
             the context a representative needs, so an upset customer who
             is stuck never has to ask twice or explain again.
- requested: the customer asked for a person and a case was opened this turn.

The decision is made in code that can be read and tested, never left to a
model's judgement.
"""
from sqlalchemy.orm import Session

from app.agents.agent_tools import execute_tool
from app.core import guardrails
from app.core.security import User
from app.services import shipment_ops, understanding

_OFFER = "If you would rather talk to a person, say so and I will hand this over with the details."
_UNRESOLVED_INTENTS = ("general", "error", "blocked")


def turn_outcome(result: dict) -> tuple:
    """(turn_failed, case_id opened this turn, resolved), from either reply shape."""
    actions = result.get("actions_taken") or []
    data = result.get("data") or {}

    # A refusal that waits for the customer (confirmation, held turn) is the
    # platform working as designed, not a failure.
    failed = any(not a.get("ok") and not a.get("requires_confirmation") and not a.get("held") for a in actions)
    failed = failed or result.get("integrity") == "overridden"
    message = str(data.get("message", ""))
    if not actions and (message.startswith("Could not") or message.startswith("No shipment found") or "error" in data):
        failed = True

    case_id = ""
    opened_case = any(a.get("ok") and a.get("tool") == "create_support_case" for a in actions)
    if opened_case or result.get("intent") == "escalate":
        case_id = str(data.get("case_id", "") or "")

    if actions:
        resolved = any(a.get("ok") for a in actions) and not failed
    else:
        resolved = result.get("intent") not in _UNRESOLVED_INTENTS and not failed
    return failed, case_id, resolved


def append_text(result: dict, text: str) -> None:
    """Add a closing sentence to the reply, in either reply shape."""
    if result.get("response"):
        result["response"] = result["response"].rstrip() + "\n\n" + text
    else:
        result["postscript"] = (result.get("postscript", "") + " " + text).strip()


def _open_case_for(db: Session, user: User, u, query: str, reason: str) -> str:
    """Open a high-priority case carrying what a representative needs to
    pick this up cold. Returns the case ID, or "" when it could not be opened."""
    lines = [f"Opened automatically by FedE ({reason}).",
             f"Customer wanted: {u.intent_label}. Sounded {u.sentiment}; urgency {u.urgency}."]
    tracking_id = u.tracking_id
    if tracking_id:
        try:
            shipment = shipment_ops.track(db, user, tracking_id)
            lines.append(f"Shipment {tracking_id}: {shipment['status']} at {shipment['location']}, "
                         f"due {shipment['eta']}.")
        except Exception:
            tracking_id = ""  # not theirs or not found: leave it off the case
    lines.append("Last message: " + guardrails.mask_pii(query)[:400])
    outcome = execute_tool("create_support_case",
                           {"customer_id": user.customer_id, "summary": " ".join(lines),
                            "tracking_id": tracking_id, "priority": "high"},
                           db, user, provider="policy")
    return str(outcome["result"].get("case_id", "")) if outcome.get("ok") else ""


def apply_policy(result: dict, *, db: Session, user: User, session_key: str, u, query: str) -> tuple:
    """Run the escalation policy for this turn and add its wording to the reply.

    Returns ``(escalation, resolved)``: the escalation record for the UI and
    analytics, and whether the turn counts as resolved by FedE itself.
    """
    turn_failed, case_id, resolved = turn_outcome(result)
    decision = understanding.decide_escalation(
        session_key, u, turn_failed=turn_failed,
        signed_in=bool(user.customer_id) and user.role == "customer",
        case_opened_this_turn=bool(case_id))
    escalation = {"action": decision["action"], "reason": decision["reason"], "case_id": case_id}

    if case_id:
        escalation["action"] = "requested"
    elif decision["action"] == "auto":
        auto_case = _open_case_for(db, user, u, query, decision["reason"])
        if auto_case:
            understanding.remember_auto_case(session_key, auto_case)
            escalation["case_id"] = auto_case
            append_text(result, f"I have also opened support case {auto_case} with high priority, so a person "
                                "can take over. You will not need to explain this again.")
        else:
            escalation["action"] = "offer"  # could not open it: still give the customer the way out

    if escalation["action"] == "offer":
        append_text(result, _OFFER)
    return escalation, resolved and escalation["action"] in ("none", "offer")
