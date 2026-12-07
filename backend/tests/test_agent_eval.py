"""
Agent evaluation set (hardening item: "agent evaluation set run in CI").

Replays evals/conversations.json against the deterministic path and checks
what FedE understood (intent, mood, urgency, clarity), what the policy did
(escalation, guardrail) and what actually changed in the database.
"""
import json
from pathlib import Path

import pytest

CASES = json.loads((Path(__file__).resolve().parents[1] / "evals" / "conversations.json").read_text())["cases"]
_PASSWORDS = {"cust001": "cust001-demo", "cust002": "cust002-demo", "agent": "fedex-agent-demo"}


def _headers(client, username):
    if not username:
        return {}
    token = client.post("/auth/token", data={"username": username, "password": _PASSWORDS[username]}).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


@pytest.mark.parametrize("case", CASES, ids=[c["id"] for c in CASES])
def test_eval_case(client, agent_auth, case):
    headers = _headers(client, case["user"])
    for turn in case["turns"]:
        r = client.post("/ask", json={"query": turn["say"], "session_id": "eval-" + case["id"]}, headers=headers)
        assert r.status_code == 200, r.text
        body = r.json()["response"]
        u, esc = body["understanding"], body["escalation"]
        for key in ("intent", "sentiment", "urgency", "language"):
            if key in turn:
                assert u[key] == turn[key], f"{key}: expected {turn[key]}, got {u[key]}"
        if "low_confidence" in turn:
            assert u["low_confidence"] is turn["low_confidence"]
        if "min_confidence" in turn:
            assert u["confidence"] >= turn["min_confidence"]
        if "escalation" in turn:
            assert esc["action"] == turn["escalation"], esc
        if "guardrail" in turn:
            assert body["guardrail"] == turn["guardrail"]
        if "case_opened" in turn:
            assert bool(esc["case_id"]) is turn["case_opened"]
        if turn.get("case_priority"):
            cases = client.get("/cases", headers=agent_auth).json()["cases"]
            assert [c for c in cases if c["case_id"] == esc["case_id"]][0]["priority"] == turn["case_priority"]
        for tid, status in turn.get("status_after", {}).items():
            assert client.get(f"/track/{tid}").json()["status"] == status
        for tid, eta in turn.get("eta_after", {}).items():
            assert client.get(f"/track/{tid}").json()["eta"] == eta
