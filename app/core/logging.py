"""SONORA Structured Logging & Request Correlation ID Observability (LOG-01).

Provides thread-safe, async-safe request correlation ID tracking via contextvars,
strict incoming X-Request-ID header validation, log record filtering, and structured formatting.
"""

import contextvars
import logging
import re
import secrets
import sys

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


class CorrelationIdFilter(logging.Filter):
    """Logging filter that injects `request_id` into all LogRecords."""

    def filter(self, record: logging.LogRecord) -> bool:
        req_id = get_request_id()
        record.request_id = req_id if req_id is not None else "-"
        return True


def setup_logging(level: str = "INFO") -> logging.Logger:
    """Configures structured console logging with timestamp, level, request ID, and logger."""
    numeric_level = getattr(logging, level.upper(), logging.INFO)

    formatter = logging.Formatter(
        fmt="%(asctime)s [%(levelname)s] [%(name)s] [req_id=%(request_id)s]: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(formatter)
    handler.addFilter(CorrelationIdFilter())

    root_logger = logging.getLogger()
    if not root_logger.handlers:
        root_logger.addHandler(handler)
    else:
        root_logger.handlers[0] = handler
        if not any(isinstance(f, CorrelationIdFilter) for f in root_logger.handlers[0].filters):
            root_logger.handlers[0].addFilter(CorrelationIdFilter())

    root_logger.setLevel(numeric_level)
    return logging.getLogger("sonora")


logger = setup_logging()
