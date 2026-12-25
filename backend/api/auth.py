"""
Manual self-hosted JWT authentication (zero Supabase Auth email limits).

Security properties:
- Passwords hashed with Python stdlib `hashlib.scrypt` (memory-hard, per-user random salt)
  and verified in constant time via `hmac.compare_digest`.
- Short-lived access JWT (HS256, 30 min) pinned to algorithm, issuer, audience, and type="access".
- Opaque 256-bit refresh token stored ONLY as a SHA-256 hash in `public.refresh_tokens`,
  delivered via an HttpOnly cookie scoped strictly to `/api/auth`, with rotation on every refresh
  and instant revocation on logout.
- Timing-safe dummy hash verification on unknown emails + generic error messages to prevent enumeration.
"""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import logging
import os
import re
import secrets
from typing import AsyncGenerator

import jwt
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from api.security import (
    get_client_ip,
    get_db,
    rate_limiter,
    safe_error,
    validate_sheet_id,
)

logger = logging.getLogger("sheetx.auth")

JWT_SECRET: str = (os.getenv("JWT_SECRET") or "").strip()
JWT_ALGORITHM = "HS256"
JWT_ISSUER = "sheetx-api"
JWT_AUDIENCE = "sheetx-users"
ACCESS_TOKEN_MINUTES = int(os.getenv("ACCESS_TOKEN_MINUTES", "30"))
REFRESH_TOKEN_DAYS = int(os.getenv("REFRESH_TOKEN_DAYS", "14"))
REFRESH_COOKIE_NAME = "sheetx_refresh_token"

# scrypt parameters (OWASP-recommended memory-hard configuration)
_SCRYPT_N = 2**14
_SCRYPT_R = 8
_SCRYPT_P = 1
_SCRYPT_DKLEN = 64

# Cookie security defaults: strict in production, local-HTTP friendly in dev
_IS_PROD = os.getenv("ENV", "development").lower() == "production"
COOKIE_SAMESITE = os.getenv("COOKIE_SAMESITE", "lax").strip().lower()
if COOKIE_SAMESITE not in {"lax", "strict", "none"}:
    COOKIE_SAMESITE = "lax"
COOKIE_SECURE = (
    os.getenv("COOKIE_SECURE", "").lower() == "true"
    or _IS_PROD
    or COOKIE_SAMESITE == "none"
)

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

if not JWT_SECRET or len(JWT_SECRET) < 32:
    logger.warning(
        "JWT_SECRET is missing or shorter than 32 chars in backend/.ENV. "
        "Add a strong 64-char random JWT_SECRET before signing up / logging in."
    )


def _require_jwt_secret() -> str:
    if not JWT_SECRET or len(JWT_SECRET) < 32:
        raise HTTPException(
            status_code=500,
            detail="Server JWT_SECRET is not configured (must be at least 32 characters).",
        )
    return JWT_SECRET


def _hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    derived = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=_SCRYPT_N,
        r=_SCRYPT_R,
        p=_SCRYPT_P,
        dklen=_SCRYPT_DKLEN,
    )
    return f"scrypt${_SCRYPT_N}${_SCRYPT_R}${_SCRYPT_P}${salt.hex()}${derived.hex()}"


def _verify_password(password: str, stored_hash: str) -> bool:
    try:
        scheme, n_s, r_s, p_s, salt_hex, hash_hex = stored_hash.split("$")
        if scheme != "scrypt":
            return False
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(hash_hex)
        derived = hashlib.scrypt(
            password.encode("utf-8"),
            salt=salt,
            n=int(n_s),
            r=int(r_s),
            p=int(p_s),
            dklen=len(expected),
        )
        return hmac.compare_digest(derived, expected)
    except Exception:
        return False


# Pre-computed dummy hash so login timing is consistent for nonexistent emails
_DUMMY_HASH = _hash_password("timing-protection-dummy-password")


def _hash_refresh_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def _create_access_token(user_id: str, email: str) -> tuple[str, int]:
    secret = _require_jwt_secret()
    now = datetime.now(timezone.utc)
    expires_in = ACCESS_TOKEN_MINUTES * 60
    payload = {
        "sub": user_id,
        "email": email,
        "type": "access",
        "iss": JWT_ISSUER,
        "aud": JWT_AUDIENCE,
        "iat": now,
        "exp": now + timedelta(seconds=expires_in),
    }
    token = jwt.encode(payload, secret, algorithm=JWT_ALGORITHM)
    return token, expires_in


def _issue_refresh_token(user_id: str) -> str:
    raw = secrets.token_urlsafe(48)
    token_hash = _hash_refresh_token(raw)
    expires_at = (datetime.now(timezone.utc) + timedelta(days=REFRESH_TOKEN_DAYS)).isoformat()
    get_db().table("refresh_tokens").insert({
        "user_id": user_id,
        "token_hash": token_hash,
        "expires_at": expires_at,
    }).execute()
    return raw


@dataclass(frozen=True)
class AuthUser:
    id: str
    email: str | None
    access_token: str


