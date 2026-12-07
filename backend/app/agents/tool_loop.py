"""
The agentic tool loop: the model plans, the platform decides what may run.

One customer message is one ``run``. Each round the model either answers or
asks for tools. Before any tool runs, the platform checks, in this order:

1. Is the turn locked? After a high-impact tool has been refused, the
   customer has to answer first. The model may ask, never retry.
2. Is the turn held to read-only? A message that tripped the injection
   screen, or one too unclear to act on, cannot change anything.
3. Otherwise the tool goes through ``execute_tool``: tier check, execute,
   verify by reading back, audit log.

Before a final answer goes out, the integrity guard checks that any claim of
a change is backed by a tool that actually succeeded.

The loop is provider-agnostic (Anthropic or Groq, see ``llm_service``).
"""
import json
from dataclasses import dataclass, field
from typing import Optional

from sqlalchemy.orm import Session

from app.agents import confirmations, integrity, prompts
from app.agents.agent_tools import HIGH_IMPACT, REVERSIBLE, TOOL_SCHEMAS, TOOLS, execute_tool, tier_of
from app.core.logger import get_logger
from app.core.security import User
from app.db.crud import record_agent_event

logger = get_logger()

MAX_TOOL_ROUNDS = 5
# After this many retries against a locked turn, the platform asks the
# customer itself instead of waiting for the model to do it.
_MAX_LOCKED_RETRIES = 2

# Why a turn is read-only, as told to the model.
HOLD_REASONS = {
    "injection_screened": ("Held by the platform: this message matched the prompt-injection screen, so only "
                           "read-only tools may run in this turn. Tell the customer nothing was changed and "
                           "ask them to repeat the request in plain words."),
    "low_confidence_hold": ("Held by the platform: the request is not clear enough to change anything. Ask the "
                            "customer one short clarifying question; do not retry this tool in this turn."),
}
_HOLD_AUDIT_NOTES = {
    "injection_screened": "Refused: turn held to read-only (prompt-injection screen)",
    "low_confidence_hold": "Refused: turn held to read-only (request not clear)",
}


def empty_usage() -> dict:
    return {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0, "model_calls": 0}


class TurnInterrupted(Exception):
    """The provider failed after a change had already been made.

    Carries an honest, finished reply, so the caller never re-runs the turn
    on another provider and repeats the change.
    """

    def __init__(self, result: dict, cause: Exception):
        super().__init__(str(cause))
        self.result = result
        self.cause = cause


@dataclass
class _Turn:
    """Everything the loop tracks while handling one customer message."""
    provider_name: str
    session_key: str
    grant: Optional[dict]          # the one high-impact action the customer confirmed, if any
    hold: str                      # "" or a key of HOLD_REASONS
    actions: list = field(default_factory=list)
    data: Optional[dict] = None    # result of the last successful tool, for the UI cards
    usage: dict = field(default_factory=empty_usage)
    integrity: str = "clean"       # clean | corrected | overridden | locked | interrupted
    awaiting_confirmation: bool = False
    locked_retries: int = 0

    def count(self, model_turn) -> None:
        """Accumulate the real token usage the provider reported."""
        self.usage["model_calls"] += 1
        self.usage["prompt_tokens"] += model_turn.prompt_tokens
        self.usage["completion_tokens"] += model_turn.completion_tokens
        self.usage["total_tokens"] += model_turn.prompt_tokens + model_turn.completion_tokens

    def reply(self, text: str) -> dict:
        return {
            "intent": "agentic",
            "actions_taken": self.actions,
            "data": self.data or {},
            "response": text,
            "llm_provider": self.provider_name,
            "usage": self.usage,
            "integrity": self.integrity,
        }


def _is_held(turn: _Turn, tool_name: str) -> bool:
    """A held turn is read-only. Asking for a person is still allowed when the
    request was merely unclear (but not when it tripped the injection screen)."""
    if not turn.hold or tier_of(tool_name) < REVERSIBLE:
        return False
    return not (turn.hold == "low_confidence_hold" and tool_name == "create_support_case")


def _run_tool(turn: _Turn, call, db: Session, user: User) -> dict:
    """Apply the platform's gates to one tool call, then execute it."""
    tracking_id = str((call.args or {}).get("tracking_id", "") or "").upper()

    if turn.awaiting_confirmation and tier_of(call.name) >= HIGH_IMPACT:
        turn.locked_retries += 1
        return {"ok": False, "requires_confirmation": True,
                "error": "Locked: the customer has not confirmed yet. Ask them and stop."}

    if _is_held(turn, call.name):
        record_agent_event(db, user.username, user.role, call.name, False, turn.provider_name,
                           tracking_id, user.customer_id or "", _HOLD_AUDIT_NOTES[turn.hold])
        return {"ok": False, "held": True, "error": HOLD_REASONS[turn.hold]}

    confirmed = bool(turn.grant and turn.grant.get("tool") == call.name
                     and turn.grant.get("tracking_id") == tracking_id)
    outcome = execute_tool(call.name, call.args, db, user, provider=turn.provider_name,
                           confirmed_by_customer=confirmed)
    if outcome.get("requires_confirmation") and not turn.awaiting_confirmation:
        # Lock the turn and remember what to ask, so only the customer's own
        # next message can open this exact action.
        turn.awaiting_confirmation = True
        confirmations.remember(turn.session_key, call.name, tracking_id)
    return outcome


