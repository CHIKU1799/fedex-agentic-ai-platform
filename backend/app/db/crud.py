import uuid
from datetime import datetime, timedelta, timezone
from sqlalchemy.orm import Session
from app.db.models import (
    Shipment, Notification, CustomerPreference, SupportCase, AgentEvent, DeliveryCommitment,
)


# ── Shipment CRUD ──

def get_shipment(db: Session, tracking_id: str):
    return db.query(Shipment).filter(Shipment.tracking_id == tracking_id).first()


def list_shipments_by_customer(db: Session, customer_id: str):
    return (
        db.query(Shipment)
        .filter(Shipment.customer_id == customer_id)
        .order_by(Shipment.created_at.desc())
        .all()
    )


def create_shipment(db: Session, shipment_data: dict):
    shipment = Shipment(**shipment_data)
    db.add(shipment)
    db.commit()
    db.refresh(shipment)
    return shipment


def update_shipment(db: Session, tracking_id: str, updates: dict):
    shipment = get_shipment(db, tracking_id)
    if not shipment:
        return None
    for key, value in updates.items():
        setattr(shipment, key, value)
    shipment.updated_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(shipment)
    return shipment


def cancel_shipment(db: Session, tracking_id: str):
    shipment = get_shipment(db, tracking_id)
    if not shipment:
        return None
    shipment.status = "cancelled"
    shipment.updated_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(shipment)
    return shipment


# ── Notification CRUD ──

def create_notification(db: Session, customer_id: str, tracking_id: str, message: str, notification_type: str):
    notification = Notification(
        id=str(uuid.uuid4()),
        customer_id=customer_id,
        tracking_id=tracking_id,
        message=message,
        notification_type=notification_type,
    )
    db.add(notification)
    db.commit()
    db.refresh(notification)
    return notification


def get_notifications(db: Session, customer_id: str):
    return db.query(Notification).filter(Notification.customer_id == customer_id).order_by(Notification.created_at.desc()).all()


def mark_notification_read(db: Session, notification_id: str):
    notification = db.query(Notification).filter(Notification.id == notification_id).first()
    if not notification:
        return None
    notification.is_read = "true"
    db.commit()
    db.refresh(notification)
    return notification

# ── Customer preference CRUD (agent memory) ──

def upsert_preference(db: Session, customer_id: str, preference: str, value: str):
    row = (
        db.query(CustomerPreference)
        .filter(CustomerPreference.customer_id == customer_id,
                CustomerPreference.preference == preference)
        .first()
    )
    if row:
        row.value = value
        row.updated_at = datetime.now(timezone.utc)
    else:
        row = CustomerPreference(
            id=str(uuid.uuid4()), customer_id=customer_id,
            preference=preference, value=value,
        )
        db.add(row)
    db.commit()
    db.refresh(row)
    return row


def get_preferences(db: Session, customer_id: str):
    return (
        db.query(CustomerPreference)
        .filter(CustomerPreference.customer_id == customer_id)
        .order_by(CustomerPreference.preference)
        .all()
    )


# ── Support case CRUD (human handoff) ──

def create_support_case(db: Session, customer_id: str, summary: str,
                        tracking_id: str = "", priority: str = "normal"):
    case = SupportCase(
        id=f"CASE-{uuid.uuid4().hex[:8].upper()}",
        customer_id=customer_id,
        tracking_id=tracking_id,
        summary=summary,
        priority=priority,
    )
    db.add(case)
    db.commit()
    db.refresh(case)
    return case


def list_support_cases(db: Session, customer_id: str = ""):
    query = db.query(SupportCase)
    if customer_id:
        query = query.filter(SupportCase.customer_id == customer_id)
    return query.order_by(SupportCase.created_at.desc()).all()


def notify_once(db: Session, customer_id: str, tracking_id: str, message: str,
                notification_type: str, window_hours: int = 24):
    """Create a notification unless the same shipment/type was already
    notified and is either still unread OR was created inside the dedupe
    window. Stops both inbox spam and the read-then-refire duplicate."""
    if not customer_id:
        return None
    cutoff = datetime.now(timezone.utc) - timedelta(hours=window_hours)
    existing = (
        db.query(Notification)
        .filter(
            Notification.customer_id == customer_id,
            Notification.tracking_id == tracking_id,
            Notification.notification_type == notification_type,
        )
        .all()
    )
    for n in existing:
        created = n.created_at
        if created is not None and created.tzinfo is None:
            created = created.replace(tzinfo=timezone.utc)
        if n.is_read != "true" or (created is not None and created >= cutoff):
            return None
    return create_notification(db, customer_id, tracking_id, message, notification_type)