def _verify_access_token(token: str) -> AuthUser:
    """Strictly verify our HS256 access JWT and return AuthUser, or raise 401."""
    if not token or token.count(".") != 2:
        raise HTTPException(status_code=401, detail="Invalid authentication token.")

    # Explicitly check header alg before decoding (blocks alg="none" and algorithm confusion)
    try:
        header = jwt.get_unverified_header(token)
    except jwt.PyJWTError:
        raise HTTPException(status_code=401, detail="Invalid authentication token.")

    if header.get("alg") != JWT_ALGORITHM:
        raise HTTPException(status_code=401, detail="Unsupported token algorithm.")

    secret = _require_jwt_secret()
    try:
        claims = jwt.decode(
            token,
            secret,
            algorithms=[JWT_ALGORITHM],
            audience=JWT_AUDIENCE,
            issuer=JWT_ISSUER,
            options={"require": ["exp", "iat", "sub", "type"]},
        )
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=401, detail="Session expired. Please sign in again.")
    except jwt.PyJWTError:
        raise HTTPException(status_code=401, detail="Invalid authentication token.")

    if claims.get("type") != "access":
        raise HTTPException(status_code=401, detail="Invalid token type.")

    user_id = claims.get("sub")
    if not user_id:
        raise HTTPException(status_code=401, detail="Invalid token subject.")
    return AuthUser(id=str(user_id), email=claims.get("email"), access_token=token)


def _extract_bearer_token(request: Request) -> str | None:
    auth_header = request.headers.get("authorization")
    if not auth_header:
        return None
    parts = auth_header.strip().split(" ", 1)
    if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1].strip():
        raise HTTPException(status_code=401, detail="Malformed Authorization header.")
    return parts[1].strip()


async def get_optional_user(request: Request) -> AsyncGenerator[AuthUser | None, None]:
    """Validate Bearer JWT if provided (401 on invalid/expired), else treat caller as guest."""
    token = _extract_bearer_token(request)
    user = _verify_access_token(token) if token else None
    yield user


def assert_sheet_access(
    sheet_id: str,
    user: AuthUser | None,
    *,
    require_owner: bool = False,
) -> dict:
    """
    Authorize access to a sheet before any read/write/delete/AI action.
    - Public demo sheets (`is_public=True`):
        * Guests & users can view and edit.
        * Only the sheet's actual `owner_id` can delete (`require_owner=True`).
          Demo sheets with `owner_id IS NULL` cannot be deleted via API.
    - Private sheets (`is_public=False`):
        * Only `owner_id == user.id` can view, edit, or delete.
    """
    valid_id = validate_sheet_id(sheet_id)
    resp = (
        get_db()
        .table("sheets_metadata")
        .select("id, owner_id, is_public, file_name, columns_schema, total_rows")
        .eq("id", valid_id)
        .limit(1)
        .execute()
    )
    if not resp.data:
        raise HTTPException(status_code=404, detail="Sheet not found.")

    meta = resp.data[0]
    owner_id = meta.get("owner_id")
    is_public = bool(meta.get("is_public", False))
    is_owner = bool(user and owner_id and str(owner_id) == user.id)

    if require_owner:
        if is_public and owner_id is None:
            raise HTTPException(status_code=403, detail="Public demo sheets cannot be deleted.")
        if not user:
            raise HTTPException(status_code=401, detail="Please sign in to delete this sheet.")
        if not is_owner:
            raise HTTPException(status_code=403, detail="You do not have permission to delete this sheet.")
        return meta

    if is_public:
        return meta

    if not user:
        raise HTTPException(status_code=401, detail="Authentication required to access this private sheet.")
    if not is_owner:
        raise HTTPException(status_code=403, detail="You do not have permission to access this sheet.")
    return meta


def _set_refresh_cookie(response: Response, refresh_token: str) -> None:
    response.set_cookie(
        key=REFRESH_COOKIE_NAME,
        value=refresh_token,
        httponly=True,
        secure=COOKIE_SECURE,
        samesite=COOKIE_SAMESITE,
        max_age=REFRESH_TOKEN_DAYS * 24 * 60 * 60,
        path="/api/auth",
    )


def _clear_refresh_cookie(response: Response) -> None:
    response.delete_cookie(
        key=REFRESH_COOKIE_NAME,
        httponly=True,
        secure=COOKIE_SECURE,
        samesite=COOKIE_SAMESITE,
        path="/api/auth",
    )


# --- Manual Auth Endpoints ---

auth_router = APIRouter(prefix="/auth", tags=["auth"])


class AuthCredentials(BaseModel):
    email: str = Field(..., min_length=3, max_length=254)
    password: str = Field(..., min_length=8, max_length=128)


