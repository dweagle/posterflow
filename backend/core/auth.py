"""
App-level password authentication.

Passwords are stored as PBKDF2-HMAC-SHA256 hashes (stdlib only, no extra deps).
The middleware guards all /api/* routes when a password has been configured.
Routes under /api/auth/ and a few utility endpoints are always exempt.
"""
import asyncio
import hashlib
import hmac
import secrets
import time
from starlette.concurrency import run_in_threadpool
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.websockets import WebSocket
from sqlalchemy.orm import Session
from database import SessionLocal
from models.setting import get_setting, upsert_setting
from core.logging import LogTags, log_info, log_warning

APP_PASSWORD_HASH_KEY = "app_password_hash"  # nosec B105 - this is a DB setting key name, not a password value
APP_PASSWORD_SALT_KEY = "app_password_salt"  # nosec B105 - this is a DB setting key name, not a password value
WEBHOOK_TOKEN_KEY = "plex_webhook_token"  # nosec B105 - this is a DB setting key name, not a password value

# Paths always exempt from auth (must be reachable before the user unlocks the app)
_EXEMPT_PATHS: frozenset[str] = frozenset({
    "/api/health",
    "/api/version",
    "/api/version/update",
    "/api/auth/status",
    "/api/auth/verify",
    "/api/posterflow/asset-upload/webhook",
    "/api/posterflow/asset-upload/webhook/plex",
    "/api/posterflow/asset-upload/webhook/jellyfin",
    "/api/posterflow/asset-upload/webhook/tofa",
    # the same receivers at the address saved before the page was renamed
    "/api/posterflow/plex-upload/webhook",
    "/api/posterflow/plex-upload/webhook/plex",
    "/api/posterflow/plex-upload/webhook/jellyfin",
    "/api/posterflow/plex-upload/webhook/tofa",
})

# Path prefixes that are always exempt (static frontend assets, WebSocket, etc.)
_EXEMPT_PREFIXES: tuple[str, ...] = (
    "/api/auth/",
    "/ws",
    "/api/stats/posters/",
    "/api/stats/artwork/",
    "/api/idarr/pending-matches/source-image",
    "/api/artwork-finder/local-image",
    "/api/artwork-finder/gracenote-image-proxy",
    "/api/maker-tools/gemini-image/file",
    "/api/posterflow/asset-upload/source-image",
    "/api/posterflow/asset-upload/plex-thumb",
    "/api/posterflow/drive-image",
)

# (method, path-prefix) pairs that skip the password header check because the endpoint
# self-authenticates another way (a signed ?token= in the query). Only the listed method is
# exempt — other methods on the same path stay guarded (e.g. GET-to-fetch a PSD accepts a
# signed token, but PUT-to-save still requires the Bearer header).
_EXEMPT_METHOD_PREFIXES: tuple[tuple[str, str], ...] = (
    ("GET", "/api/maker-tools/psd-exports/"),  # Photopea files:[url] fetch — see verify_psd_access_token
    ("GET", "/api/maker-tools/poster-exports/"),  # request picker <img> thumbnails; path containment guards it
)


# ---------------------------------------------------------------------------
# Low-level helpers
# ---------------------------------------------------------------------------

def _pbkdf2(password: str, salt: bytes) -> str:
    """Return hex-encoded PBKDF2-HMAC-SHA256 digest."""
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 260_000)
    return dk.hex()


def hash_password(password: str) -> tuple[str, str]:
    """Generate a fresh salt, hash the password. Returns (salt_hex, hash_hex)."""
    salt = secrets.token_bytes(32)
    return salt.hex(), _pbkdf2(password, salt)


def verify_password(password: str, salt_hex: str, hash_hex: str) -> bool:
    """Constant-time comparison of a candidate password against stored values."""
    try:
        salt = bytes.fromhex(salt_hex)
    except ValueError:
        return False
    candidate = _pbkdf2(password, salt)
    return secrets.compare_digest(candidate, hash_hex)


# ---------------------------------------------------------------------------
# DB-level helpers (used by the API router)
# ---------------------------------------------------------------------------

def is_password_set(db: Session) -> bool:
    """Return True if an app password has been configured in the database."""
    setting = get_setting(db, APP_PASSWORD_HASH_KEY)
    return bool(setting and setting.value)


def check_password(db: Session, password: str) -> bool:
    """Return True if `password` matches the stored hash (or no password is set)."""
    hash_setting = get_setting(db, APP_PASSWORD_HASH_KEY)
    salt_setting = get_setting(db, APP_PASSWORD_SALT_KEY)

    if not hash_setting or not hash_setting.value:
        return True  # no password configured – open access

    if not salt_setting or not salt_setting.value:
        return False  # hash exists but salt is missing – deny

    return verify_password(password, salt_setting.value, hash_setting.value)


