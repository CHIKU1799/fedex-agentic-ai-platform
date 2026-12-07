"""
Planner agent: the one entry point for every customer message.

``handle_user_query`` is a short pipeline. Each step lives in its own module
so it can be read, tested and changed on its own:

  1. read the message   guardrails (injection screen, card numbers) and
                        understanding (intent, mood, urgency, confidence)
  2. plan and act       tool_loop with an AI provider, or offline_router
                        when none is configured or reachable
  3. hand over          handoff applies the escalation policy
  4. close the turn     screen the reply, store a masked transcript, record
                        derived signals for analytics

People stay in charge throughout. A high-impact change needs the customer's
own "yes" (``confirmations``), an unclear or suspicious message cannot change
anything, a claim of success has to be backed by a verified tool call
(``integrity``), and a person is offered or brought in when FedE is not
getting the customer anywhere (``handoff``). All of that is code, not prompt.
"""
from dataclasses import dataclass, field
from typing import Optional

from sqlalchemy.orm import Session

from app.agents import confirmations, handoff, offline_router, tool_loop
from app.core import guardrails
from app.core.config import settings
from app.core.logger import get_logger
from app.core.security import User
from app.db.crud import record_agent_event, record_conversation_signal
from app.services import conversation_store, llm_service, understanding
from app.services.llm_service import AnthropicProvider, GroqProvider, ProviderBillingError, get_llm_client

logger = get_logger()

# Kept under their old names for callers and tests that reach them here.
_detect_intent = offline_router.detect_intent
_extract_deadline = offline_router.extract_deadline
_extract_tracking_id = offline_router.extract_tracking_id


@dataclass
class _Message:
    """One customer message, as the platform read it before anything acts."""
    query: str                     # as typed; never sent to a model or stored as is
    model_query: str               # card numbers removed: the only form a model sees
    session_id: str
    session_key: str               # user + client session
    history: list
    understanding: understanding.Understanding
    flags: list = field(default_factory=list)   # injection rules the message matched
    hold: str = ""                 # why this turn is read-only, or ""
    grant: Optional[dict] = None   # the high-impact action the customer just confirmed


def _provider_chain() -> list:
    """Configured, non-demoted providers in preference order.

    Anthropic availability goes through ``get_llm_client()`` (tests patch it
    on this module); Groq needs only its API key. A provider demoted at
    runtime (billing/credential failure) is skipped for this process.
    """
    chain = []
    preference = settings.LLM_PROVIDER
    client = get_llm_client()
    if client is not None and preference in ("auto", "anthropic") and not llm_service.is_demoted("anthropic"):
        chain.append(AnthropicProvider(client))
    if settings.GROQ_API_KEY and preference in ("auto", "groq") and not llm_service.is_demoted("groq"):
        chain.append(GroqProvider())
    return chain


def _read_message(query: str, db: Session, user: User, session_id: str) -> _Message:
    """Step 1: screen the input and work out what the customer wants."""
    key = confirmations.session_key(user.username, session_id)
    history = conversation_store.get_history(key if session_id else "")

    # Is this message the answer to something FedE asked last turn?
    answering_confirmation = (bool(confirmations.pending(key))
                              and confirmations.customer_answer(query) is not None)
    last = history[-1] if history else {}
    answering_followup = last.get("role") == "assistant" and "?" in str(last.get("content", ""))

    flags = guardrails.screen_input(query)
    if user.role == "agent":
        # FedEx agents legitimately ask about other customers' shipments.
        flags = [flag for flag in flags if flag != "other_customer"]

    u = understanding.analyse(query, offline_router.detect_intent(query), has_history=bool(history),
                              answering_confirmation=answering_confirmation,
                              answering_followup=answering_followup)

    if flags:
        # A flagged message can never carry a confirmation.
        confirmations.clear(key)
        grant = None
        record_agent_event(db, user.username, user.role, "input_screen", False, "policy",
                           u.tracking_id, user.customer_id or "",
                           "Refused: message matched the prompt-injection screen (" + ", ".join(flags) + ")")
    else:
        # Consumed exactly once per message, whichever provider ends up answering.
        grant = confirmations.resolve(key, query)

    hold = "injection_screened" if flags else "low_confidence_hold" if u.low_confidence else ""
    return _Message(query=query, model_query=guardrails.mask_cards(query), session_id=session_id,
                    session_key=key, history=history, understanding=u, flags=flags, hold=hold, grant=grant)


