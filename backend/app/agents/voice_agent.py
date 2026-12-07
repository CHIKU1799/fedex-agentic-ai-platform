"""
Voice agent: speech in, the same planner as text chat, text out.

Audio is transcribed (OpenAI Whisper), the text goes through
``handle_user_query`` exactly like a typed message, so every guardrail,
confirmation and handoff rule applies to voice as well. The reply is spoken
by the browser, so nothing is synthesised here.
"""
from app.agents.planner_agent import handle_user_query
from app.core.logger import get_logger
from app.services.speech_service import speech_to_text

logger = get_logger()


class VoiceAgent:
    async def process_voice(self, audio_bytes: bytes, db, user, session_id: str = "") -> dict:
        try:
            heard = speech_to_text(audio_bytes)
            # Length only: what the customer said is never logged.
            logger.info(f"Transcribed voice query ({len(heard or '')} chars)")
            if not heard or heard.startswith("STT Error"):
                return {"error": heard or "Could not understand audio", "text": "", "response": None}
            # The session ID keeps voice turns in the same conversation as
            # typed ones, so "yes" can confirm what FedE just asked.
            return {"text": heard, "response": handle_user_query(heard, db, user, session_id)}
        except Exception as exc:
            logger.error(f"VoiceAgent error: {type(exc).__name__}")
            return {"error": "Sorry, I could not process that recording. Please try again."}
