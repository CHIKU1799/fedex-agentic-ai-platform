"""
Tool definitions and dispatch for the agentic planner.

The model is given a set of typed tools and decides which to call. Each tool
is declared once, in the registry below: its schema, its autonomy tier, the
operation it runs, how its result is verified and how it reads in the
activity feed. Adding a tool means adding one ``Tool`` entry, nothing else.

Every tool runs through ``execute_tool``, the governance pipeline:
tier check -> execute -> verify (read back) -> audit log. The operations
themselves live in ``app.services.shipment_ops``, so rules and access
control are identical to the REST API.
"""
from dataclasses import dataclass
from typing import Callable, Optional

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.security import User
from app.db.crud import get_shipment, record_agent_event
from app.services import shipment_ops


@dataclass(frozen=True)
class Tool:
    """Everything the platform knows about one tool, in one place.

    tier:    autonomy tier (see below).
    label:   the line shown in the activity feed when the tool succeeds.
    params:  JSON-schema properties the model may pass.
    run:     the real operation, always a ``shipment_ops`` call so the rules
             and access control match the REST API.
    verify:  optional read-back check for a mutation: given the shipment as
             re-read from the database and the arguments, did it take effect?
    """
    name: str
    tier: int
    label: str
    description: str
    params: dict
    required: tuple
    run: Callable
    verify: Optional[Callable] = None

    @property
    def schema(self) -> dict:
        """Anthropic tool-use schema (Groq gets a translated copy)."""
        return {
            "name": self.name,
            "description": self.description,
            "input_schema": {"type": "object", "properties": self.params, "required": list(self.required)},
        }


def _text(description: str = "", enum: Optional[list] = None) -> dict:
    """A string parameter."""
    spec = {"type": "string"}
    if description:
        spec["description"] = description
    if enum:
        spec["enum"] = enum
    return spec


_TRACKING_ID = _text("Tracking ID such as FX100001.")
_CUSTOMER_ID = _text("Customer ID such as CUST001.")
_PRIORITY = _text("low, normal, or high.", ["low", "normal", "high"])

# ── Governance: autonomy tiers ─────────────────────────────────────
# 1 = read-only: act silently.
# 2 = reversible change: act, then tell the customer what changed.
# 3 = hard to reverse / high impact: the tool REFUSES until the customer's
#     own message has confirmed this exact action. The platform holds that
#     confirmation (see ``confirmations``), so a jailbroken model cannot
#     grant it to itself.
READ_ONLY, REVERSIBLE, HIGH_IMPACT = 1, 2, 3

_HIGH_IMPACT_NOTE = (
    "The platform refuses the first call and shows the customer a confirmation control; ask in one "
    "short sentence and stop. Only after the customer's own next message says yes will the same call succeed."
)