def _action_entry(call, outcome: dict) -> dict:
    """What the UI and the analytics see about one tool call."""
    entry = {"tool": call.name, "arguments": call.args, "ok": outcome.get("ok", False)}
    if outcome.get("requires_confirmation"):
        entry["requires_confirmation"] = True
    if outcome.get("held"):
        entry["held"] = True
    if outcome.get("ok") and isinstance(outcome.get("result"), dict) and outcome["result"].get("verified"):
        entry["verified"] = True
    if not outcome.get("ok") and outcome.get("error"):
        entry["error"] = str(outcome["error"])[:200]
    return entry


def _platform_asks(turn: _Turn) -> dict:
    """The model kept retrying a locked action instead of asking. The platform asks."""
    pending = confirmations.pending(turn.session_key) or {}
    verb = "cancel" if pending.get("tool") == "cancel_shipment" else "redirect"
    turn.integrity = "locked"
    return turn.reply(f"Before I {verb} {pending.get('tracking_id') or 'this shipment'}, I need your "
                      "confirmation. Do you want me to go ahead?")


def _interrupted(turn: _Turn) -> dict:
    """An honest wrap-up when the provider drops out after a change was made."""
    done = []
    for action in turn.actions:
        if action.get("ok") and tier_of(action["tool"]) >= REVERSIBLE:
            tracking_id = (action.get("arguments") or {}).get("tracking_id")
            done.append(TOOLS[action["tool"]].label + (f" ({tracking_id})" if tracking_id else ""))
    turn.integrity = "interrupted"
    return turn.reply("Here is what I completed: " + "; ".join(done) + ". I lost my connection before I could "
                      "finish the reply, so if you asked for anything else, please ask me again.")


def run(provider, query: str, db: Session, user: User, history: list, *,
        session_key: str = "", grant: Optional[dict] = None, tone: str = "", hold: str = "") -> dict:
    """Handle one customer message with the given provider and return the reply.

    ``grant`` is the platform's record that the customer confirmed one
    specific high-impact action in this very message; it is the only thing
    that lets such a tool run.
    """
    system = (prompts.STABLE_PROMPT, prompts.turn_context(db, user, tone))
    messages = list(history) + [{"role": "user", "content": query}]
    turn = _Turn(provider_name=provider.name, session_key=session_key, grant=grant, hold=hold)

    for _ in range(MAX_TOOL_ROUNDS):
        try:
            model_turn = provider.chat(system, messages, TOOL_SCHEMAS)
        except Exception as exc:
            if integrity.made_a_change(turn.actions):
                raise TurnInterrupted(_interrupted(turn), exc) from exc
            raise
        turn.count(model_turn)

        if not model_turn.tool_calls:
            text = model_turn.text
            if integrity.unbacked_claim(query, text, turn.actions):
                if turn.integrity == "clean":
                    # One correction round: the model may still act, or come clean.
                    turn.integrity = "corrected"
                    logger.warning("Integrity guard: reply claimed a change with no tool call; nudging.")
                    messages.extend(provider.assistant_messages(model_turn))
                    messages.append({"role": "user", "content": integrity.NUDGE})
                    continue
                turn.integrity = "overridden"
                logger.warning("Integrity guard: claim persisted after nudge; replacing reply.")
                text = integrity.HONEST_REPLY
            return turn.reply(text)

        messages.extend(provider.assistant_messages(model_turn))
        tool_results = []
        for call in model_turn.tool_calls:
            # Names and argument keys only: values may hold addresses or other PII.
            logger.info(f"Agent tool call: {call.name}(args: {sorted((call.args or {}).keys())}) as {user.role}")
            outcome = _run_tool(turn, call, db, user)
            turn.actions.append(_action_entry(call, outcome))
            if outcome.get("ok") and "result" in outcome:
                turn.data = outcome["result"]
            tool_results.append({
                "id": call.id,
                "content": json.dumps(outcome, default=str),
                "is_error": not outcome.get("ok", False),
            })
        messages.extend(provider.tool_result_messages(tool_results))

        if turn.locked_retries >= _MAX_LOCKED_RETRIES:
            return _platform_asks(turn)

    logger.warning("Agentic loop hit max tool rounds without a final answer.")
    return turn.reply("I've taken the actions I could. Please let me know if you need anything else.")
