"""Authentication + authorization (Secure by Design)."""


from fakes import FUTURE_DATE


def test_public_tracking_needs_no_auth(client):
    r = client.get("/track/FX100001")
    assert r.status_code == 200
    assert r.json()["status"] == "in_transit"


def test_token_rejects_bad_credentials(client):
    r = client.post("/auth/token", data={"username": "cust001", "password": "nope"})
    assert r.status_code == 401
    # Message must not reveal which field was wrong.
    assert "username or password" in r.json()["detail"].lower()


def test_mutation_requires_auth(client):
    r = client.post("/reschedule", json={"tracking_id": "FX100001", "new_date": FUTURE_DATE})
    assert r.status_code == 401


def test_customer_cannot_touch_other_customers_shipment(client, cust002_auth):
    # cust002 does NOT own FX100001 (CUST001's shipment).
    r = client.post("/reschedule", headers=cust002_auth,
                    json={"tracking_id": "FX100001", "new_date": FUTURE_DATE})
    assert r.status_code == 403
    # And the shipment must be untouched.
    assert client.get("/track/FX100001").json()["status"] == "in_transit"


def test_customer_can_modify_own_shipment(client, cust001_auth):
    r = client.post("/reschedule", headers=cust001_auth,
                    json={"tracking_id": "FX100001", "new_date": FUTURE_DATE})
    assert r.status_code == 200
    assert r.json()["status"] == "rescheduled"
    assert client.get("/track/FX100001").json()["eta"] == FUTURE_DATE


def test_agent_can_modify_any_shipment(client, agent_auth):
    r = client.post("/reschedule", headers=agent_auth,
                    json={"tracking_id": "FX100001", "new_date": FUTURE_DATE})
    assert r.status_code == 200


def test_only_agent_can_create_shipment(client, cust001_auth, agent_auth):
    payload = {"tracking_id": "FX900001", "location": "X", "eta": "2026-12-01",
               "customer_id": "CUST001", "origin": "A", "destination": "B"}
    assert client.post("/shipment", headers=cust001_auth, json=payload).status_code == 403
    assert client.post("/shipment", headers=agent_auth, json=payload).status_code == 200


def test_customer_cannot_read_other_notifications(client, cust002_auth):
    r = client.get("/notifications/CUST001", headers=cust002_auth)
    assert r.status_code == 403


def test_invalid_token_rejected(client):
    r = client.post("/reschedule",
                    headers={"Authorization": "Bearer not.a.real.token"},
                    json={"tracking_id": "FX100001", "new_date": FUTURE_DATE})
    assert r.status_code == 401


def test_customer_cannot_mark_another_customers_alert_read(client, cust002_auth, cust001_auth):
    # n1 belongs to CUST001. Another customer gets a 404 (existence not revealed)
    # and the alert stays unread.
    r = client.patch("/notifications/n1/read", headers=cust002_auth)
    assert r.status_code == 404
    notes = client.get("/notifications/CUST001", headers=cust001_auth).json()["notifications"]
    assert notes[0]["is_read"] == "false"


def test_owner_and_agent_can_mark_alert_read(client, cust001_auth, agent_auth):
    assert client.patch("/notifications/n1/read", headers=cust001_auth).status_code == 200
    notes = client.get("/notifications/CUST001", headers=cust001_auth).json()["notifications"]
    assert notes[0]["is_read"] == "true"
    assert client.patch("/notifications/n1/read", headers=agent_auth).status_code == 200
    assert client.patch("/notifications/missing/read", headers=agent_auth).status_code == 404


def test_barcode_scan_requires_sign_in(client):
    r = client.post("/scan", files={"file": ("x.png", b"not-an-image", "image/png")})
    assert r.status_code == 401
