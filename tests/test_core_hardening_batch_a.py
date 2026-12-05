"""Unit and security tests for Batch A core hardening additions.

Covers config limits, video container/resolution validation + anti-upscale enforcement,
SecretRedactionFilter across messages and tracebacks, upload magic-byte checks,
SQLite LIKE escaping, and HTTP Range parsing.
"""

from __future__ import annotations

import logging

import pytest

from app.core.config import settings
from app.core.constants import (
    SUPPORTED_VIDEO_HEIGHTS,
    ErrorCode,
    MediaType,
    TrackStatus,
    VideoContainer,
    parse_and_validate_video_target,
)
from app.core.logging import SecretRedactionFilter, redact_secrets
from app.core.security import (
    InvalidURLException,
    escape_like_pattern,
    parse_http_range,
    validate_upload_magic_bytes,
)


class TestBatchAConfigAndConstants:
    def test_new_phase_b_settings_bounds_exist(self) -> None:
        assert settings.MAX_UPLOAD_BYTES > 0
        assert settings.MAX_ARCHIVE_BYTES > 0
        assert settings.MAX_ARCHIVE_ENTRIES > 0
        assert settings.MAX_DURATION_SECONDS > 0
        assert settings.MAX_FILESIZE_BYTES > 0
        assert settings.MAX_QUEUED_JOBS > 0
        assert settings.MAX_ACTIVE_JOBS_PER_SESSION > 0
        assert settings.MAX_SSE_PER_SESSION > 0
        assert settings.SSE_QUEUE_MAXSIZE > 0
        assert settings.MAX_SESSION_STORAGE_BYTES > 0
        assert settings.METADATA_RATE_LIMIT_PER_MINUTE > 0
        assert settings.DOWNLOAD_RATE_LIMIT_PER_MINUTE > 0

    def test_video_container_and_resolution_validation(self) -> None:
        assert {c.value for c in VideoContainer} == {"mp4", "mkv", "webm"}
        assert SUPPORTED_VIDEO_HEIGHTS == (360, 480, 720, 1080, 1440, 2160)
        assert {m.value for m in MediaType} == {"audio", "video", "archive"}
        assert TrackStatus.FAILED.value == "failed"
        assert ErrorCode.QUEUE_FULL.value == "QUEUE_FULL"

        assert parse_and_validate_video_target("mkv", "1080p", [720, 1080]) == ("mkv", 1080)
        assert parse_and_validate_video_target(VideoContainer.WEBM, 720, [720, 1080]) == (
            "webm",
            720,
        )
        assert parse_and_validate_video_target("mp4", "best", [720]) == ("mp4", None)

        with pytest.raises(ValueError, match="Unsupported video container"):
            parse_and_validate_video_target("avi", 720)
        with pytest.raises(ValueError, match="Unsupported video resolution"):
            parse_and_validate_video_target("mp4", 999)
        with pytest.raises(ValueError, match="upscaling is prohibited"):
            parse_and_validate_video_target("mp4", 2160, available_heights=[480, 720, 1080])


class TestSecretRedactionLogging:
    def test_redact_secrets_scrubs_proxy_tokens_headers_and_cookies(self) -> None:
        raw = (
            "Proxy http://alice:super_secret_pw@proxy.local:8080 failed on "
            "https://cdn.example/video?token=abc123&sig=xyz987&v=1 "
            "Authorization: Bearer eyJhbGciOiJIUzI1NiJ9 "
            "Cookie: sonora_session_id=session_token_abcdef123456"
        )
        cleaned = redact_secrets(raw)
        assert "super_secret_pw" not in cleaned
        assert "alice:" not in cleaned
        assert "abc123" not in cleaned
        assert "xyz987" not in cleaned
        assert "eyJhbGciOiJIUzI1NiJ9" not in cleaned
        assert "session_token_abcdef123456" not in cleaned
        assert "v=1" in cleaned

    def test_secret_redaction_filter_scrubs_messages_and_tracebacks(self) -> None:
        secret_filter = SecretRedactionFilter()
        try:
            raise RuntimeError("Upstream error http://bob:my_proxy_pw@proxy.host:3128/?token=tok99")
        except RuntimeError:
            import sys

            exc_info = sys.exc_info()

        rec = logging.LogRecord(
            name="sonora",
            level=logging.ERROR,
            pathname=__file__,
            lineno=1,
            msg="Download failed with cookie %s",
            args=("sonora_session_id=abcdef1234567890",),
            exc_info=exc_info,
        )
        assert secret_filter.filter(rec) is True
        formatter = logging.Formatter("%(message)s\n%(exc_text)s")
        rendered = formatter.format(rec)
        assert "my_proxy_pw" not in rendered
        assert "tok99" not in rendered
        assert "abcdef1234567890" not in rendered
        assert "[REDACTED]" in rendered


