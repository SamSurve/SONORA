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
from functools import lru_cache
from typing import Any

from app.core.config import settings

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
    r"\b(https?|socks(?:4a?|5h?)?)://(?:([^/\s:@]+)(?::([^/\s@]*))?|:([^/\s@]+))@",
    re.IGNORECASE,
)
_SENSITIVE_QUERY_RE = re.compile(
    r"([?&#](?:token|sig|key|auth|signature|password|passwd|secret|cookie|"
    r"access_token|refresh_token|id_token|client_secret|session|"
    r"api_key|apikey|x-amz-signature|x-amz-credential|x-amz-security-token|"
    r"x-goog-signature|x-goog-credential)=)"
    r"([^&#\s'\"]+)",
    re.IGNORECASE,
)
_HEADER_KEY_ALTS = (
    r"Authorization|Proxy-Authorization|Cookie|Set-Cookie|X-Auth-Token|X-Api-Key"
)
_AUTH_HEADER_RE = re.compile(
    r"(?<![A-Za-z0-9_-])(?P<header>Proxy-Authorization|Authorization|X-Auth-Token|X-Api-Key)"
    r"(?P<sep>\s*[:=]\s*)(?!\[REDACTED\](?:[\s,;\"'\)\]}]|$))"
    r"(?P<value>"
    r"(?:Digest|AWS4-HMAC-SHA256)\s+(?:[^\s,;\r\n=]+=(?:\"[^\"\r\n]*\"|[^\s,;\r\n]+)"
    r"(?:\s*,\s*[^\s,;\r\n=]+=(?:\"[^\"\r\n]*\"|[^\s,;\r\n]+))*)|"
    r"(?:Bearer|Basic|Token|ApiKey|OAuth|Negotiate|NTLM)\s+"
    r"(?P<q>['\"]?)(?:\\.|[^\s,;'\")\]}\r\n])+(?P=q)|"
    r"(?P<vq>['\"]).+?(?P=vq)|"
    r"[^\s,;'\")\]}\r\n]+"
    r")",
    re.IGNORECASE,
)
_COOKIE_HEADER_RE = re.compile(
    r"(?<![A-Za-z0-9_-])(?P<header>Set-Cookie|Cookie)"
    r"(?P<sep>\s*[:=]\s*)(?!\[REDACTED\](?:[\s,;\"'\)\]}]|$))"
    r"(?P<value>"
    r"[^\s;\r\n=]+=(?:\"[^\r\n\"]*\"|[^\s;\r\n]*)"
    r"(?:\s*;\s*(?:Expires=[^;\r\n]+|[^\s;\r\n=]+=(?:\"[^\r\n\"]*\"|[^\s;\r\n]*)|"
    r"HttpOnly|Secure|Partitioned|SameSite=[^\s;\r\n]+))*|"
    r"(?P<single>[^\s;\r\n]+)"
    r")",
    re.IGNORECASE,
)
_AUTH_SCHEME_RE = re.compile(
    r"\b(?P<scheme>Bearer|Basic)\s+(?!\[REDACTED\])(?P<tok>[^\s'\"<>()\[\]{},;]+)",
    re.IGNORECASE,
)
_SENSITIVE_KV_RE = re.compile(
    r"(?<![A-Za-z0-9_-])(?P<name>token|password|passwd|secret|api_key|apikey|"
    r"access_token|refresh_token|client_secret)\s*=\s*"
    r"(?:(?P<q>['\"])(?!\[REDACTED\](?P=q))(?P<qval>(?:\\.|(?!(?P=q))[^\r\n])+)(?P=q)"
    r"|(?!\[REDACTED\](?:[\s,;\"'\)\]}]|$))(?!(?:true|false|none|null)\b)"
    r"(?P<uval>[^\s;'\",\)\]}\r\n]+))",
    re.IGNORECASE,
)
_PROSE_PREFIX_WORDS = frozenset(
    {"no", "not", "invalid", "missing", "without", "bad", "expired", "denied", "failed"}
)
_BEARER_STOPWORDS = frozenset(
    {
        "of",
        "the",
        "for",
        "to",
        "in",
        "is",
        "token",
        "header",
        "auth",
        "authentication",
        "authorization",
        "value",
        "string",
    }
)


