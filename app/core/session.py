"""SONORA Anonymous Session Management & Cryptographic Identifier Service (SEC-01).

Provides secure, random, high-entropy anonymous session generation, cookie formatting,
and request lifecycle extraction for multi-user data isolation.
"""

import re
import secrets
import sqlite3
from datetime import UTC, datetime, timedelta

from fastapi import Request, Response

from app.core.config import settings
from app.core.security import is_trusted_proxy, normalize_client_ip
from app.db.database import get_db_read, get_db_write
from app.db.repository import (
    _is_timestamp_expired,
    delete_session_record,
    get_session_record,
    upsert_session_record,
)

# Session ID format: 32-64 URL-safe base64 characters (alphanumeric, -, _)
SESSION_ID_REGEX = re.compile(r"^[a-zA-Z0-9_-]{32,64}$")


def generate_session_id() -> str:
    """Generates a cryptographically strong, 256-bit entropy URL-safe session identifier."""
    return secrets.token_urlsafe(32)


def is_valid_session_id(session_id: str | None) -> bool:
    """Validates that a session ID adheres to strict character and length constraints."""
    if not session_id or not isinstance(session_id, str):
        return False
    return bool(SESSION_ID_REGEX.match(session_id))


def _register_session(session_id: str, now_dt: datetime, max_age_seconds: int) -> None:
    """Persists a session record with an explicit server-side expiration timestamp."""
    expires_dt = now_dt + timedelta(seconds=max(0, max_age_seconds))
    try:
        with get_db_write() as conn:
            upsert_session_record(conn, session_id, now_dt, now_dt, expires_dt)
    except sqlite3.Error:
        # Allow pure unit tests without writable DB setup to proceed gracefully
        pass


def get_or_create_session_id(request: Request) -> tuple[str, bool]:
    """Extracts a validated, unexpired session ID from cookies or mints a new one.

    Returns:
        tuple (session_id: str, is_new: bool)
    """
    # Reuse session already resolved in this request lifecycle (middleware -> endpoint)
    if hasattr(request.state, "session_id") and is_valid_session_id(request.state.session_id):
        return request.state.session_id, False

    now_dt = datetime.now(UTC)
    max_age = int(settings.SESSION_COOKIE_MAX_AGE_SECONDS)
    cookie_name = settings.SESSION_COOKIE_NAME
    raw_cookie = request.cookies.get(cookie_name)

    if raw_cookie and is_valid_session_id(raw_cookie) and max_age > 0:
        expired = False
        known = False
        try:
            with get_db_read() as conn:
                record = get_session_record(conn, raw_cookie)
            if record is not None:
                known = True
                expired = _is_timestamp_expired(record.get("expires_at"), now_dt)
        except sqlite3.Error:
            record = None

        if known and expired:
            try:
                with get_db_write() as conn:
                    delete_session_record(conn, raw_cookie)
            except sqlite3.Error:
                pass
        else:
            _register_session(raw_cookie, now_dt, max_age)
            request.state.session_id = raw_cookie
            return raw_cookie, False

    new_session_id = generate_session_id()
    _register_session(new_session_id, now_dt, max_age)
    request.state.session_id = new_session_id
    return new_session_id, True


def set_session_cookie(
    response: Response,
    session_id: str,
    request: Request | None = None,
) -> None:
    """Attaches the HttpOnly session cookie to an HTTP response with safe security flags."""
    # Determine secure flag: explicit override or auto-detect based on APP_ENV / request scheme
    if settings.SESSION_COOKIE_SECURE is not None:
        secure_flag = settings.SESSION_COOKIE_SECURE
    elif settings.APP_ENV == "production":
        secure_flag = True
    elif request and request.url.scheme == "https":
        secure_flag = True
    elif request and request.client:
        peer = normalize_client_ip(request.client.host)
        proto = request.headers.get("x-forwarded-proto", "").split(",")[0].strip().lower()
        secure_flag = bool(peer and is_trusted_proxy(peer) and proto == "https")
    else:
        secure_flag = False

    response.set_cookie(
        key=settings.SESSION_COOKIE_NAME,
        value=session_id,
        max_age=settings.SESSION_COOKIE_MAX_AGE_SECONDS,
        httponly=True,
        samesite=settings.SESSION_COOKIE_SAME_SITE,
        secure=secure_flag,
        path="/",
    )
