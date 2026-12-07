"""Customer priority: transparent ranking of who needs attention first."""
from types import SimpleNamespace as NS

from app.services.analytics_service import customer_priority


def _ship(tid, cust, status):
    return NS(tracking_id=tid, customer_id=cust, status=status)


def test_problems_outrank_volume():
    shipments = [
        _ship("A1", "BIG", "in_transit"), _ship("A2", "BIG", "delivered"), _ship("A3", "BIG", "in_transit"),
        _ship("B1", "SMALL", "delivery_attempt_failed"), _ship("B2", "SMALL", "delayed"),
    ]
    ranked = customer_priority(shipments, [], [])
    assert [r["customer_id"] for r in ranked] == ["SMALL", "BIG"]
    assert ranked[0]["score"] == 20 + 25 + 15
    assert ranked[0]["level"] == "high"
    assert any("B1" in why for why in ranked[0]["reasons"])
    assert ranked[1]["score"] == 30 and ranked[1]["level"] == "standard"


def test_at_risk_goal_and_open_case_add_points_and_cap_at_100():
    shipments = [_ship(f"C{i}", "C", "exception") for i in range(5)]
    commitments = [NS(customer_id="C", tracking_id="C0", status="AT_RISK")]
    cases = [NS(customer_id="C", status="open"), NS(customer_id="C", status="closed")]
    ranked = customer_priority(shipments, commitments, cases)
    assert ranked[0]["score"] == 100 and ranked[0]["level"] == "critical"
    assert "1 open support case" in ranked[0]["reasons"]


def test_delivered_shipments_do_not_count_as_problems():
    ranked = customer_priority([_ship("D1", "D", "delivered")], [], [])
    assert ranked[0]["score"] == 10 and ranked[0]["active_shipments"] == 0