@lru_cache(maxsize=8)
def _get_cookie_patterns(
    cookie_name: str,
) -> tuple[re.Pattern[str], re.Pattern[str], re.Pattern[str]]:
    """Builds cached quoted-dict, header-tuple, and key=value regexes for configured cookies."""
    clean_name = cookie_name.strip() or "sonora_session_id"
    if clean_name.lower() == "sonora_session_id":
        cookie_alts = "sonora_session_id"
    else:
        cookie_alts = f"{re.escape(clean_name)}|sonora_session_id"
    all_keys = f"{_HEADER_KEY_ALTS}|{cookie_alts}"

    quoted_dict_re = re.compile(
        rf"(?P<prefix>b?(?P<kq>['\"])(?:{all_keys})(?P=kq)\s*:\s*b?(?P<vq>['\"]))"
        rf"(?P<val>(?:\\.|(?!(?P=vq))[^\r\n])+)"
        rf"(?P=vq)",
        re.IGNORECASE,
    )
    tuple_pair_re = re.compile(
        rf"(?P<prefix>\(\s*b?(?P<kq>['\"])(?:{all_keys})(?P=kq)\s*,\s*b?(?P<vq>['\"]))"
        rf"(?P<val>(?:\\.|(?!(?P=vq))[^\r\n])+)"
        rf"(?P=vq)(?=\s*\))",
        re.IGNORECASE,
    )
    session_cookie_re = re.compile(
        rf"(?<![A-Za-z0-9_-])(?P<name>{cookie_alts})\s*=\s*"
        rf"(?:(?P<q>['\"])(?!\[REDACTED\])(?P<qval>(?:\\.|(?!(?P=q))[^\r\n])+)(?P=q)"
        rf"|(?!\[REDACTED\])(?P<uval>[^\s;'\",\)\}}\r\n]+))",
        re.IGNORECASE,
    )
    return quoted_dict_re, tuple_pair_re, session_cookie_re


def _previous_word(text: str, start_idx: int) -> str:
    prefix = text[:start_idx].rstrip()
    m = re.search(r"([A-Za-z]+)$", prefix)
    return m.group(1).lower() if m else ""


def _following_looks_like_prose(text: str, end_idx: int) -> bool:
    suffix = text[end_idx:]
    return bool(re.match(r"^[ \t]+[a-z]{2,}\b", suffix))


def _looks_like_basic_credential(token: str) -> bool:
    if ":" in token and not token.endswith(":"):
        return True
    if any(ch.isdigit() or ch in "+/=_~%-" for ch in token):
        return True
    if re.search(r"[a-z][A-Z]", token) or re.fullmatch(r"[A-Z]{4,}", token):
        return True
    return False


def _replace_url_userinfo(match: re.Match[str]) -> str:
    scheme = match.group(1)
    if match.group(4) is not None:
        return f"{scheme}://:***@"
    if match.group(3) is not None:
        return f"{scheme}://***:***@"
    return f"{scheme}://***@"


def _replace_auth_header(match: re.Match[str]) -> str:
    value = match.group("value")
    if value == "[REDACTED]":
        return match.group(0)

    header = match.group("header")
    sep = match.group("sep")
    if ":" in sep and header.lower() in (
        "authorization",
        "proxy-authorization",
        "x-auth-token",
        "x-api-key",
    ):
        has_scheme = bool(
            re.match(
                r"^(?:Bearer|Basic|Token|ApiKey|OAuth|Digest|Negotiate|NTLM|AWS4-)",
                value,
                re.IGNORECASE,
            )
        )
        if not has_scheme:
            prev_word = _previous_word(match.string, match.start("header"))
            plain_word = bool(re.fullmatch(r"[a-z]{1,20}", value))
            if plain_word and (
                prev_word in _PROSE_PREFIX_WORDS
                or _following_looks_like_prose(match.string, match.end())
            ):
                return match.group(0)
    return f"{header}{sep}[REDACTED]"


def _replace_cookie_header(match: re.Match[str]) -> str:
    value = match.group("value")
    if value == "[REDACTED]":
        return match.group(0)

    single = match.group("single")
    sep = match.group("sep")
    if single is not None and ":" in sep:
        prev_word = _previous_word(match.string, match.start("header"))
        plain_word = bool(re.fullmatch(r"[a-z]{1,20}", single))
        if plain_word and (
            prev_word in _PROSE_PREFIX_WORDS
            or _following_looks_like_prose(match.string, match.end())
        ):
            return match.group(0)
    return f"{match.group('header')}{sep}[REDACTED]"


def _replace_auth_scheme(match: re.Match[str]) -> str:
    scheme = match.group("scheme")
    token = match.group("tok")
    if scheme.lower() == "basic":
        if not _looks_like_basic_credential(token):
            return match.group(0)
    elif re.fullmatch(r"[A-Za-z]+", token) and token.lower() in _BEARER_STOPWORDS:
        return match.group(0)
    return f"{scheme} [REDACTED]"


def _replace_cookie_kv(match: re.Match[str]) -> str:
    q = match.group("q")
    if q is not None:
        return f"{match.group('name')}={q}[REDACTED]{q}"
    return f"{match.group('name')}=[REDACTED]"


