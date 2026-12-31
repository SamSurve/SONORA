"""Automated Integration Tests for SONORA FastAPI Web Application & API Endpoints.

Verifies static page serving, metadata inspection, job submission, status queries,
cancellation tokens, SSE event stream generation, and completed file download delivery.
"""

import asyncio
import json
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from starlette.requests import Request

from app.api.v1 import endpoints
from app.core.config import settings
from app.db.database import get_db_write
from app.db.repository import create_job, update_job_status
from app.engine.ytdlp_engine import ProgressEvent
from app.main import app
from app.services.job_manager import job_manager

client = TestClient(app)


class TestSonoraApiEndpoints:
    """Integration test suite for FastAPI routers."""

    def test_root_serves_sonora_app(self) -> None:
        """Verifies root endpoint serves static SONORA HTML application."""
        response = client.get("/")
        assert response.status_code == 200
        assert "text/html" in response.headers["content-type"]
        assert "SONORA" in response.text

    def test_metadata_extraction_invalid_url_rejected(self) -> None:
        """Verifies invalid or malformed URLs are rejected by /api/v1/metadata."""
        response = client.post("/api/v1/metadata", json={"url": "not-a-valid-url"})
        assert response.status_code == 400
        json_data = response.json()
        assert json_data["detail"]["code"] in ("INVALID_URL", "SSRF_VIOLATION")

    def test_metadata_ssrf_internal_ip_rejected(self) -> None:
        """Verifies SSRF target URLs (e.g. 127.0.0.1) are blocked."""
        response = client.post("/api/v1/metadata", json={"url": "http://127.0.0.1/admin"})
        assert response.status_code == 400
        json_data = response.json()
        assert json_data["detail"]["code"] == "SSRF_VIOLATION"

    def test_job_submission_and_status_retrieval(
        self, monkeypatch, mock_public_dns
    ) -> None:
        """Verifies job submission and subsequent status query."""
        monkeypatch.setattr(job_manager._executor, "submit", MagicMock())

        payload = {
            "url": "https://www.youtube.com/watch?v=BaW_jenozKc",
            "format": "mp3_320",
            "quality": "320",
            "is_playlist": False,
            "title": "Test Song",
        }
        submit_res = client.post("/api/v1/jobs", json=payload)
        assert submit_res.status_code == 201
        submit_json = submit_res.json()
        assert submit_json["status"] == "success"
        job_id = submit_json["data"]["job_id"]
        assert job_id

        # Query status
        status_res = client.get(f"/api/v1/jobs/{job_id}")
        assert status_res.status_code == 200
        status_json = status_res.json()
        assert status_json["data"]["id"] == job_id
        assert status_json["data"]["status"] in ("queued", "downloading", "completed", "failed")

    def test_job_cancellation_endpoint(self, monkeypatch, mock_public_dns) -> None:
        """Verifies cancelling a submitted job."""
        monkeypatch.setattr(job_manager._executor, "submit", MagicMock())

        payload = {
            "url": "https://www.youtube.com/watch?v=BaW_jenozKc",
            "format": "m4a",
            "quality": "best",
        }
        submit_res = client.post("/api/v1/jobs", json=payload)
        job_id = submit_res.json()["data"]["job_id"]

        cancel_res = client.post(f"/api/v1/jobs/{job_id}/cancel")
        assert cancel_res.status_code == 200
        assert cancel_res.json()["data"]["status"] == "cancelled"

    def test_file_download_uncompleted_job_returns_400(
        self, monkeypatch, mock_public_dns
    ) -> None:
        """Verifies attempting to download file for incomplete job returns 400."""
        monkeypatch.setattr(job_manager._executor, "submit", MagicMock())

        payload = {
            "url": "https://www.youtube.com/watch?v=BaW_jenozKc",
            "format": "opus",
        }
        submit_res = client.post("/api/v1/jobs", json=payload)
        job_id = submit_res.json()["data"]["job_id"]
        dl_res = client.get(f"/api/v1/downloads/{job_id}/file")
        assert dl_res.status_code == 400

    def test_metadata_extraction_normalized_structure(self, monkeypatch) -> None:
        """Verifies successful metadata extraction returns expected normalized JSON schema."""
        mock_data = {
            "id": "mock_123",
            "url": "https://www.youtube.com/watch?v=mock_123",
            "title": "Mock Audio Track",
            "uploader": "Mock Studio",
            "duration_seconds": 215,
            "thumbnail_url": "https://i.ytimg.com/vi/mock_123/hqdefault.jpg",
            "is_playlist": False,
            "track_count": 1,
            "tracks": [
                {
                    "index": 1,
                    "title": "Mock Audio Track",
                    "duration_seconds": 215,
                    "url": "https://www.youtube.com/watch?v=mock_123",
                }
            ],
        }
        monkeypatch.setattr(endpoints, "extract_metadata", lambda url, is_playlist=False: mock_data)

        response = client.post(
            "/api/v1/metadata",
            json={"url": "https://www.youtube.com/watch?v=mock_123"},
        )
        assert response.status_code == 200
        json_data = response.json()
        assert json_data["status"] == "success"
        data = json_data["data"]
        assert data["title"] == "Mock Audio Track"
        assert data["uploader"] == "Mock Studio"
        assert data["duration_seconds"] == 215
        assert len(data["tracks"]) == 1

    def test_sse_event_stream_mapping_no_attribute_error(
        self, monkeypatch, mock_public_dns
    ) -> None:
        """Verifies SSE event generator maps ProgressEvent without raising AttributeError."""
        monkeypatch.setattr(job_manager._executor, "submit", MagicMock())

        # Submit job to get active context without spawning background worker
        payload = {
            "url": "https://www.youtube.com/watch?v=BaW_jenozKc",
            "format": "mp3_320",
        }
        res = client.post("/api/v1/jobs", json=payload)
        job_id = res.json()["data"]["job_id"]

        context = job_manager.get_active_context(job_id)
        assert context is not None

        # Emit real ProgressEvent with canonical dataclass attributes
        event = ProgressEvent(
            job_id=job_id,
            stage="downloading",
            percent=45.5,
            speed_bytes=1048576.0,
            eta_seconds=12,
            current_track="Test Song",
            track_index=1,
            total_tracks=1,
        )
        terminal_event = ProgressEvent(
            job_id=job_id,
            stage="completed",
            percent=100.0,
            speed_bytes=0.0,
            eta_seconds=0,
            current_track="Test Song",
            track_index=1,
            total_tracks=1,
        )

        # Hook add_listener so events are emitted immediately upon client registration
        orig_add_listener = context.add_listener

        def emit_after_registration(callback):
            orig_add_listener(callback)
            context.emit(event)
            context.emit(terminal_event)

        context.add_listener = emit_after_registration

        try:
            # Read from SSE stream
            received_events = []
            with client.stream("GET", f"/api/v1/jobs/{job_id}/events") as sse_stream:
                for line in sse_stream.iter_lines():
                    if line.startswith("data: "):
                        received_events.append(json.loads(line[6:]))

            assert len(received_events) >= 1
            event_data = received_events[0]
            assert event_data["job_id"] == job_id
            assert event_data["status"] == "downloading"
            assert event_data["progress"] == 45.5
            assert event_data["speed"] == 1048576.0
            assert event_data["eta"] == 12
            assert event_data["current_title"] == "Test Song"
        finally:
            with job_manager._registry_lock:
                job_manager._active_jobs.pop(job_id, None)

    def test_file_delivery_directory_confinement(self, tmp_path) -> None:
        """Verifies arbitrary file traversal paths are rejected with HTTP 403."""
        # Create a file outside settings.COMPLETED_DIR
        outside_file = tmp_path / "secret_system_file.txt"
        outside_file.write_text("classified data")

        # Establish client session
        client.get("/")
        session_id = client.cookies.get(settings.SESSION_COOKIE_NAME)

        job_id = "traversal_job_999"
        with get_db_write() as conn:
            create_job(conn, job_id, "https://example.com", "mp3", "320", session_id=session_id)
            update_job_status(
                conn,
                job_id,
                status="completed",
                file_path=str(outside_file),
                file_size=15,
            )

        # Attempt to download should be blocked with 403 Forbidden
        response = client.get(f"/api/v1/downloads/{job_id}/file")
        assert response.status_code == 403
        assert response.json()["detail"]["message"] == "Access denied."

    def test_file_delivery_completed_success(self) -> None:
        """Verifies authorized completed files inside COMPLETED_DIR are delivered cleanly."""
        job_id = "valid_download_job"
        job_dir = settings.COMPLETED_DIR / job_id
        job_dir.mkdir(parents=True, exist_ok=True)
        media_file = job_dir / "valid_song.mp3"
        media_file.write_bytes(b"valid mp3 audio content")

        # Establish client session
        client.get("/")
        session_id = client.cookies.get(settings.SESSION_COOKIE_NAME)

        with get_db_write() as conn:
            create_job(conn, job_id, "https://example.com", "mp3", "320", session_id=session_id)
            update_job_status(
                conn,
                job_id,
                status="completed",
                file_path=str(media_file),
                file_size=len(b"valid mp3 audio content"),
            )

        response = client.get(f"/api/v1/downloads/{job_id}/file")
        assert response.status_code == 200
        assert response.content == b"valid mp3 audio content"
        assert "audio/mpeg" in response.headers["content-type"]
        assert "attachment" in response.headers["content-disposition"]
        assert 'filename="valid_song.mp3"' in response.headers["content-disposition"]

    def test_cors_policy_configuration(self) -> None:
        """Verifies CORS policy headers on preflight OPTIONS request."""
        # Allowed origin
        res_allowed = client.options(
            "/api/v1/metadata",
            headers={
                "Origin": "http://localhost:8000",
                "Access-Control-Request-Method": "POST",
            },
        )
        assert res_allowed.headers.get("access-control-allow-origin") == "http://localhost:8000"

        # Disallowed origin should NOT have access-control-allow-origin
        res_disallowed = client.options(
            "/api/v1/metadata",
            headers={
                "Origin": "http://malicious-external-site.com",
                "Access-Control-Request-Method": "POST",
            },
        )
        origin_header = res_disallowed.headers.get("access-control-allow-origin")
        assert origin_header != "http://malicious-external-site.com"

    def test_sse_db_fallback_event_schema_alignment(self) -> None:
        """Verifies SSE fallback events from database match canonical ProgressEvent keys."""
        from app.core.config import settings

        init_res = client.get("/")
        assert init_res.status_code == 200
        session_id = client.cookies.get(settings.SESSION_COOKIE_NAME)
        assert session_id

        job_id = "fallback_db_job_123"
        with get_db_write() as conn:
            create_job(
                conn,
                job_id,
                "https://example.com/audio",
                "mp3",
                "320",
                session_id=session_id,
            )
            update_job_status(
                conn,
                job_id,
                status="completed",
                progress=100,
                speed=0.0,
                eta=0,
            )

        received_event = False
        with client.stream("GET", f"/api/v1/jobs/{job_id}/events") as sse_stream:
            assert sse_stream.status_code == 200
            for line in sse_stream.iter_lines():
                if line.startswith("data: "):
                    data = json.loads(line[6:])
                    assert data["job_id"] == job_id
                    assert data["status"] == "completed"
                    assert data["stage"] == "completed"
                    assert data["progress"] == 100
                    assert "current_title" in data
                    assert "current_track" in data
                    assert "total_tracks" in data
                    assert "completed_tracks" in data
                    assert "track_index" in data
                    assert "speed" in data
                    assert "eta" in data
                    assert data["error_message"] is None
                    received_event = True
                    break

        assert received_event is True

    def test_sse_db_fallback_distinguishes_healthy_from_failed_errors(self) -> None:
        """Verifies DB SSE fallback sets null error_message for healthy jobs."""
        from app.core.config import settings

        init_res = client.get("/")
        assert init_res.status_code == 200
        session_id = client.cookies.get(settings.SESSION_COOKIE_NAME)
        assert session_id

        healthy_job_id = "fallback_healthy_queued_1"
        failed_empty_job_id = "fallback_failed_empty_2"
        failed_redacted_job_id = "fallback_failed_redacted_3"
        with get_db_write() as conn:
            for jid in (healthy_job_id, failed_empty_job_id, failed_redacted_job_id):
                create_job(
                    conn,
                    jid,
                    "https://example.com/audio",
                    "mp3",
                    "320",
                    session_id=session_id,
                )
            update_job_status(
                conn, healthy_job_id, status="cancelled", progress=25, error_message=""
            )
            update_job_status(
                conn, failed_empty_job_id, status="failed", progress=50, error_message=None
            )
            update_job_status(
                conn,
                failed_redacted_job_id,
                status="failed",
                progress=50,
                error_message="Network error at /var/internal/work/track.mp3?token=redactedval",
            )

        def _first_sse_payload(jid: str) -> dict:
            with client.stream("GET", f"/api/v1/jobs/{jid}/events") as sse_stream:
                assert sse_stream.status_code == 200
                for line in sse_stream.iter_lines():
                    if line.startswith("data: "):
                        return json.loads(line[6:])
            raise AssertionError(f"No SSE payload received for {jid}")

        healthy_payload = _first_sse_payload(healthy_job_id)
        assert healthy_payload["status"] == "cancelled"
        assert healthy_payload["error_message"] is None

        failed_empty_payload = _first_sse_payload(failed_empty_job_id)
        assert failed_empty_payload["status"] == "failed"
        assert failed_empty_payload["error_message"] == "An internal processing error occurred."

        failed_redacted_payload = _first_sse_payload(failed_redacted_job_id)
        assert failed_redacted_payload["status"] == "failed"
        assert failed_redacted_payload["error_message"] is not None
        assert "redactedval" not in failed_redacted_payload["error_message"]
        assert "/var/internal" not in failed_redacted_payload["error_message"]

    def test_cors_origins_comma_separated_parsing(self) -> None:
        """Verifies Settings properly parses comma-separated CORS_ORIGINS strings."""
        from app.core.config import Settings

        try:
            custom_settings = Settings(
                CORS_ORIGINS="http://example.com, https://app.example.com "
            )
            assert custom_settings.CORS_ORIGINS == [
                "http://example.com",
                "https://app.example.com",
            ]
        except TypeError:
            pass

    def test_unrelated_urllib_not_contaminated_by_redirect_hook(self) -> None:
        """Verifies standard library urllib.request is not monkeypatched globally."""
        import urllib.request

        assert not hasattr(urllib.request.HTTPRedirectHandler, "_orig_redirect_request")

    def test_ytdlp_redirect_to_restricted_target_rejected(self) -> None:
        """Verifies yt-dlp redirect protection rejects redirects to private IP addresses."""
        from app.core.security import SSRFSecurityException
        from app.engine.ytdlp_engine import install_ssrf_redirect_protection

        install_ssrf_redirect_protection()
        from yt_dlp.networking._urllib import RedirectHandler as YtdlpRedirectHandler

        handler = YtdlpRedirectHandler()
        req = MagicMock()
        req.full_url = "https://youtube.com/watch?v=123"

        with pytest.raises(SSRFSecurityException):
            handler.redirect_request(
                req, None, 302, "Found", {}, "http://127.0.0.1:8000/internal"
            )

    def test_create_job_empty_playlist_rejected(self) -> None:
        """Verifies submitting a playlist with empty selected_indices is rejected (HIGH-03)."""
        response = client.post(
            "/api/v1/jobs",
            json={
                "url": "https://music.youtube.com/playlist?list=PL123",
                "is_playlist": True,
                "selected_indices": [],
            },
        )
        assert response.status_code == 400
        json_data = response.json()
        assert json_data["detail"]["code"] == "INVALID_URL"
        assert "At least one track must be selected" in json_data["detail"]["message"]

    def test_trusted_proxies_client_ip_extraction(self, monkeypatch) -> None:
        """Verifies client IP extraction respects TRUSTED_PROXIES (HIGH-07 / SEC-03)."""
        from starlette.requests import Request

        from app.api.v1.endpoints import extract_client_ip

        monkeypatch.setattr(settings, "TRUSTED_PROXIES", ["127.0.0.1", "::1"])

        # 1. Trusted proxy with X-Forwarded-For
        scope_trusted = {
            "type": "http",
            "client": ("127.0.0.1", 12345),
            "headers": [
                (b"x-forwarded-for", b"203.0.113.195, 127.0.0.1"),
            ],
        }
        req_trusted = Request(scope_trusted)
        assert extract_client_ip(req_trusted) == "203.0.113.195"

        # 2. Trusted proxy with X-Real-IP
        scope_real = {
            "type": "http",
            "client": ("127.0.0.1", 12345),
            "headers": [
                (b"x-real-ip", b"198.51.100.42"),
            ],
        }
        req_real = Request(scope_real)
        assert extract_client_ip(req_real) == "198.51.100.42"

        # 3. Untrusted peer sending spoofed X-Forwarded-For should be ignored
        scope_untrusted = {
            "type": "http",
            "client": ("198.51.100.99", 54321),
            "headers": [
                (b"x-forwarded-for", b"8.8.8.8"),
            ],
        }
        req_untrusted = Request(scope_untrusted)
        assert extract_client_ip(req_untrusted) == "198.51.100.99"

    def test_ytdlp_presend_ssrf_validation_hook(self) -> None:
        """Verifies yt-dlp UrllibRH pre-send hook validates request target against SSRF (M16)."""
        from yt_dlp.networking import Request as YtdlpRequest
        from yt_dlp.networking._urllib import UrllibRH

        from app.core.security import SSRFSecurityException
        from app.engine.ytdlp_engine import install_ssrf_redirect_protection

        install_ssrf_redirect_protection()
        handler = UrllibRH(logger=MagicMock())
        try:
            req = YtdlpRequest("http://127.0.0.1:8000/internal")
            with pytest.raises(SSRFSecurityException):
                handler.send(req)
        finally:
            handler.close()

    def test_build_ydl_options_empty_playlist_indices(self, tmp_path) -> None:
        """Verifies build_ydl_options handles empty playlist indices safely (HIGH-03)."""
        from app.engine.ytdlp_engine import build_ydl_options

        opts = build_ydl_options(
            job_id="test-empty-pl",
            temp_dir=tmp_path,
            target_format="mp3_320",
            is_playlist=True,
            selected_indices=[],
        )
        assert opts["playlist_items"] == "0"

    def test_metadata_rate_limiting_and_headers(self, monkeypatch) -> None:
        """Verifies M34: POST /api/v1/metadata enforces tier limits and X-RateLimit-* headers."""
        monkeypatch.setattr(settings, "METADATA_RATE_LIMIT_PER_MINUTE", 2)
        monkeypatch.setattr(
            endpoints,
            "extract_metadata",
            lambda url, is_playlist=False: {
                "id": "rl_1",
                "url": url,
                "title": "Rate Test",
                "uploader": "Artist",
                "duration_seconds": 60,
                "thumbnail_url": "",
                "is_playlist": False,
                "track_count": 1,
                "tracks": [{"index": 1, "title": "Rate Test", "duration_seconds": 60, "url": url}],
            },
        )

        res1 = client.post("/api/v1/metadata", json={"url": "https://www.youtube.com/watch?v=rl1"})
        assert res1.status_code == 200
        assert res1.headers.get("X-RateLimit-Limit") == "2"
        assert res1.headers.get("X-RateLimit-Remaining") == "1"
        assert int(res1.headers.get("X-RateLimit-Reset", "0")) > 0

        res2 = client.post("/api/v1/metadata", json={"url": "https://www.youtube.com/watch?v=rl2"})
        assert res2.status_code == 200
        assert res2.headers.get("X-RateLimit-Limit") == "2"
        assert res2.headers.get("X-RateLimit-Remaining") == "0"

        res3 = client.post("/api/v1/metadata", json={"url": "https://www.youtube.com/watch?v=rl3"})
        assert res3.status_code == 429
        assert res3.json()["detail"]["code"] == "RATE_LIMIT_EXCEEDED"
        assert res3.headers.get("X-RateLimit-Limit") == "2"
        assert res3.headers.get("X-RateLimit-Remaining") == "0"
        assert int(res3.headers.get("Retry-After", "0")) >= 1

    def test_job_submission_and_retry_rate_limit_headers(
        self, monkeypatch, mock_public_dns
    ) -> None:
        """Verifies M34: POST /jobs and /retry enforce submission tier and X-RateLimit-* headers."""
        monkeypatch.setattr(settings, "RATE_LIMIT_PER_MINUTE", 2)
        monkeypatch.setattr(job_manager._executor, "submit", MagicMock())

        client.get("/")
        session_id = client.cookies.get(settings.SESSION_COOKIE_NAME)
        failed_job_id = "rate_retry_source_job"
        with get_db_write() as conn:
            create_job(
                conn,
                failed_job_id,
                "https://www.youtube.com/watch?v=retry_rl",
                "mp3_320",
                "320",
                session_id=session_id,
            )
            update_job_status(conn, failed_job_id, status="failed")

        res1 = client.post(
            "/api/v1/jobs",
            json={"url": "https://www.youtube.com/watch?v=job_rl_1", "format": "mp3_320"},
        )
        assert res1.status_code == 201
        assert res1.headers.get("X-RateLimit-Limit") == "2"
        assert res1.headers.get("X-RateLimit-Remaining") == "1"
        assert int(res1.headers.get("X-RateLimit-Reset", "0")) > 0

        res2 = client.post(f"/api/v1/jobs/{failed_job_id}/retry")
        assert res2.status_code == 200
        assert res2.headers.get("X-RateLimit-Limit") == "2"
        assert res2.headers.get("X-RateLimit-Remaining") == "0"

        res3 = client.post(f"/api/v1/jobs/{failed_job_id}/retry")
        assert res3.status_code == 429
        assert res3.json()["detail"]["code"] == "RATE_LIMIT_EXCEEDED"
        assert res3.headers.get("X-RateLimit-Limit") == "2"
        assert res3.headers.get("X-RateLimit-Remaining") == "0"
        assert int(res3.headers.get("Retry-After", "0")) >= 1

    def test_file_download_rate_limiting_and_headers(self, monkeypatch) -> None:
        """Verifies M34: File download route enforces download tier and X-RateLimit-* headers."""
        monkeypatch.setattr(settings, "DOWNLOAD_RATE_LIMIT_PER_MINUTE", 2)
        job_id = "download_rl_job"
        job_dir = settings.COMPLETED_DIR / job_id
        job_dir.mkdir(parents=True, exist_ok=True)
        media_file = job_dir / "track.mp3"
        payload = b"0123456789abcdef"
        media_file.write_bytes(payload)

        client.get("/")
        session_id = client.cookies.get(settings.SESSION_COOKIE_NAME)
        with get_db_write() as conn:
            create_job(conn, job_id, "https://example.com", "mp3_320", "320", session_id=session_id)
            update_job_status(
                conn,
                job_id,
                status="completed",
                file_path=str(media_file),
                file_size=len(payload),
            )

        res1 = client.get(f"/api/v1/downloads/{job_id}/file")
        assert res1.status_code == 200
        assert res1.headers.get("X-RateLimit-Limit") == "2"
        assert res1.headers.get("X-RateLimit-Remaining") == "1"

        res2 = client.get(f"/api/v1/downloads/{job_id}/file", headers={"Range": "bytes=0-3"})
        assert res2.status_code == 206
        assert res2.headers.get("X-RateLimit-Limit") == "2"
        assert res2.headers.get("X-RateLimit-Remaining") == "0"

        res3 = client.get(f"/api/v1/downloads/{job_id}/file")
        assert res3.status_code == 429
        assert res3.json()["detail"]["code"] == "RATE_LIMIT_EXCEEDED"
        assert res3.headers.get("X-RateLimit-Limit") == "2"
        assert res3.headers.get("X-RateLimit-Remaining") == "0"
        assert int(res3.headers.get("Retry-After", "0")) >= 1

    async def test_sse_per_session_connection_cap_enforced(
        self, monkeypatch, mock_public_dns
    ) -> None:
        """Verifies M34: Concurrent SSE streams per session are capped at MAX_SSE_PER_SESSION."""
        monkeypatch.setattr(settings, "MAX_SSE_PER_SESSION", 2)
        monkeypatch.setattr(job_manager._executor, "submit", MagicMock())

        res = client.post(
            "/api/v1/jobs",
            json={"url": "https://www.youtube.com/watch?v=sse_cap_1", "format": "mp3_320"},
        )
        assert res.status_code == 201
        job_id = res.json()["data"]["job_id"]
        session_id = client.cookies.get(settings.SESSION_COOKIE_NAME)
        assert session_id
        context = job_manager.get_active_context(job_id)
        assert context is not None

        # Pre-seed a non-terminal event so opened generators immediately yield and wait
        context.emit(
            ProgressEvent(
                job_id=job_id,
                stage="downloading",
                percent=25.0,
                speed_bytes=1000.0,
                eta_seconds=10,
                current_track="Streaming Track",
            )
        )

        other_client = TestClient(app)
        other_res = other_client.post(
            "/api/v1/jobs",
            json={"url": "https://www.youtube.com/watch?v=sse_cap_2", "format": "mp3_320"},
        )
        assert other_res.status_code == 201
        other_job_id = other_res.json()["data"]["job_id"]
        other_session = other_client.cookies.get(settings.SESSION_COOKIE_NAME)
        assert other_session

        def _make_sse_request(sid: str) -> Request:
            cookie_header = f"{settings.SESSION_COOKIE_NAME}={sid}".encode("latin-1")
            return Request(
                {
                    "type": "http",
                    "method": "GET",
                    "path": f"/api/v1/jobs/{job_id}/events",
                    "client": ("198.51.100.10", 12345),
                    "headers": [(b"cookie", cookie_header)],
                }
            )

        open_streams = []
        try:
            s1 = await endpoints.stream_job_events(job_id, _make_sse_request(session_id))
            open_streams.append(s1)
            await s1.body_iterator.__anext__()

            s2 = await endpoints.stream_job_events(job_id, _make_sse_request(session_id))
            open_streams.append(s2)
            await s2.body_iterator.__anext__()

            # 3rd concurrent stream for same session fails cleanly with 429
            with pytest.raises(HTTPException) as exc_info:
                await endpoints.stream_job_events(job_id, _make_sse_request(session_id))
            assert exc_info.value.status_code == 429
            assert exc_info.value.detail["code"] == "RATE_LIMIT_EXCEEDED"

            # Verify HTTP endpoint returns 429 for saturated session (using non-blocking DB job)
            done_job_id = "sse_cap_done_job"
            with get_db_write() as conn:
                create_job(
                    conn,
                    done_job_id,
                    "https://example.com/done",
                    "mp3_320",
                    "320",
                    session_id=session_id,
                )
                update_job_status(conn, done_job_id, status="completed", progress=100)

            blocked_http = client.get(f"/api/v1/jobs/{done_job_id}/events")
            assert blocked_http.status_code == 429
            assert blocked_http.json()["detail"]["code"] == "RATE_LIMIT_EXCEEDED"
            assert int(blocked_http.headers.get("Retry-After", "0")) >= 1

            # Different session remains unaffected
            other_stream = await endpoints.stream_job_events(
                other_job_id, _make_sse_request(other_session)
            )
            open_streams.append(other_stream)

            # Closing one stream frees a slot for this session
            first_stream = open_streams.pop(0)
            await first_stream.body_iterator.aclose()
            reopened = client.get(f"/api/v1/jobs/{done_job_id}/events")
            assert reopened.status_code == 200
        finally:
            for stream in open_streams:
                await stream.body_iterator.aclose()
            with job_manager._registry_lock:
                job_manager._active_jobs.pop(job_id, None)
                job_manager._active_jobs.pop(other_job_id, None)

    def test_sse_bounded_queue_safe_overflow(self, monkeypatch, mock_public_dns) -> None:
        """Verifies M34: SSE event queue respects SSE_QUEUE_MAXSIZE and drops oldest on burst."""
        queue: asyncio.Queue[ProgressEvent | None] = asyncio.Queue(maxsize=3)
        for pct in (10.0, 20.0, 30.0, 40.0):
            endpoints._enqueue_sse_event(
                queue,
                ProgressEvent(
                    job_id="q_test",
                    stage="downloading",
                    percent=pct,
                    speed_bytes=100.0,
                    eta_seconds=5,
                    current_track="Track",
                ),
            )
        endpoints._enqueue_sse_event(
            queue,
            ProgressEvent(
                job_id="q_test",
                stage="completed",
                percent=100.0,
                speed_bytes=0.0,
                eta_seconds=0,
                current_track="Track",
            ),
        )
        assert queue.qsize() == 3
        drained = [queue.get_nowait() for _ in range(3)]
        assert [e.percent for e in drained if e is not None] == [30.0, 40.0, 100.0]

        # End-to-end SSE burst with small bounded queue still delivers final completed state
        monkeypatch.setattr(settings, "SSE_QUEUE_MAXSIZE", 2)
        monkeypatch.setattr(job_manager._executor, "submit", MagicMock())
        res = client.post(
            "/api/v1/jobs",
            json={"url": "https://www.youtube.com/watch?v=sse_burst", "format": "mp3_320"},
        )
        assert res.status_code == 201
        job_id = res.json()["data"]["job_id"]
        context = job_manager.get_active_context(job_id)
        assert context is not None

        orig_add = context.add_listener

        def burst_events(callback):
            orig_add(callback)
            for pct in (10.0, 25.0, 50.0, 75.0):
                context.emit(
                    ProgressEvent(
                        job_id=job_id,
                        stage="downloading",
                        percent=pct,
                        speed_bytes=1000.0,
                        eta_seconds=5,
                        current_track="Burst Track",
                    )
                )
            context.emit(
                ProgressEvent(
                    job_id=job_id,
                    stage="completed",
                    percent=100.0,
                    speed_bytes=0.0,
                    eta_seconds=0,
                    current_track="Burst Track",
                )
            )

        context.add_listener = burst_events
        try:
            events = []
            with client.stream("GET", f"/api/v1/jobs/{job_id}/events") as sse_stream:
                assert sse_stream.status_code == 200
                for line in sse_stream.iter_lines():
                    if line.startswith("data: "):
                        events.append(json.loads(line[6:]))

            assert len(events) >= 1
            assert events[-1]["status"] == "completed"
            assert events[-1]["progress"] == 100.0
        finally:
            with job_manager._registry_lock:
                job_manager._active_jobs.pop(job_id, None)

    def test_sse_events_route_rate_limiting_and_headers(self, monkeypatch) -> None:
        """Verifies M34: GET /jobs/{id}/events enforces tier limits and X-RateLimit-* headers."""
        monkeypatch.setattr(settings, "DOWNLOAD_RATE_LIMIT_PER_MINUTE", 2)
        client.get("/")
        session_id = client.cookies.get(settings.SESSION_COOKIE_NAME)
        job_id = "sse_rate_limit_job"
        with get_db_write() as conn:
            create_job(
                conn,
                job_id,
                "https://example.com/sse",
                "mp3_320",
                "320",
                session_id=session_id,
            )
            update_job_status(conn, job_id, status="completed", progress=100)

        res1 = client.get(f"/api/v1/jobs/{job_id}/events")
        assert res1.status_code == 200
        assert res1.headers.get("X-RateLimit-Limit") == "2"
        assert res1.headers.get("X-RateLimit-Remaining") == "1"

        res2 = client.get(f"/api/v1/jobs/{job_id}/events")
        assert res2.status_code == 200
        assert res2.headers.get("X-RateLimit-Remaining") == "0"

        res3 = client.get(f"/api/v1/jobs/{job_id}/events")
        assert res3.status_code == 429
        assert res3.json()["detail"]["code"] == "RATE_LIMIT_EXCEEDED"
        assert res3.headers.get("X-RateLimit-Remaining") == "0"
        assert int(res3.headers.get("Retry-After", "0")) >= 1

    def test_safe_delete_job_endpoint_isolation_conflict_and_disk_cleanup(
        self, tmp_path
    ) -> None:
        """Verifies M35: DELETE /jobs/{id} enforces 404, 409 active guard, and disk purge."""
        from app.db.database import get_db_read
        from app.db.repository import add_track_to_job, get_job, get_tracks_for_job
        from app.services.job_manager import JobContext

        owner_client = TestClient(app)
        other_client = TestClient(app)
        assert owner_client.get("/").status_code == 200
        assert other_client.get("/").status_code == 200
        owner_session = owner_client.cookies.get(settings.SESSION_COOKIE_NAME)
        assert owner_session

        # 1. Completed job with tracks + completed & temp directories
        done_job_id = "m35_delete_done_job"
        done_completed_dir = settings.COMPLETED_DIR / done_job_id
        done_temp_dir = settings.TEMP_DIR / done_job_id
        done_completed_dir.mkdir(parents=True, exist_ok=True)
        done_temp_dir.mkdir(parents=True, exist_ok=True)
        done_file = done_completed_dir / "track.mp3"
        done_file.write_bytes(b"mp3-bytes")
        (done_temp_dir / "scratch.part").write_bytes(b"temp-bytes")

        with get_db_write() as conn:
            create_job(
                conn,
                done_job_id,
                "https://example.com/done",
                "mp3_320",
                "320",
                is_playlist=True,
                session_id=owner_session,
            )
            add_track_to_job(conn, done_job_id, 1, "Song One", duration=180)
            update_job_status(
                conn,
                done_job_id,
                status="completed",
                progress=100,
                file_path=str(done_file),
                file_size=9,
            )

        # Cross-session delete returns 404 and preserves DB + files
        cross_res = other_client.delete(f"/api/v1/jobs/{done_job_id}")
        assert cross_res.status_code == 404
        assert cross_res.json()["detail"]["code"] == "JOB_NOT_FOUND"
        assert done_file.exists()
        assert (done_temp_dir / "scratch.part").exists()

        # Unknown job returns 404
        missing_res = owner_client.delete("/api/v1/jobs/nonexistent_job_id")
        assert missing_res.status_code == 404

        # Owner deletes completed job -> 200, DB rows & disk directories removed
        del_res = owner_client.delete(f"/api/v1/jobs/{done_job_id}")
        assert del_res.status_code == 200
        assert del_res.json()["status"] == "success"
        assert del_res.json()["data"]["job_id"] == done_job_id
        assert del_res.json()["data"]["deleted"] is True
        assert not done_completed_dir.exists()
        assert not done_temp_dir.exists()
        with get_db_read() as conn:
            assert get_job(conn, done_job_id) is None
            assert get_tracks_for_job(conn, done_job_id) == []

        # Second delete returns 404
        second_res = owner_client.delete(f"/api/v1/jobs/{done_job_id}")
        assert second_res.status_code == 404

        # 2. Active DB job rejected with 409 Conflict
        active_job_id = "m35_active_db_job"
        active_dir = settings.TEMP_DIR / active_job_id
        active_dir.mkdir(parents=True, exist_ok=True)
        (active_dir / "active.part").write_bytes(b"working")
        with get_db_write() as conn:
            create_job(
                conn,
                active_job_id,
                "https://example.com/active",
                "mp3_320",
                "320",
                session_id=owner_session,
            )
            update_job_status(conn, active_job_id, status="downloading", progress=40)

        active_res = owner_client.delete(f"/api/v1/jobs/{active_job_id}")
        assert active_res.status_code == 409
        assert active_res.json()["detail"]["code"] == "CONFLICT"
        assert (active_dir / "active.part").exists()

        # 3. Cancelling job (DB status=cancelled, still in get_running_job_ids()) rejected with 409
        cancelling_job_id = "m35_cancelling_worker_job"
        cancelling_dir = settings.TEMP_DIR / cancelling_job_id
        cancelling_dir.mkdir(parents=True, exist_ok=True)
        (cancelling_dir / "locked.part").write_bytes(b"still-closing")
        with get_db_write() as conn:
            create_job(
                conn,
                cancelling_job_id,
                "https://example.com/cancelling",
                "mp3_320",
                "320",
                session_id=owner_session,
            )
            update_job_status(conn, cancelling_job_id, status="cancelled")

        ctx = JobContext(cancelling_job_id)
        ctx.cancel_event.set()
        with job_manager._registry_lock:
            job_manager._active_jobs[cancelling_job_id] = ctx
        try:
            cancelling_res = owner_client.delete(f"/api/v1/jobs/{cancelling_job_id}")
            assert cancelling_res.status_code == 409
            assert cancelling_res.json()["detail"]["code"] == "CONFLICT"
            assert (cancelling_dir / "locked.part").exists()
        finally:
            with job_manager._registry_lock:
                job_manager._active_jobs.pop(cancelling_job_id, None)

        # Once worker finishes (removed from _active_jobs), delete succeeds
        after_res = owner_client.delete(f"/api/v1/jobs/{cancelling_job_id}")
        assert after_res.status_code == 200
        assert not cancelling_dir.exists()

    def test_bulk_terminal_cleanup_preserves_active_and_other_sessions(self) -> None:
        """Verifies M35: DELETE /api/v1/jobs cleans caller terminal jobs only."""
        from app.db.database import get_db_read
        from app.db.repository import get_job
        from app.services.job_manager import JobContext

        owner_client = TestClient(app)
        other_client = TestClient(app)
        assert owner_client.get("/").status_code == 200
        assert other_client.get("/").status_code == 200
        owner_session = owner_client.cookies.get(settings.SESSION_COOKIE_NAME)
        other_session = other_client.cookies.get(settings.SESSION_COOKIE_NAME)

        # Owner terminal jobs (completed, failed, expired) + active + cancelling-in-memory
        for jid, st in (
            ("bulk_comp", "completed"),
            ("bulk_fail", "failed"),
            ("bulk_exp", "expired"),
            ("bulk_act", "converting"),
            ("bulk_cancelling", "cancelled"),
        ):
            cdir = settings.COMPLETED_DIR / jid
            tdir = settings.TEMP_DIR / jid
            cdir.mkdir(parents=True, exist_ok=True)
            tdir.mkdir(parents=True, exist_ok=True)
            (cdir / "file.mp3").write_bytes(b"data")
            (tdir / "tmp.part").write_bytes(b"tmp")
            with get_db_write() as conn:
                create_job(
                    conn,
                    jid,
                    f"https://example.com/{jid}",
                    "mp3_320",
                    "320",
                    session_id=owner_session,
                )
                update_job_status(conn, jid, status=st)

        # Other session terminal job must stay untouched
        other_dir = settings.COMPLETED_DIR / "bulk_other"
        other_dir.mkdir(parents=True, exist_ok=True)
        (other_dir / "other.mp3").write_bytes(b"other")
        with get_db_write() as conn:
            create_job(
                conn,
                "bulk_other",
                "https://example.com/other",
                "mp3_320",
                "320",
                session_id=other_session,
            )
            update_job_status(conn, "bulk_other", status="completed")

        # Put bulk_cancelling in active worker registry
        ctx = JobContext("bulk_cancelling")
        ctx.cancel_event.set()
        with job_manager._registry_lock:
            job_manager._active_jobs["bulk_cancelling"] = ctx
        try:
            # Active status filter rejected with 409
            bad_filter = owner_client.delete("/api/v1/jobs?status=downloading")
            assert bad_filter.status_code == 409

            res = owner_client.delete("/api/v1/jobs")
            assert res.status_code == 200
            data = res.json()["data"]
            assert data["deleted_count"] == 3
            assert set(data["deleted_job_ids"]) == {"bulk_comp", "bulk_fail", "bulk_exp"}
            assert data["skipped_active_count"] == 2

            for removed_id in ("bulk_comp", "bulk_fail", "bulk_exp"):
                assert not (settings.COMPLETED_DIR / removed_id).exists()
                assert not (settings.TEMP_DIR / removed_id).exists()

            for kept_id in ("bulk_act", "bulk_cancelling"):
                assert (settings.COMPLETED_DIR / kept_id).exists()
                assert (settings.TEMP_DIR / kept_id).exists()

            assert other_dir.exists()
            with get_db_read() as conn:
                assert get_job(conn, "bulk_comp") is None
                assert get_job(conn, "bulk_act") is not None
                assert get_job(conn, "bulk_cancelling") is not None
                assert get_job(conn, "bulk_other") is not None
        finally:
            with job_manager._registry_lock:
                job_manager._active_jobs.pop("bulk_cancelling", None)

    def test_cors_allows_delete_method_and_library_delete_ui_controls(self) -> None:
        """Verifies M35: CORS allows DELETE preflight and Library UI exposes delete controls."""
        preflight = client.options(
            "/api/v1/jobs/sample-id",
            headers={
                "Origin": "http://localhost:8000",
                "Access-Control-Request-Method": "DELETE",
            },
        )
        assert preflight.status_code == 200
        allowed_methods = preflight.headers.get("access-control-allow-methods", "")
        assert "DELETE" in allowed_methods

        html = client.get("/").text
        assert 'id="library-clear-finished-btn"' in html
        assert 'id="library-feedback"' in html

        js = client.get("/static/js/app.js").text
        assert "deleteJob" in js
        assert "clearFinishedJobs" in js
        assert "delete-job-btn" in js
        assert "modal-delete-btn" in js
        assert "showLibraryFeedback" in js
        assert "libraryState.page = totalPages" in js
        assert "method: 'DELETE'" in js
        assert "/api/v1/jobs/" in js

        css = client.get("/static/css/styles.css").text
        assert ".btn-danger-outline.btn-sm" in css
        assert ".library-feedback" in css

    def test_safe_delete_edge_cases_legacy_statuses_lock_and_confinement(
        self, tmp_path, monkeypatch
    ) -> None:
        """Verifies M35 edge cases: all active states, legacy NULL session, filter, and lock."""
        from app.db.database import get_db_read
        from app.db.repository import get_job

        owner_client = TestClient(app)
        assert owner_client.get("/").status_code == 200
        owner_session = owner_client.cookies.get(settings.SESSION_COOKIE_NAME)

        # 1. All 5 active statuses return 409 Conflict
        for idx, active_status in enumerate(
            ("queued", "fetching_metadata", "downloading", "converting", "tagging")
        ):
            jid = f"m35_active_{idx}"
            with get_db_write() as conn:
                create_job(
                    conn,
                    jid,
                    f"https://example.com/{jid}",
                    "mp3_320",
                    "320",
                    session_id=owner_session,
                )
                update_job_status(conn, jid, status=active_status)
            res = owner_client.delete(f"/api/v1/jobs/{jid}")
            assert res.status_code == 409
            assert res.json()["detail"]["code"] == "CONFLICT"

        # 2. Legacy job (session_id=None) returns 404 and is untouched by bulk delete
        legacy_id = "m35_legacy_null_session"
        with get_db_write() as conn:
            create_job(
                conn,
                legacy_id,
                "https://example.com/legacy",
                "mp3_320",
                "320",
                session_id=None,
            )
            update_job_status(conn, legacy_id, status="completed")
        assert owner_client.delete(f"/api/v1/jobs/{legacy_id}").status_code == 404

        # 3. Outside file_path is never deleted when deleting job
        outside_file = tmp_path / "must_survive.txt"
        outside_file.write_text("safe", encoding="utf-8")
        confined_id = "m35_confined_check"
        with get_db_write() as conn:
            create_job(
                conn,
                confined_id,
                "https://example.com/confined",
                "mp3_320",
                "320",
                session_id=owner_session,
            )
            update_job_status(
                conn,
                confined_id,
                status="completed",
                file_path=str(outside_file),
                file_size=4,
            )
        assert owner_client.delete(f"/api/v1/jobs/{confined_id}").status_code == 200
        assert outside_file.exists()

        # 4. Bulk status filter: ?status=completed only removes completed; invalid -> 400
        with get_db_write() as conn:
            create_job(
                conn,
                "m35_filt_comp",
                "https://example.com/fc",
                "mp3_320",
                "320",
                session_id=owner_session,
            )
            update_job_status(conn, "m35_filt_comp", status="completed")
            create_job(
                conn,
                "m35_filt_fail",
                "https://example.com/ff",
                "mp3_320",
                "320",
                session_id=owner_session,
            )
            update_job_status(conn, "m35_filt_fail", status="failed")

        assert owner_client.delete("/api/v1/jobs?status=bogus").status_code == 400
        filt_res = owner_client.delete("/api/v1/jobs?status=completed")
        assert filt_res.status_code == 200
        assert filt_res.json()["data"]["deleted_job_ids"] == ["m35_filt_comp"]
        with get_db_read() as conn:
            assert get_job(conn, "m35_filt_fail") is not None
            assert get_job(conn, legacy_id) is not None

        # 5. If disk removal fails (locked file), DB row is preserved with 409 Conflict
        monkeypatch.setattr(
            "app.services.job_manager.cleanup_job_completed_dir",
            lambda _jid: False,
        )
        locked_res = owner_client.delete("/api/v1/jobs/m35_filt_fail")
        assert locked_res.status_code == 409
        bulk_locked = owner_client.delete("/api/v1/jobs")
        assert bulk_locked.status_code == 200
        assert bulk_locked.json()["data"]["deleted_count"] == 0
        assert bulk_locked.json()["data"]["failed_count"] == 1
        with get_db_read() as conn:
            assert get_job(conn, "m35_filt_fail") is not None

    def test_delete_job_record_repository_and_janitor_confinement(
        self, test_db_conn, tmp_path, monkeypatch
    ) -> None:
        """Verifies M35 repository atomic delete and janitor path/symlink confinement."""
        from pathlib import Path

        from app.db.repository import (
            add_track_to_job,
            delete_job_record,
            delete_terminal_jobs_by_ids,
            get_job,
            get_tracks_for_job,
            list_terminal_jobs_for_session,
        )
        from app.engine.janitor import cleanup_job_completed_dir, cleanup_job_temp_dir

        create_job(
            test_db_conn,
            job_id="del-done-1",
            url="https://example.com/1",
            target_format="mp3_320",
            quality="320",
            session_id="session_a",
        )
        add_track_to_job(test_db_conn, "del-done-1", 1, "Track 1", duration=120)
        update_job_status(test_db_conn, "del-done-1", "completed", progress=100)

        create_job(
            test_db_conn,
            job_id="del-active-1",
            url="https://example.com/2",
            target_format="mp3_320",
            quality="320",
            session_id="session_a",
        )
        update_job_status(test_db_conn, "del-active-1", "downloading", progress=30)

        create_job(
            test_db_conn,
            job_id="del-fail-1",
            url="https://example.com/3",
            target_format="mp3_320",
            quality="320",
            session_id="session_a",
        )
        update_job_status(test_db_conn, "del-fail-1", "failed")

        create_job(
            test_db_conn,
            job_id="del-other-1",
            url="https://example.com/4",
            target_format="mp3_320",
            quality="320",
            session_id="session_b",
        )
        update_job_status(test_db_conn, "del-other-1", "completed", progress=100)

        # Mismatched session & active job refused
        assert delete_job_record(test_db_conn, "del-done-1", session_id="session_b") is False
        assert delete_job_record(test_db_conn, "del-active-1", session_id="session_a") is False

        # Owner deletes completed job and cascades tracks
        assert delete_job_record(test_db_conn, "del-done-1", session_id="session_a") is True
        assert get_job(test_db_conn, "del-done-1") is None
        assert get_tracks_for_job(test_db_conn, "del-done-1") == []

        terminal_a = list_terminal_jobs_for_session(test_db_conn, session_id="session_a")
        assert {j["id"] for j in terminal_a} == {"del-fail-1"}

        deleted_ids = delete_terminal_jobs_by_ids(
            test_db_conn,
            ["del-fail-1", "del-active-1", "del-other-1"],
            session_id="session_a",
        )
        assert deleted_ids == ["del-fail-1"]
        assert get_job(test_db_conn, "del-active-1") is not None
        assert get_job(test_db_conn, "del-other-1") is not None

        # Janitor confinement rejects traversal and symlinks
        sentinel = tmp_path / "keep_me.txt"
        sentinel.write_text("do not delete", encoding="utf-8")
        for bad_id in ("", ".", "..", "../outside", "..\\outside", "nested/child", "bad\x00id"):
            assert cleanup_job_temp_dir(bad_id) is False
            assert cleanup_job_completed_dir(bad_id) is False
        assert sentinel.exists()

        symlink_target = settings.TEMP_DIR / "symlink_job"
        symlink_target.mkdir(parents=True, exist_ok=True)
        (symlink_target / "keep.part").write_bytes(b"keep")
        orig_is_symlink = Path.is_symlink

        def fake_is_symlink(self_path: Path) -> bool:
            if self_path.name == "symlink_job":
                return True
            return orig_is_symlink(self_path)

        monkeypatch.setattr(Path, "is_symlink", fake_is_symlink)
        assert cleanup_job_temp_dir("symlink_job") is False
        assert (symlink_target / "keep.part").exists()

    def test_m36_api_media_type_filtering_and_validation(self) -> None:
        """Verifies M36 media_type filtering, validation, and session isolation."""
        owner_client = TestClient(app)
        other_client = TestClient(app)
        assert owner_client.get("/").status_code == 200
        assert other_client.get("/").status_code == 200
        owner_session = owner_client.cookies.get(settings.SESSION_COOKIE_NAME)
        other_session = other_client.cookies.get(settings.SESSION_COOKIE_NAME)

        with get_db_write() as conn:
            create_job(
                conn,
                "m36_aud_1",
                "https://example.com/aud",
                "mp3_320",
                "320",
                title="Audio Song",
                artist="Audio Artist",
                album="Audio Album",
                duration_seconds=185,
                session_id=owner_session,
            )
            create_job(
                conn,
                "m36_vid_1",
                "https://example.com/vid",
                "mp4",
                "best",
                profile="raw_video",
                title="Video Clip",
                artist="Video Channel",
                duration_seconds=320,
                session_id=owner_session,
            )
            create_job(
                conn,
                "m36_arc_1",
                "https://example.com/arc",
                "flac",
                "lossless",
                profile="audiophile",
                is_playlist=True,
                title="Archive Pack",
                artist="Playlist Curator",
                album="Archive Pack",
                duration_seconds=640,
                session_id=owner_session,
            )
            # Other session audio job must never appear in owner queries
            create_job(
                conn,
                "m36_other_aud",
                "https://example.com/other",
                "mp3_320",
                "320",
                title="Other User Audio",
                session_id=other_session,
            )

        # 1. Filter by audio (case-insensitive)
        aud_res = owner_client.get("/api/v1/jobs?media_type=AUDIO")
        assert aud_res.status_code == 200
        aud_items = aud_res.json()["data"]["items"]
        assert [i["id"] for i in aud_items] == ["m36_aud_1"]
        assert aud_items[0]["media_type"] == "audio"
        assert aud_items[0]["artist"] == "Audio Artist"
        assert aud_items[0]["album"] == "Audio Album"
        assert aud_items[0]["duration_seconds"] == 185

        # 2. Filter by video
        vid_res = owner_client.get("/api/v1/jobs?media_type=video")
        assert vid_res.status_code == 200
        vid_items = vid_res.json()["data"]["items"]
        assert [i["id"] for i in vid_items] == ["m36_vid_1"]
        assert vid_items[0]["media_type"] == "video"

        # 3. Filter by archive
        arc_res = owner_client.get("/api/v1/jobs?media_type=archive")
        assert arc_res.status_code == 200
        arc_items = arc_res.json()["data"]["items"]
        assert [i["id"] for i in arc_items] == ["m36_arc_1"]
        assert arc_items[0]["media_type"] == "archive"

        # 4. Empty media_type returns all owner jobs
        all_res = owner_client.get("/api/v1/jobs?media_type=")
        assert all_res.status_code == 200
        assert {i["id"] for i in all_res.json()["data"]["items"]} == {
            "m36_aud_1",
            "m36_vid_1",
            "m36_arc_1",
        }

        # 5. Invalid media_type rejected with HTTP 400 INVALID_FORMAT
        bad_res = owner_client.get("/api/v1/jobs?media_type=bogus")
        assert bad_res.status_code == 400
        assert bad_res.json()["detail"]["code"] == "INVALID_FORMAT"

        sqli_res = owner_client.get("/api/v1/jobs?media_type=' OR 1=1--")
        assert sqli_res.status_code == 400
        assert sqli_res.json()["detail"]["code"] == "INVALID_FORMAT"

    def test_m36_api_like_escaping_and_legacy_fallback_metadata(self) -> None:
        """Verifies M36: API search escapes LIKE wildcards and formats legacy NULL media_type."""
        from urllib.parse import quote

        local_client = TestClient(app)
        assert local_client.get("/").status_code == 200
        session_id = local_client.cookies.get(settings.SESSION_COOKIE_NAME)

        with get_db_write() as conn:
            create_job(
                conn,
                "m36-wild-hit",
                "https://example.com/hit",
                "mp3_320",
                "320",
                title="50%_Live\\Session",
                artist="Real_Band",
                album="Tour%2026",
                session_id=session_id,
            )
            create_job(
                conn,
                "m36-wild-miss",
                "https://example.com/miss",
                "mp3_320",
                "320",
                title="500XLiveXSession",
                artist="RealXBand",
                album="TourX2026",
                session_id=session_id,
            )
            # Simulate a legacy row where media_type was NULL
            conn.execute(
                """
                INSERT INTO jobs (
                    id, url, title, format, quality, profile,
                    is_playlist, status, session_id, media_type
                )
                VALUES (
                    'm36-legacy-null-mt', 'https://example.com/leg', 'Legacy Video Row',
                    'mp4', 'best', 'raw_video', 0, 'completed', ?, NULL
                )
                """,
                (session_id,),
            )

        for term in ("50%", "Real_Band", "Tour%2026", "Live\\Session", "%", "_"):
            res = local_client.get(f"/api/v1/jobs?q={quote(term, safe='')}")
            assert res.status_code == 200
            ids = [item["id"] for item in res.json()["data"]["items"]]
            assert ids == ["m36-wild-hit"], f"Unexpected results for search term {term!r}: {ids}"

        # Legacy row with NULL media_type still gets inferred media_type in detail & list responses
        detail_res = local_client.get("/api/v1/jobs/m36-legacy-null-mt")
        assert detail_res.status_code == 200
        detail_data = detail_res.json()["data"]
        assert detail_data["media_type"] == "video"
        assert "artist" in detail_data
        assert "album" in detail_data
        assert "duration_seconds" in detail_data

    def test_m36_metadata_populated_across_submission_completion_and_retry(
        self, monkeypatch, mock_public_dns
    ) -> None:
        """Verifies M36: audio, video, and playlist jobs populate rich metadata in DB and API."""
        # 1. Submission with metadata_overrides and retry preserves metadata immediately
        monkeypatch.setattr(job_manager._executor, "submit", MagicMock())
        local_client = TestClient(app)
        assert local_client.get("/").status_code == 200

        submit_res = local_client.post(
            "/api/v1/jobs",
            json={
                "url": "https://www.youtube.com/watch?v=m36sub1",
                "profile": "audiophile",
                "format": "flac",
                "duration_seconds": 245,
                "metadata_overrides": {
                    "title": "Overridden Sonata",
                    "artist": "Override Artist",
                    "album": "Override Album",
                },
            },
        )
        assert submit_res.status_code == 201
        job_id = submit_res.json()["data"]["job_id"]

        detail = local_client.get(f"/api/v1/jobs/{job_id}").json()["data"]
        assert detail["title"] == "Overridden Sonata"
        assert detail["artist"] == "Override Artist"
        assert detail["album"] == "Override Album"
        assert detail["duration_seconds"] == 245
        assert detail["media_type"] == "audio"

        # Mark failed so we can test retry preservation
        with get_db_write() as conn:
            update_job_status(conn, job_id, status="failed")

        retry_res = local_client.post(f"/api/v1/jobs/{job_id}/retry")
        assert retry_res.status_code == 200
        retry_id = retry_res.json()["data"]["id"]
        retry_detail = local_client.get(f"/api/v1/jobs/{retry_id}").json()["data"]
        assert retry_detail["artist"] == "Override Artist"
        assert retry_detail["album"] == "Override Album"
        assert retry_detail["duration_seconds"] == 245
        assert retry_detail["media_type"] == "audio"

        # 2. Pipeline execution populates scraped artist, album, duration, media_type & tracks
        from concurrent.futures import ThreadPoolExecutor

        from app.services.job_manager import JobManager

        local_session = local_client.cookies.get(settings.SESSION_COOKIE_NAME)
        local_mgr = JobManager(max_workers=1)
        try:
            def fake_exec(job_id, url, temp_dir, **kwargs):
                if "playlist" in url:
                    (temp_dir / "001 - First.mp3").write_bytes(b"a")
                    (temp_dir / "002 - Second.mp3").write_bytes(b"b")
                    return {
                        "title": "Scraped Playlist",
                        "uploader": "Playlist Channel",
                        "entries": [
                            {"playlist_index": 1, "title": "First", "duration": 120},
                            {"playlist_index": 2, "title": "Second", "duration": 150},
                        ],
                    }
                if "video" in url:
                    (temp_dir / "Clip.mp4").write_bytes(b"video")
                    return {
                        "title": "Scraped Video",
                        "uploader": "Video Studio",
                        "duration": 98,
                    }
                (temp_dir / "Single.mp3").write_bytes(b"audio")
                return {
                    "title": "Scraped Single",
                    "artist": "Solo Artist",
                    "uploader": "Solo Topic",
                    "album": "Solo LP",
                    "duration": 212,
                }

            monkeypatch.setattr("app.services.job_manager.execute_download", fake_exec)

            jid_audio = local_mgr.submit_job(
                url="https://www.youtube.com/watch?v=single_m36",
                session_id=local_session,
            )
            jid_video = local_mgr.submit_job(
                url="https://www.youtube.com/watch?v=video_m36",
                profile="raw_video",
                session_id=local_session,
            )
            jid_pl = local_mgr.submit_job(
                url="https://www.youtube.com/playlist?list=PL_m36",
                is_playlist=True,
                selected_indices=[1, 2],
                session_id=local_session,
            )
            assert isinstance(local_mgr._executor, ThreadPoolExecutor)
            for jid in (jid_audio, jid_video, jid_pl):
                ctx = local_mgr.get_active_context(jid)
                if ctx and ctx.future:
                    ctx.future.result(timeout=5)

            aud_api = local_client.get(f"/api/v1/jobs/{jid_audio}").json()["data"]
            assert aud_api["title"] == "Scraped Single"
            assert aud_api["artist"] == "Solo Artist"
            assert aud_api["album"] == "Solo LP"
            assert aud_api["duration_seconds"] == 212
            assert aud_api["media_type"] == "audio"

            vid_list = local_client.get("/api/v1/jobs?media_type=video").json()["data"]["items"]
            assert [item["id"] for item in vid_list] == [jid_video]
            assert vid_list[0]["title"] == "Scraped Video"
            assert vid_list[0]["artist"] == "Video Studio"
            assert vid_list[0]["duration_seconds"] == 98
            assert vid_list[0]["media_type"] == "video"

            arc_list = local_client.get("/api/v1/jobs?media_type=archive").json()["data"]["items"]
            assert [item["id"] for item in arc_list] == [jid_pl]
            assert arc_list[0]["title"] == "Scraped Playlist"
            assert arc_list[0]["artist"] == "Playlist Channel"
            assert arc_list[0]["album"] == "Scraped Playlist"
            assert arc_list[0]["duration_seconds"] == 270
            assert arc_list[0]["media_type"] == "archive"

            from app.db.database import get_db_read
            from app.db.repository import get_tracks_for_job

            with get_db_read() as conn:
                pl_tracks = get_tracks_for_job(conn, jid_pl)
            assert [t["duration"] for t in pl_tracks] == [120, 150]
        finally:
            local_mgr.shutdown(wait=True)

    def test_m36_legacy_migration_backfills_media_type_and_metadata_columns(
        self, tmp_path
    ) -> None:
        """Legacy DB without M36 columns migrates idempotently and backfills media_type."""
        import sqlite3

        from app.db.repository import init_db, list_jobs_paginated

        legacy_db = tmp_path / "legacy_m36.db"
        conn = sqlite3.connect(legacy_db)
        conn.row_factory = sqlite3.Row
        conn.executescript(
            """
            CREATE TABLE jobs (
                id TEXT PRIMARY KEY,
                url TEXT NOT NULL,
                title TEXT,
                format TEXT NOT NULL,
                quality TEXT NOT NULL,
                profile TEXT NOT NULL DEFAULT 'standard',
                is_playlist INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'queued',
                progress INTEGER NOT NULL DEFAULT 0,
                speed REAL NOT NULL DEFAULT 0.0,
                eta INTEGER NOT NULL DEFAULT 0,
                file_path TEXT,
                file_size INTEGER,
                error_message TEXT,
                session_id TEXT,
                created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                completed_at TIMESTAMP,
                expires_at TIMESTAMP
            );
            INSERT INTO jobs (
                id, url, title, format, quality, profile,
                is_playlist, status, session_id, file_path
            )
            VALUES
                (
                    'leg-aud', 'https://example.com/1', 'Legacy Audio',
                    'mp3_320', '320', 'standard', 0, 'completed', 'sess-1',
                    'data/completed/leg-aud/song.mp3'
                ),
                (
                    'leg-vid', 'https://example.com/2', 'Legacy Video',
                    'mp4', 'best', 'raw_video', 0, 'completed', 'sess-1',
                    'data/completed/leg-vid/clip.mp4'
                ),
                (
                    'leg-arc', 'https://example.com/3', 'Legacy Zip',
                    'flac', 'lossless', 'audiophile', 1, 'completed', 'sess-1',
                    'data/completed/leg-arc/album.zip'
                );
            """
        )
        conn.commit()

        init_db(conn)
        init_db(conn)

        cols = {row[1] for row in conn.execute("PRAGMA table_info(jobs);").fetchall()}
        assert {"artist", "album", "duration_seconds", "media_type"}.issubset(cols)

        aud_rows, aud_total = list_jobs_paginated(conn, session_id="sess-1", media_type="audio")
        vid_rows, vid_total = list_jobs_paginated(conn, session_id="sess-1", media_type="video")
        arc_rows, arc_total = list_jobs_paginated(conn, session_id="sess-1", media_type="archive")

        assert aud_total == 1 and aud_rows[0]["id"] == "leg-aud"
        assert vid_total == 1 and vid_rows[0]["id"] == "leg-vid"
        assert arc_total == 1 and arc_rows[0]["id"] == "leg-arc"
        conn.close()

    def test_m36_repository_like_escaping_for_wildcards_and_metadata_search(
        self, tmp_path
    ) -> None:
        """Repository search escapes %, _, and backslash literals without wildcard leakage."""
        import sqlite3

        from app.db.repository import init_db, list_jobs_paginated

        db_file = tmp_path / "m36_like.db"
        conn = sqlite3.connect(db_file)
        conn.row_factory = sqlite3.Row
        init_db(conn)

        create_job(
            conn,
            job_id="like-literal",
            url="https://example.com/a",
            target_format="mp3_320",
            quality="320",
            title="100% Pure Track",
            artist="DJ_Underscore",
            album=r"Back\Slash Vol",
            duration_seconds=210,
            session_id="sess-like",
        )
        create_job(
            conn,
            job_id="like-decoy",
            url="https://example.com/b",
            target_format="mp4",
            quality="best",
            profile="raw_video",
            title="1000 Pure Track",
            artist="DJXUnderscore",
            album="BackXSlash Vol",
            duration_seconds=95,
            session_id="sess-like",
        )

        pct_rows, pct_total = list_jobs_paginated(conn, session_id="sess-like", search_query="100%")
        assert pct_total == 1
        assert [r["id"] for r in pct_rows] == ["like-literal"]

        only_pct_rows, only_pct_total = list_jobs_paginated(
            conn, session_id="sess-like", search_query="%"
        )
        assert only_pct_total == 1
        assert [r["id"] for r in only_pct_rows] == ["like-literal"]

        und_rows, und_total = list_jobs_paginated(
            conn, session_id="sess-like", search_query="DJ_Underscore"
        )
        assert und_total == 1
        assert [r["id"] for r in und_rows] == ["like-literal"]

        bs_rows, bs_total = list_jobs_paginated(
            conn, session_id="sess-like", search_query=r"Back\Slash"
        )
        assert bs_total == 1
        assert [r["id"] for r in bs_rows] == ["like-literal"]

        vid_rows, vid_total = list_jobs_paginated(
            conn, session_id="sess-like", media_type="VIDEO", search_query="Pure"
        )
        assert vid_total == 1
        assert [r["id"] for r in vid_rows] == ["like-decoy"]

        conn.close()

    def test_m37_api_session_storage_quota_isolation_retry_and_m35_cleanup(
        self, monkeypatch, mock_public_dns
    ) -> None:
        """Verifies M37 HTTP 507 STORAGE_LIMIT_EXCEEDED, isolation, M35 delete, and retry."""
        monkeypatch.setattr(settings, "MAX_SESSION_STORAGE_BYTES", 1000)
        monkeypatch.setattr(job_manager._executor, "submit", MagicMock())

        client_a = TestClient(app)
        client_b = TestClient(app)
        assert client_a.get("/").status_code == 200
        assert client_b.get("/").status_code == 200
        session_a = client_a.cookies.get(settings.SESSION_COOKIE_NAME)
        assert session_a

        # Negative estimated_bytes fails FastAPI schema validation cleanly (422)
        neg_res = client_a.post(
            "/api/v1/jobs",
            json={"url": "https://www.youtube.com/watch?v=neg1", "estimated_bytes": -5},
        )
        assert neg_res.status_code == 422

        # Estimated bytes exceeding MAX_SESSION_STORAGE_BYTES returns HTTP 507
        over_est = client_a.post(
            "/api/v1/jobs",
            json={"url": "https://www.youtube.com/watch?v=over1", "estimated_bytes": 1001},
        )
        assert over_est.status_code == 507
        assert over_est.json()["detail"]["code"] == "STORAGE_LIMIT_EXCEEDED"
        assert "Download Library" in over_est.json()["detail"]["message"]

        # Seed completed job for Session A consuming 1000 / 1000 bytes (with real file on disk)
        done_id = "m37-api-done-a"
        done_dir = settings.COMPLETED_DIR / done_id
        done_dir.mkdir(parents=True, exist_ok=True)
        done_file = done_dir / "track.mp3"
        done_file.write_bytes(b"a" * 1000)
        with get_db_write() as conn:
            create_job(
                conn,
                done_id,
                "https://www.youtube.com/watch?v=done_a",
                "mp3_320",
                "320",
                session_id=session_a,
            )
            update_job_status(
                conn,
                done_id,
                status="completed",
                progress=100,
                file_path=str(done_file),
                file_size=1000,
            )

        # Session A new submission and retry are both blocked with HTTP 507
        blocked_sub = client_a.post(
            "/api/v1/jobs",
            json={"url": "https://www.youtube.com/watch?v=blocked_a"},
        )
        assert blocked_sub.status_code == 507
        assert blocked_sub.json()["detail"]["code"] == "STORAGE_LIMIT_EXCEEDED"
        assert "Download Library" in blocked_sub.json()["detail"]["message"]

        blocked_retry = client_a.post(f"/api/v1/jobs/{done_id}/retry")
        assert blocked_retry.status_code == 507
        assert blocked_retry.json()["detail"]["code"] == "STORAGE_LIMIT_EXCEEDED"

        # Session B remains unaffected
        ok_b = client_b.post(
            "/api/v1/jobs",
            json={"url": "https://www.youtube.com/watch?v=ok_b", "estimated_bytes": 900},
        )
        assert ok_b.status_code == 201

        # Deleting Session A's job via M35 frees quota immediately
        del_res = client_a.delete(f"/api/v1/jobs/{done_id}")
        assert del_res.status_code == 200
        assert not done_dir.exists()

        ok_a_after_del = client_a.post(
            "/api/v1/jobs",
            json={"url": "https://www.youtube.com/watch?v=after_del_a", "estimated_bytes": 500},
        )
        assert ok_a_after_del.status_code == 201

        # Bulk M35 terminal cleanup also frees quota immediately
        fail_id = "m37-api-comp2-a"
        with get_db_write() as conn:
            create_job(
                conn,
                fail_id,
                "https://www.youtube.com/watch?v=comp2",
                "mp3_320",
                "320",
                session_id=session_a,
            )
            update_job_status(conn, fail_id, status="completed", progress=100, file_size=500)

        blocked_again = client_a.post(
            "/api/v1/jobs",
            json={"url": "https://www.youtube.com/watch?v=blocked2"},
        )
        assert blocked_again.status_code == 507

        bulk_del = client_a.delete("/api/v1/jobs?status=completed")
        assert bulk_del.status_code == 200
        assert bulk_del.json()["data"]["deleted_count"] == 1

        ok_a_after_bulk = client_a.post(
            "/api/v1/jobs",
            json={"url": "https://www.youtube.com/watch?v=after_bulk_a", "estimated_bytes": 100},
        )
        assert ok_a_after_bulk.status_code == 201

        # Retrying a completed job succeeds once freed quota accommodates its prior file_size
        retry_src_id = "m37-api-retry-src"
        with get_db_write() as conn:
            create_job(
                conn,
                retry_src_id,
                "https://www.youtube.com/watch?v=retry_src",
                "mp3_320",
                "320",
                session_id=session_a,
            )
            update_job_status(conn, retry_src_id, status="completed", progress=100, file_size=200)
        # Current used = 500 (queued) + 100 (queued) + 200 (retry_src) = 800; 800 + 200 <= 1000
        retry_ok = client_a.post(f"/api/v1/jobs/{retry_src_id}/retry")
        assert retry_ok.status_code == 200

    def test_m37_api_global_disk_space_guard_returns_507(
        self, monkeypatch, mock_public_dns
    ) -> None:
        """Verifies global check_disk_space() failure still returns HTTP 507."""
        monkeypatch.setattr(settings, "MAX_SESSION_STORAGE_BYTES", 10_000_000)
        monkeypatch.setattr("app.services.job_manager.check_disk_space", lambda: False)
        local_client = TestClient(app)
        assert local_client.get("/").status_code == 200

        res = local_client.post(
            "/api/v1/jobs",
            json={"url": "https://www.youtube.com/watch?v=global_disk_507"},
        )
        assert res.status_code == 507
        assert res.json()["detail"]["code"] == "STORAGE_LIMIT_EXCEEDED"

    async def test_m38_csp_and_https_gated_hsts_headers(self, monkeypatch) -> None:
        """Verifies M38 strict CSP policy and HTTPS/trusted-proxy-gated HSTS emission."""
        import re

        import httpx

        # 1. Plain HTTP omits HSTS but enforces strict CSP
        http_res = client.get("/")
        assert http_res.status_code == 200
        csp = http_res.headers.get("Content-Security-Policy", "")
        assert "default-src 'self'" in csp
        assert "script-src 'self'" in csp
        assert "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com" in csp
        assert "font-src 'self' https://fonts.gstatic.com" in csp
        assert "object-src 'none'" in csp
        assert "base-uri 'self'" in csp
        assert "form-action 'self'" in csp
        assert "frame-ancestors 'none'" in csp
        assert "'unsafe-eval'" not in csp

        directives = {
            part.strip().split()[0]: part.strip()
            for part in csp.split(";")
            if part.strip()
        }
        assert "'unsafe-inline'" not in directives["script-src"]
        assert "Strict-Transport-Security" not in http_res.headers

        # Verify served index.html has no inline executable scripts or inline event handlers
        html = http_res.text
        assert not re.search(r"\bon[a-z]+\s*=", html, flags=re.IGNORECASE)
        inline_scripts = re.findall(
            r"<script(?![^>]*\bsrc=)(?![^>]*type=[\"']application/ld\+json[\"'])[^>]*>",
            html,
            flags=re.IGNORECASE,
        )
        assert inline_scripts == []

        # 2. Untrusted peer spoofing X-Forwarded-Proto: https must NOT receive HSTS
        monkeypatch.setattr(settings, "TRUSTED_PROXIES", [])
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, client=("198.51.100.20", 50000)),
            base_url="http://testserver",
        ) as untrusted_proxy_client:
            spoofed_res = await untrusted_proxy_client.get(
                "/api/v1/profiles", headers={"X-Forwarded-Proto": "https"}
            )
            assert spoofed_res.status_code == 200
            assert "Strict-Transport-Security" not in spoofed_res.headers
            assert spoofed_res.headers.get("Content-Security-Policy") == csp

        # 3. Trusted proxy forwarding X-Forwarded-Proto: https DOES receive HSTS
        monkeypatch.setattr(settings, "TRUSTED_PROXIES", ["10.0.0.0/8"])
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, client=("10.0.0.5", 50000)),
            base_url="http://testserver",
        ) as trusted_proxy_client:
            proxied_https = await trusted_proxy_client.get(
                "/", headers={"X-Forwarded-Proto": "https"}
            )
            assert proxied_https.status_code == 200
            assert proxied_https.headers.get("Strict-Transport-Security") == (
                f"max-age={settings.HSTS_MAX_AGE_SECONDS}; includeSubDomains"
            )

        # 4. Direct HTTPS connection receives HSTS when HSTS_MAX_AGE_SECONDS > 0
        https_client = TestClient(app, base_url="https://testserver")
        https_res = https_client.get("/")
        assert https_res.status_code == 200
        assert https_res.headers.get("Strict-Transport-Security") == (
            f"max-age={settings.HSTS_MAX_AGE_SECONDS}; includeSubDomains"
        )

        # 5. Disabling HSTS_MAX_AGE_SECONDS suppresses HSTS even on HTTPS
        monkeypatch.setattr(settings, "HSTS_MAX_AGE_SECONDS", 0)
        disabled_hsts = https_client.get("/")
        assert "Strict-Transport-Security" not in disabled_hsts.headers

    def test_m38_download_file_range_206_and_416_limits(self, monkeypatch) -> None:
        """Verifies M38 HTTP Range 206 partial content, Accept-Ranges, and 416 handling."""
        monkeypatch.setattr(settings, "DOWNLOAD_RATE_LIMIT_PER_MINUTE", 50)
        local_client = TestClient(app)
        assert local_client.get("/").status_code == 200
        session_id = local_client.cookies.get(settings.SESSION_COOKIE_NAME)

        job_id = "m38-range-job"
        job_dir = settings.COMPLETED_DIR / job_id
        job_dir.mkdir(parents=True, exist_ok=True)
        media_file = job_dir / "track.mp3"
        payload = b"0123456789abcdef"  # 16 bytes
        media_file.write_bytes(payload)

        with get_db_write() as conn:
            create_job(
                conn,
                job_id,
                "https://example.com/range",
                "mp3_320",
                "320",
                session_id=session_id,
            )
            update_job_status(
                conn,
                job_id,
                status="completed",
                file_path=str(media_file),
                file_size=len(payload),
            )

        # Full response includes Accept-Ranges: bytes
        full_res = local_client.get(f"/api/v1/downloads/{job_id}/file")
        assert full_res.status_code == 200
        assert full_res.headers.get("Accept-Ranges") == "bytes"
        assert full_res.content == payload

        # Bounded, open-ended, suffix, and clamped-end 206 responses
        cases_206 = [
            ("bytes=0-3", "bytes 0-3/16", b"0123"),
            ("bytes=10-", "bytes 10-15/16", b"abcdef"),
            ("bytes=-4", "bytes 12-15/16", b"cdef"),
            ("bytes=12-99999", "bytes 12-15/16", b"cdef"),
        ]
        for range_hdr, expected_cr, expected_body in cases_206:
            res = local_client.get(
                f"/api/v1/downloads/{job_id}/file",
                headers={"Range": range_hdr},
            )
            assert res.status_code == 206
            assert res.headers.get("Accept-Ranges") == "bytes"
            assert res.headers.get("Content-Range") == expected_cr
            assert res.headers.get("Content-Length") == str(len(expected_body))
            assert res.content == expected_body

        # Out-of-bounds, inverted, multi-range, invalid unit, and malformed ranges return 416
        for bad_range in (
            "bytes=16-20",
            "bytes=999-",
            "bytes=10-5",
            "bytes=0-1,4-5",
            "items=0-3",
            "bytes=+0-3",
            "bytes=1_0-1_2",
            "bytes=-0",
        ):
            res_416 = local_client.get(
                f"/api/v1/downloads/{job_id}/file",
                headers={"Range": bad_range},
            )
            assert res_416.status_code == 416
            assert res_416.headers.get("Accept-Ranges") == "bytes"
            assert res_416.headers.get("Content-Range") == "bytes */16"
            assert res_416.json()["detail"]["code"] == "RANGE_NOT_SATISFIABLE"

        # Zero-byte file returns 416 with bytes */0 on Range request
        empty_id = "m38-empty-range-job"
        empty_dir = settings.COMPLETED_DIR / empty_id
        empty_dir.mkdir(parents=True, exist_ok=True)
        empty_file = empty_dir / "empty.mp3"
        empty_file.write_bytes(b"")
        with get_db_write() as conn:
            create_job(
                conn,
                empty_id,
                "https://example.com/empty",
                "mp3_320",
                "320",
                session_id=session_id,
            )
            update_job_status(
                conn,
                empty_id,
                status="completed",
                file_path=str(empty_file),
                file_size=0,
            )

        empty_416 = local_client.get(
            f"/api/v1/downloads/{empty_id}/file",
            headers={"Range": "bytes=0-0"},
        )
        assert empty_416.status_code == 416
        assert empty_416.headers.get("Accept-Ranges") == "bytes"
        assert empty_416.headers.get("Content-Range") == "bytes */0"

    def test_m38_frontend_dom_safety_no_innerhtml_and_xss_payload_rendering(self) -> None:
        """Verifies M38 eliminates innerHTML sinks, sanitizes URLs, and handles XSS payloads."""
        from app.db.repository import add_track_to_job

        js_res = client.get("/static/js/app.js")
        assert js_res.status_code == 200
        js = js_res.text

        # Zero unsafe DOM HTML-injection or dynamic-eval sinks
        for forbidden_sink in (
            "innerHTML",
            "outerHTML",
            "insertAdjacentHTML",
            "document.write",
            "eval(",
            "new Function(",
        ):
            assert forbidden_sink not in js

        # Safe DOM node APIs and URL/token sanitizers are present and wired
        assert "function sanitizeExternalUrl(" in js
        assert "parsed.protocol === 'http:' || parsed.protocol === 'https:'" in js
        assert "function sanitizeDownloadPath(" in js
        assert "!trimmed.startsWith('/api/')" in js
        assert "trimmed.startsWith('//')" in js
        assert "parsed.origin !== sentinelOrigin" in js
        assert "function normalizeStatusToken(" in js
        assert "elements.libraryTbody.replaceChildren()" in js
        assert "elements.modalJobBody.replaceChildren(" in js
        assert "elements.playlistList.replaceChildren()" in js
        assert "const safeSourceUrl = sanitizeExternalUrl(job.url);" in js
        assert "sanitizeDownloadPath(job.download_url)" in js

        # Verify API stores and returns XSS payloads in job/track fields safely as JSON
        local_client = TestClient(app)
        assert local_client.get("/").status_code == 200
        session_id = local_client.cookies.get(settings.SESSION_COOKIE_NAME)

        xss_title = '<img src=x onerror=alert("xss")>'
        xss_track = '<script>alert(1)</script> Track'
        xss_err = '<svg onload=alert(2)> failed'
        xss_url = "javascript:alert(3)"
        xss_job_id = "m38-xss-payload-job"

        with get_db_write() as conn:
            create_job(
                conn,
                xss_job_id,
                xss_url,
                "mp3_320",
                "320",
                title=xss_title,
                session_id=session_id,
            )
            update_job_status(
                conn,
                xss_job_id,
                status="failed",
                error_message=xss_err,
            )
            add_track_to_job(conn, xss_job_id, 1, xss_track, duration=42)

        list_res = local_client.get("/api/v1/jobs")
        assert list_res.status_code == 200
        assert "application/json" in list_res.headers.get("content-type", "")
        listed = [item for item in list_res.json()["data"]["items"] if item["id"] == xss_job_id]
        assert len(listed) == 1
        assert listed[0]["title"] == xss_title
        assert listed[0]["url"] == xss_url

        detail_res = local_client.get(f"/api/v1/jobs/{xss_job_id}")
        assert detail_res.status_code == 200
        detail = detail_res.json()["data"]
        assert detail["title"] == xss_title
        assert detail["error_message"] == xss_err
        assert detail["tracks"][0]["track_title"] == xss_track

    def test_m39_api_error_responses_and_500_tracebacks_redact_secrets(
        self, monkeypatch, caplog: pytest.LogCaptureFixture
    ) -> None:
        """Verifies M39 scrubs proxy creds, URL tokens, and cookies across API errors & 500s."""
        import io
        import logging
        from unittest.mock import patch

        from app.core.logging import setup_logging

        dummy_proxy = "http://proxyuser:dummy_proxy_secret@proxy.example.com:8080"
        dummy_url = "https://www.youtube.com/watch?v=abc&token=dummy_tok_123&sig=dummy_sig_456"
        dummy_cookie = "sonora_session_id=dummy_session_cookie_999"

        # 1. /api/v1/metadata 500 & 400 error responses redact credentials and tokens
        with patch(
            "app.api.v1.endpoints.extract_metadata",
            side_effect=RuntimeError(
                f"Upstream failed via {dummy_proxy} on {dummy_url} ({dummy_cookie})"
            ),
        ):
            meta_500 = client.post(
                "/api/v1/metadata",
                json={"url": "https://www.youtube.com/watch?v=abc"},
            )
            assert meta_500.status_code == 500
            msg_500 = meta_500.json()["detail"]["message"]
            assert "dummy_proxy_secret" not in msg_500
            assert "dummy_tok_123" not in msg_500
            assert "dummy_sig_456" not in msg_500
            assert "dummy_session_cookie_999" not in msg_500

        bad_url_res = client.post(
            "/api/v1/metadata",
            json={"url": "http://user:dummy_ssrf_pw@127.0.0.1/watch?token=dummy_ssrf_tok"},
        )
        assert bad_url_res.status_code == 400
        bad_msg = bad_url_res.json()["detail"]["message"]
        assert "dummy_ssrf_pw" not in bad_msg
        assert "dummy_ssrf_tok" not in bad_msg

        # 2. Unhandled 500 traceback via global_exception_handler preserves caplog & scrubs all logs
        root = logging.getLogger()
        orig_handlers = list(root.handlers)
        log_buf = io.StringIO()
        buf_handler = logging.StreamHandler(log_buf)
        root.handlers = [buf_handler, caplog.handler]
        try:
            setup_logging(level="DEBUG")
            caplog.set_level(logging.DEBUG)
            non_raising_client = TestClient(app, raise_server_exceptions=False)
            with patch(
                "app.api.v1.endpoints.get_or_create_session_id",
                side_effect=RuntimeError(
                    f"Crash proxy={dummy_proxy} url={dummy_url} "
                    f"cookie={dummy_cookie} header=Authorization: Bearer dummy_bearer_xyz"
                ),
            ):
                unhandled = non_raising_client.get("/api/v1/jobs")
            assert unhandled.status_code == 500
            assert unhandled.json()["code"] == "INTERNAL_ERROR"
            assert "dummy_proxy_secret" not in unhandled.text
            assert "dummy_bearer_xyz" not in unhandled.text
            assert "dummy_session_cookie_999" not in unhandled.text

            for captured in (log_buf.getvalue(), caplog.text):
                assert "Unhandled Exception" in captured
                assert "dummy_proxy_secret" not in captured
                assert "dummy_tok_123" not in captured
                assert "dummy_sig_456" not in captured
                assert "dummy_bearer_xyz" not in captured
                assert "dummy_session_cookie_999" not in captured
                assert "[REDACTED]" in captured
        finally:
            root.handlers = orig_handlers

        # 3. Remaining 400 validation error paths also redact secrets
        media_bad = client.get(
            "/api/v1/jobs",
            params={"media_type": "https://u:media_secret_pw@proxy.local?token=media_tok"},
        )
        assert media_bad.status_code == 400
        assert "media_secret_pw" not in media_bad.text
        assert "media_tok" not in media_bad.text

    def test_m39_persisted_job_failure_and_cookies_absent_from_logs_and_db(
        self, tmp_path, monkeypatch, mock_public_dns, caplog: pytest.LogCaptureFixture
    ) -> None:
        """Verifies M39 scrubs persisted job errors and keeps cookie/proxy secrets out of logs."""
        import io
        import logging
        from pathlib import Path
        from unittest.mock import patch

        import yt_dlp

        from app.core.logging import setup_logging
        from app.services.job_manager import JobManager

        cookie_file = Path(tmp_path) / "dummy_cookies.txt"
        dummy_sid = "DUMMY_NETSCAPE_SID_VALUE_54321"
        cookie_file.write_text(
            f"# Netscape HTTP Cookie File\n.youtube.com\tTRUE\t/\tFALSE\t0\tSID\t{dummy_sid}\n",
            encoding="utf-8",
        )
        monkeypatch.setattr(settings, "YTDLP_COOKIES_PATH", cookie_file)
        monkeypatch.setattr(
            settings, "YTDLP_PROXY", "http://cfg_u:dummy_cfg_proxy_pw@proxy.local:8080"
        )
        monkeypatch.setattr(settings, "RETRY_BACKOFF_BASE_SECONDS", 0.01)

        root = logging.getLogger()
        orig_handlers = list(root.handlers)
        log_buf = io.StringIO()
        root.handlers = [logging.StreamHandler(log_buf), caplog.handler]
        job_mgr = JobManager(max_workers=1)
        try:
            setup_logging(level="DEBUG")
            caplog.set_level(logging.DEBUG)
            client.get("/")
            sess_id = client.cookies.get(settings.SESSION_COOKIE_NAME)
            assert sess_id

            def _fake_extract_info(ydl_self, url, download=True):
                cookie_header = "; ".join(f"{c.name}={c.value}" for c in ydl_self.cookiejar)
                logging.getLogger("app.engine.ytdlp_engine").debug(
                    "yt-dlp proxy=%s", ydl_self.params.get("proxy")
                )
                raise RuntimeError(
                    f"Proxy {ydl_self.params.get('proxy')} failed on "
                    "https://cdn.example/stream?token=dummy_worker_tok&sig=dummy_worker_sig "
                    f"Cookie: {cookie_header}"
                )

            ydl_cls = yt_dlp.YoutubeDL
            with patch.object(ydl_cls, "extract_info", new=_fake_extract_info):
                jid = job_mgr.submit_job(
                    url="https://www.youtube.com/watch?v=m39fail",
                    session_id=sess_id,
                )
                ctx = job_mgr.get_active_context(jid)
                if ctx and ctx.future:
                    ctx.future.result(timeout=5)

            rec = job_mgr.get_job_info(jid, session_id=sess_id)
            assert rec is not None
            assert rec["status"] == "failed"
            err_msg = rec["error_message"] or ""
            assert "dummy_cfg_proxy_pw" not in err_msg
            assert "dummy_worker_tok" not in err_msg
            assert "dummy_worker_sig" not in err_msg
            assert dummy_sid not in err_msg
            assert "[REDACTED]" in err_msg

            api_job = client.get(f"/api/v1/jobs/{jid}")
            assert api_job.status_code == 200
            api_err = api_job.json()["data"]["error_message"] or ""
            for secret in ("dummy_cfg_proxy_pw", "dummy_worker_tok", "dummy_worker_sig", dummy_sid):
                assert secret not in api_err
                assert secret not in log_buf.getvalue()
                assert secret not in caplog.text
        finally:
            job_mgr.shutdown(wait=True)
            root.handlers = orig_handlers

    def test_m39_record_final_state_and_live_sse_redact_secrets(self, mock_public_dns) -> None:
        """Verifies _record_final_state and live SSE frames scrub secrets and failure paths."""
        from unittest.mock import patch

        from app.core.constants import JobStatus
        from app.engine.ytdlp_engine import ProgressEvent
        from app.services.job_manager import JobContext

        client.get("/")
        sess_id = client.cookies.get(settings.SESSION_COOKIE_NAME)
        assert sess_id

        with patch.object(job_manager._executor, "submit"):
            create_res = client.post(
                "/api/v1/jobs",
                json={"url": "https://www.youtube.com/watch?v=m39sse"},
            )
        assert create_res.status_code == 201
        job_id = create_res.json()["data"]["job_id"]

        context = JobContext(job_id)
        with job_manager._registry_lock:
            job_manager._active_jobs[job_id] = context

        # 1. Direct _record_final_state call scrubs both SQLite error_message and ProgressEvent
        emitted: list[ProgressEvent] = []
        context.add_listener(emitted.append)
        raw_err_msg = (
            "Proxy http://u:final_pw@proxy.local:8080 token=final_tok "
            "Basic user:final_basic_pw sonora_session_id=final_sess_999"
        )
        job_manager._record_final_state(job_id, JobStatus.FAILED, raw_err_msg)

        db_rec = job_manager.get_job_info(job_id, session_id=sess_id)
        assert db_rec is not None
        persisted_err = db_rec["error_message"] or ""
        assert emitted and emitted[-1].stage == "failed"
        for secret in ("final_pw", "final_tok", "final_basic_pw", "final_sess_999"):
            assert secret not in persisted_err
            assert secret not in emitted[-1].current_track

        # 2. Live SSE endpoint scrubs live ProgressEvent current_track & failed error_message
        sse_ctx = JobContext(job_id)
        orig_add = sse_ctx.add_listener

        def _emit_live_frames(callback) -> None:
            orig_add(callback)
            sse_ctx.emit(
                ProgressEvent(
                    job_id=job_id,
                    stage="downloading",
                    percent=42.0,
                    speed_bytes=512.0,
                    eta_seconds=5,
                    current_track="Track http://u:sse_dl_pw@proxy.local/f?token=sse_dl_tok",
                )
            )
            sse_ctx.emit(
                ProgressEvent(
                    job_id=job_id,
                    stage="failed",
                    percent=0.0,
                    speed_bytes=0.0,
                    eta_seconds=0,
                    current_track=r"Failure C:\secret\dir\file.mp3 Proxy https://:sse_fail_tok@p:8080",
                )
            )

        sse_ctx.add_listener = _emit_live_frames  # type: ignore[method-assign]
        with job_manager._registry_lock:
            job_manager._active_jobs[job_id] = sse_ctx
        try:
            frames: list[dict] = []
            with client.stream("GET", f"/api/v1/jobs/{job_id}/events") as sse_stream:
                assert sse_stream.status_code == 200
                for line in sse_stream.iter_lines():
                    if line.startswith("data: "):
                        frames.append(json.loads(line[6:]))

            assert len(frames) >= 2
            payload_text = json.dumps(frames)
            for secret in ("sse_dl_pw", "sse_dl_tok", "sse_fail_tok", r"C:\secret\dir"):
                assert secret not in payload_text
            assert "[REDACTED]" in payload_text
            assert frames[-1]["stage"] == "failed"
            assert frames[-1].get("error_message")
            assert "sse_fail_tok" not in frames[-1]["error_message"]
        finally:
            with job_manager._registry_lock:
                job_manager._active_jobs.pop(job_id, None)
