"""TDD Tests for M21 — Video Containers and Resolution Selection.

Verifies:
1. Metadata inspection exposes sorted, deduplicated available_video_heights (360..2160).
2. JobManager & POST /api/v1/jobs validate video_container (mp4, mkv, webm) and
   video_resolution (360p..2160p, best) while rejecting upscaling above available_heights
   and rejecting video options paired with audio-only profiles/formats.
3. execute_download receives exact video_container, video_resolution, and available_heights.
4. POST /api/v1/jobs/{id}/retry preserves video container and resolution settings.
5. Download endpoint serves .mp4 (video/mp4), .mkv (video/x-matroska), and .webm (video/webm)
   without colliding with .opus (audio/opus).
6. Frontend HTML/JS exposes and wires #video-options-panel, #video-container-select, and
   #video-resolution-select capped to available_video_heights.
"""

from pathlib import Path
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.core.constants import DownloadProfile
from app.db.database import get_db_write
from app.db.repository import create_job, update_job_status
from app.main import app
from app.services.job_manager import InvalidFormatException, JobManager, job_manager
from app.services.metadata_service import extract_metadata

client = TestClient(app)


class TestM21MetadataAndValidation:
    """Verifies metadata video height inspection and JobManager validation rules."""

    def test_extract_metadata_returns_sorted_deduped_video_heights(
        self, monkeypatch: pytest.MonkeyPatch, mock_public_dns: None
    ) -> None:
        raw_info = {
            "id": "vid_m21",
            "title": "4K Concert",
            "uploader": "Live Stage",
            "duration": 300,
            "formats": [
                {"acodec": "opus", "vcodec": "none", "abr": 160, "height": None},
                {"acodec": "none", "vcodec": "vp9", "height": 1080},
                {"acodec": "none", "vcodec": "avc1", "height": 360},
                {"acodec": "none", "vcodec": "vp9", "height": 1080},
                {"acodec": "none", "vcodec": "av01", "height": 720},
                {"acodec": "mp4a.40.2", "vcodec": "avc1", "height": 480},
            ],
        }
        monkeypatch.setattr(
            "app.services.metadata_service.extract_media_info", lambda *a, **k: raw_info
        )

        meta = extract_metadata("https://www.youtube.com/watch?v=m21_heights")
        assert meta["available_video_heights"] == [360, 480, 720, 1080]

    def test_resolve_format_and_profile_supports_mkv_webm_and_resolution(self) -> None:
        prof, fmt, qual = JobManager.resolve_format_and_profile(
            profile="raw_video",
            video_container="mkv",
            video_resolution="720p",
            available_heights=[360, 720, 1080],
        )
        assert prof == DownloadProfile.RAW_VIDEO.value
        assert fmt == "mkv"
        assert qual == "720p"

        prof2, fmt2, qual2 = JobManager.resolve_format_and_profile(
            target_format="webm",
            video_resolution=480,
            available_heights=[360, 480, 720],
        )
        assert prof2 == DownloadProfile.RAW_VIDEO.value
        assert fmt2 == "webm"
        assert qual2 == "480p"

    def test_resolve_format_and_profile_rejects_upscaling_and_audio_conflicts(self) -> None:
        with pytest.raises(InvalidFormatException, match="upscaling is prohibited"):
            JobManager.resolve_format_and_profile(
                profile="raw_video",
                video_container="mp4",
                video_resolution="1080p",
                available_heights=[360, 720],
            )

        with pytest.raises(InvalidFormatException, match="incompatible"):
            JobManager.resolve_format_and_profile(
                profile="audiophile",
                video_container="mkv",
            )

        with pytest.raises(InvalidFormatException, match="Video resolution"):
            JobManager.resolve_format_and_profile(
                target_format="mp3_320",
                video_resolution="720p",
            )


