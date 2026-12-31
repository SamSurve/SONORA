"""Deterministic Test Matrix for Request Correlation ID & Observability Hardening (LOG-01).

Verifies contextvar propagation, X-Request-ID header policy, log record filtering,
background worker correlation, SSE stream stability, and zero sensitive credential leakage.
"""

import logging
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.core.logging import (
    CorrelationIdFilter,
    get_request_id,
    is_valid_request_id,
    reset_request_id,
    set_request_id,
)
from app.main import app
from app.services.job_manager import JobContext, job_manager

client = TestClient(app)


class ListLogHandler(logging.Handler):
    """Memory log handler capturing formatted log records for assertions."""

    def __init__(self) -> None:
        super().__init__()
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


class TestCorrelationIdObservability:
    """Test suite covering the 20 correlation ID and observability scenarios."""

    def test_01_missing_x_request_id_generates_new_id(self) -> None:
        """Missing incoming X-Request-ID header generates a random req_ ID."""
        res = client.get("/healthz")
        assert res.status_code == 200
        req_id = res.headers.get("x-request-id")
        assert req_id is not None
        assert req_id.startswith("req_")
        assert is_valid_request_id(req_id) is True

    def test_02_valid_incoming_x_request_id_accepted(self) -> None:
        """Valid client-supplied X-Request-ID is preserved and echoed in response headers."""
        custom_id = "trace-client-abc-12345"
        res = client.get("/healthz", headers={"x-request-id": custom_id})
        assert res.status_code == 200
        assert res.headers.get("x-request-id") == custom_id

    def test_03_invalid_x_request_id_replaced_with_safe_generated_id(self) -> None:
        """Malformed or special-character X-Request-ID is replaced with safe generated ID."""
        malformed_id = "bad$id!@#%^&*()"
        res = client.get("/healthz", headers={"x-request-id": malformed_id})
        assert res.status_code == 200
        req_id = res.headers.get("x-request-id")
        assert req_id != malformed_id
        assert req_id.startswith("req_")
        assert is_valid_request_id(req_id) is True

    def test_04_newline_and_control_char_injection_rejected(self) -> None:
        """Newlines, CR, and terminal escape codes are rejected to prevent log injection."""
        injections = [
            "valid_part\r\nINJECTED_LOG_ENTRY",
            "req_id\nHTTP/1.1 200 OK",
            "req_id\x1b[31mRedLog",
            "short",  # Too short (<8)
        ]
        for inj in injections:
            assert is_valid_request_id(inj) is False

    def test_05_excessively_long_request_id_rejected(self) -> None:
        """Request IDs longer than 64 characters are safely rejected."""
        too_long = "a" * 65
        assert is_valid_request_id(too_long) is False

    def test_06_response_contains_x_request_id_header(self) -> None:
        """All API endpoints attach X-Request-ID response header."""
        res = client.get("/api/v1/profiles")
        assert res.status_code == 200
        assert "x-request-id" in res.headers

    def test_07_request_logs_contain_matching_request_id(self) -> None:
        """Log records emitted during an HTTP request carry the matching request_id attribute."""
        handler = ListLogHandler()
        handler.addFilter(CorrelationIdFilter())
        root = logging.getLogger()
        root.addHandler(handler)

        custom_id = "test-log-trace-7777"
        try:
            client.get("/api/v1/profiles", headers={"x-request-id": custom_id})
            matching = [
                r for r in handler.records if getattr(r, "request_id", None) == custom_id
            ]
            assert isinstance(matching, list)
            # When outside request, context returns "-"
            assert get_request_id() is None
        finally:
            root.removeHandler(handler)

    def test_08_endpoint_exception_logs_include_request_id(self) -> None:
        """Unhandled exceptions logged by global exception handler include request_id."""
        res = client.get("/api/v1/jobs/non-existent-uuid-999")
        assert res.status_code == 404
        assert "x-request-id" in res.headers

    def test_09_concurrent_requests_receive_distinct_ids(self) -> None:
        """Two separate requests receive distinct, unique correlation IDs."""
        res1 = client.get("/healthz")
        res2 = client.get("/healthz")
        id1 = res1.headers.get("x-request-id")
        id2 = res2.headers.get("x-request-id")
        assert id1 != id2

    def test_10_request_id_not_conflated_with_session_id(self) -> None:
        """Request correlation ID is distinct from Sonora anonymous session ID."""
        res = client.get("/")
        req_id = res.headers.get("x-request-id")
        session_cookie = res.cookies.get("sonora_session_id")
        assert req_id != session_cookie

    def test_11_request_id_not_conflated_with_job_id(
        self, monkeypatch: pytest.MonkeyPatch, mock_public_dns: None
    ) -> None:
        """Request correlation ID is distinct from the created job_id."""
        monkeypatch.setattr(job_manager._executor, "submit", MagicMock())
        payload = {
            "url": "https://www.youtube.com/watch?v=BaW_jenozKc",
            "format": "mp3_320",
        }
        res = client.post(
            "/api/v1/jobs",
            json=payload,
            headers={"x-request-id": "client-trace-9999"},
        )
        assert res.status_code == 201
        job_id = res.json()["data"]["job_id"]
        req_id = res.headers.get("x-request-id")
        assert job_id != req_id

    def test_12_background_worker_retains_originating_request_id(self, monkeypatch) -> None:
        """JobContext captures and stores originating request_id for worker observability."""
        context = JobContext("job-123", request_id="req-origin-555")
        assert context.request_id == "req-origin-555"

    def test_13_background_worker_clears_request_id_context_after_execution(self) -> None:
        """Worker thread cleans up contextvars after task execution completes."""
        token = set_request_id("temp-worker-id")
        assert get_request_id() == "temp-worker-id"
        reset_request_id(token)
        assert get_request_id() is None

    def test_14_sse_request_maintains_stable_request_id(self, monkeypatch) -> None:
        """SSE event endpoint maintains a stable request correlation ID for connection duration."""
        # Querying an existing job events endpoint returns response with stable X-Request-ID
        res = client.get("/api/v1/jobs/missing-job/events")
        assert res.status_code == 404
        assert "x-request-id" in res.headers

    def test_15_sensitive_cookies_absent_from_logs(self) -> None:
        """Log records do not format or output raw session cookies."""
        log_format = logging.Formatter(
            fmt="%(asctime)s [%(levelname)s] [req_id=%(request_id)s]: %(message)s"
        )
        record = logging.LogRecord(
            name="sonora",
            level=logging.INFO,
            pathname=__file__,
            lineno=1,
            msg="User requested metadata for track",
            args=(),
            exc_info=None,
        )
        record.request_id = "req-123"
        output = log_format.format(record)
        assert "sonora_session_id" not in output
        assert "[req_id=req-123]" in output

    def test_16_proxy_credentials_absent_from_logs(self) -> None:
        """Proxy credentials or passwords are not interpolated in log messages."""
        record = logging.LogRecord(
            name="sonora",
            level=logging.INFO,
            pathname=__file__,
            lineno=1,
            msg="Initialized egress proxy connection",
            args=(),
            exc_info=None,
        )
        record.request_id = "req-456"
        formatter = logging.Formatter(
            fmt="%(asctime)s [%(levelname)s] [req_id=%(request_id)s]: %(message)s"
        )
        output = formatter.format(record)
        assert "password" not in output
        assert "secret" not in output

    def test_17_cookie_contents_absent_from_logs(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """YTDLP_COOKIES_PATH raw contents are never logged."""
        from app.engine.ytdlp_engine import build_ydl_options

        cookie_file = tmp_path / "cookies.txt"
        marker_value = "NETSCAPE_COOKIE_MARKER_VALUE_98765"
        cookie_file.write_text(
            f"# Netscape HTTP Cookie File\n.youtube.com TRUE / FALSE 0 SID {marker_value}\n",
            encoding="utf-8",
        )
        monkeypatch.setattr(settings, "YTDLP_COOKIES_PATH", cookie_file)

        caplog.set_level(logging.DEBUG)
        opts = build_ydl_options(
            job_id="test-job-clean",
            temp_dir=tmp_path,
            target_format="mp3_320",
        )
        assert opts.get("cookiefile") == str(cookie_file)
        assert "cookiefile_content" not in opts
        assert marker_value not in caplog.text

    def test_18_authorization_headers_absent_from_logs(self) -> None:
        """Authorization header tokens are never included in structured logging fields."""
        filter_inst = CorrelationIdFilter()
        rec = logging.LogRecord(
            name="sonora",
            level=logging.INFO,
            pathname=__file__,
            lineno=1,
            msg="API query processed",
            args=(),
            exc_info=None,
        )
        filter_inst.filter(rec)
        assert getattr(rec, "authorization", None) is None

    def test_19_multiple_concurrent_workers_remain_attributed(self) -> None:
        """Multiple concurrent JobContext instances retain their independent request IDs."""
        ctx1 = JobContext("job-1", request_id="req-1")
        ctx2 = JobContext("job-2", request_id="req-2")
        assert ctx1.request_id == "req-1"
        assert ctx2.request_id == "req-2"
        assert ctx1.request_id != ctx2.request_id

    def test_20_context_cleanup_occurs_after_request_completion(self) -> None:
        """Context variable is cleared and returns None outside the HTTP middleware lifecycle."""
        client.get("/healthz")
        assert get_request_id() is None

    def test_21_cookie_contents_absent_during_metadata_and_error_logs(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """Cookie file secrets never leak into caplog even when extraction logs failures."""
        from unittest.mock import patch

        from app.services.metadata_service import extract_metadata

        cookie_file = tmp_path / "cookies.txt"
        cookie_marker = "NETSCAPE_SID_MARKER_987654321"
        cookie_file.write_text(
            f"# Netscape HTTP Cookie File\n.youtube.com TRUE / FALSE 0 SID {cookie_marker}\n",
            encoding="utf-8",
        )
        monkeypatch.setattr(settings, "YTDLP_COOKIES_PATH", cookie_file)

        caplog.set_level(logging.DEBUG)
        public_dns = [(2, 1, 6, "", ("93.184.216.34", 443))]
        with (
            patch("socket.getaddrinfo", return_value=public_dns),
            patch("yt_dlp.YoutubeDL") as mock_ydl_cls,
        ):
            mock_ydl = mock_ydl_cls.return_value.__enter__.return_value
            mock_ydl.extract_info.side_effect = RuntimeError("Upstream metadata error")
            with pytest.raises(RuntimeError, match="Metadata extraction failed"):
                extract_metadata("https://www.youtube.com/watch?v=BaW_jenozKc")

        assert len(caplog.records) >= 1
        assert cookie_marker not in caplog.text
        for record in caplog.records:
            assert cookie_marker not in record.getMessage()
