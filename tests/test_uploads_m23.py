"""TDD Tests for M23 — User-Owned Media Upload and Conversion.

Verifies:
1. POST /api/v1/uploads/jobs accepts valid audio and video uploads, streams safely to
   isolated temp storage, verifies magic bytes + FFmpeg container probe, converts/remuxes,
   tags metadata, and serves downloadable output with session ownership.
2. Enforces MAX_UPLOAD_BYTES (HTTP 413 FILE_TOO_LARGE) with scratch cleanup.
3. Rejects spoofed magic bytes, executable/HTML headers, disallowed extensions, and
   corrupted payloads (HTTP 400).
4. Prevents filename path traversal and enforces session storage quota (507) + rate limits (429).
5. Frontend HTML/JS wires #media-upload-input and #upload-submit-btn to /api/v1/uploads/jobs.
"""

import subprocess
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.engine.ffmpeg_locator import get_ffmpeg_path
from app.main import app
from app.services.job_manager import job_manager

client = TestClient(app)


def _synth_wav_bytes(tmp_path: Path, name: str = "upload_tone.wav") -> bytes:
    ffmpeg_bin = get_ffmpeg_path()
    wav_path = tmp_path / name
    res = subprocess.run(  # noqa: S603
        [
            ffmpeg_bin,
            "-y",
            "-nostdin",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=1",
            str(wav_path),
        ],
        capture_output=True,
        text=True,
        shell=False,
        timeout=30,
    )
    assert res.returncode == 0, res.stderr
    return wav_path.read_bytes()


def _synth_mp4_bytes(tmp_path: Path, name: str = "upload_clip.mp4") -> bytes:
    ffmpeg_bin = get_ffmpeg_path()
    mp4_path = tmp_path / name
    res = subprocess.run(  # noqa: S603
        [
            ffmpeg_bin,
            "-y",
            "-nostdin",
            "-f",
            "lavfi",
            "-i",
            "testsrc=duration=1:size=320x240:rate=10",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=1",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-c:a",
            "aac",
            str(mp4_path),
        ],
        capture_output=True,
        text=True,
        shell=False,
        timeout=30,
    )
    assert res.returncode == 0, res.stderr
    return mp4_path.read_bytes()


def _wait_for_terminal(job_id: str, timeout: float = 15.0) -> dict[str, object]:
    deadline = time.time() + timeout
    while time.time() < deadline:
        res = client.get(f"/api/v1/jobs/{job_id}")
        assert res.status_code == 200
        data = res.json()["data"]
        if data["status"] in ("completed", "failed", "cancelled"):
            return data
        time.sleep(0.05)
    raise AssertionError(f"Upload job '{job_id}' did not finish within {timeout}s")


