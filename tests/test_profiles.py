"""Automated Tests for SONORA Download Profiles (Phase 5 / Feature 1).

Covers profile taxonomy, yt-dlp option builders, database schema persistence,
job execution pipelines (including Raw Video .mp4 and Audiophile .flac),
API endpoint validation, and file delivery MIME mappings.
"""

import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.core.constants import PROFILE_TAXONOMY, AudioFormat, DownloadProfile
from app.db.database import get_db, get_db_read, get_db_write
from app.db.repository import create_job, get_job, init_db, update_job_status
from app.engine.archive_packager import MEDIA_EXTENSIONS, create_playlist_zip
from app.engine.ytdlp_engine import build_ydl_options
from app.main import app
from app.services.job_manager import JobManager, job_manager

client = TestClient(app)


class TestDownloadProfileTaxonomy:
    """Verifies profile definitions and taxonomy specifications."""

    def test_all_expected_profiles_exist(self) -> None:
        """Verifies the four required download profiles exist in the enum."""
        assert DownloadProfile.AUDIOPHILE.value == "audiophile"
        assert DownloadProfile.STANDARD.value == "standard"
        assert DownloadProfile.SPACE_SAVER.value == "space_saver"
        assert DownloadProfile.RAW_VIDEO.value == "raw_video"

    def test_profile_taxonomy_semantics(self) -> None:
        """Verifies technical semantics defined for each profile."""
        audiophile = PROFILE_TAXONOMY[DownloadProfile.AUDIOPHILE]
        assert audiophile.extension == "flac"
        assert not audiophile.is_video
        assert audiophile.audio_format == AudioFormat.FLAC

        standard = PROFILE_TAXONOMY[DownloadProfile.STANDARD]
        assert standard.extension == "mp3"
        assert not standard.is_video
        assert standard.bitrate_kbps == "320"

        space_saver = PROFILE_TAXONOMY[DownloadProfile.SPACE_SAVER]
        assert space_saver.extension == "m4a"
        assert not space_saver.is_video
        assert space_saver.bitrate_kbps == "128"

        raw_video = PROFILE_TAXONOMY[DownloadProfile.RAW_VIDEO]
        assert raw_video.extension == "mp4"
        assert raw_video.is_video


class TestYtdlpEngineProfiles:
    """Verifies yt-dlp options generation for each profile."""

    def test_audiophile_flac_options(self, tmp_path: Path) -> None:
        """Verifies audiophile profile generates FLAC extraction options."""
        opts = build_ydl_options(
            job_id="test_flac",
            temp_dir=tmp_path,
            profile=DownloadProfile.AUDIOPHILE,
        )
        assert opts["format"] == "bestaudio/best"
        postprocessors = opts.get("postprocessors", [])
        extract_pp = [pp for pp in postprocessors if pp.get("key") == "FFmpegExtractAudio"]
        assert len(extract_pp) == 1
        assert extract_pp[0]["preferredcodec"] == "flac"
        assert "merge_output_format" not in opts

    def test_standard_mp3_options(self, tmp_path: Path) -> None:
        """Verifies standard profile generates MP3 320 kbps options."""
        opts = build_ydl_options(
            job_id="test_std",
            temp_dir=tmp_path,
            profile=DownloadProfile.STANDARD,
        )
        assert opts["format"] == "bestaudio/best"
        postprocessors = opts.get("postprocessors", [])
        extract_pp = [pp for pp in postprocessors if pp.get("key") == "FFmpegExtractAudio"]
        assert len(extract_pp) == 1
        assert extract_pp[0]["preferredcodec"] == "mp3"
        assert extract_pp[0]["preferredquality"] == "320"

    def test_space_saver_m4a_options(self, tmp_path: Path) -> None:
        """Verifies space saver profile generates M4A 128 kbps options."""
        opts = build_ydl_options(
            job_id="test_saver",
            temp_dir=tmp_path,
            profile=DownloadProfile.SPACE_SAVER,
        )
        assert "bestaudio[ext=m4a]" in opts["format"]
        postprocessors = opts.get("postprocessors", [])
        extract_pp = [pp for pp in postprocessors if pp.get("key") == "FFmpegExtractAudio"]
        assert len(extract_pp) == 1
        assert extract_pp[0]["preferredcodec"] == "m4a"
        assert extract_pp[0]["preferredquality"] == "128"

    def test_raw_video_mp4_options(self, tmp_path: Path) -> None:
        """Verifies raw video profile merges to MP4 and omits audio extraction."""
        opts = build_ydl_options(
            job_id="test_video",
            temp_dir=tmp_path,
            profile=DownloadProfile.RAW_VIDEO,
        )
        assert "bestvideo[ext=mp4]+bestaudio[ext=m4a]" in opts["format"]
        assert opts.get("merge_output_format") == "mp4"
        postprocessors = opts.get("postprocessors", [])
        extract_pp = [pp for pp in postprocessors if pp.get("key") == "FFmpegExtractAudio"]
        assert len(extract_pp) == 0

    def test_backward_compatibility_without_profile(self, tmp_path: Path) -> None:
        """Verifies omitting profile preserves legacy target_format behavior."""
        opts = build_ydl_options(
            job_id="test_legacy",
            temp_dir=tmp_path,
            target_format="opus",
        )
        postprocessors = opts.get("postprocessors", [])
        extract_pp = [pp for pp in postprocessors if pp.get("key") == "FFmpegExtractAudio"]
        assert len(extract_pp) == 1
        assert extract_pp[0]["preferredcodec"] == "opus"


