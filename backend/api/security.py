"""
Shared security utilities:
- Server-side Supabase DB client (uses SUPABASE_SERVICE_ROLE_KEY when set so RLS blocks direct anon access)
- UUID validation & filename sanitization
- Lightweight thread-safe rate limiter
- Safe error logging helper
"""
import contextvars
import logging
import os
import re
import threading
import time
import uuid
from collections import deque
from dotenv import load_dotenv
from fastapi import HTTPException, Request
from supabase import Client, ClientOptions, create_client

load_dotenv()

logger = logging.getLogger("sheetx.security")

SUPABASE_URL: str = (os.environ.get("SUPABASE_URL") or "").strip().rstrip("/")
SUPABASE_KEY: str = (os.environ.get("SUPABASE_KEY") or "").strip()
SUPABASE_SERVICE_ROLE_KEY: str = (os.environ.get("SUPABASE_SERVICE_ROLE_KEY") or "").strip()

if not SUPABASE_URL or (not SUPABASE_KEY and not SUPABASE_SERVICE_ROLE_KEY):
    raise RuntimeError("Missing SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY (or SUPABASE_KEY) in .env/.ENV file")

if not SUPABASE_SERVICE_ROLE_KEY:
    logger.warning(
        "SUPABASE_SERVICE_ROLE_KEY is not set in backend/.ENV. "
        "Falling back to SUPABASE_KEY; with RLS locked down, DB calls will be denied until SUPABASE_SERVICE_ROLE_KEY is added."
    )

# Server-only DB key for manual JWT mode
_DB_KEY: str = SUPABASE_SERVICE_ROLE_KEY or SUPABASE_KEY

# Upload & payload limits
MAX_UPLOAD_BYTES = int(os.getenv("MAX_UPLOAD_BYTES", str(10 * 1024 * 1024)))  # 10 MB
MAX_IMAGE_BYTES = int(os.getenv("MAX_IMAGE_BYTES", str(5 * 1024 * 1024)))    # 5 MB decoded
ALLOWED_IMAGE_MIMES = {"image/png", "image/jpeg", "image/webp", "image/gif"}

# Per-request Supabase client context
_request_supabase: contextvars.ContextVar[Client | None] = contextvars.ContextVar(
    "request_supabase", default=None
)

_server_client: Client = create_client(
    SUPABASE_URL,
    _DB_KEY,
    options=ClientOptions(auto_refresh_token=False, persist_session=False),
)


def create_supabase_for_token(access_token: str | None = None) -> Client:
    """Return the server-side Supabase client (manual JWT auth enforces access in FastAPI)."""
    return _server_client


def set_request_supabase(client: Client) -> contextvars.Token:
    return _request_supabase.set(client)


def reset_request_supabase(token: contextvars.Token) -> None:
    _request_supabase.reset(token)


def get_db() -> Client:
    """Return the current request's Supabase client."""
    client = _request_supabase.get()
    return client if client is not None else _server_client


class SupabaseProxy:
    """Proxy delegating attribute access to the active Supabase client."""
    def __getattr__(self, name: str):
        return getattr(get_db(), name)


def validate_sheet_id(sheet_id: str) -> str:
    """Validate that sheet_id is a canonical UUID string."""
    try:
        return str(uuid.UUID(str(sheet_id).strip()))
    except (ValueError, TypeError, AttributeError):
        raise HTTPException(status_code=400, detail="Invalid sheet ID format.")


def sanitize_filename(filename: str, fallback: str = "sheet.xlsx") -> str:
    """Strip directory paths and control characters from an uploaded filename."""
    base = os.path.basename((filename or "").replace("\\", "/")).strip()
    base = re.sub(r"[\x00-\x1f\x7f]", "", base)
    if not base:
        base = fallback
    if len(base) > 120:
        stem, ext = os.path.splitext(base)
        base = f"{stem[:120 - len(ext)]}{ext}"
    return base


def safe_error(
    log: logging.Logger,
    context: str,
    exc: Exception,
    status_code: int = 500,
    public_message: str = "An internal error occurred. Please try again.",
) -> HTTPException:
    """Log full details server-side and return a generic HTTPException to the client."""
    log.exception("%s: %s", context, exc)
    return HTTPException(status_code=status_code, detail=public_message)


def get_client_ip(request: Request) -> str:
    """Get caller IP safely without trusting arbitrary spoofed headers unless opted in."""
    if os.getenv("TRUST_PROXY_HEADERS", "false").lower() == "true":
        forwarded = request.headers.get("x-forwarded-for", "")
        if forwarded:
            return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


class SlidingWindowRateLimiter:
    """Thread-safe in-memory sliding-window rate limiter."""

    def __init__(self) -> None:
        self._hits: dict[tuple[str, str], deque[float]] = {}
        self._lock = threading.Lock()
        self._ops = 0

    def check(self, bucket: str, key: str, max_requests: int, window_seconds: int) -> None:
        now = time.monotonic()
        cutoff = now - window_seconds
        full_key = (bucket, key)
        with self._lock:
            dq = self._hits.get(full_key)
            if dq is None:
                dq = deque()
                self._hits[full_key] = dq
            while dq and dq[0] <= cutoff:
                dq.popleft()
            if len(dq) >= max_requests:
                retry_after = max(1, int(window_seconds - (now - dq[0])))
                raise HTTPException(
                    status_code=429,
                    detail="Too many requests. Please slow down and try again shortly.",
                    headers={"Retry-After": str(retry_after)},
                )
            dq.append(now)

            self._ops += 1
            if self._ops % 500 == 0:
                stale = [k for k, v in self._hits.items() if not v or v[-1] <= cutoff]
                for k in stale:
                    del self._hits[k]


rate_limiter = SlidingWindowRateLimiter()


def enforce_rate_limit(
    request: Request,
    bucket: str,
    user_id: str | None,
    *,
    auth_max: int,
    anon_max: int,
    window_seconds: int = 60,
) -> None:
    """Apply tighter rate limits for anonymous traffic than signed-in users."""
    if user_id:
        rate_limiter.check(bucket, f"u:{user_id}", auth_max, window_seconds)
    else:
        ip = get_client_ip(request)
        rate_limiter.check(bucket, f"ip:{ip}", anon_max, window_seconds)
