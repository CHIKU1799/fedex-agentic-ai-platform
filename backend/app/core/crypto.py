"""
Encryption at rest and audit integrity.

Where this operates: inside the API process, between the application and the
database. Sensitive columns (delivery address, case summaries, saved
preferences, alert text) are encrypted with AES-256-GCM before they are
written, and decrypted after they are read, so the database file, its backups
and anyone reading it directly see ciphertext only. This is field-level
encryption and sits on top of, not instead of, disk or managed-database
encryption in production.

Keys never live in the database:

  DATA_ENCRYPTION_KEY           dedicated key (recommended; from a vault in production)
  DATA_ENCRYPTION_KEY_PREVIOUS  the last key, still accepted for reads during rotation
  (unset)                       derived from JWT_SECRET with HKDF, so a deployment that
                                already has a signing secret is encrypted by default
  (nothing set, local dev)      a random key kept in a 0600 file beside the code

Two separate keys are derived with HKDF from the master: one for data, one for
signing the audit chain, so a leak of one use does not expose the other.
"""
import base64
import hashlib
import hmac
import os
from pathlib import Path

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from sqlalchemy.types import Text, TypeDecorator

from app.core.logger import get_logger

logger = get_logger()

_PREFIX = "enc:v1:"
_DEV_KEY_FILE = Path(__file__).resolve().parents[2] / ".data_key"


def _derive(master: bytes, purpose: str) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=b"fede-at-rest-v1",
                info=purpose.encode()).derive(master)


def _master_key() -> tuple:
    """Return (key material, where it came from)."""
    dedicated = os.getenv("DATA_ENCRYPTION_KEY", "")
    if dedicated:
        return dedicated.encode(), "dedicated key"
    signing = os.getenv("JWT_SECRET", "")
    if signing:
        return signing.encode(), "derived from the signing secret"
    if os.getenv("ENV", "development") == "production":
        raise RuntimeError("No DATA_ENCRYPTION_KEY or JWT_SECRET in production. Refusing to start "
                           "without a key for encryption at rest.")
    try:
        if not _DEV_KEY_FILE.exists():
            _DEV_KEY_FILE.write_bytes(base64.urlsafe_b64encode(os.urandom(32)))
            os.chmod(_DEV_KEY_FILE, 0o600)
        return _DEV_KEY_FILE.read_bytes().strip(), "local development key file"
    except OSError:
        return os.urandom(32), "ephemeral key (this process only)"


_material, KEY_SOURCE = _master_key()
_DATA_KEYS = [_derive(_material, "data")]
if os.getenv("DATA_ENCRYPTION_KEY_PREVIOUS"):
    _DATA_KEYS.append(_derive(os.environ["DATA_ENCRYPTION_KEY_PREVIOUS"].encode(), "data"))
_AUDIT_KEY = _derive(_material, "audit-chain")
del _material


def encrypt(plaintext: str) -> str:
    if plaintext is None or plaintext == "":
        return plaintext
    nonce = os.urandom(12)
    sealed = AESGCM(_DATA_KEYS[0]).encrypt(nonce, plaintext.encode("utf-8"), None)
    return _PREFIX + base64.urlsafe_b64encode(nonce + sealed).decode("ascii")


def decrypt(stored: str) -> str:
    if not stored or not stored.startswith(_PREFIX):
        return stored  # legacy plaintext row written before encryption was switched on
    try:
        blob = base64.urlsafe_b64decode(stored[len(_PREFIX):])
    except Exception:
        return "[unreadable]"
    for key in _DATA_KEYS:
        try:
            return AESGCM(key).decrypt(blob[:12], blob[12:], None).decode("utf-8")
        except Exception:
            continue
    logger.warning("A stored value could not be decrypted with the current keys.")
    return "[unreadable]"


def is_encrypted(stored: str) -> bool:
    return bool(stored) and stored.startswith(_PREFIX)


class EncryptedText(TypeDecorator):
    """A text column that is ciphertext in the database and plain text in the app."""
    impl = Text
    cache_ok = True

    def process_bind_param(self, value, dialect):
        return encrypt(value) if isinstance(value, str) else value

    def process_result_value(self, value, dialect):
        return decrypt(value) if isinstance(value, str) else value


def audit_mac(*parts) -> str:
    """Keyed hash that links one audit record to the one before it."""
    message = "\x1f".join("" if p is None else str(p) for p in parts).encode("utf-8")
    return hmac.new(_AUDIT_KEY, message, hashlib.sha256).hexdigest()
