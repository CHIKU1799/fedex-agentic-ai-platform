"""The agent's structure: one tool registry, a cacheable prompt, provider
failover that never repeats a change, and confirmations consumed once."""
import json

import app.agents.planner_agent as planner
from app.agents import agent_tools, prompts
from app.core.config import settings
from app.services import llm_service
from fakes import FUTURE_DATE, FakeAnthropic, msg, tool_call


def _groq_text(text):
    return {"choices": [{"message": {"role": "assistant", "content": text}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5}}


class _FlakyAnthropic:
    """Raises a passing (non-billing) error on the call numbered ``fail_on``."""

    def __init__(self, scripted, fail_on):
        self._inner = FakeAnthropic(scripted)
        self._fail_on = fail_on
        self._count = 0
        outer = self

        class _Messages:
            def create(self, **kwargs):
                outer._count += 1
                if outer._count == outer._fail_on:
                    raise TimeoutError("upstream timed out")
                return outer._inner.messages.create(**kwargs)

        self.messages = _Messages()


def test_every_tool_is_declared_once_with_schema_tier_and_label():
    names = [schema["name"] for schema in agent_tools.TOOL_SCHEMAS]
    assert len(names) == len(set(names)) == len(agent_tools.TOOLS) == len(agent_tools.AUTONOMY_TIERS)
    for tool in agent_tools.TOOLS.values():
        assert tool.tier in (1, 2, 3) and tool.label and tool.description
        assert set(tool.required) <= set(tool.params), tool.name
    # Only the two hard-to-reverse actions are high impact.
    assert {n for n, t in agent_tools.AUTONOMY_TIERS.items() if t == 3} == {"redirect_package", "cancel_shipment"}
    # Every tool that changes a shipment's state is verified by reading it back.
    for name in ("reschedule_delivery", "redirect_package", "cancel_shipment", "hold_at_location"):
        assert agent_tools.TOOLS[name].verify is not None


def test_stable_prompt_is_sent_first_and_marked_cacheable(client, monkeypatch, cust001_auth):
    fake = FakeAnthropic([msg("FX100001 is in transit.")])
    monkeypatch.setattr(planner, "get_llm_client", lambda: fake)
    client.post("/ask", json={"query": "where is FX100001?"}, headers=cust001_auth)
    stable, per_turn = fake.calls[0]["system"]
    assert stable["text"] == prompts.STABLE_PROMPT and stable["cache_control"] == {"type": "ephemeral"}
    # Anything that changes per request stays out of the cached part.
    assert "cache_control" not in per_turn and "CUST001" in per_turn["text"]
    assert "CUST001" not in stable["text"] and "Today is" not in stable["text"]


def test_passing_provider_error_fails_over_to_the_next_provider(client, monkeypatch, cust001_auth):
    monkeypatch.setattr(planner, "get_llm_client", lambda: _FlakyAnthropic([], fail_on=1))
    monkeypatch.setattr(settings, "GROQ_API_KEY", "gsk-test")
    monkeypatch.setattr(llm_service, "_groq_post", lambda payload: _groq_text("FX100001 is in transit."))
    body = client.post("/ask", json={"query": "where is FX100001?"}, headers=cust001_auth).json()["response"]
    assert body["llm_provider"] == "groq" and body["response"] == "FX100001 is in transit."
    # A passing error does not demote the provider for the whole process.
    assert not llm_service.is_demoted("anthropic")


def test_provider_failure_after_a_change_never_repeats_the_change(client, monkeypatch, cust001_auth, agent_auth):
    flaky = _FlakyAnthropic([
        msg(tool_calls=[tool_call("c1", "create_support_case", json.dumps(
            {"customer_id": "CUST001", "summary": "Box arrived crushed.", "tracking_id": "FX100001"}))]),
    ], fail_on=2)
    monkeypatch.setattr(planner, "get_llm_client", lambda: flaky)
    groq_calls = []
    monkeypatch.setattr(settings, "GROQ_API_KEY", "gsk-test")
    monkeypatch.setattr(llm_service, "_groq_post", lambda payload: groq_calls.append(payload) or _groq_text("hi"))

    body = client.post("/ask", json={"query": "my box arrived damaged, FX100001"},
                       headers=cust001_auth).json()["response"]
    assert body["integrity"] == "interrupted"
    assert "Escalated to a human representative (FX100001)" in body["response"]
    assert groq_calls == []  # the turn was not replayed on the other provider
    assert len(client.get("/cases", headers=agent_auth).json()["cases"]) == 1  # one case, not two


def test_confirmation_survives_a_provider_failover(client, monkeypatch, cust001_auth):
    """The customer's "yes" is consumed once per message, so it still counts
    when the first provider is out of credits and the second one answers."""
    ask = FakeAnthropic([
        msg(tool_calls=[tool_call("c1", "cancel_shipment", json.dumps({"tracking_id": "FX100001"}))]),
        msg("Do you want me to cancel FX100001?"),
    ])
    monkeypatch.setattr(planner, "get_llm_client", lambda: ask)
    first = client.post("/ask", json={"query": "cancel FX100001", "session_id": "s1"},
                        headers=cust001_auth).json()["response"]
    assert first["actions_taken"][0]["requires_confirmation"] is True

    class _Broke:
        class messages:
            @staticmethod
            def create(**kwargs):
                raise RuntimeError("Your credit balance is too low")

    monkeypatch.setattr(planner, "get_llm_client", lambda: _Broke())
    monkeypatch.setattr(settings, "GROQ_API_KEY", "gsk-test")
    replies = iter([
        {"choices": [{"message": {"role": "assistant", "content": None, "tool_calls": [
            {"id": "g1", "type": "function",
             "function": {"name": "cancel_shipment", "arguments": json.dumps({"tracking_id": "FX100001"})}}]}}],
         "usage": {}},
        _groq_text("FX100001 is cancelled."),
    ])
    monkeypatch.setattr(llm_service, "_groq_post", lambda payload: next(replies))
    second = client.post("/ask", json={"query": "yes, go ahead", "session_id": "s1"},
                         headers=cust001_auth).json()["response"]
    assert second["llm_provider"] == "groq"
    assert second["actions_taken"][0]["ok"] is True
    assert client.get("/track/FX100001").json()["status"] == "cancelled"


def test_voice_turns_share_the_typed_conversation(client, monkeypatch, cust001_auth):
    import app.agents.voice_agent as voice_agent
    fake = FakeAnthropic([
        msg("FX100001 is in transit."),
        msg(tool_calls=[tool_call("c1", "reschedule_delivery",
                                  json.dumps({"tracking_id": "FX100001", "new_date": FUTURE_DATE}))]),
        msg("Moved it."),
    ])
    monkeypatch.setattr(planner, "get_llm_client", lambda: fake)
    client.post("/ask", json={"query": "where is FX100001?", "session_id": "v1"}, headers=cust001_auth)
    monkeypatch.setattr(voice_agent, "speech_to_text", lambda audio: f"reschedule it to {FUTURE_DATE}")
    r = client.post("/voice", headers=cust001_auth, data={"session_id": "v1"},
                    files={"file": ("a.wav", b"RIFFxxxx", "audio/wav")})
    assert r.json()["response"]["actions_taken"][0]["ok"] is True
    # The spoken turn saw the earlier typed turn as history.
    assert any("where is FX100001?" in str(m.get("content")) for m in fake.calls[1]["messages"])