class TestUploadLikeAndRangeHelpers:
    @pytest.mark.parametrize(
        ("filename", "header"),
        [
            ("song.mp3", b"ID3\x03\x00\x00\x00\x00\x00\x00"),
            ("song.mp3", b"\xff\xfb\x90\x00" + b"\x00" * 8),
            ("track.m4a", b"\x00\x00\x00\x20ftypM4A \x00\x00\x00\x00"),
            ("track.aac", b"\xff\xf1\x50\x80\x00\x1f\xfc"),
            ("track.flac", b"fLaC\x00\x00\x00\x22"),
            ("track.wav", b"RIFF$\x00\x00\x00WAVEfmt "),
            ("track.ogg", b"OggS\x00\x02\x00\x00\x00\x00"),
            ("track.opus", b"OggS\x00\x02\x00\x00\x00\x00"),
            ("clip.mp4", b"\x00\x00\x00\x18ftypisom\x00\x00\x02\x00"),
            ("clip.mkv", b"\x1a\x45\xdf\xa3\x9f\x42\x86\x81"),
            ("clip.webm", b"\x1a\x45\xdf\xa3\x9f\x42\x86\x81"),
        ],
    )
    def test_validate_upload_magic_bytes_accepts_valid_headers(
        self, filename: str, header: bytes
    ) -> None:
        ext = validate_upload_magic_bytes(filename, header)
        assert filename.endswith(ext)

    def test_validate_upload_magic_bytes_rejects_spoofed_and_disallowed_files(self) -> None:
        with pytest.raises(InvalidURLException, match="Unsupported uploaded media extension"):
            validate_upload_magic_bytes("payload.exe", b"MZ\x90\x00\x03\x00")
        with pytest.raises(InvalidURLException, match="disallowed executable/markup"):
            validate_upload_magic_bytes("fake.mp3", b"<html><script>alert(1)</script></html>")
        with pytest.raises(InvalidURLException, match="do not match declared"):
            validate_upload_magic_bytes("fake.flac", b"OggS\x00\x02\x00\x00")

    def test_escape_like_pattern_escapes_wildcards(self) -> None:
        assert escape_like_pattern(r"100%_rock\mix") == r"100\%\_rock\\mix"

    def test_parse_http_range_valid_and_unsatisfiable(self) -> None:
        assert parse_http_range("bytes=0-99", 1000) == (0, 99)
        assert parse_http_range("bytes=500-", 1000) == (500, 999)
        assert parse_http_range("bytes=-200", 1000) == (800, 999)
        assert parse_http_range("bytes=-5000", 1000) == (0, 999)
        assert parse_http_range("bytes=0-5000", 1000) == (0, 999)
        assert parse_http_range("bytes=0-", 1) == (0, 0)

        for bad in (
            "bytes=1000-1001",
            "bytes=50-10",
            "bytes=0-1,2-3",
            "items=0-10",
            "bytes=-0",
            "bytes=+0-5",
            "bytes=-+5",
            "bytes=1_0-2_0",
            "bytes=0-2_0",
            "bytes=abc-def",
            "bytes=-",
            "bytes=",
        ):
            with pytest.raises(ValueError):
                parse_http_range(bad, 1000)

        with pytest.raises(ValueError, match="empty file"):
            parse_http_range("bytes=0-1", 0)

    def test_classify_and_normalize_media_type(self) -> None:
        from app.core.constants import classify_media_type, normalize_media_type

        assert normalize_media_type(None) is None
        assert normalize_media_type("") is None
        assert normalize_media_type("   ") is None
        assert normalize_media_type("AUDIO") == "audio"
        assert normalize_media_type(" Video ") == "video"
        assert normalize_media_type("archive") == "archive"
        with pytest.raises(ValueError, match="Unsupported media_type"):
            normalize_media_type("executable")

        assert classify_media_type(target_format="mp3_320", profile="standard") == "audio"
        assert classify_media_type(target_format="mp4", profile="raw_video") == "video"
        assert classify_media_type(target_format="mkv", profile="custom") == "video"
        assert classify_media_type(target_format="webm", profile="custom") == "video"
        assert classify_media_type(target_format="mp3_320", is_playlist=True) == "archive"
        assert (
            classify_media_type(
                target_format="mp3_320",
                file_path="/data/completed/j1/dir.v1/track_without_ext",
            )
            == "audio"
        )
        assert (
            classify_media_type(
                target_format="mp3_320",
                file_path="/data/completed/j1/bundle.zip",
            )
            == "archive"
        )
        assert (
            classify_media_type(
                target_format="mp4",
                file_path="/data/completed/j1/clip.webm",
            )
            == "video"
        )