class TestDatabaseRepositoryProfile:
    """Verifies SQLite profile schema column, migration, and persistence."""

    def test_create_and_get_job_persists_profile(self, temp_db_path: Path) -> None:
        """Verifies creating a job with custom profile stores it in SQLite."""
        with patch.object(settings, "DB_PATH", temp_db_path):
            with get_db() as conn:
                init_db(conn)
                job = create_job(
                    conn=conn,
                    job_id="prof_job_1",
                    url="https://example.com/audio",
                    target_format="flac",
                    quality="lossless",
                    profile="audiophile",
                )
                assert job["profile"] == "audiophile"

                fetched = get_job(conn, "prof_job_1")
                assert fetched is not None
                assert fetched["profile"] == "audiophile"

    def test_default_profile_is_standard(self, temp_db_path: Path) -> None:
        """Verifies creating a job without explicit profile defaults to standard."""
        with patch.object(settings, "DB_PATH", temp_db_path):
            with get_db() as conn:
                init_db(conn)
                job = create_job(
                    conn=conn,
                    job_id="prof_job_2",
                    url="https://example.com/audio",
                    target_format="mp3_320",
                    quality="320",
                )
                assert job["profile"] == "standard"


class TestArchivePackagerMediaExtensions:
    """Verifies MEDIA_EXTENSIONS and packaging support video formats."""

    def test_media_extensions_includes_video_formats(self) -> None:
        """Verifies MEDIA_EXTENSIONS includes mp4, mkv, webm alongside audio."""
        assert ".mp4" in MEDIA_EXTENSIONS
        assert ".mkv" in MEDIA_EXTENSIONS
        assert ".webm" in MEDIA_EXTENSIONS
        assert ".mp3" in MEDIA_EXTENSIONS
        assert ".flac" in MEDIA_EXTENSIONS

    def test_create_playlist_zip_with_mp4_files(self, tmp_path: Path) -> None:
        """Verifies create_playlist_zip packages .mp4 files into a valid ZIP."""
        completed_dir = tmp_path / "test_completed_dir"
        completed_dir.mkdir(parents=True, exist_ok=True)
        (completed_dir / "001 - Video Track.mp4").write_bytes(b"dummy mp4 video content")
        (completed_dir / "002 - Video Track 2.mp4").write_bytes(b"dummy mp4 video 2 content")

        zip_path, total_size = create_playlist_zip(
            job_id="test_pack_video",
            job_completed_dir=completed_dir,
            playlist_title="Video Collection",
        )
        assert zip_path.exists()
        assert zip_path.suffix == ".zip"
        assert total_size > 0