class TestM21ApiAndDelivery:
    """Verifies /jobs submission, pipeline wiring, retry, and video MIME delivery."""

    @pytest.mark.parametrize(
        ("container", "resolution", "expected_quality"),
        [
            ("mp4", "720p", "720p"),
            ("mkv", "1080", "1080p"),
            ("webm", "best", "best"),
        ],
    )
    def test_api_submit_video_container_and_resolution(
        self,
        monkeypatch: pytest.MonkeyPatch,
        mock_public_dns: None,
        container: str,
        resolution: str,
        expected_quality: str,
    ) -> None:
        mock_submit = MagicMock()
        monkeypatch.setattr(job_manager._executor, "submit", mock_submit)

        res = client.post(
            "/api/v1/jobs",
            json={
                "url": "https://www.youtube.com/watch?v=m21_api_vid",
                "profile": "raw_video",
                "video_container": container,
                "video_resolution": resolution,
                "available_heights": [360, 720, 1080],
            },
        )
        assert res.status_code == 201
        job_id = res.json()["data"]["job_id"]

        detail = client.get(f"/api/v1/jobs/{job_id}").json()["data"]
        assert detail["profile"] == "raw_video"
        assert detail["format"] == container
        assert detail["quality"] == expected_quality
        assert detail["media_type"] == "video"

        submit_kwargs = mock_submit.call_args.kwargs
        assert submit_kwargs["video_container"] == container
        assert submit_kwargs["video_resolution"] == (
            expected_quality if expected_quality != "best" else "best"
        )
        assert submit_kwargs["available_heights"] == [360, 720, 1080]

    def test_api_rejects_upscaling_or_invalid_video_container_with_400(
        self, monkeypatch: pytest.MonkeyPatch, mock_public_dns: None
    ) -> None:
        monkeypatch.setattr(job_manager._executor, "submit", MagicMock())
        res = client.post(
            "/api/v1/jobs",
            json={
                "url": "https://www.youtube.com/watch?v=m21_bad_res",
                "profile": "raw_video",
                "video_container": "mp4",
                "video_resolution": "2160p",
                "available_heights": [360, 720],
            },
        )
        assert res.status_code == 400
        assert res.json()["detail"]["code"] == "INVALID_FORMAT"

        res_bad_cont = client.post(
            "/api/v1/jobs",
            json={
                "url": "https://www.youtube.com/watch?v=m21_bad_cont",
                "profile": "raw_video",
                "video_container": "avi",
            },
        )
        assert res_bad_cont.status_code == 400
        assert res_bad_cont.json()["detail"]["code"] == "INVALID_FORMAT"

    def test_retry_preserves_video_container_and_resolution(
        self, monkeypatch: pytest.MonkeyPatch, mock_public_dns: None
    ) -> None:
        mock_submit = MagicMock()
        monkeypatch.setattr(job_manager._executor, "submit", mock_submit)

        res = client.post(
            "/api/v1/jobs",
            json={
                "url": "https://www.youtube.com/watch?v=m21_retry_vid",
                "profile": "raw_video",
                "video_container": "webm",
                "video_resolution": "720p",
                "available_heights": [360, 720],
            },
        )
        assert res.status_code == 201
        job_id = res.json()["data"]["job_id"]
        with get_db_write() as conn:
            update_job_status(conn, job_id, status="failed", error_message="Simulated fail")

        retry_res = client.post(f"/api/v1/jobs/{job_id}/retry")
        assert retry_res.status_code == 200
        new_id = retry_res.json()["data"]["job_id"]
        new_detail = client.get(f"/api/v1/jobs/{new_id}").json()["data"]
        assert new_detail["format"] == "webm"
        assert new_detail["quality"] == "720p"
        assert new_detail["profile"] == "raw_video"
        assert mock_submit.call_args.kwargs["video_container"] == "webm"
        assert mock_submit.call_args.kwargs["video_resolution"] == "720p"

    def test_pipeline_passes_video_options_to_execute_download(
        self, monkeypatch: pytest.MonkeyPatch, mock_public_dns: None, tmp_path: Path
    ) -> None:
        captured_calls: list[dict[str, object]] = []

        def fake_exec(job_id, url, temp_dir, **kwargs):
            captured_calls.append(kwargs)
            out_file = temp_dir / "Video Clip.mkv"
            out_file.write_bytes(b"\x1a\x45\xdf\xa3dummy mkv")
            return {"title": "Video Clip", "uploader": "Creator"}

        monkeypatch.setattr("app.services.job_manager.execute_download", fake_exec)
        monkeypatch.setattr("app.services.job_manager.tag_audio_file", lambda **kw: True)

        mgr = JobManager(max_workers=1)
        try:
            jid = mgr.submit_job(
                url="https://www.youtube.com/watch?v=m21_exec",
                profile="raw_video",
                video_container="mkv",
                video_resolution="720p",
                available_heights=[360, 720, 1080],
            )
            ctx = mgr.get_active_context(jid)
            if ctx and ctx.future:
                ctx.future.result(timeout=10.0)
        finally:
            mgr.shutdown(wait=True)

        assert len(captured_calls) == 1
        assert captured_calls[0]["video_container"] == "mkv"
        assert captured_calls[0]["video_resolution"] == "720p"
        assert captured_calls[0]["available_heights"] == [360, 720, 1080]

    @pytest.mark.parametrize(
        ("filename", "expected_mime"),
        [
            ("clip.mp4", "video/mp4"),
            ("clip.mkv", "video/x-matroska"),
            ("clip.webm", "video/webm"),
            ("track.opus", "audio/opus"),
        ],
    )
    def test_video_and_opus_mime_types_delivered_accurately(
        self, filename: str, expected_mime: str
    ) -> None:
        client.get("/")
        session_id = client.cookies.get(settings.SESSION_COOKIE_NAME)
        jid = f"m21-mime-{Path(filename).suffix.lstrip('.')}"
        job_dir = settings.COMPLETED_DIR / jid
        job_dir.mkdir(parents=True, exist_ok=True)
        target = job_dir / filename
        target.write_bytes(b"media bytes")

        with get_db_write() as conn:
            create_job(
                conn=conn,
                job_id=jid,
                url="https://www.youtube.com/watch?v=m21_mime",
                target_format=Path(filename).suffix.lstrip("."),
                quality="720p" if expected_mime.startswith("video/") else "best",
                profile="raw_video" if expected_mime.startswith("video/") else "custom",
                session_id=session_id,
            )
            update_job_status(conn, jid, status="completed", file_path=str(target), file_size=11)

        res = client.get(f"/api/v1/downloads/{jid}/file")
        assert res.status_code == 200
        assert res.headers["content-type"].startswith(expected_mime)


class TestM21FrontendVideoWiring:
    """Verifies HTML/JS controls for video container and resolution selection."""

    def test_frontend_exposes_and_wires_video_controls(self) -> None:
        html = client.get("/").text
        js = client.get("/static/js/app.js").text

        assert 'id="video-options-panel"' in html
        assert 'id="video-container-select"' in html
        assert 'id="video-resolution-select"' in html
        for c in ("mp4", "mkv", "webm"):
            assert f'value="{c}"' in html
        for h in ("2160", "1440", "1080", "720", "480", "360"):
            assert f'value="{h}"' in html

        assert "video-container-select" in js
        assert "video-resolution-select" in js
        assert "available_video_heights" in js
        assert "video_container" in js
        assert "video_resolution" in js