_TOOLS = [
    Tool(
        "track_shipment", READ_ONLY, "Checked shipment status",
        "Look up the current status, location and ETA of a shipment by its tracking ID (e.g. FX100001).",
        {"tracking_id": _TRACKING_ID}, ("tracking_id",),
        run=lambda db, user, a: shipment_ops.track(db, user, a["tracking_id"]),
    ),
    Tool(
        "reschedule_delivery", REVERSIBLE, "Rescheduled the delivery",
        "Change the delivery date for a shipment. Use only when the customer clearly asked to "
        "reschedule and gave a date.",
        {"tracking_id": _TRACKING_ID, "new_date": _text("New delivery date in YYYY-MM-DD format.")},
        ("tracking_id", "new_date"),
        run=lambda db, user, a: shipment_ops.reschedule(db, user, a["tracking_id"], a["new_date"]),
        verify=lambda s, a: s.eta == a.get("new_date") and s.status == "rescheduled",
    ),
    Tool(
        "redirect_package", HIGH_IMPACT, "Redirected the package",
        "Change the delivery address for a shipment. HIGH-IMPACT (autonomy tier 3): call it as soon "
        "as you know the new address. " + _HIGH_IMPACT_NOTE,
        {"tracking_id": _TRACKING_ID, "new_address": _text("Full new delivery address.")},
        ("tracking_id", "new_address"),
        run=lambda db, user, a: shipment_ops.redirect(db, user, a["tracking_id"], a["new_address"]),
        verify=lambda s, a: s.destination == a.get("new_address"),
    ),
    Tool(
        "cancel_shipment", HIGH_IMPACT, "Cancelled the shipment",
        "Cancel a shipment. HIGH-IMPACT (autonomy tier 3): call it right away. " + _HIGH_IMPACT_NOTE,
        {"tracking_id": _TRACKING_ID, "reason": _text("Optional cancellation reason.")},
        ("tracking_id",),
        run=lambda db, user, a: shipment_ops.cancel(db, user, a["tracking_id"], a.get("reason", "")),
        verify=lambda s, a: s.status == "cancelled",
    ),
    Tool(
        "set_delivery_commitment", REVERSIBLE, "Took on a delivery commitment",
        "Create a delivery commitment the agent becomes responsible for, when the customer states an "
        "OUTCOME with a deadline (e.g. 'I need this before Friday'). FedE's monitoring loop then watches "
        "ETA, status and weather against the target date and intervenes when the goal is at risk. "
        "Restating a deadline updates the existing commitment.",
        {"customer_id": _CUSTOMER_ID, "tracking_id": _TRACKING_ID,
         "target_date": _text("Deadline in YYYY-MM-DD format."), "priority": _PRIORITY},
        ("customer_id", "tracking_id", "target_date"),
        run=lambda db, user, a: shipment_ops.set_delivery_commitment(
            db, user, a["customer_id"], a["tracking_id"], a["target_date"], a.get("priority", "normal")),
    ),
    Tool(
        "get_delivery_commitments", READ_ONLY, "Reviewed delivery commitments",
        "List the delivery commitments FedE is watching for a customer, including AT_RISK ones with the reason.",
        {"customer_id": _CUSTOMER_ID}, ("customer_id",),
        run=lambda db, user, a: shipment_ops.commitments_for(db, user, a["customer_id"]),
    ),
    Tool(
        "list_customer_shipments", READ_ONLY, "Reviewed the customer's shipments",
        "List all shipments belonging to a customer ID. Use for 'what are all my packages?' or to find "
        "a shipment when the user doesn't give a tracking ID.",
        {"customer_id": _CUSTOMER_ID}, ("customer_id",),
        run=lambda db, user, a: shipment_ops.list_for_customer(db, user, a["customer_id"]),
    ),
    Tool(
        "check_weather_impact", READ_ONLY, "Checked weather conditions",
        "Check the weather forecast at a shipment's destination and assess delivery-delay risk "
        "(low/moderate/high) around its ETA. Use when the user asks about weather, or proactively when a "
        "shipment is delayed or in transit and weather could explain or threaten the ETA. High risk "
        "automatically notifies the customer.",
        {"tracking_id": _TRACKING_ID}, ("tracking_id",),
        run=lambda db, user, a: shipment_ops.weather_impact(db, user, a["tracking_id"]),
    ),
    Tool(
        "suggest_delivery_dates", READ_ONLY, "Evaluated lower-risk delivery dates",
        "Get weather-aware delivery-date suggestions for a shipment: a 7-day risk outlook at the "
        "destination plus the earliest low-risk date. Use before rescheduling around bad weather, or when "
        "the user asks 'when should I get it delivered instead?'.",
        {"tracking_id": _TRACKING_ID}, ("tracking_id",),
        run=lambda db, user, a: shipment_ops.suggest_delivery_dates(db, user, a["tracking_id"]),
    ),
    Tool(
        "hold_at_location", REVERSIBLE, "Held the shipment for pickup",
        "Hold the package for pickup at a FedEx facility instead of delivering it. Use when the customer "
        "will not be home, or when they choose pickup because weather risk at the destination is high.",
        {"tracking_id": _TRACKING_ID,
         "location": _text("Optional preferred pickup location; defaults to the facility nearest the destination.")},
        ("tracking_id",),
        run=lambda db, user, a: shipment_ops.hold_at_location(db, user, a["tracking_id"], a.get("location", "")),
        verify=lambda s, a: s.status == "hold_requested",
    ),
    Tool(
        "plan_optimal_route", READ_ONLY, "Planned the optimal hub route",
        "Compute the shortest hub-to-hub route for a shipment (Dijkstra over the FedEx hub network), with "
        "live weather risk at each hub and an automatic reroute around high-risk hubs. Use when the user "
        "asks how their package will travel, why the route goes a certain way, whether weather will delay "
        "or reroute it, or how long transit will take.",
        {"tracking_id": _TRACKING_ID}, ("tracking_id",),
        run=lambda db, user, a: shipment_ops.journey_for(db, user, a["tracking_id"]),
    ),
    Tool(
        "save_customer_preference", REVERSIBLE, "Remembered a preference",
        "Remember a durable customer preference for future conversations (e.g. delivery_window='after "
        "6pm', preferred_pickup='FedEx Midtown', contact_channel='sms'). Use whenever the customer states "
        "a lasting preference, so they never have to repeat it.",
        {"customer_id": _CUSTOMER_ID,
         "preference": _text("Short snake_case preference name, e.g. delivery_window."),
         "value": _text("The preference value, e.g. 'after 6pm on weekdays'.")},
        ("customer_id", "preference", "value"),
        run=lambda db, user, a: shipment_ops.save_preference(
            db, user, a["customer_id"], a["preference"], a["value"]),
    ),
    Tool(
        "get_customer_preferences", READ_ONLY, "Recalled stored preferences",
        "List the stored preferences for a customer. Use to personalize suggestions (delivery windows, "
        "pickup points) before proposing an action.",
        {"customer_id": _CUSTOMER_ID}, ("customer_id",),
        run=lambda db, user, a: shipment_ops.preferences_for(db, user, a["customer_id"]),
    ),
    Tool(
        "create_support_case", REVERSIBLE, "Escalated to a human representative",
        "Escalate to a human FedEx representative by opening a support case. Write a concise, factual "
        "summary of the customer's issue from this conversation (what happened, what was tried, what they "
        "need). Use for complaints, damaged/lost packages, refunds, or anything the tools cannot resolve.",
        {"customer_id": _CUSTOMER_ID,
         "summary": _text("Concise case summary written for the human rep."),
         "tracking_id": _text("Optional related tracking ID such as FX100001."),
         "priority": _PRIORITY},
        ("customer_id", "summary"),
        run=lambda db, user, a: shipment_ops.open_support_case(
            db, user, a["customer_id"], a["summary"], a.get("tracking_id", ""), a.get("priority", "normal")),
    ),
    Tool(
        "get_customer_notifications", READ_ONLY, "Reviewed notifications",
        "List proactive notifications (delays, ETA updates, exceptions) for a customer ID.",
        {"customer_id": _CUSTOMER_ID}, ("customer_id",),
        run=lambda db, user, a: shipment_ops.notifications_for(db, user, a["customer_id"]),
    ),
]

