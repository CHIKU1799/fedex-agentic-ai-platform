"""Encryption at rest, the tamper-evident audit trail, the security posture
endpoint and data minimisation for guests."""
import pytest
from sqlalchemy import text

from app.core import crypto
from app.db.crud import record_agent_event, verify_audit_chain
from app.db.database import SessionLocal, engine


def test_sensitive_columns_are_ciphertext_on_disk(client, cust001_auth):
    client.post("/ask", json={"query": "My package FX100001 arrived damaged"}, headers=cust001_auth)
    with engine.connect() as conn:
        raw_dest = conn.execute(text("SELECT destination FROM shipments WHERE tracking_id='FX100001'")).scalar()
        raw_note = conn.execute(text("SELECT message FROM notifications LIMIT 1")).scalar()
        raw_case = conn.execute(text("SELECT summary FROM support_cases LIMIT 1")).scalar()
    for raw in (raw_dest, raw_note, raw_case):
        assert raw.startswith("enc:v1:")
    assert "NY" not in raw_dest and "damaged" not in raw_case
    # ...and the application still reads plain text.
    assert client.get("/track/FX100001").json()["destination"] == "NY"


def test_encryption_roundtrip_unique_nonce_and_tamper_detection():
    a, b = crypto.encrypt("221B Baker Street"), crypto.encrypt("221B Baker Street")
    assert a != b and crypto.decrypt(a) == "221B Baker Street"
    tampered = a[:-4] + ("AAAA" if not a.endswith("AAAA") else "BBBB")
    assert crypto.decrypt(tampered) == "[unreadable]"
    assert crypto.decrypt("legacy plaintext") == "legacy plaintext"


def test_audit_trail_is_append_only():
    db = SessionLocal()
    record_agent_event(db, "cust001", "customer", "track_shipment", True, note="Checked shipment status")
    with pytest.raises(Exception):
        db.execute(text("UPDATE agent_events SET note='edited'"))
    db.rollback()
    with pytest.raises(Exception):
        db.execute(text("DELETE FROM agent_events"))
    db.rollback()
    db.close()


def test_audit_chain_detects_an_edit_even_if_the_triggers_are_removed():
    db = SessionLocal()
    for i in range(3):
        record_agent_event(db, "cust001", "customer", "track_shipment", True, note=f"step {i}")
    assert verify_audit_chain(db) == {"intact": True, "records": 3, "legacy_records": 0, "broken_at": None, "reason": ""}
    # Someone with direct database access drops the trigger and rewrites history.
    db.execute(text("DROP TRIGGER agent_events_no_update"))
    db.execute(text("UPDATE agent_events SET note='nothing happened' WHERE seq=2"))
    db.commit()
    db.expire_all()
    result = verify_audit_chain(db)
    assert result["intact"] is False and result["broken_at"] == 2
    db.close()


def test_audit_notes_are_pii_masked():
    db = SessionLocal()
    e = record_agent_event(db, "cust001", "customer", "redirect_package", False,
                           note="Refused: contact jo@example.com or 9876543210")
    assert "example.com" not in e.note and "9876543210" not in e.note
    db.close()


def test_posture_is_agent_only_and_reports_live_state(client, cust001_auth, agent_auth):
    assert client.get("/security/posture", headers=cust001_auth).status_code == 403
    assert client.get("/audit/verify", headers=cust001_auth).status_code == 403
    p = client.get("/security/posture", headers=agent_auth).json()
    assert p["counts"]["attention"] == 0
    assert p["encryption_at_rest"]["encrypted"] == p["encryption_at_rest"]["checked"] > 0
    assert p["audit"]["intact"] is True and p["audit"]["append_only"] is True
    layers = {c["layer"] for c in p["controls"]}
    assert layers == {l["key"] for l in p["layers"]}


def test_guest_tracking_does_not_reveal_the_customer(client, cust001_auth, cust002_auth, agent_auth):
    assert client.get("/track/FX100001").json()["customer_id"] is None
    assert client.get("/track/FX100001", headers=cust002_auth).json()["customer_id"] is None
    assert client.get("/track/FX100001", headers=cust001_auth).json()["customer_id"] == "CUST001"
    assert client.get("/track/FX100001", headers=agent_auth).json()["customer_id"] == "CUST001"


def test_forged_forwarded_for_does_not_reset_the_rate_limit(monkeypatch):
    from app.core.config import settings
    from app.core.middleware import RateLimitMiddleware
    from starlette.requests import Request
    mw = RateLimitMiddleware(app=None)
    scope = {"type": "http", "headers": [(b"x-forwarded-for", b"1.2.3.4")], "client": ("10.0.0.9", 1234)}
    monkeypatch.setattr(settings, "TRUST_PROXY_HEADERS", False)
    assert mw._client_ip(Request(scope)) == "10.0.0.9"
    monkeypatch.setattr(settings, "TRUST_PROXY_HEADERS", True)
    scope["headers"].append((b"x-real-ip", b"8.8.8.8"))
    assert mw._client_ip(Request(scope)) == "8.8.8.8"
