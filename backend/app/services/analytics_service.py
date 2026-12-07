"""
Agentic analytics: what did the AI actually do?

Aggregates the agent_events audit trail plus the business tables into one
ops-dashboard payload: action volumes per tool, success rate, which brain
served the requests (Anthropic / Groq / offline router), proactive
notification counts by type, open support cases, and fleet health by
shipment status.
"""
from collections import Counter

from sqlalchemy.orm import Session

from app.core.config import settings
from app.db.crud import list_agent_events
from app.db.models import (
    ConversationSignal, CustomerPreference, DeliveryCommitment, Notification, Shipment, SupportCase,
)


def _is_guardrail_stop(event) -> bool:
    """A refusal by design (confirmation gate, authorization, business rule) is
    the platform working, not an error, so it is counted on its own."""
    note = event.note or ""
    return event.ok != "true" and (note.startswith("Blocked pending customer confirmation")
                                   or note.startswith("Refused:"))


_ACTIVE_PROBLEMS = {
    "delivery_attempt_failed": (25, "a delivery attempt failed"),
    "exception": (25, "a shipment has a problem"),
    "delayed": (15, "a shipment is delayed"),
}


def customer_priority(shipments, commitments, cases) -> list:
    """
    Rank customers by how much they need attention right now.

    Two transparent parts, capped at 100: how much business the customer has
    with us (10 points per shipment, up to 40) and what is going wrong for them
    at this moment (failed attempt or problem 25, delay 15, delivery goal at
    risk 20, open support case 15). Every point comes with a plain reason so an
    agent can see why a customer is at the top. Real account value (revenue,
    contract tier) can be added as another part when that data is connected.
    """
    by_customer: dict = {}
    for s in shipments:
        if s.customer_id:
            by_customer.setdefault(s.customer_id, []).append(s)

    ranked = []
    for customer_id, owned in by_customer.items():
        active = [s for s in owned if s.status not in ("delivered", "cancelled")]
        score = min(40, 10 * len(owned))
        reasons = [f"{len(owned)} shipment{'s' if len(owned) != 1 else ''} with FedEx, {len(active)} on the way"]
        for s in active:
            if s.status in _ACTIVE_PROBLEMS:
                points, why = _ACTIVE_PROBLEMS[s.status]
                score += points
                reasons.append(f"{why} ({s.tracking_id})")
        for c in commitments:
            if c.customer_id == customer_id and c.status == "AT_RISK":
                score += 20
                reasons.append(f"a delivery goal is at risk ({c.tracking_id})")
        open_cases = sum(1 for c in cases if c.customer_id == customer_id and c.status == "open")
        if open_cases:
            score += 15 * open_cases
            reasons.append(f"{open_cases} open support case{'s' if open_cases != 1 else ''}")
        score = min(100, score)
        ranked.append({
            "customer_id": customer_id,
            "score": score,
            "level": "critical" if score >= 70 else "high" if score >= 45 else "standard",
            "shipments": len(owned),
            "active_shipments": len(active),
            "reasons": reasons,
        })
    ranked.sort(key=lambda r: (-r["score"], r["customer_id"]))
    return ranked


