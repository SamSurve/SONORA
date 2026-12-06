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

    def test_m39_redact_secrets_basic_dict_repr_socks_and_google_params(self) -> None:
        raw = (
            "Proxy socks5h://proxy_u:dummy_socks_pw@10.0.0.2:1080 "
            "headers={'Authorization': 'Basic dXNlcjpkdW1teV9wYXNz', "
            "'Proxy-Authorization': 'Bearer proxy_tok_999', "
            "'X-Api-Key': 'api_secret_val', "
            "'sonora_session_id': 'sess_dummy_12345678'} "
            "url=https://cdn.example/dl?api_key=k123&x-goog-signature=gsig9&id=42"
        )
        cleaned = redact_secrets(raw)
        for secret in (
            "dummy_socks_pw",
            "proxy_u:",
            "dXNlcjpkdW1teV9wYXNz",
            "proxy_tok_999",
            "api_secret_val",
            "sess_dummy_12345678",
            "k123",
            "gsig9",
        ):
            assert secret not in cleaned
        assert "socks5h://***:***@" in cleaned
        assert "id=42" in cleaned

    def test_m39_setup_logging_preserves_existing_handlers_and_redacts_debug_info(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        import io

        from app.core.logging import install_secret_redaction_filters, setup_logging

        root = logging.getLogger()
        orig_handlers = list(root.handlers)
        orig_level = root.level
        stream = io.StringIO()
        custom_handler = logging.StreamHandler(stream)
        root.handlers = [custom_handler, caplog.handler]

        private_logger = logging.getLogger("app.m39_non_prop")
        orig_prop = private_logger.propagate
        orig_priv_handlers = list(private_logger.handlers)
        priv_stream = io.StringIO()
        priv_handler = logging.StreamHandler(priv_stream)
        private_logger.handlers = [priv_handler]
        private_logger.propagate = False
        try:
            caplog.set_level(logging.DEBUG)
            setup_logging(level="DEBUG")
            assert custom_handler in root.handlers
            assert caplog.handler in root.handlers

            test_logger = logging.getLogger("app.m39_test")
            test_logger.debug(
                "Proxy http://u1:pw_debug@proxy.test:8080 url=https://ex.com?token=tok_dbg"
            )
            test_logger.info("Cookie: sonora_session_id=sess_info_secret_999")
            private_logger.info("NonProp http://u2:pw_priv@proxy.test:8080")

            # Installing filters dynamically on root/named loggers never replaces handlers
            install_secret_redaction_filters()
            assert private_logger.handlers == [priv_handler]

            for captured in (stream.getvalue(), caplog.text, priv_stream.getvalue()):
                assert "pw_debug" not in captured
                assert "tok_dbg" not in captured
                assert "sess_info_secret_999" not in captured
                assert "pw_priv" not in captured
            assert "[REDACTED]" in stream.getvalue()
            assert "[REDACTED]" in caplog.text
            assert "http://***:***@" in priv_stream.getvalue()
        finally:
            private_logger.handlers = orig_priv_handlers
            private_logger.propagate = orig_prop
            root.handlers = orig_handlers
            root.setLevel(orig_level)

    def test_m39_redact_secrets_bypasses_and_anti_overredaction(self, monkeypatch) -> None:
        raw = (
            "EmptyUser https://:only_token@proxy.local:8080 "
            "Socks4a socks4a://u:socks4a_pw@proxy.local:1080 "
            "Frag https://cdn.example/v#access_token=frag_tok_123&v=2 "
            'JsonCookie {"Cookie": "note=it\'s; secret=cookie_val_99"} '
            "DictAuth {'Authorization': 'Bearer it\"inner_quote_tok'} "
            "BytesDict {b'Authorization': b'Bearer bytes_secret_123'} "
            "TupleHdr [('X-Api-Key', 'tuple_api_secret_99')] "
            "EncBearer Bearer tok%2Bencoded "
            "ColonBasic Basic user:raw_secret_pw "
            'QuotedSess sonora_session_id="quoted_sess_secret" '
            "EncSess sonora_session_id=ab%2Fencoded_sess_secret "
            "SignedSess sonora_session_id=prefix12.signed_secret "
            "ShortSess sonora_session_id=short12"
        )
        cleaned = redact_secrets(raw)
        for leak in (
            "only_token",
            "socks4a_pw",
            "frag_tok_123",
            "cookie_val_99",
            "inner_quote_tok",
            "bytes_secret_123",
            "tuple_api_secret_99",
            "tok%2Bencoded",
            "raw_secret_pw",
            "quoted_sess_secret",
            "encoded_sess_secret",
            "signed_secret",
            "short12",
        ):
            assert leak not in cleaned
        assert "v=2" in cleaned
        assert redact_secrets(cleaned) == cleaned

        # Dynamic configured SESSION_COOKIE_NAME is scrubbed across kv, dict, and tuple reprs
        monkeypatch.setattr(settings, "SESSION_COOKIE_NAME", "custom_sonora_sid")
        custom_raw = (
            "custom_sonora_sid=custom_val_77 "
            "{'custom_sonora_sid': 'custom_dict_88'} "
            "[('custom_sonora_sid', 'custom_tuple_99')]"
        )
        custom_clean = redact_secrets(custom_raw)
        assert "custom_val_77" not in custom_clean
        assert "custom_dict_88" not in custom_clean
        assert "custom_tuple_99" not in custom_clean
        assert custom_clean.count("[REDACTED]") == 3

        # Anti-over-redaction: benign prose and trailing diagnostic attributes stay intact
        assert (
            redact_secrets("Basic validation failed for mp3")
            == "Basic validation failed for mp3"
        )
        assert redact_secrets("Basic Authentication failed") == "Basic Authentication failed"
        assert redact_secrets("The bearer token expired") == "The bearer token expired"
        assert (
            redact_secrets("No authorization: upstream denied request")
            == "No authorization: upstream denied request"
        )
        assert (
            redact_secrets("Invalid cookie: expected valid value")
            == "Invalid cookie: expected valid value"
        )
        trailing_auth = redact_secrets(
            "Authorization: Bearer tok_123 status=502 endpoint=/api/v1/metadata"
        )
        assert "tok_123" not in trailing_auth
        assert "status=502 endpoint=/api/v1/metadata" in trailing_auth
        assert redact_secrets(trailing_auth) == trailing_auth

        trailing_cookie = redact_secrets("Cookie: a=1; b=2 status=502")
        assert "a=1" not in trailing_cookie
        assert "b=2" not in trailing_cookie
        assert "status=502" in trailing_cookie

    def test_m39_uvicorn_access_formatter_and_malformed_log_records(self) -> None:
        import io
        import logging.config

        import uvicorn.config

        from app.api.v1 import endpoints

        root = logging.getLogger()
        orig_handlers = list(root.handlers)
        orig_level = root.level
        acc_logger = logging.getLogger("uvicorn.access")
        orig_acc_handlers = list(acc_logger.handlers)
        orig_acc_prop = acc_logger.propagate
        orig_acc_level = acc_logger.level
        uv_logger = logging.getLogger("uvicorn")
        orig_uv_handlers = list(uv_logger.handlers)
        orig_uv_prop = uv_logger.propagate
        try:
            logging.config.dictConfig(uvicorn.config.LOGGING_CONFIG)
            acc_stream = io.StringIO()
            acc_logger.handlers[0].setStream(acc_stream)
            # Replicates ASGI lifespan calling get_job_manager() after Uvicorn logging setup
            endpoints.get_job_manager()

            acc_logger.info(
                '%s - "%s %s HTTP/%s" %d',
                "127.0.0.1:4321",
                "GET",
                "/api/v1/jobs?token=uvicorn_tok_secret",
                "1.1",
                200,
            )
            acc_out = acc_stream.getvalue()
            assert "uvicorn_tok_secret" not in acc_out
            assert "/api/v1/jobs?token=[REDACTED]" in acc_out
            assert "200 OK" in acc_out

            # Malformed %-format string must redact non-string args instead of leaking raw reprs
            redaction_filter = SecretRedactionFilter()
            bad_tuple_rec = logging.LogRecord(
                name="sonora",
                level=logging.ERROR,
                pathname=__file__,
                lineno=1,
                msg="Broken format %s %s",
                args=(RuntimeError("http://u:leaked_tuple_pw@proxy:8080"),),
                exc_info=None,
            )
            assert redaction_filter.filter(bad_tuple_rec) is True
            assert "leaked_tuple_pw" not in repr(bad_tuple_rec.args)
            assert "http://***:***@" in repr(bad_tuple_rec.args)

            bad_dict_rec = logging.LogRecord(
                name="sonora",
                level=logging.ERROR,
                pathname=__file__,
                lineno=1,
                msg="Missing key %(missing)s",
                args=({"detail": RuntimeError("Authorization: Bearer leaked_dict_tok")},),
                exc_info=None,
            )
            bad_dict_rec.args = {"detail": RuntimeError("Authorization: Bearer leaked_dict_tok")}
            assert redaction_filter.filter(bad_dict_rec) is True
            assert "leaked_dict_tok" not in repr(bad_dict_rec.args)
            assert "[REDACTED]" in repr(bad_dict_rec.args)

            # Malformed exc_info must not crash logging
            bad_exc_rec = logging.LogRecord(
                name="sonora",
                level=logging.ERROR,
                pathname=__file__,
                lineno=1,
                msg="Exc check",
                args=(),
                exc_info=None,
            )
            bad_exc_rec.exc_info = (  # type: ignore[assignment]
                RuntimeError,
                "bad_exc_tok?token=bad_exc_99",
                None,
            )
            assert redaction_filter.filter(bad_exc_rec) is True
            assert "bad_exc_99" not in (bad_exc_rec.exc_text or "")
        finally:
            uv_logger.handlers = orig_uv_handlers
            uv_logger.propagate = orig_uv_prop
            acc_logger.handlers = orig_acc_handlers
            acc_logger.propagate = orig_acc_prop
            acc_logger.setLevel(orig_acc_level)
            root.handlers = orig_handlers
            root.setLevel(orig_level)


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
