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
                    received_event = True
                    break

        assert received_event is True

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
