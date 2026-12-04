"""SONORA Structured Logging & Request Correlation ID Observability (LOG-01).

Provides thread-safe, async-safe request correlation ID tracking via contextvars,
strict incoming X-Request-ID header validation, log record filtering, and structured formatting.
"""

import contextvars
import logging
import re
import secrets
import sys
import traceback

# Request Correlation ID format: 8-64 alphanumeric, -, _ (rejects CR, LF, and control chars)
REQUEST_ID_REGEX = re.compile(r"^[a-zA-Z0-9_-]{8,64}$")

# Context variable tracking correlation ID across async coroutine hierarchies
_request_id_ctx: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "request_id", default=None
)


def get_request_id() -> str | None:
    """Retrieves the active request correlation ID from context, or None outside a request."""
    return _request_id_ctx.get()


def set_request_id(request_id: str | None) -> contextvars.Token:
    """Binds a request correlation ID to the current context."""
    return _request_id_ctx.set(request_id)


def reset_request_id(token: contextvars.Token) -> None:
    """Safely resets the request correlation ID context to its prior state."""
    _request_id_ctx.reset(token)


def generate_request_id() -> str:
    """Generates a high-entropy, cryptographically strong random correlation ID."""
    return f"req_{secrets.token_hex(8)}"


def is_valid_request_id(request_id: str | None) -> bool:
    """Validates that an incoming request ID meets strict alphanumeric and length bounds."""
    if not request_id or not isinstance(request_id, str):
        return False
    # Reject newlines and control characters to eliminate log injection attacks
    if any(c in request_id for c in ("\r", "\n", "\x00", "\x1b")):
        return False
    return bool(REQUEST_ID_REGEX.match(request_id.strip()))


_URL_USERINFO_RE = re.compile(
    r"(https?|socks[45]?h?)://([^/\s:@]+)(?::([^/\s@]*))?@",
    re.IGNORECASE,
)
_SENSITIVE_QUERY_RE = re.compile(
    r"([?&](?:token|sig|key|auth|signature|password|passwd|secret|cookie|access_token|session|"
    r"x-amz-signature|x-amz-credential)=)([^&\s'\"]+)",
    re.IGNORECASE,
)
_HEADER_SECRET_RE = re.compile(
    r"((?:Authorization|Cookie|Set-Cookie|X-Auth-Token)\s*[:=]\s*)([^\r\n]+)",
    re.IGNORECASE,
)
_BEARER_TOKEN_RE = re.compile(r"\b(Bearer\s+)[A-Za-z0-9._~+/-]+=*", re.IGNORECASE)
_SESSION_COOKIE_RE = re.compile(r"(sonora_session_id=)([A-Za-z0-9_=-]{8,})", re.IGNORECASE)


def redact_secrets(text: str) -> str:
    """Scrubs proxy credentials, auth tokens, cookies, and secret query parameters (M39)."""
    if not text:
        return text
    cleaned = _URL_USERINFO_RE.sub(
        lambda m: f"{m.group(1)}://***:***@" if m.group(3) is not None else f"{m.group(1)}://***@",
        text,
    )
    cleaned = _SENSITIVE_QUERY_RE.sub(r"\1[REDACTED]", cleaned)
    cleaned = _HEADER_SECRET_RE.sub(r"\1[REDACTED]", cleaned)
    cleaned = _BEARER_TOKEN_RE.sub(r"\1[REDACTED]", cleaned)
    cleaned = _SESSION_COOKIE_RE.sub(r"\1[REDACTED]", cleaned)
    return cleaned


class SecretRedactionFilter(logging.Filter):
    """Logging filter scrubbing secrets across log messages and formatted tracebacks (M39)."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            rendered = record.getMessage()
            record.msg = redact_secrets(rendered)
            record.args = None
        except Exception:
            record.msg = redact_secrets(str(record.msg))
            if isinstance(record.args, tuple):
                record.args = tuple(
                    redact_secrets(a) if isinstance(a, str) else a for a in record.args
                )

        if record.exc_info:
            formatted_tb = "".join(traceback.format_exception(*record.exc_info)).rstrip()
            record.exc_text = redact_secrets(formatted_tb)
            record.exc_info = None
        elif record.exc_text:
            record.exc_text = redact_secrets(record.exc_text)
        return True


class CorrelationIdFilter(logging.Filter):
    """Logging filter that injects `request_id` into all LogRecords."""

    def filter(self, record: logging.LogRecord) -> bool:
        req_id = get_request_id()
        record.request_id = req_id if req_id is not None else "-"
        return True


def setup_logging(level: str = "INFO") -> logging.Logger:
    """Configures structured console logging with correlation IDs and secret redaction."""
    numeric_level = getattr(logging, level.upper(), logging.INFO)

    formatter = logging.Formatter(
        fmt="%(asctime)s [%(levelname)s] [%(name)s] [req_id=%(request_id)s]: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(formatter)
    handler.addFilter(CorrelationIdFilter())
    handler.addFilter(SecretRedactionFilter())

    root_logger = logging.getLogger()
    if not root_logger.handlers:
        root_logger.addHandler(handler)
    else:
        root_logger.handlers[0] = handler
        if not any(isinstance(f, CorrelationIdFilter) for f in root_logger.handlers[0].filters):
            root_logger.handlers[0].addFilter(CorrelationIdFilter())
        if not any(isinstance(f, SecretRedactionFilter) for f in root_logger.handlers[0].filters):
            root_logger.handlers[0].addFilter(SecretRedactionFilter())

    root_logger.setLevel(numeric_level)
    return logging.getLogger("sonora")


logger = setup_logging()
