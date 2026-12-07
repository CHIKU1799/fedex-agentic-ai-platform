from sqlalchemy import Column, DDL, Float, Integer, String, DateTime, Text, event
from datetime import datetime, timezone
from app.core.crypto import EncryptedText
from app.db.database import Base


class Shipment(Base):
    __tablename__ = "shipments"

    tracking_id = Column(String, primary_key=True)
    status = Column(String)
    location = Column(String)
    eta = Column(String)
    customer_id = Column(String, index=True)
    origin = Column(String)
    destination = Column(EncryptedText)   # delivery address: encrypted at rest
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))
    updated_at = Column(DateTime, default=lambda: datetime.now(timezone.utc), onupdate=lambda: datetime.now(timezone.utc))


class Notification(Base):
    __tablename__ = "notifications"

    id = Column(String, primary_key=True)
    customer_id = Column(String, index=True)
    tracking_id = Column(String)
    message = Column(EncryptedText)       # encrypted at rest
    notification_type = Column(String)  # delay, eta_update, delivered, exception
    is_read = Column(String, default="false")
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))

class CustomerPreference(Base):
    """Durable customer memory written by the agent (e.g. delivery_window:
    'after 6pm'). Injected into the planner's system prompt every turn so
    the assistant personalizes without being reminded."""
    __tablename__ = "customer_preferences"

    id = Column(String, primary_key=True)
    customer_id = Column(String, index=True)
    preference = Column(String)  # e.g. delivery_window, preferred_pickup, contact_channel
    value = Column(EncryptedText)         # encrypted at rest
    updated_at = Column(DateTime, default=lambda: datetime.now(timezone.utc), onupdate=lambda: datetime.now(timezone.utc))


class SupportCase(Base):
    """Human-handoff record. The agent writes the summary itself from the
    conversation, so a support rep starts with context instead of a cold
    transcript."""
    __tablename__ = "support_cases"

    id = Column(String, primary_key=True)  # e.g. CASE-1A2B3C4D
    customer_id = Column(String, index=True)
    tracking_id = Column(String)
    summary = Column(EncryptedText)       # encrypted at rest
    priority = Column(String, default="normal")  # low, normal, high
    status = Column(String, default="open")      # open, in_progress, resolved
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))


class AgentEvent(Base):
    """Audit trail of every action the agent takes (agentic loop, fallback
    router, fleet watch, verification checks). Powers the agentic-analytics
    dashboard and the customer-facing activity feed: what the AI actually
    did, why, how reliably, and what it saved."""
    __tablename__ = "agent_events"

    id = Column(String, primary_key=True)
    username = Column(String)
    role = Column(String)
    tool = Column(String, index=True)
    ok = Column(String, default="true")        # "true" / "false"
    provider = Column(String, default="")      # anthropic / groq / offline / fleet_watch
    tracking_id = Column(String, default="")
    customer_id = Column(String, index=True, default="")
    note = Column(Text, default="")            # the "reason" column of the action log
    cost_avoided = Column(Float, default=0.0)  # $ vs the failed-attempt benchmark
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))
    # Tamper evidence: each record carries a keyed hash of itself and of the
    # record before it. The table is also append-only (database triggers).
    seq = Column(Integer, index=True)
    prev_hash = Column(String, default="")
    hash = Column(String, default="")


# Append-only, enforced by the database: an audit record can be added, never
# changed or removed. Created with the table, so it also holds in tests.
for _name, _verb in (("agent_events_no_update", "UPDATE"), ("agent_events_no_delete", "DELETE")):
    event.listen(AgentEvent.__table__, "after_create", DDL(
        f"CREATE TRIGGER IF NOT EXISTS {_name} BEFORE {_verb} ON agent_events "
        "BEGIN SELECT RAISE(ABORT, 'agent_events is append-only'); END").execute_if(dialect="sqlite"))


class ConversationSignal(Base):
    """One row per assistant turn, holding only derived labels (never the
    message text): what was asked, how the customer sounded, how sure FedE
    was, what the guardrails did and what the turn cost. Feeds the
    understanding panel on the Operations screen."""
    __tablename__ = "conversation_signals"

    id = Column(String, primary_key=True)
    username = Column(String, default="")
    customer_id = Column(String, index=True, default="")
    intent = Column(String, default="")
    sentiment = Column(String, default="calm")
    urgency = Column(String, default="normal")
    confidence = Column(Float, default=0.0)
    escalation = Column(String, default="none")   # none / offer / auto / requested
    guardrail = Column(String, default="")        # "" / injection_screened / low_confidence_hold
    provider = Column(String, default="")
    prompt_tokens = Column(Integer, default=0)
    completion_tokens = Column(Integer, default=0)
    resolved = Column(String, default="false")    # a tool ran successfully and no handoff was needed
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))


class DeliveryCommitment(Base):
    """An outcome the agent is responsible for ("deliver FX123 by Friday").
    The monitoring loop re-evaluates every active commitment against ETA,
    status and weather, marks it AT_RISK/MET/MISSED, and intervenes."""
    __tablename__ = "delivery_commitments"

    id = Column(String, primary_key=True)      # e.g. C-1A2B3C4D
    tracking_id = Column(String, index=True)
    customer_id = Column(String, index=True)
    goal_type = Column(String, default="DELIVER_BY")
    target_date = Column(String)               # YYYY-MM-DD
    status = Column(String, default="ACTIVE")  # ACTIVE, AT_RISK, MET, MISSED, CANCELLED
    priority = Column(String, default="normal")
    risk_reason = Column(Text, default="")
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))
    updated_at = Column(DateTime, default=lambda: datetime.now(timezone.utc), onupdate=lambda: datetime.now(timezone.utc))