def _ask_model(message: _Message, db: Session, user: User) -> Optional[dict]:
    """Step 2a: the agentic path. Returns None when no provider could answer.

    A provider that fails before changing anything hands the turn to the next
    one. A provider that fails after a change returns an honest wrap-up
    instead, so no change is ever made twice.
    """
    tone = understanding.tone_guidance(message.understanding)
    for provider in _provider_chain():
        try:
            return tool_loop.run(provider, message.model_query, db, user, message.history,
                                 session_key=message.session_key, grant=message.grant,
                                 tone=tone, hold=message.hold)
        except tool_loop.TurnInterrupted as interrupted:
            logger.error(f"Provider '{provider.name}' failed after a change was made: "
                         f"{type(interrupted.cause).__name__}")
            if isinstance(interrupted.cause, ProviderBillingError):
                llm_service.demote(provider.name)
            return interrupted.result
        except ProviderBillingError as exc:
            # Out of credits / bad key: stop using this provider for the
            # life of the process and try the next one.
            logger.warning(f"Provider '{provider.name}' unavailable ({exc}); trying next provider.")
            llm_service.demote(provider.name)
        except Exception as exc:
            # A passing failure (timeout, overload): try the next provider
            # for this turn only. Log the type, never the message content.
            logger.error(f"Provider '{provider.name}' failed: {type(exc).__name__}; trying next provider.")
    return None


def _answer_offline(message: _Message, db: Session, user: User) -> dict:
    """Step 2b: the deterministic path, used when no model answered."""
    if message.flags and offline_router.detect_intent(message.query) in offline_router.CHANGE_INTENTS:
        return {"intent": "blocked", "data": {"message": guardrails.INJECTION_NOTICE}}
    result = offline_router.run(message.model_query, db, user)
    opening = understanding.acknowledgement(message.understanding)
    if opening:
        result["preface"] = opening
    return result


def _close_turn(result: dict, message: _Message, escalation: dict, resolved: bool,
                db: Session, user: User) -> dict:
    """Step 4: screen the reply, remember the conversation, record signals."""
    u = message.understanding
    if message.flags and result.get("response"):
        result["response"] = result["response"].rstrip() + "\n\n" + guardrails.INJECTION_NOTICE
    if result.get("response"):
        result["response"] = guardrails.mask_cards(result["response"])

    anything_held = message.flags or any(a.get("held") for a in result.get("actions_taken") or [])
    result["understanding"] = u.public()
    result["escalation"] = escalation
    result["guardrail"] = message.hold if anything_held else ""

    if result.get("llm_provider") and message.session_id:
        # Only the final user/assistant text is kept, PII-masked. Tool calls
        # and their results are never stored.
        conversation_store.append_turn(message.session_key, guardrails.mask_pii(message.query),
                                       guardrails.mask_pii(result.get("response", "")))

    usage = result.get("usage") or {}
    record_conversation_signal(
        db, username=user.username, customer_id=user.customer_id or "", intent=u.intent,
        sentiment=u.sentiment, urgency=u.urgency, confidence=u.confidence,
        escalation=escalation["action"], guardrail=result["guardrail"],
        provider=result.get("llm_provider", "offline"),
        prompt_tokens=int(usage.get("prompt_tokens", 0)), completion_tokens=int(usage.get("completion_tokens", 0)),
        resolved="true" if resolved else "false")
    return result


def handle_user_query(query: str, db: Session, user: User, session_id: str = "") -> dict:
    """Answer one customer message. Used by the /ask and /voice endpoints."""
    message = _read_message(query, db, user, session_id)

    result = _ask_model(message, db, user)
    if result is None:
        try:
            result = _answer_offline(message, db, user)
        except Exception as exc:
            # Last resort: never surface a stack trace to the customer.
            logger.error(f"Offline router error: {type(exc).__name__}")
            return {"intent": "error", "data": {"error": "Sorry, I hit an unexpected problem handling that."},
                    "usage": tool_loop.empty_usage()}
        result.setdefault("usage", tool_loop.empty_usage())

    escalation, resolved = handoff.apply_policy(
        result, db=db, user=user, session_key=message.session_key, u=message.understanding, query=query)
    return _close_turn(result, message, escalation, resolved, db, user)