class TestApiDownloadProfiles:
    """Verifies API endpoints for profile listing, submission, and delivery."""

    def test_list_profiles_endpoint(self) -> None:
        """Verifies GET /api/v1/profiles returns 4 profiles with valid taxonomy."""
        response = client.get("/api/v1/profiles")
        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "success"
        profile_list = data["data"]
        assert len(profile_list) == 4
        ids = {p["id"] for p in profile_list}
        assert ids == {"audiophile", "standard", "space_saver", "raw_video"}

    def test_submit_job_with_audiophile_profile(self, monkeypatch, mock_public_dns) -> None:
        """Verifies submitting a job with profile='audiophile'."""
        monkeypatch.setattr(job_manager._executor, "submit", MagicMock())

        payload = {
            "url": "https://www.youtube.com/watch?v=BaW_jenozKc",
            "profile": "audiophile",
        }
        res = client.post("/api/v1/jobs", json=payload)
        assert res.status_code == 201
        job_id = res.json()["data"]["job_id"]

        status_res = client.get(f"/api/v1/jobs/{job_id}")
        assert status_res.status_code == 200
        job_data = status_res.json()["data"]
        assert job_data["profile"] == "audiophile"
        assert job_data["format"] == "flac"

    def test_submit_job_with_raw_video_profile(self, monkeypatch, mock_public_dns) -> None:
        """Verifies submitting a job with profile='raw_video'."""
        monkeypatch.setattr(job_manager._executor, "submit", MagicMock())

        payload = {
            "url": "https://www.youtube.com/watch?v=BaW_jenozKc",
            "profile": "raw_video",
        }
        res = client.post("/api/v1/jobs", json=payload)
        assert res.status_code == 201
        job_id = res.json()["data"]["job_id"]

        status_res = client.get(f"/api/v1/jobs/{job_id}")
        assert status_res.status_code == 200
        job_data = status_res.json()["data"]
        assert job_data["profile"] == "raw_video"
        assert job_data["format"] == "mp4"

    def test_submit_job_with_space_saver_profile(self, monkeypatch, mock_public_dns) -> None:
        """Verifies submitting a job with profile='space_saver'."""
        monkeypatch.setattr(job_manager._executor, "submit", MagicMock())

        payload = {
            "url": "https://www.youtube.com/watch?v=BaW_jenozKc",
            "profile": "space_saver",
        }
        res = client.post("/api/v1/jobs", json=payload)
        assert res.status_code == 201
        job_id = res.json()["data"]["job_id"]

        status_res = client.get(f"/api/v1/jobs/{job_id}")
        assert status_res.status_code == 200
        job_data = status_res.json()["data"]
        assert job_data["profile"] == "space_saver"
        assert job_data["format"] == "m4a"
        assert job_data["quality"] == "128"

    def test_submit_job_default_profile_is_standard(self, monkeypatch, mock_public_dns) -> None:
        """Verifies omitting profile defaults to standard MP3 320 kbps."""
        monkeypatch.setattr(job_manager._executor, "submit", MagicMock())

        payload = {
            "url": "https://www.youtube.com/watch?v=BaW_jenozKc",
        }
        res = client.post("/api/v1/jobs", json=payload)
        assert res.status_code == 201
        job_id = res.json()["data"]["job_id"]

        status_res = client.get(f"/api/v1/jobs/{job_id}")
        assert status_res.status_code == 200
        job_data = status_res.json()["data"]
        assert job_data["profile"] == "standard"
        assert job_data["format"] == "mp3_320"

    def test_submit_job_invalid_profile_returns_422(self) -> None:
        """Verifies submitting an invalid profile string returns 422 Unprocessable Entity."""
        payload = {
            "url": "https://www.youtube.com/watch?v=BaW_jenozKc",
            "profile": "non_existent_profile",
        }
        res = client.post("/api/v1/jobs", json=payload)
        assert res.status_code == 422
        errors = res.json().get("detail", [])
        assert any("profile" in str(err) for err in errors)