def set_password(db: Session, new_password: str) -> None:
    """Hash and persist a new password. Pass empty string to remove authentication."""
    if not new_password:
        upsert_setting(db, APP_PASSWORD_HASH_KEY, "")
        upsert_setting(db, APP_PASSWORD_SALT_KEY, "")
        log_info(LogTags.API, "App password removed")
    else:
        salt_hex, hash_hex = hash_password(new_password)
        upsert_setting(db, APP_PASSWORD_HASH_KEY, hash_hex)
        upsert_setting(db, APP_PASSWORD_SALT_KEY, salt_hex)
        log_info(LogTags.API, "App password updated")


# ---------------------------------------------------------------------------
# Webhook token
# ---------------------------------------------------------------------------
# Inbound ARR/Plex webhooks can't carry the app Bearer token, so the webhook
# path is exempt from the password middleware. When a password IS set, the
# webhook handler instead authenticates the caller with this standalone token
# (appended to the webhook URL as ?token=...), so the endpoint isn't left open.

def get_webhook_token(db: Session) -> str:
    """Return the stored webhook token, or '' if none has been generated yet."""
    setting = get_setting(db, WEBHOOK_TOKEN_KEY)
    return setting.value if setting and setting.value else ""


def get_or_create_webhook_token(db: Session) -> str:
    """Return the webhook token, generating and persisting one if absent."""
    existing = get_webhook_token(db)
    if existing:
        return existing
    token = secrets.token_urlsafe(32)
    upsert_setting(db, WEBHOOK_TOKEN_KEY, token)
    log_info(LogTags.API, "Generated upload webhook token")
    return token


def regenerate_webhook_token(db: Session) -> str:
    """Generate a fresh webhook token, replacing any existing one."""
    token = secrets.token_urlsafe(32)
    upsert_setting(db, WEBHOOK_TOKEN_KEY, token)
    log_info(LogTags.API, "Regenerated upload webhook token")
    return token


def verify_webhook_token(db: Session, candidate: str) -> bool:
    """Constant-time comparison of a candidate webhook token against the stored value."""
    stored = get_webhook_token(db)
    if not stored or not candidate:
        return False
    return secrets.compare_digest(candidate, stored)


# ---------------------------------------------------------------------------
# PSD access tokens
# ---------------------------------------------------------------------------
# When a password is set, Photopea (a third-party origin) loads an exported PSD via
# files:[url] and can't send the app Bearer header. We sign a file-scoped, expiring token,
# append it to the PSD URL as ?token=&exp=, and the GET endpoint validates it. The token is
# HMAC'd with the password hash as the key, so it grants access to exactly one filename,
# expires, and is invalidated when the password changes. It is NOT the password — safe to put
# in the URL that Photopea's JS can read.

_PSD_TOKEN_TTL = 12 * 3600  # seconds


def _psd_signing_key(db: Session) -> bytes | None:
    """HMAC key for PSD access tokens — the app password hash, or None if no password is set."""
    setting = get_setting(db, APP_PASSWORD_HASH_KEY)
    if setting and setting.value:
        return setting.value.encode("utf-8")
    return None


def mint_psd_access_token(db: Session, filename: str, ttl: int = _PSD_TOKEN_TTL) -> tuple[str, int] | None:
    """Sign a file-scoped, expiring access token for `filename`.

    Returns (token, exp) when a password is set, or None when it isn't (no token needed).
    """
    key = _psd_signing_key(db)
    if key is None:
        return None
    exp = int(time.time()) + ttl
    sig = hmac.new(key, f"{filename}:{exp}".encode("utf-8"), hashlib.sha256).hexdigest()
    return sig, exp


def verify_psd_access_token(db: Session, filename: str, token: str, exp: str) -> bool:
    """Validate a PSD access token. Returns True when no password is set (open access)."""
    key = _psd_signing_key(db)
    if key is None:
        return True
    if not token:
        return False
    try:
        exp_int = int(exp)
    except (TypeError, ValueError):
        return False
    if exp_int < int(time.time()):
        return False
    expected = hmac.new(key, f"{filename}:{exp_int}".encode("utf-8"), hashlib.sha256).hexdigest()
    return secrets.compare_digest(expected, token)


# ---------------------------------------------------------------------------
# Middleware
# ---------------------------------------------------------------------------

# Simple time-based cache so we don't hit the DB on every single request.
_CACHE_TTL = 5.0  # seconds