def understanding_summary(db: Session) -> dict:
    """What the understanding layer saw across conversations: mood, urgency,
    clarity, handoffs, guardrail holds, and what a conversation turn costs.
    Built from derived labels only; no message text is stored."""
    rows = db.query(ConversationSignal).all()
    turns = len(rows)
    model_rows = [r for r in rows if (r.prompt_tokens or 0) + (r.completion_tokens or 0) > 0]
    cost = sum((r.prompt_tokens or 0) * settings.LLM_INPUT_USD_PER_MTOK
               + (r.completion_tokens or 0) * settings.LLM_OUTPUT_USD_PER_MTOK for r in model_rows) / 1_000_000
    resolved = sum(1 for r in rows if r.resolved == "true")
    return {
        "turns": turns,
        "sentiment": dict(Counter(r.sentiment for r in rows)),
        "urgent": sum(1 for r in rows if r.urgency == "urgent"),
        "low_confidence": sum(1 for r in rows if (r.confidence or 0) < 0.4),
        "avg_confidence": round(sum(r.confidence or 0 for r in rows) / turns, 2) if turns else None,
        "intents": dict(Counter(r.intent for r in rows).most_common(8)),
        "escalations": dict(Counter(r.escalation for r in rows if r.escalation != "none")),
        "injection_screened": sum(1 for r in rows if r.guardrail == "injection_screened"),
        "held_unclear": sum(1 for r in rows if r.guardrail == "low_confidence_hold"),
        "resolved_turns": resolved,
        "resolution_rate": round(resolved / turns, 3) if turns else None,
        "model_turns": len(model_rows),
        "avg_tokens_per_turn": (round(sum((r.prompt_tokens or 0) + (r.completion_tokens or 0) for r in model_rows)
                                      / len(model_rows)) if model_rows else None),
        "est_cost_per_turn_usd": round(cost / len(model_rows), 4) if model_rows else None,
        "est_cost_per_resolved_usd": round(cost / resolved, 4) if (model_rows and resolved) else None,
        "price_basis": (f"${settings.LLM_INPUT_USD_PER_MTOK:g} in / ${settings.LLM_OUTPUT_USD_PER_MTOK:g} out "
                        "per million tokens (configurable estimate)"),
    }


def agent_analytics(db: Session) -> dict:
    events = list_agent_events(db)
    guardrail_stops = sum(1 for e in events if _is_guardrail_stop(e))
    executed = len(events) - guardrail_stops
    baseline = max(0, settings.OPS_BASELINE_ACTIONS)
    baseline_errors = min(baseline, max(0, settings.OPS_BASELINE_ERRORS))

    tool_counter = Counter()
    tool_ok = Counter()
    provider_counter = Counter()
    ok_total = 0
    for e in events:
        tool_counter[e.tool] += 1
        provider_counter[e.provider or "unknown"] += 1
        if e.ok == "true":
            tool_ok[e.tool] += 1
            ok_total += 1

    cases = db.query(SupportCase).all()
    notifications = db.query(Notification).all()
    shipments = db.query(Shipment).all()
    commitments = db.query(DeliveryCommitment).all()

    return {
        "totals": {
            "agent_actions": len(events),
            # Actions that ran to completion and verified, over actions that were
            # allowed to run (live + seeded demo history). Guardrail stops excluded.
            "success_rate": (round((ok_total + baseline - baseline_errors) / (executed + baseline), 5)
                             if (executed + baseline) else None),
            "actions_measured": executed + baseline,
            "baseline_actions": baseline,
            "guardrail_stops": guardrail_stops,
            "cases_total": len(cases),
            "cases_open": sum(1 for c in cases if c.status == "open"),
            "notifications_sent": len(notifications),
            "preferences_stored": db.query(CustomerPreference).count(),
            "cost_avoided_usd": round(sum(e.cost_avoided or 0.0 for e in events), 2),
        },
        "commitments": {
            "total": len(commitments),
            "by_status": dict(Counter(c.status for c in commitments)),
            "at_risk": [
                {
                    "commitment_id": c.id,
                    "tracking_id": c.tracking_id,
                    "customer_id": c.customer_id,
                    "target_date": c.target_date,
                    "risk_reason": c.risk_reason,
                }
                for c in commitments if c.status == "AT_RISK"
            ],
        },
        "customer_priority": customer_priority(shipments, commitments, cases),
        "understanding": understanding_summary(db),
        "tool_usage": [
            {"tool": tool, "count": count, "ok": tool_ok.get(tool, 0)}
            for tool, count in tool_counter.most_common()
        ],
        "provider_usage": dict(provider_counter),
        "notifications_by_type": dict(Counter(n.notification_type for n in notifications)),
        "shipments_by_status": dict(Counter(s.status for s in shipments)),
        "recent_actions": [
            {
                "tool": e.tool,
                "ok": e.ok == "true",
                "role": e.role,
                "provider": e.provider,
                "note": e.note,
                "tracking_id": e.tracking_id,
                "cost_avoided": e.cost_avoided or 0.0,
                "at": e.created_at.isoformat() if e.created_at else None,
            }
            for e in events[:12]
        ],
    }
