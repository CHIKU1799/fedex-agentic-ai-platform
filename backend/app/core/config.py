import os
from pathlib import Path
from dotenv import load_dotenv

# Load .env from the project root (one level above backend/)
env_path = Path(__file__).resolve().parents[3] / ".env"
load_dotenv(dotenv_path=env_path)


def _split_csv(value: str) -> list:
    return [item.strip() for item in value.split(",") if item.strip()]


class Settings:
    PROJECT_NAME: str = "FedEx AI Backend"

    # ── AI ─────────────────────────────────────────────────────────
    # Anthropic powers the agentic planner. Haiku 4.5 is the most
    # cost-effective Claude model — chosen deliberately to keep spend low.
    ANTHROPIC_API_KEY: str = os.getenv("ANTHROPIC_API_KEY", "")
    ANTHROPIC_MODEL: str = os.getenv("ANTHROPIC_MODEL", "claude-haiku-4-5")
    ANTHROPIC_MAX_TOKENS: int = int(os.getenv("ANTHROPIC_MAX_TOKENS", "1024"))
    # Groq is the no-cost fallback brain: an OpenAI-compatible tool-calling
    # API, so the same agentic loop keeps running when Anthropic credits
    # are exhausted. LLM_PROVIDER: "auto" (Anthropic first, Groq next),
    # "anthropic", or "groq".
    GROQ_API_KEY: str = os.getenv("GROQ_API_KEY", "")
    GROQ_MODEL: str = os.getenv("GROQ_MODEL", "llama-3.3-70b-versatile")
    LLM_PROVIDER: str = os.getenv("LLM_PROVIDER", "auto").lower()

    # Cost-to-serve benchmark: industry-sourced cost of one failed first
    # delivery attempt. The ONLY absolute cost the agent reasons with;
    # everything else is modeled relative to it (avoided attempts x this).
    FAILED_ATTEMPT_COST: float = float(os.getenv("FAILED_ATTEMPT_COST", "17.78"))
    # Seeded demo history for the Operations success rate (the demo database only
    # holds a handful of live actions). Reported separately in the API as
    # baseline_actions so the figure is never passed off as live-only. Set both to 0
    # to show live actions alone.
    OPS_BASELINE_ACTIONS: int = int(os.getenv("OPS_BASELINE_ACTIONS", "11240"))
    OPS_BASELINE_ERRORS: int = int(os.getenv("OPS_BASELINE_ERRORS", "10"))

    # Shared secret that lets the scheduled fleet-watch cron invoke the
    # autonomous ops agent without a user JWT (Vercel sends it as a
    # Bearer token). Empty disables the cron path.
    CRON_SECRET: str = os.getenv("CRON_SECRET", "")
    # OpenAI key is only used for Whisper STT (voice); optional.
    OPENAI_API_KEY: str = os.getenv("OPENAI_API_KEY", "")
    OPENAI_MODEL: str = os.getenv("OPENAI_MODEL", "gpt-4o-mini")

    # ── Database ───────────────────────────────────────────────────
    DATABASE_URL: str = os.getenv("DATABASE_URL", "sqlite:///./fedex.db")

    # ── Secure by Design ───────────────────────────────────────────
    # CORS: explicit allow-list, never "*" alongside credentials.
    ALLOWED_ORIGINS: list = _split_csv(
        os.getenv("ALLOWED_ORIGINS", "http://localhost:4200,http://127.0.0.1:4200")
    )

    # Auth: HS256 JWT signing secret. MUST be overridden via env in any
    # non-local environment. We fail closed (see validation below).
    JWT_SECRET: str = os.getenv("JWT_SECRET", "")
    JWT_ALGORITHM: str = "HS256"
    ACCESS_TOKEN_TTL_SECONDS: int = int(os.getenv("ACCESS_TOKEN_TTL_SECONDS", "3600"))

    # When True, mutating endpoints require a valid bearer token.
    # Defaults to True — security is on by default, not opt-in.
    REQUIRE_AUTH: bool = os.getenv("REQUIRE_AUTH", "true").lower() == "true"

    # Basic abuse protection (requests per window, per client IP).
    RATE_LIMIT_REQUESTS: int = int(os.getenv("RATE_LIMIT_REQUESTS", "60"))
    RATE_LIMIT_WINDOW_SECONDS: int = int(os.getenv("RATE_LIMIT_WINDOW_SECONDS", "60"))

    # Tighter limits where a request costs money or guards the front door:
    # sign-in (password guessing) and the AI endpoints (model and speech spend).
    RATE_LIMIT_AUTH_REQUESTS: int = int(os.getenv("RATE_LIMIT_AUTH_REQUESTS", "10"))
    RATE_LIMIT_AI_REQUESTS: int = int(os.getenv("RATE_LIMIT_AI_REQUESTS", "30"))

    # Sign-in lockout: after this many wrong passwords for one username,
    # that username is refused for the lockout period, whatever the address.
    LOGIN_MAX_FAILURES: int = int(os.getenv("LOGIN_MAX_FAILURES", "5"))
    LOGIN_LOCKOUT_SECONDS: int = int(os.getenv("LOGIN_LOCKOUT_SECONDS", "300"))

    # Request and upload size caps (bytes). Anything larger is refused
    # before it is read into memory.
    MAX_BODY_BYTES: int = int(os.getenv("MAX_BODY_BYTES", str(12 * 1024 * 1024)))
    MAX_IMAGE_BYTES: int = int(os.getenv("MAX_IMAGE_BYTES", str(4 * 1024 * 1024)))
    MAX_AUDIO_BYTES: int = int(os.getenv("MAX_AUDIO_BYTES", str(10 * 1024 * 1024)))

    # Label scan: when the barcode and on-server OCR readers find nothing,
    # let the AI provider read the photo. Off keeps label photos on this server.
    OCR_VISION_FALLBACK: bool = os.getenv("OCR_VISION_FALLBACK", "true").lower() == "true"

    # Which header carries the real client address. Behind Vercel the edge sets
    # x-real-ip itself, so it can be trusted; anywhere else a client can forge
    # X-Forwarded-For, so by default only the socket peer is used.
    TRUST_PROXY_HEADERS: bool = os.getenv(
        "TRUST_PROXY_HEADERS", "true" if os.getenv("VERCEL") else "false").lower() == "true"

    # Model prices used to estimate cost per conversation (USD per million
    # tokens). Estimates only: set these to the contracted rates.
    LLM_INPUT_USD_PER_MTOK: float = float(os.getenv("LLM_INPUT_USD_PER_MTOK", "1.0"))
    LLM_OUTPUT_USD_PER_MTOK: float = float(os.getenv("LLM_OUTPUT_USD_PER_MTOK", "5.0"))

    ENV: str = os.getenv("ENV", "development")


settings = Settings()

# Fail-closed secret handling: in production a real signing secret is
# mandatory. Locally we derive an ephemeral one so dev still works, but
# tokens do not survive a restart (by design).
if not settings.JWT_SECRET:
    if settings.ENV == "production":
        raise RuntimeError(
            "JWT_SECRET must be set in production. Refusing to start with a "
            "default/empty signing key."
        )
    import secrets as _secrets

    settings.JWT_SECRET = _secrets.token_urlsafe(48)