@auth_router.post("/signup")
async def signup(creds: AuthCredentials, request: Request, response: Response):
    rate_limiter.check("auth_signup", f"ip:{get_client_ip(request)}", max_requests=15, window_seconds=300)
    _require_jwt_secret()

    email = creds.email.strip().lower()
    if not _EMAIL_RE.match(email):
        raise HTTPException(status_code=400, detail="Please enter a valid email address.")

    db = get_db()
    try:
        existing = db.table("users").select("id").eq("email", email).limit(1).execute()
        if existing.data:
            raise HTTPException(status_code=400, detail="Unable to create account with those details.")

        password_hash = _hash_password(creds.password)
        inserted = (
            db.table("users")
            .insert({"email": email, "password_hash": password_hash})
            .execute()
        )
        if not inserted.data:
            raise HTTPException(status_code=500, detail="Unable to create account right now.")

        user_row = inserted.data[0]
        user_id = str(user_row["id"])
        access_token, expires_in = _create_access_token(user_id, email)
        refresh_token = _issue_refresh_token(user_id)
        _set_refresh_cookie(response, refresh_token)

        return {
            "access_token": access_token,
            "expires_in": expires_in,
            "needs_confirmation": False,
            "user": {"id": user_id, "email": email},
        }
    except HTTPException:
        raise
    except Exception as exc:
        raise safe_error(logger, "signup failed", exc, public_message="Unable to create account right now.")


@auth_router.post("/login")
async def login(creds: AuthCredentials, request: Request, response: Response):
    rate_limiter.check("auth_login", f"ip:{get_client_ip(request)}", max_requests=20, window_seconds=300)
    _require_jwt_secret()

    email = creds.email.strip().lower()
    db = get_db()
    try:
        resp = db.table("users").select("id, email, password_hash").eq("email", email).limit(1).execute()
        user_row = resp.data[0] if resp.data else None

        # Always run scrypt check even when user does not exist (prevents timing enumeration)
        stored_hash = user_row["password_hash"] if user_row else _DUMMY_HASH
        password_ok = _verify_password(creds.password, stored_hash)

        if not user_row or not password_ok:
            raise HTTPException(status_code=401, detail="Invalid email or password.")

        user_id = str(user_row["id"])
        access_token, expires_in = _create_access_token(user_id, user_row["email"])
        refresh_token = _issue_refresh_token(user_id)
        _set_refresh_cookie(response, refresh_token)

        return {
            "access_token": access_token,
            "expires_in": expires_in,
            "user": {"id": user_id, "email": user_row["email"]},
        }
    except HTTPException:
        raise
    except Exception as exc:
        raise safe_error(logger, "login failed", exc, public_message="Unable to sign in right now.")


@auth_router.post("/refresh")
async def refresh_session(request: Request, response: Response):
    rate_limiter.check("auth_refresh", f"ip:{get_client_ip(request)}", max_requests=40, window_seconds=300)
    raw_token = request.cookies.get(REFRESH_COOKIE_NAME)
    if not raw_token:
        return {"access_token": None, "user": None}

    if not JWT_SECRET or len(JWT_SECRET) < 32:
        _clear_refresh_cookie(response)
        return {"access_token": None, "user": None}

    db = get_db()
    token_hash = _hash_refresh_token(raw_token)
    try:
        resp = (
            db.table("refresh_tokens")
            .select("id, user_id, expires_at, revoked_at")
            .eq("token_hash", token_hash)
            .limit(1)
            .execute()
        )
        if not resp.data:
            _clear_refresh_cookie(response)
            return {"access_token": None, "user": None}

        row = resp.data[0]
        expires_at = datetime.fromisoformat(row["expires_at"].replace("Z", "+00:00"))
        now = datetime.now(timezone.utc)

        if row.get("revoked_at") is not None or expires_at <= now:
            _clear_refresh_cookie(response)
            return {"access_token": None, "user": None}

        user_resp = db.table("users").select("id, email").eq("id", row["user_id"]).limit(1).execute()
        if not user_resp.data:
            _clear_refresh_cookie(response)
            return {"access_token": None, "user": None}

        # Rotate refresh token (revoke old token, issue new one)
        db.table("refresh_tokens").update({"revoked_at": now.isoformat()}).eq("id", row["id"]).execute()
        user_row = user_resp.data[0]
        user_id = str(user_row["id"])

        new_access, expires_in = _create_access_token(user_id, user_row["email"])
        new_refresh = _issue_refresh_token(user_id)
        _set_refresh_cookie(response, new_refresh)

        return {
            "access_token": new_access,
            "expires_in": expires_in,
            "user": {"id": user_id, "email": user_row["email"]},
        }
    except Exception as exc:
        logger.warning("refresh_session error: %s", exc)
        _clear_refresh_cookie(response)
        return {"access_token": None, "user": None}


@auth_router.post("/logout")
async def logout(request: Request, response: Response):
    raw_token = request.cookies.get(REFRESH_COOKIE_NAME)
    if raw_token:
        try:
            token_hash = _hash_refresh_token(raw_token)
            get_db().table("refresh_tokens").update(
                {"revoked_at": datetime.now(timezone.utc).isoformat()}
            ).eq("token_hash", token_hash).is_("revoked_at", "null").execute()
        except Exception:
            pass

    _clear_refresh_cookie(response)
    return {"success": True}


@auth_router.get("/me")
async def get_me(user: AuthUser | None = Depends(get_optional_user)):
    if not user:
        return {"user": None}
    return {"user": {"id": user.id, "email": user.email}}