class TestJobManagerPipelineProfiles:
    """Verifies end-to-end pipeline execution with different media profiles."""

    @patch("app.services.job_manager.execute_download")
    def test_pipeline_executes_raw_video_profile(
        self, mock_exec: MagicMock, temp_db_path: Path, tmp_path: Path
    ) -> None:
        """Verifies pipeline successfully processes, tags, and delivers .mp4 video files."""
        def fake_download(job_id, url, temp_dir, **kwargs):
            video_file = temp_dir / "Sample Video.mp4"
            video_file.write_bytes(b"dummy mp4 video bytes")
            return {"title": "Sample Video", "uploader": "Video Creator"}

        mock_exec.side_effect = fake_download

        with patch.object(settings, "DB_PATH", temp_db_path):
            with get_db() as conn:
                init_db(conn)
            mgr = JobManager(max_workers=1)

            mock_addr = [(2, 1, 6, "", ("142.250.190.46", 443))]
            with patch("socket.getaddrinfo", return_value=mock_addr):
                job_id = mgr.submit_job(
                    url="https://www.youtube.com/watch?v=video123",
                    profile=DownloadProfile.RAW_VIDEO,
                )

            # Wait for completion
            deadline = 5.0
            completed = False
            start = time.time()
            while time.time() - start < deadline:
                with get_db_read() as conn:
                    job = get_job(conn, job_id)
                if job and job["status"] in ("completed", "failed"):
                    completed = True
                    break
                time.sleep(0.05)

            mgr.shutdown(wait=True)
            assert completed, "Job did not finish in time"
            assert job["status"] == "completed"
            assert job["profile"] == "raw_video"
            assert job["file_path"].endswith(".mp4")

    @patch("app.services.job_manager.execute_download")
    def test_pipeline_executes_audiophile_flac_profile(
        self, mock_exec: MagicMock, temp_db_path: Path, tmp_path: Path
    ) -> None:
        """Verifies pipeline successfully processes, tags, and delivers .flac files."""
        def fake_download(job_id, url, temp_dir, **kwargs):
            flac_file = temp_dir / "Acoustic Symphony.flac"
            flac_file.write_bytes(b"dummy flac audio bytes")
            return {"title": "Acoustic Symphony", "uploader": "Orchestra"}

        mock_exec.side_effect = fake_download

        with patch.object(settings, "DB_PATH", temp_db_path):
            with get_db() as conn:
                init_db(conn)
            mgr = JobManager(max_workers=1)

            mock_addr = [(2, 1, 6, "", ("142.250.190.46", 443))]
            with patch("socket.getaddrinfo", return_value=mock_addr):
                job_id = mgr.submit_job(
                    url="https://www.youtube.com/watch?v=flac123",
                    profile=DownloadProfile.AUDIOPHILE,
                )

            # Wait for completion
            deadline = 5.0
            completed = False
            start = time.time()
            while time.time() - start < deadline:
                with get_db_read() as conn:
                    job = get_job(conn, job_id)
                if job and job["status"] in ("completed", "failed"):
                    completed = True
                    break
                time.sleep(0.05)

            mgr.shutdown(wait=True)
            assert completed, "Job did not finish in time"
            assert job["status"] == "completed"
            assert job["profile"] == "audiophile"
            assert job["file_path"].endswith(".flac")