# ── Agent audit events (agentic analytics + activity feed) ──

def _event_hash(event, prev_hash: str) -> str:
    from app.core.crypto import audit_mac
    return audit_mac(prev_hash, event.seq, event.id, event.username, event.role, event.tool, event.ok,
                     event.provider, event.tracking_id, event.customer_id, event.note,
                     f"{event.cost_avoided or 0.0:.4f}")


def record_agent_event(db: Session, username: str, role: str, tool: str,
                       ok: bool, provider: str = "", tracking_id: str = "",
                       customer_id: str = "", note: str = "",
                       cost_avoided: float = 0.0):
    """Best-effort audit write: analytics must never break the action.

    The note is PII-masked, and each record is chained to the previous one
    with a keyed hash so an edited, removed or re-ordered record is detected
    by ``verify_audit_chain``."""
    from app.core.guardrails import mask_pii
    try:
        last = db.query(AgentEvent).order_by(AgentEvent.seq.desc()).first()
        prev_hash = (last.hash or "") if last is not None and last.seq is not None else ""
        seq = ((last.seq or 0) + 1) if last is not None else 1
        event = AgentEvent(
            id=str(uuid.uuid4()), username=username, role=role,
            tool=tool, ok="true" if ok else "false", provider=provider,
            tracking_id=tracking_id or "", customer_id=customer_id or "",
            note=mask_pii(note or "")[:500], cost_avoided=cost_avoided or 0.0,
            seq=seq, prev_hash=prev_hash,
        )
        event.hash = _event_hash(event, prev_hash)
        db.add(event)
        db.commit()
        return event
    except Exception:
        db.rollback()
        return None


def verify_audit_chain(db: Session) -> dict:
    """Walk the audit trail in order and recompute every link."""
    events = (db.query(AgentEvent).filter(AgentEvent.seq.isnot(None))
              .order_by(AgentEvent.seq.asc()).all())
    legacy = db.query(AgentEvent).filter(AgentEvent.seq.is_(None)).count()
    prev_hash, expected_seq = "", None
    for e in events:
        if expected_seq is not None and e.seq != expected_seq:
            return {"intact": False, "records": len(events), "legacy_records": legacy,
                    "broken_at": e.seq, "reason": "a record is missing or out of order"}
        if (e.prev_hash or "") != prev_hash or e.hash != _event_hash(e, prev_hash):
            return {"intact": False, "records": len(events), "legacy_records": legacy,
                    "broken_at": e.seq, "reason": "a record does not match its hash"}
        prev_hash, expected_seq = e.hash, e.seq + 1
    return {"intact": True, "records": len(events), "legacy_records": legacy, "broken_at": None, "reason": ""}


def record_conversation_signal(db: Session, **fields):
    """Best-effort: derived labels for one assistant turn. Never message text."""
    from app.db.models import ConversationSignal
    try:
        row = ConversationSignal(id=str(uuid.uuid4()), **fields)
        db.add(row)
        db.commit()
        return row
    except Exception:
        db.rollback()
        return None


def list_agent_events(db: Session, limit: int = 500, customer_id: str = ""):
    query = db.query(AgentEvent)
    if customer_id:
        query = query.filter(AgentEvent.customer_id == customer_id)
    return query.order_by(AgentEvent.created_at.desc()).limit(limit).all()


# ── Delivery commitments (goal-driven autonomy) ──

def create_commitment(db: Session, tracking_id: str, customer_id: str,
                      target_date: str, priority: str = "normal"):
    commitment = DeliveryCommitment(
        id=f"C-{uuid.uuid4().hex[:8].upper()}",
        tracking_id=tracking_id,
        customer_id=customer_id,
        target_date=target_date,
        priority=priority,
    )
    db.add(commitment)
    db.commit()
    db.refresh(commitment)
    return commitment


def list_commitments(db: Session, customer_id: str = "", active_only: bool = False):
    query = db.query(DeliveryCommitment)
    if customer_id:
        query = query.filter(DeliveryCommitment.customer_id == customer_id)
    if active_only:
        query = query.filter(DeliveryCommitment.status.in_(("ACTIVE", "AT_RISK")))
    return query.order_by(DeliveryCommitment.created_at.desc()).all()


def set_commitment_status(db: Session, commitment_id: str, status: str, risk_reason: str = ""):
    commitment = db.query(DeliveryCommitment).filter(DeliveryCommitment.id == commitment_id).first()
    if not commitment:
        return None
    commitment.status = status
    commitment.risk_reason = risk_reason
    commitment.updated_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(commitment)
    return commitment
