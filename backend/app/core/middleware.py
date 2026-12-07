"""
Secure-by-Design HTTP middleware: security headers, a request size cap, and
lightweight, in-memory, per-IP rate limiting (abuse / brute-force / LLM-cost
control) with tighter limits on sign-in and on the AI endpoints.

The rate limiter is a fixed-window counter kept in-process. For a single
demo node this is sufficient; in production this moves to Redis (already
provisioned in docker-compose) so limits are shared across replicas.
"""
import time
from collections import defaultdict

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse

from app.core.config import settings

_SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "X-XSS-Protection": "0",
    "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'",
    # HSTS only meaningful over HTTPS; safe to advertise for prod termination.
    "Strict-Transport-Security": "max-age=63072000; includeSubDomains",
    # API answers hold customer data: no browser or shared cache may keep them.
    "Cache-Control": "no-store",
    # Other sites cannot embed or read these responses.
    "Cross-Origin-Resource-Policy": "same-site",
    "Permissions-Policy": "camera=(), geolocation=(), payment=(), usb=()",
}

# Paths with their own, tighter rate limit. Everything else shares the
# general limit. Each group has its own counter per client.
_AUTH_PATHS = ("/auth/token",)
_AI_PATHS = ("/ask", "/voice", "/scan")


def _rate_group(path: str) -> tuple:
    """(group name, requests allowed per window) for a request path."""
    if path in _AUTH_PATHS:
        return "auth", settings.RATE_LIMIT_AUTH_REQUESTS
    if path in _AI_PATHS:
        return "ai", settings.RATE_LIMIT_AI_REQUESTS
    return "general", settings.RATE_LIMIT_REQUESTS


class BodySizeLimitMiddleware(BaseHTTPMiddleware):
    """Refuse a request whose declared size is over the cap, before any of
    it is read. Uploads are capped again, per type, as they are read."""

    async def dispatch(self, request: Request, call_next):
        declared = request.headers.get("content-length", "")
        if declared.isdigit() and int(declared) > settings.MAX_BODY_BYTES:
            return JSONResponse(status_code=413, content={"detail": "Request too large."})
        return await call_next(request)


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        response = await call_next(request)
        for header, value in _SECURITY_HEADERS.items():
            response.headers.setdefault(header, value)
        return response


class RateLimitMiddleware(BaseHTTPMiddleware):
    def __init__(self, app):
        super().__init__(app)
        self._hits = defaultdict(list)  # (client_ip, group) -> [timestamps]

    def _client_ip(self, request: Request) -> str:
        # Forwarding headers are client-controlled unless a trusted edge
        # overwrites them, so they are only read when the deployment says so.
        if settings.TRUST_PROXY_HEADERS:
            real = request.headers.get("x-real-ip") or request.headers.get("x-vercel-forwarded-for")
            if real:
                return real.split(",")[0].strip()
            fwd = request.headers.get("x-forwarded-for")
            if fwd:
                return fwd.split(",")[-1].strip()  # the hop the edge appended
        return request.client.host if request.client else "unknown"

    async def dispatch(self, request: Request, call_next):
        # Never rate-limit health checks or CORS preflight.
        if request.method == "OPTIONS" or request.url.path == "/health":
            return await call_next(request)

        group, limit = _rate_group(request.url.path)
        now = time.time()
        window = settings.RATE_LIMIT_WINDOW_SECONDS
        bucket = self._hits[(self._client_ip(request), group)]
        # Drop timestamps outside the current window.
        cutoff = now - window
        bucket[:] = [t for t in bucket if t > cutoff]

        if len(bucket) >= limit:
            retry_after = int(window - (now - bucket[0])) + 1
            return JSONResponse(
                status_code=429,
                content={"detail": "Rate limit exceeded. Please slow down."},
                headers={"Retry-After": str(retry_after)},
            )

        bucket.append(now)
        if len(self._hits) > 5000:
            # Bound memory: forget clients with nothing left in the window.
            for key in [k for k, v in self._hits.items() if not v or v[-1] <= cutoff]:
                self._hits.pop(key, None)
        return await call_next(request)