class TestM23UploadEndpointAndPipeline:
    """Verifies end-to-end upload conversion, security checks, and quotas."""

    def test_upload_wav_converts_tags_and_delivers_mp3_with_session_isolation(
        self, tmp_path: Path
    ) -> None:
        wav_bytes = _synth_wav_bytes(tmp_path)
        res = client.post(
            "/api/v1/uploads/jobs",
            files={"file": ("../../evil_path/my_recording.wav", wav_bytes, "audio/wav")},
            data={
                "format": "mp3_192",
                "quality": "192",
                "profile": "custom",
                "title": "Uploaded Acoustic",
                "artist": "Studio Owner",
                "album": "Demo Tape",
                "year": "2026",
            },
        )
        assert res.status_code == 201, res.text
        job_id = res.json()["data"]["job_id"]

        final = _wait_for_terminal(job_id)
        assert final["status"] == "completed", final.get("error_message")
        assert final["format"] == "mp3_192"
        assert final["title"] == "Uploaded Acoustic"
        assert final["artist"] == "Studio Owner"
        assert final["file_available"] is True

        dl = client.get(f"/api/v1/downloads/{job_id}/file")
        assert dl.status_code == 200
        assert dl.headers["content-type"].startswith("audio/mpeg")
        assert len(dl.content) > 0

        # Cross-session isolation must deny access with 404
        other = TestClient(app)
        assert other.get(f"/api/v1/jobs/{job_id}").status_code == 404
        assert other.get(f"/api/v1/downloads/{job_id}/file").status_code == 404

    def test_upload_mp4_remuxes_to_mkv_and_extracts_audio(self, tmp_path: Path) -> None:
        mp4_bytes = _synth_mp4_bytes(tmp_path)

        # 1. Video remux MP4 -> MKV
        res_vid = client.post(
            "/api/v1/uploads/jobs",
            files={"file": ("clip.mp4", mp4_bytes, "video/mp4")},
            data={
                "profile": "raw_video",
                "video_container": "mkv",
                "title": "Clip MKV",
            },
        )
        assert res_vid.status_code == 201, res_vid.text
        vid_id = res_vid.json()["data"]["job_id"]
        vid_done = _wait_for_terminal(vid_id)
        assert vid_done["status"] == "completed", vid_done.get("error_message")
        assert vid_done["media_type"] == "video"
        dl_vid = client.get(f"/api/v1/downloads/{vid_id}/file")
        assert dl_vid.status_code == 200
        assert dl_vid.headers["content-type"].startswith("video/x-matroska")

        # 2. Video -> MP3 audio extraction
        res_aud = client.post(
            "/api/v1/uploads/jobs",
            files={"file": ("clip.mp4", mp4_bytes, "video/mp4")},
            data={"format": "mp3_128", "quality": "128", "profile": "custom"},
        )
        assert res_aud.status_code == 201, res_aud.text
        aud_id = res_aud.json()["data"]["job_id"]
        aud_done = _wait_for_terminal(aud_id)
        assert aud_done["status"] == "completed", aud_done.get("error_message")
        assert aud_done["media_type"] == "audio"

    def test_upload_rejects_oversized_payload_with_413_and_cleans_temp(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(settings, "MAX_UPLOAD_BYTES", 1024)
        oversized = b"RIFF" + b"\x00" * 4 + b"WAVE" + (b"\x00" * 2048)

        res = client.post(
            "/api/v1/uploads/jobs",
            files={"file": ("too_big.wav", oversized, "audio/wav")},
            data={"format": "mp3_320", "quality": "320"},
        )
        assert res.status_code == 413
        assert res.json()["detail"]["code"] == "FILE_TOO_LARGE"
        # No dangling upload scratch files left behind
        assert list(settings.TEMP_DIR.iterdir()) == []

    @pytest.mark.parametrize(
        ("filename", "payload"),
        [
            ("payload.exe", b"MZ\x90\x00\x03\x00\x00\x00"),
            ("fake.mp3", b"<html><script>alert(1)</script></html>"),
            ("fake.flac", b"OggS\x00\x02\x00\x00\x00\x00"),
            ("corrupt.mp3", b"ID3\x03\x00\x00\x00\x00\x00\x00not_real_mpeg_frames"),
        ],
    )
    def test_upload_rejects_malicious_spoofed_or_corrupt_media_with_400(
        self, filename: str, payload: bytes
    ) -> None:
        res = client.post(
            "/api/v1/uploads/jobs",
            files={"file": (filename, payload, "application/octet-stream")},
            data={"format": "mp3_320", "quality": "320"},
        )
        assert res.status_code == 400
        assert res.json()["detail"]["code"] in ("UNSUPPORTED_MEDIA", "INVALID_FORMAT")
        assert list(settings.TEMP_DIR.iterdir()) == []

    def test_upload_enforces_session_storage_quota_and_rate_limit(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        wav_bytes = _synth_wav_bytes(tmp_path)

        # 1. Quota check -> 507
        monkeypatch.setattr(settings, "MAX_SESSION_STORAGE_BYTES", 100)
        res_quota = client.post(
            "/api/v1/uploads/jobs",
            files={"file": ("small.wav", wav_bytes, "audio/wav")},
            data={"format": "mp3_128", "quality": "128"},
        )
        assert res_quota.status_code == 507
        assert res_quota.json()["detail"]["code"] == "STORAGE_LIMIT_EXCEEDED"

        # 2. Rate limit check -> 429
        monkeypatch.setattr(settings, "MAX_SESSION_STORAGE_BYTES", 5 * 1024 * 1024 * 1024)
        job_manager.rate_limiter.reset()
        monkeypatch.setattr(settings, "RATE_LIMIT_PER_MINUTE", 1)
        res1 = client.post(
            "/api/v1/uploads/jobs",
            files={"file": ("first.wav", wav_bytes, "audio/wav")},
            data={"format": "mp3_128", "quality": "128"},
        )
        assert res1.status_code == 201
        _wait_for_terminal(res1.json()["data"]["job_id"])

        res2 = client.post(
            "/api/v1/uploads/jobs",
            files={"file": ("second.wav", wav_bytes, "audio/wav")},
            data={"format": "mp3_128", "quality": "128"},
        )
        assert res2.status_code == 429
        assert res2.json()["detail"]["code"] == "RATE_LIMIT_EXCEEDED"


class TestM23FrontendUploadWiring:
    """Verifies HTML/JS exposes and wires upload controls."""

    def test_frontend_wires_upload_panel(self) -> None:
        html = client.get("/").text
        js = client.get("/static/js/app.js").text

        assert 'id="upload-media-panel"' in html
        assert 'id="media-upload-input"' in html
        assert 'id="upload-submit-btn"' in html
        assert "/api/v1/uploads/jobs" in js
        assert "FormData" in js
        assert "media-upload-input" in js
        assert "upload-submit-btn" in js
