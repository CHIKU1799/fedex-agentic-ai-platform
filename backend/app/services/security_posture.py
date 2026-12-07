"""
Security posture: every control, where it operates, and whether it is on.

"Where it operates" is the point of this module. A control only protects the
boundary it sits on, so each entry names its layer:

  browser    the customer's device
  edge       Vercel's network edge, in front of the application
  api        the FastAPI process: every request passes through it
  agent      the AI planner and its tool loop
  authz      shipment_ops, the single point every change passes through
  data       the database and what is written to it
  ai         the boundary to outside AI providers
  pipeline   CI, before code is released

States are measured from the running process where they can be, and are
"planned" where the control is not built. Nothing here is asserted without
either a live check or a pointer to the code.
"""
from sqlalchemy.orm import Session

from app.agents.agent_tools import AUTONOMY_TIERS
from app.core import crypto
from app.core.config import settings
from app.db.crud import verify_audit_chain
from app.db.database import audit_is_append_only, engine

LAYERS = [
    ("browser", "Browser", "The customer's device"),
    ("edge", "Edge", "Vercel's network edge, in front of the app"),
    ("api", "API", "Every request passes through the FastAPI service"),
    ("agent", "AI agent", "The planner and its tool loop"),
    ("authz", "Authorization point", "shipment_ops: the one place a change can happen"),
    ("data", "Data", "The database and what is written to it"),
    ("ai", "AI provider boundary", "What leaves for Anthropic, Groq or speech services"),
    ("pipeline", "Release pipeline", "Checks that run before code ships"),
]


def _encrypted_columns_sample(db: Session) -> dict:
    """Read raw rows (bypassing decryption) to prove what is on disk."""
    from sqlalchemy import text
    checked = encrypted = 0
    for query in (
        "SELECT destination FROM shipments WHERE destination IS NOT NULL AND destination != '' LIMIT 200",
        "SELECT message FROM notifications WHERE message IS NOT NULL AND message != '' LIMIT 200",
        "SELECT summary FROM support_cases WHERE summary IS NOT NULL AND summary != '' LIMIT 200",
        "SELECT value FROM customer_preferences WHERE value IS NOT NULL AND value != '' LIMIT 200",
    ):
        rows = db.execute(text(query)).fetchall()
        checked += len(rows)
        encrypted += sum(1 for r in rows if crypto.is_encrypted(r[0]))
    return {"checked": checked, "encrypted": encrypted}