class TestFormatVsProfileResolutionRegression:
    """M18 regression tests verifying explicit formats are never overridden by Standard."""

    _PUBLIC_DNS = [(2, 1, 6, "", ("142.250.190.46", 443))]

    @pytest.mark.parametrize(
        (
            "format_code",
            "ui_quality",
            "expected_codec",
            "expected_pp_quality",
            "expected_db_profile",
        ),
        [
            ("m4a", "best", "m4a", None, "custom"),
            ("opus", "best", "opus", None, "custom"),
            ("mp3_256", "256", "mp3", "256", "custom"),
            ("mp3_vbr", "v0", "mp3", "0", "custom"),
            ("flac", "lossless", "flac", None, "audiophile"),
            ("mp3_320", "320", "mp3", "320", "standard"),
        ],
    )
    @pytest.mark.parametrize("submitted_profile", [None, "standard"])
    def test_api_format_chip_submissions_preserve_selected_format_and_engine_options(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        format_code: str,
        ui_quality: str,
        expected_codec: str,
        expected_pp_quality: str | None,
        expected_db_profile: str,
        submitted_profile: str | None,
    ) -> None:
        """All 6 UI format chips preserve output codec/quality in DB, dispatch, and yt-dlp."""
        captured_dispatch: list[dict[str, object]] = []

        def fake_submit(fn, *args, **kwargs):
            captured_dispatch.append(dict(kwargs))
            return MagicMock()

        monkeypatch.setattr(job_manager._executor, "submit", fake_submit)

        payload = {
            "url": "https://www.youtube.com/watch?v=BaW_jenozKc",
            "format": format_code,
            "quality": ui_quality,
            "profile": submitted_profile,
        }
        with patch("socket.getaddrinfo", return_value=self._PUBLIC_DNS):
            res = client.post("/api/v1/jobs", json=payload)

        assert res.status_code == 201, res.text
        job_id = res.json()["data"]["job_id"]

        status_res = client.get(f"/api/v1/jobs/{job_id}")
        assert status_res.status_code == 200
        job_data = status_res.json()["data"]
        assert job_data["format"] == format_code
        assert job_data["quality"] == ui_quality
        assert job_data["profile"] == expected_db_profile

        assert len(captured_dispatch) == 1
        dispatched = captured_dispatch[0]
        assert dispatched["target_format"] == format_code
        assert dispatched["quality"] == ui_quality

        opts = build_ydl_options(
            job_id=job_id,
            temp_dir=tmp_path,
            target_format=dispatched["target_format"],  # type: ignore[arg-type]
            profile=dispatched["profile"],  # type: ignore[arg-type]
            quality=dispatched["quality"],  # type: ignore[arg-type]
        )
        extract_pp = [
            pp for pp in opts.get("postprocessors", []) if pp.get("key") == "FFmpegExtractAudio"
        ]
        assert len(extract_pp) == 1
        assert extract_pp[0]["preferredcodec"] == expected_codec
        if expected_pp_quality is None:
            assert "preferredquality" not in extract_pp[0]
        else:
            assert extract_pp[0]["preferredquality"] == expected_pp_quality

    @pytest.mark.parametrize(
        ("format_code", "expected_quality", "expected_db_profile"),
        [
            ("m4a", "best", "custom"),
            ("opus", "best", "custom"),
            ("mp3_256", "256", "custom"),
            ("mp3_vbr", "v0", "custom"),
            ("flac", "lossless", "audiophile"),
        ],
    )
    def test_api_format_without_profile_or_quality_uses_format_defaults(
        self,
        monkeypatch: pytest.MonkeyPatch,
        format_code: str,
        expected_quality: str,
        expected_db_profile: str,
    ) -> None:
        """Omitting profile and quality preserves explicit format with matching default quality."""
        monkeypatch.setattr(job_manager._executor, "submit", MagicMock())

        payload = {
            "url": "https://www.youtube.com/watch?v=BaW_jenozKc",
            "format": format_code,
        }
        with patch("socket.getaddrinfo", return_value=self._PUBLIC_DNS):
            res = client.post("/api/v1/jobs", json=payload)

        assert res.status_code == 201, res.text
        job_id = res.json()["data"]["job_id"]
        job_data = client.get(f"/api/v1/jobs/{job_id}").json()["data"]
        assert job_data["format"] == format_code
        assert job_data["quality"] == expected_quality
        assert job_data["profile"] == expected_db_profile

    @pytest.mark.parametrize(
        (
            "profile_name",
            "expected_format",
            "expected_quality",
            "expected_codec",
            "expected_pp_quality",
            "is_video",
        ),
        [
            ("audiophile", "flac", "lossless", "flac", None, False),
            ("standard", "mp3_320", "320", "mp3", "320", False),
            ("space_saver", "m4a", "128", "m4a", "128", False),
            ("raw_video", "mp4", "best", None, None, True),
        ],
    )
    def test_all_preset_profiles_preserve_profile_semantics(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        profile_name: str,
        expected_format: str,
        expected_quality: str,
        expected_codec: str | None,
        expected_pp_quality: str | None,
        is_video: bool,
    ) -> None:
        """All 4 preset profiles persist canonical format/quality and yt-dlp options."""
        captured_dispatch: list[dict[str, object]] = []

        def fake_submit(fn, *args, **kwargs):
            captured_dispatch.append(dict(kwargs))
            return MagicMock()

        monkeypatch.setattr(job_manager._executor, "submit", fake_submit)

        payload = {
            "url": "https://www.youtube.com/watch?v=BaW_jenozKc",
            "profile": profile_name,
        }
        with patch("socket.getaddrinfo", return_value=self._PUBLIC_DNS):
            res = client.post("/api/v1/jobs", json=payload)

        assert res.status_code == 201, res.text
        job_id = res.json()["data"]["job_id"]
        job_data = client.get(f"/api/v1/jobs/{job_id}").json()["data"]
        assert job_data["profile"] == profile_name
        assert job_data["format"] == expected_format
        if is_video:
            assert job_data["quality"] == "best"
        else:
            assert job_data["quality"] == expected_quality

        dispatched = captured_dispatch[0]
        opts = build_ydl_options(
            job_id=job_id,
            temp_dir=tmp_path,
            target_format=dispatched["target_format"],  # type: ignore[arg-type]
            profile=dispatched["profile"],  # type: ignore[arg-type]
            quality=dispatched["quality"],  # type: ignore[arg-type]
        )
        extract_pp = [
            pp for pp in opts.get("postprocessors", []) if pp.get("key") == "FFmpegExtractAudio"
        ]
        if is_video:
            assert opts.get("merge_output_format") == "mp4"
            assert extract_pp == []
        else:
            assert len(extract_pp) == 1
            assert extract_pp[0]["preferredcodec"] == expected_codec
            if expected_pp_quality is None:
                assert "preferredquality" not in extract_pp[0]
            else:
                assert extract_pp[0]["preferredquality"] == expected_pp_quality

    @pytest.mark.parametrize(
        ("format_code", "expected_codec", "expected_quality"),
        [
            ("m4a", "m4a", None),
            ("opus", "opus", None),
            ("mp3_256", "mp3", "256"),
            ("mp3_vbr", "mp3", "0"),
            ("flac", "flac", None),
        ],
    )
    def test_build_ydl_options_does_not_let_standard_override_explicit_format(
        self,
        tmp_path: Path,
        format_code: str,
        expected_codec: str,
        expected_quality: str | None,
    ) -> None:
        """Direct build_ydl_options calls preserve explicit format even if STANDARD passed."""
        opts = build_ydl_options(
            job_id="direct_override_check",
            temp_dir=tmp_path,
            target_format=format_code,
            profile=DownloadProfile.STANDARD,
        )
        extract_pp = [
            pp for pp in opts.get("postprocessors", []) if pp.get("key") == "FFmpegExtractAudio"
        ]
        assert len(extract_pp) == 1
        assert extract_pp[0]["preferredcodec"] == expected_codec
        if expected_quality is None:
            assert "preferredquality" not in extract_pp[0]
        else:
            assert extract_pp[0]["preferredquality"] == expected_quality

    @pytest.mark.parametrize(
        ("format_code", "quality", "expected_ext"),
        [
            ("m4a", "best", ".m4a"),
            ("opus", "best", ".opus"),
            ("mp3_256", "256", ".mp3"),
            ("mp3_vbr", "v0", ".mp3"),
            ("flac", "lossless", ".flac"),
        ],
    )
    @patch("app.services.job_manager.execute_download")
    def test_job_manager_worker_preserves_explicit_format_without_standard_override(
        self,
        mock_exec: MagicMock,
        temp_db_path: Path,
        format_code: str,
        quality: str,
        expected_ext: str,
    ) -> None:
        """JobManager worker forwards exact explicit format and quality to execute_download."""
        received_calls: list[dict[str, object]] = []

        def fake_download(job_id, url, temp_dir, **kwargs):
            received_calls.append(dict(kwargs))
            (temp_dir / f"Sample Track{expected_ext}").write_bytes(b"dummy media bytes")
            return {"title": "Sample Track", "uploader": "Artist"}

        mock_exec.side_effect = fake_download

        with patch.object(settings, "DB_PATH", temp_db_path):
            with get_db() as conn:
                init_db(conn)
            mgr = JobManager(max_workers=1)
            try:
                with patch("socket.getaddrinfo", return_value=self._PUBLIC_DNS):
                    job_id = mgr.submit_job(
                        url="https://www.youtube.com/watch?v=BaW_jenozKc",
                        target_format=format_code,
                        quality=quality,
                        profile=DownloadProfile.STANDARD,
                    )
                ctx = mgr.get_active_context(job_id)
                if ctx and ctx.future:
                    ctx.future.result(timeout=5)
                with get_db_read() as conn:
                    job = get_job(conn, job_id)
            finally:
                mgr.shutdown(wait=True)

        assert job is not None
        assert job["status"] == "completed"
        assert job["format"] == format_code
        assert job["quality"] == quality
        assert len(received_calls) == 1
        assert received_calls[0]["target_format"] == format_code
        assert received_calls[0]["quality"] == quality
        if format_code == "flac":
            assert received_calls[0]["profile"] in (DownloadProfile.AUDIOPHILE, "audiophile")
        else:
            assert received_calls[0]["profile"] in ("custom", None)

    @pytest.mark.parametrize(
        ("submit_payload", "expected_format", "expected_quality", "expected_profile"),
        [
            (
                {
                    "url": "https://www.youtube.com/watch?v=BaW_jenozKc",
                    "format": "opus",
                    "quality": "best",
                    "profile": None,
                },
                "opus",
                "best",
                "custom",
            ),
            (
                {
                    "url": "https://www.youtube.com/watch?v=BaW_jenozKc",
                    "format": "m4a",
                    "quality": "best",
                    "profile": None,
                },
                "m4a",
                "best",
                "custom",
            ),
            (
                {
                    "url": "https://www.youtube.com/watch?v=BaW_jenozKc",
                    "profile": "space_saver",
                },
                "m4a",
                "128",
                "space_saver",
            ),
        ],
    )
    def test_retry_job_preserves_custom_format_and_preset_profile(
        self,
        monkeypatch: pytest.MonkeyPatch,
        submit_payload: dict[str, object],
        expected_format: str,
        expected_quality: str,
        expected_profile: str,
    ) -> None:
        """Retrying keeps custom M4A/Opus choices instead of resetting to Standard/Space Saver."""
        monkeypatch.setattr(job_manager._executor, "submit", MagicMock())

        with patch("socket.getaddrinfo", return_value=self._PUBLIC_DNS):
            res = client.post("/api/v1/jobs", json=submit_payload)
        assert res.status_code == 201, res.text
        orig_job_id = res.json()["data"]["job_id"]

        with get_db_write() as conn:
            update_job_status(conn, job_id=orig_job_id, status="failed", error_message="retry test")

        with patch("socket.getaddrinfo", return_value=self._PUBLIC_DNS):
            retry_res = client.post(f"/api/v1/jobs/{orig_job_id}/retry")
        assert retry_res.status_code == 200, retry_res.text
        retry_job_id = retry_res.json()["data"]["job_id"]

        retry_job = client.get(f"/api/v1/jobs/{retry_job_id}").json()["data"]
        assert retry_job["format"] == expected_format
        assert retry_job["quality"] == expected_quality
        assert retry_job["profile"] == expected_profile