TOOLS = {tool.name: tool for tool in _TOOLS}

# Views over the registry, so nothing about a tool is declared twice.
TOOL_SCHEMAS = [tool.schema for tool in _TOOLS]
AUTONOMY_TIERS = {tool.name: tool.tier for tool in _TOOLS}
MUTATING_TOOLS = frozenset(tool.name for tool in _TOOLS if tool.tier >= REVERSIBLE)

# A hold or reschedule that rescues a failed-attempt shipment avoids roughly
# one more failed attempt (sourced benchmark, see settings.FAILED_ATTEMPT_COST).
_RESCUES_FAILED_ATTEMPT = {"hold_at_location", "reschedule_delivery"}


def tier_of(name: str) -> int:
    """Autonomy tier of a tool; unknown names are treated as read-only here
    because ``execute_tool`` rejects them before anything runs."""
    return AUTONOMY_TIERS.get(name, READ_ONLY)


def execute_tool(name: str, arguments: dict, db: Session, user: User, provider: str = "",
                 confirmed_by_customer: bool = False) -> dict:
    """
    Execute one tool call through the governance pipeline:
    tier check -> execute -> verify (read back) -> audit log.
    Authorization and business-rule failures are returned as
    ``{"error": ...}`` so the model can relay them politely instead of
    the request 500-ing.

    ``confirmed_by_customer`` is set by the platform (see
    ``confirmations.resolve``) when the customer's own message confirmed
    this exact action. Anything the model puts in ``arguments`` (such as a
    ``confirmed`` flag) is ignored for the tier-3 gate.
    """
    arguments = {k: v for k, v in (arguments or {}).items() if k != "confirmed"}
    tool = TOOLS.get(name)
    if tool is None:
        return {"ok": False, "error": f"Unknown tool: {name}"}
    tracking_id = str(arguments.get("tracking_id", "") or "")

    # Snapshot before the action: verification target + cost attribution.
    prior_status = ""
    prior_customer = ""
    if tracking_id:
        prior = get_shipment(db, tracking_id)
        if prior is not None:
            prior_status = prior.status
            prior_customer = prior.customer_id or ""
    customer_id = str(arguments.get("customer_id", "") or "") or prior_customer or (user.customer_id or "")

    def _log(ok: bool, note: str, cost: float = 0.0):
        record_agent_event(db, user.username, user.role, name, ok, provider,
                           tracking_id, customer_id, note, cost)

    # Tier-3 gate: only the customer's own confirmation, held by the
    # platform, opens it. The model cannot grant it to itself.
    if tool.tier >= HIGH_IMPACT and not confirmed_by_customer:
        _log(False, "Blocked pending customer confirmation (autonomy tier 3)")
        return {
            "ok": False,
            "requires_confirmation": True,
            "autonomy_tier": tool.tier,
            "error": (f"{name} is a high-impact action (autonomy tier 3). The customer has not "
                      "confirmed it yet. Ask them in one short sentence and stop; do not call "
                      "this tool again in this turn. It will succeed once their next message says yes."),
        }

    try:
        result = tool.run(db, user, arguments)
    except HTTPException as exc:
        _log(False, f"Refused: {exc.detail}")
        return {"ok": False, "error": exc.detail}
    except KeyError as exc:
        _log(False, f"Missing required argument: {exc}")
        return {"ok": False, "error": f"Missing required argument: {exc}"}
    except Exception as exc:  # never leak a stack trace to the model / user
        _log(False, f"Tool execution failed: {exc}")
        return {"ok": False, "error": f"Tool execution failed: {exc}"}

    # Verification: re-read the shipment and compare expected vs actual.
    if tool.verify is not None and tracking_id:
        db.expire_all()
        actual = get_shipment(db, tracking_id)
        if actual is None or not tool.verify(actual, arguments):
            _log(False, "Post-action verification FAILED: state did not match the expected outcome")
            return {
                "ok": False,
                "verified": False,
                "error": (f"{name} did not verify: the shipment state after the action does not "
                          "match the expected outcome. Tell the customer honestly that the change "
                          "was not applied, and do not claim success."),
            }
        result["verified"] = True

    cost_avoided = 0.0
    if name in _RESCUES_FAILED_ATTEMPT and prior_status == "delivery_attempt_failed":
        cost_avoided = settings.FAILED_ATTEMPT_COST
        result["estimated_cost_avoided_usd"] = cost_avoided
        result["cost_basis"] = (
            f"Avoids ~1 failed delivery attempt at the ${settings.FAILED_ATTEMPT_COST} "
            "industry benchmark; other operational costs are not invented."
        )

    note = tool.label
    if tracking_id:
        note += f" ({tracking_id})"
    if result.get("verified"):
        note += " and verified the new state"
    _log(True, note, cost_avoided)
    return {"ok": True, "result": result}
