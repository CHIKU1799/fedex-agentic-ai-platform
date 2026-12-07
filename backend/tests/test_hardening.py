"""Sign-in lockout, tiered rate limits, response headers, token checks,
upload caps on voice, and error messages that do not leak internals."""
import base64
import hashlib
import hmac
import json

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core import config, security
from app.core.config import settings
from app.core.middleware import RateLimitMiddleware


def _sign_in(client, username, password):
    return client.post("/auth/token", data={"username": username, "password": password})


def test_account_locks_after_repeated_wrong_passwords(client, monkeypatch):
    monkeypatch.setattr(settings, "LOGIN_MAX_FAILURES", 3)
    for _ in range(3):
        assert _sign_in(client, "cust001", "wrong").status_code == 401
    # Locked now: even the right password is refused until the lockout ends.
    locked = _sign_in(client, "cust001", "cust001-demo")
    assert locked.status_code == 429
    assert int(locked.headers["Retry-After"]) > 0
    # Other accounts are not affected.
    assert _sign_in(client, "cust002", "cust002-demo").status_code == 200


def test_lockout_ends_and_a_good_sign_in_clears_the_count(client, monkeypatch):
    monkeypatch.setattr(settings, "LOGIN_MAX_FAILURES", 3)
    for _ in range(2):
        _sign_in(client, "cust001", "wrong")
    assert _sign_in(client, "cust001", "cust001-demo").status_code == 200
    for _ in range(2):  # the earlier failures no longer count
        assert _sign_in(client, "cust001", "wrong").status_code == 401
    assert _sign_in(client, "cust001", "cust001-demo").status_code == 200

    for _ in range(3):
        _sign_in(client, "cust001", "wrong")
    assert _sign_in(client, "cust001", "cust001-demo").status_code == 429
    security._failed_logins["cust001"]["locked_until"] = 0  # the lockout period passes
    assert _sign_in(client, "cust001", "cust001-demo").status_code == 200


def test_unknown_usernames_lock_the_same_way_as_real_ones(client, monkeypatch):
    # Otherwise the lockout itself would reveal which usernames exist.
    monkeypatch.setattr(settings, "LOGIN_MAX_FAILURES", 2)
    for _ in range(2):
        r = _sign_in(client, "nobody", "x")
        assert r.status_code == 401 and "username or password" in r.json()["detail"].lower()
    assert _sign_in(client, "nobody", "x").status_code == 429


def test_password_salts_are_random():
    first, second = security.hash_password("same"), security.hash_password("same")
    assert first != second and security.verify_password("same", first)


def _forge(payload):
    def b64(data):
        return base64.urlsafe_b64encode(data).rstrip(b"=").decode()
    head = b64(json.dumps({"alg": "HS256", "typ": "JWT"}).encode())
    body = b64(json.dumps(payload).encode())
    sig = hmac.new(settings.JWT_SECRET.encode(), f"{head}.{body}".encode(), hashlib.sha256).digest()
    return f"{head}.{body}.{b64(sig)}"


def test_token_without_a_subject_or_with_a_bad_expiry_is_rejected(client):
    for payload in ({"role": "agent", "exp": 9999999999},
                    {"sub": "agent", "role": "agent", "exp": "never"},
                    {"sub": "agent", "role": "agent"}):
        r = client.get("/cases", headers={"Authorization": f"Bearer {_forge(payload)}"})
        assert r.status_code == 401, payload


def test_sign_in_has_its_own_tighter_rate_limit(monkeypatch):
    monkeypatch.setattr(config.settings, "RATE_LIMIT_REQUESTS", 100)
    monkeypatch.setattr(config.settings, "RATE_LIMIT_AUTH_REQUESTS", 2)
    monkeypatch.setattr(config.settings, "RATE_LIMIT_AI_REQUESTS", 3)

    app = FastAPI()
    app.add_middleware(RateLimitMiddleware)

    @app.post("/auth/token")
    def token():
        return {"ok": True}

    @app.post("/ask")
    def ask():
        return {"ok": True}

    @app.get("/ping")
    def ping():
        return {"ok": True}

    c = TestClient(app)
    assert [c.post("/auth/token").status_code for _ in range(3)] == [200, 200, 429]
    assert [c.post("/ask").status_code for _ in range(4)] == [200, 200, 200, 429]
    # The general limit is counted separately and is untouched.
    assert all(c.get("/ping").status_code == 200 for _ in range(10))


def test_api_responses_are_not_cacheable_and_carry_isolation_headers(client):
    r = client.get("/track/FX100001")
    assert r.headers["Cache-Control"] == "no-store"
    assert r.headers["Cross-Origin-Resource-Policy"] == "same-site"
    assert "camera=()" in r.headers["Permissions-Policy"]


def test_voice_upload_is_capped(client, monkeypatch):
    monkeypatch.setattr(settings, "MAX_AUDIO_BYTES", 1024)
    r = client.post("/voice", files={"file": ("a.wav", b"0" * 5000, "audio/wav")})
    assert r.status_code == 413


def test_voice_errors_do_not_leak_internals(client, monkeypatch):
    import app.agents.voice_agent as voice_agent

    def boom(audio):
        raise RuntimeError("secret-internal-path /srv/keys/openai")
    monkeypatch.setattr(voice_agent, "speech_to_text", boom)
    r = client.post("/voice", files={"file": ("a.wav", b"RIFFxxxx", "audio/wav")})
    assert r.status_code == 200
    assert "secret-internal-path" not in r.text