def posture(db: Session) -> dict:
    chain = verify_audit_chain(db)
    append_only = audit_is_append_only()
    sample = _encrypted_columns_sample(db)
    at_rest_on = sample["checked"] == 0 or sample["encrypted"] == sample["checked"]
    tiers = {t: sum(1 for v in AUTONOMY_TIERS.values() if v == t) for t in (1, 2, 3)}

    def c(layer, name, state, detail, evidence=""):
        return {"layer": layer, "name": name, "state": state, "detail": detail, "evidence": evidence}

    controls = [
        # browser
        c("browser", "Content security policy", "on",
          "Scripts load only from this site; no inline script; the page cannot be framed.", "vercel.json"),
        c("browser", "Session token in sessionStorage with expiry", "on",
          "The token is dropped when the tab closes or the JWT expires; a 401 returns to sign-in.", "auth.interceptor.ts"),
        c("browser", "Microphone consent", "on",
          "Voice is opt-in, the mic switches itself off, and only text leaves the device.", "voice.service.ts"),
        # edge
        c("edge", "Encryption in transit (TLS + HSTS)", "on",
          "HTTPS only, enforced for two years with HSTS preload.", "vercel.json"),
        c("edge", "API gateway with shared rate limits and WAF", "planned",
          "Today the limit is per instance inside the API.", ""),
        # api
        c("api", "Authentication: OAuth2 password flow, signed JWT", "on",
          f"HS256 tokens that expire after {settings.ACCESS_TOKEN_TTL_SECONDS // 60} minutes; PBKDF2-SHA256 password hashing; "
          "the service refuses to start in production without a signing secret.", "core/security.py"),
        c("api", "Enterprise sign-in with MFA, asymmetric token signing", "planned",
          "Federate to the FedEx identity provider.", ""),
        c("api", "Sign-in lockout", "on",
          f"{settings.LOGIN_MAX_FAILURES} wrong passwords lock a username for {settings.LOGIN_LOCKOUT_SECONDS // 60} minutes, "
          "from any address; unknown usernames behave the same, so nothing is revealed.", "core/security.py"),
        c("api", "Upload checks", "on",
          f"Photos up to {settings.MAX_IMAGE_BYTES // (1024 * 1024)} MB and recordings up to {settings.MAX_AUDIO_BYTES // (1024 * 1024)} MB, "
          "refused while being read; an image is identified by its content, not its name; nothing is stored.",
          "core/uploads.py, core/middleware.py"),
        c("api", "Rate limit per client", "on",
          f"{settings.RATE_LIMIT_REQUESTS} requests per {settings.RATE_LIMIT_WINDOW_SECONDS} s, tightened to "
          f"{settings.RATE_LIMIT_AUTH_REQUESTS} for sign-in and {settings.RATE_LIMIT_AI_REQUESTS} for the AI endpoints. Client address taken from "
          + ("the trusted edge header." if settings.TRUST_PROXY_HEADERS else "the socket, so a forged X-Forwarded-For is ignored."),
          "core/middleware.py"),
        c("api", "CORS allow-list and input validation", "on",
          f"{len(settings.ALLOWED_ORIGINS)} allowed origin(s); tracking IDs, dates and message length validated at the edge of the API.",
          "main.py, schemas/request_schema.py"),
        c("api", "Logs without customer text", "on",
          "Prompts, tool arguments, voice transcripts and label text are not logged; only names and lengths.", "agents/tool_loop.py"),
        # agent
        c("agent", "Prompt-injection screen on every message", "on",
          "A message that tries to rewrite the rules is held to read-only tools, cannot carry a confirmation, and is written to the audit trail.",
          "core/guardrails.py"),
        c("agent", "Autonomy tiers fixed in code", "on",
          f"{len(AUTONOMY_TIERS)} tools: {tiers[1]} read-only, {tiers[2]} reversible, {tiers[3]} high-impact.", "agents/agent_tools.py"),
        c("agent", "Platform-held confirmation for cancel and redirect", "on",
          "Only the customer's own next message can grant it; a confirmed flag from the model is stripped.", "agents/confirmations.py"),
        c("agent", "Read-back verification and integrity guard", "on",
          "A change is reported only after it is re-read from the database; an unbacked claim is corrected or replaced.", "agents/agent_tools.py, agents/integrity.py"),
        c("agent", "A change is never made twice", "on",
          "If the AI provider fails after a change, the turn ends with an honest summary instead of being replayed on another provider.",
          "agents/tool_loop.py"),
        c("agent", "Label scan returns a tracking number and nothing else", "on",
          "Text on a label or in a barcode is untrusted: only a string shaped like a tracking number leaves the reader, "
          "so a label cannot carry instructions to the assistant.", "services/label_reader.py"),
        c("agent", "No change on an unclear request", "on",
          "When the understanding confidence is low the turn is held to read-only and FedE asks first.", "services/understanding.py"),
        c("agent", "Escalation policy in code", "on",
          "Frustration, repeated failure or an unclear request offers a person; upset and stuck opens a high-priority case.", "services/understanding.py, agents/handoff.py"),
        # authz
        c("authz", "Single authorization point", "on",
          "Customers act only on their own shipments, agents on any; the UI, the API and the model all pass through it.", "services/shipment_ops.py"),
        c("authz", "Ownership on every record, including alerts", "on",
          "Marking an alert as read checks whose it is.", "services/shipment_ops.py"),
        # data
        c("data", "Encryption at rest (AES-256-GCM, field level)", "on" if at_rest_on else "attention",
          f"Delivery address, alert text, case summaries and saved preferences are ciphertext in the database: "
          f"{sample['encrypted']} of {sample['checked']} stored values checked are encrypted. Key: {crypto.KEY_SOURCE}.",
          "core/crypto.py"),
        c("data", "Tamper-evident audit trail", "on" if chain["intact"] and append_only else "attention",
          f"{chain['records']} records linked by a keyed hash, chain {'intact' if chain['intact'] else 'BROKEN at record ' + str(chain['broken_at'])}; "
          f"the table is {'append-only (database triggers)' if append_only else 'not append-only on this database'}.",
          "db/crud.py, db/database.py"),
        c("data", "PII masking in the audit trail and stored conversation", "on",
          "Emails, phone numbers and card numbers are replaced before they are written.", "core/guardrails.py"),
        c("data", "Synthetic data only", "on", "The prototype holds no real customer data.", "seed_data.py"),
        c("data", "Managed database with disk encryption, backups, key vault and rotation", "planned",
          f"Today: {engine.dialect.name}. A previous key is already accepted for reads, so rotation needs no downtime.", ""),
        # ai
        c("ai", "Card numbers never leave", "on",
          "Payment-card numbers are removed before a message goes to an AI provider and from every reply.", "core/guardrails.py"),
        c("ai", "FedEx-approved enterprise AI tenant, residency and no-training terms", "planned",
          "Model calls go to the vendor APIs directly today, with synthetic data.", ""),
        # pipeline
        c("pipeline", "Tests, Bandit, pip-audit and CodeQL on every change", "on",
          "Includes the agent evaluation set, the confirmation gate, the integrity guard and the encryption tests.", ".github/workflows"),
        c("pipeline", "Deployment gates and infrastructure review", "planned", "", ""),
    ]
    counts = {s: sum(1 for x in controls if x["state"] == s) for s in ("on", "attention", "planned")}
    return {
        "layers": [{"key": k, "name": n, "where": w} for k, n, w in LAYERS],
        "controls": controls,
        "counts": counts,
        "audit": {**chain, "append_only": append_only},
        "encryption_at_rest": {**sample, "algorithm": "AES-256-GCM", "key_source": crypto.KEY_SOURCE},
    }