class _PasswordCache:
    __slots__ = ("hash_val", "salt_val", "loaded_at", "token_ok")

    def __init__(self) -> None:
        self.hash_val: str = ""
        self.salt_val: str = ""
        self.loaded_at: float = 0.0
        # digest of the last bearer token PBKDF2 approved, so later requests skip the slow hash
        self.token_ok: str = ""

    def token_digest(self, token: str) -> str:
        # bound to the hash it was checked against, so a changed password never inherits an approval
        return hashlib.sha256(f"{self.hash_val}:{token}".encode("utf-8")).hexdigest()

    def token_verified(self, token: str) -> bool:
        return bool(self.token_ok) and hmac.compare_digest(self.token_ok, self.token_digest(token))

    def is_fresh(self) -> bool:
        return (time.monotonic() - self.loaded_at) < _CACHE_TTL

    def load(self, db: Session) -> None:
        hash_s = get_setting(db, APP_PASSWORD_HASH_KEY)
        salt_s = get_setting(db, APP_PASSWORD_SALT_KEY)
        self.hash_val = hash_s.value if hash_s and hash_s.value else ""
        self.salt_val = salt_s.value if salt_s and salt_s.value else ""
        self.loaded_at = time.monotonic()

    def invalidate(self) -> None:
        self.loaded_at = 0.0
        self.token_ok = ""


_cache = _PasswordCache()
# one reload per expiry, however many requests notice it at once
_refresh_lock = asyncio.Lock()


def _refresh_password_cache() -> None:
    db: Session = SessionLocal()
    try:
        _cache.load(db)
    finally:
        db.close()


def invalidate_auth_cache() -> None:
    """Call this after changing the password so the next request re-reads from the DB."""
    _cache.invalidate()


async def _load_password_cache() -> None:
    # refresh from DB if stale, off the event loop like any other DB read
    if not _cache.is_fresh():
        async with _refresh_lock:
            if not _cache.is_fresh():
                await run_in_threadpool(_refresh_password_cache)


async def _token_accepted(token: str) -> bool:
    # PBKDF2 is deliberately slow; it runs in the threadpool and only until the token is known good
    if _cache.token_verified(token):
        return True
    if not await run_in_threadpool(verify_password, token, _cache.salt_val, _cache.hash_val):
        return False
    _cache.token_ok = _cache.token_digest(token)
    return True


class AppAuthMiddleware(BaseHTTPMiddleware):
    """Starlette middleware that enforces the app password when one is configured."""

    async def dispatch(self, request: Request, call_next):
        path = request.url.path

        # Only guard /api/* — static frontend files pass through freely
        if not path.startswith("/api/"):
            return await call_next(request)

        # Always-exempt individual paths
        if path in _EXEMPT_PATHS:
            return await call_next(request)

        # Always-exempt prefixes
        for prefix in _EXEMPT_PREFIXES:
            if path.startswith(prefix):
                return await call_next(request)

        # Method+prefix exemptions — the endpoint authenticates itself (signed ?token=)
        for method, prefix in _EXEMPT_METHOD_PREFIXES:
            if request.method == method and path.startswith(prefix):
                return await call_next(request)

        await _load_password_cache()

        # If no password is configured, allow everything through
        if not _cache.hash_val:
            return await call_next(request)

        # Check the Authorization header
        auth_header = request.headers.get("Authorization", "")
        if not auth_header.startswith("Bearer "):
            log_warning(LogTags.API, f"Unauthorized API request – missing Bearer token ({path})")
            return JSONResponse({"detail": "Unauthorized"}, status_code=401)

        if not await _token_accepted(auth_header[7:]):
            log_warning(LogTags.API, f"Unauthorized API request – invalid token ({path})")
            return JSONResponse({"detail": "Unauthorized"}, status_code=401)

        return await call_next(request)


# ---------------------------------------------------------------------------
# Websockets
# ---------------------------------------------------------------------------
# The middleware only sees HTTP, so each websocket handler calls authorize_websocket right
# after accepting. With a password set, the client's first message must be
# {"type": "auth", "token": <password>}.

WS_UNAUTHORIZED = 4401    # close code the frontend reads as "show the lock screen"
_WS_AUTH_TIMEOUT = 10.0   # seconds a client gets to send its auth message
_WS_WARN_INTERVAL = 60.0  # a stale tab retries every few seconds; log each socket once a minute
_ws_last_warned: dict[str, float] = {}


def _warn_ws_unauthorized(path: str, reason: str) -> None:
    now = time.monotonic()
    last = _ws_last_warned.get(path)
    if last is not None and (now - last) < _WS_WARN_INTERVAL:
        return
    _ws_last_warned[path] = now
    log_warning(LogTags.API, f"Unauthorized websocket – {reason} ({path})")


async def authorize_websocket(websocket: WebSocket) -> bool:
    """True when the socket may stream. Closes it and returns False on a missing or wrong password."""
    await _load_password_cache()
    if not _cache.hash_val:
        return True

    token = ""
    try:
        message = await asyncio.wait_for(websocket.receive_json(), timeout=_WS_AUTH_TIMEOUT)
        if isinstance(message, dict) and message.get("type") == "auth" and isinstance(message.get("token"), str):
            token = message["token"]
    except Exception:
        pass  # timed out, disconnected or not JSON: no token

    if token and await _token_accepted(token):
        return True

    _warn_ws_unauthorized(websocket.url.path, "invalid token" if token else "missing token")
    try:
        await websocket.close(code=WS_UNAUTHORIZED)
    except Exception:
        pass
    return False
