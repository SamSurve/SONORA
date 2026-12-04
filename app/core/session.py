"""SONORA Anonymous Session Management & Cryptographic Identifier Service (SEC-01).

Provides secure, random, high-entropy anonymous session generation, cookie formatting,
and request lifecycle extraction for multi-user data isolation.
"""

import re
import secrets

from fastapi import Request, Response

from app.core.config import settings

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


def get_or_create_session_id(request: Request) -> tuple[str, bool]:
    """Extracts a validated session ID from request cookies, or generates a new one.

    Returns:
        tuple (session_id: str, is_new: bool)
    """
    cookie_name = settings.SESSION_COOKIE_NAME
    raw_cookie = request.cookies.get(cookie_name)

    if raw_cookie and is_valid_session_id(raw_cookie):
        return raw_cookie, False

    # Also check if already generated and stored in request.state during this request lifecycle
    if hasattr(request.state, "session_id") and is_valid_session_id(request.state.session_id):
        return request.state.session_id, False

    new_session_id = generate_session_id()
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