def redact_secrets(text: str) -> str:
    """Scrubs proxy credentials, auth tokens, cookies, and secret query parameters (M39)."""
    if not text:
        return text
    if not isinstance(text, str):
        text = str(text)

    cookie_name = getattr(settings, "SESSION_COOKIE_NAME", "sonora_session_id")
    if not isinstance(cookie_name, str) or not cookie_name.strip():
        cookie_name = "sonora_session_id"
    quoted_dict_re, tuple_pair_re, session_cookie_re = _get_cookie_patterns(cookie_name)

    cleaned = _URL_USERINFO_RE.sub(_replace_url_userinfo, text)
    cleaned = _SENSITIVE_QUERY_RE.sub(r"\1[REDACTED]", cleaned)
    cleaned = quoted_dict_re.sub(r"\g<prefix>[REDACTED]\g<vq>", cleaned)
    cleaned = tuple_pair_re.sub(r"\g<prefix>[REDACTED]\g<vq>", cleaned)
    cleaned = session_cookie_re.sub(_replace_cookie_kv, cleaned)
    cleaned = _AUTH_HEADER_RE.sub(_replace_auth_header, cleaned)
    cleaned = _COOKIE_HEADER_RE.sub(_replace_cookie_header, cleaned)
    cleaned = _SENSITIVE_KV_RE.sub(_replace_cookie_kv, cleaned)
    cleaned = _AUTH_SCHEME_RE.sub(_replace_auth_scheme, cleaned)
    return cleaned


def _scrub_log_arg(value: Any) -> Any:
    """Safely redacts non-numeric log arguments while keeping numbers intact for %d/%f."""
    if isinstance(value, int | float | bool | type(None)):
        return value
    if isinstance(value, str):
        return redact_secrets(value)
    try:
        return redact_secrets(str(value))
    except Exception:
        return f"<{type(value).__name__}>"


class SecretRedactionFilter(logging.Filter):
    """Logging filter scrubbing secrets across log messages and formatted tracebacks (M39)."""

    def filter(self, record: logging.LogRecord) -> bool:
        # Preserve Uvicorn's 5-tuple access args so AccessFormatter.formatMessage unpacks safely.
        if (
            record.name == "uvicorn.access"
            and isinstance(record.args, tuple)
            and len(record.args) == 5
        ):
            record.msg = redact_secrets(str(record.msg))
            record.args = tuple(_scrub_log_arg(a) for a in record.args)
        else:
            try:
                rendered = record.getMessage()
                record.msg = redact_secrets(rendered)
                record.args = None
            except Exception:
                record.msg = redact_secrets(str(record.msg))
                if isinstance(record.args, tuple):
                    record.args = tuple(_scrub_log_arg(a) for a in record.args)
                elif isinstance(record.args, dict):
                    record.args = {k: _scrub_log_arg(v) for k, v in record.args.items()}
                elif record.args is not None:
                    record.args = _scrub_log_arg(record.args)

        if hasattr(record, "message") and isinstance(record.message, str):
            record.message = redact_secrets(record.message)

        if record.exc_info:
            try:
                formatted_tb = "".join(traceback.format_exception(*record.exc_info)).rstrip()
            except Exception:
                formatted_tb = str(record.exc_info)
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


_MANAGED_LOGGER_NAMES = (
    "sonora",
    "uvicorn",
    "uvicorn.error",
    "uvicorn.access",
    "uvicorn.asgi",
    "httpx",
    "urllib3",
    "yt_dlp",
)


def _attach_filters_to_logger(target: logging.Logger) -> None:
    for hdlr in target.handlers:
        if not any(isinstance(f, CorrelationIdFilter) for f in hdlr.filters):
            hdlr.addFilter(CorrelationIdFilter())
        if not any(isinstance(f, SecretRedactionFilter) for f in hdlr.filters):
            hdlr.addFilter(SecretRedactionFilter())


def install_secret_redaction_filters(target_logger: logging.Logger | None = None) -> None:
    """Attaches CorrelationIdFilter and SecretRedactionFilter without replacing handlers."""
    if target_logger is not None:
        _attach_filters_to_logger(target_logger)
        return

    _attach_filters_to_logger(logging.getLogger())
    for logger_name in _MANAGED_LOGGER_NAMES:
        _attach_filters_to_logger(logging.getLogger(logger_name))
    for entry in list(logging.root.manager.loggerDict.values()):
        if isinstance(entry, logging.Logger) and entry.handlers:
            _attach_filters_to_logger(entry)


def setup_logging(level: str = "INFO") -> logging.Logger:
    """Configures structured console logging with correlation IDs and secret redaction."""
    numeric_level = getattr(logging, level.upper(), logging.INFO)

    formatter = logging.Formatter(
        fmt="%(asctime)s [%(levelname)s] [%(name)s] [req_id=%(request_id)s]: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    root_logger = logging.getLogger()
    if not root_logger.handlers:
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(formatter)
        root_logger.addHandler(handler)

    install_secret_redaction_filters()

    root_logger.setLevel(numeric_level)
    return logging.getLogger("sonora")


logger = setup_logging()
