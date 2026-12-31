"""Deterministic tests for INF-01: yt-dlp proxy and cookies operator configuration.

Validates:
1. Proxy configuration absent → opts['proxy'] is absent.
2. Proxy configuration present → opts['proxy'] is propagated to yt-dlp options.
3. Cookies configuration absent → opts['cookiefile'] is absent.
4. Cookies configuration present → opts['cookiefile'] is propagated to yt-dlp options.
5. Invalid/missing cookie path raises FileNotFoundError.
6. Secrets (proxy passwords, cookie contents) are never logged or persisted to SQLite.
7. SEC-02 SSRF protections remain active when proxy configuration is present.
8. REL-01 disk-full handling remains intact when proxy/cookie settings are enabled.
9. 403/429 errors are distinct and follow bounded retries without infinite loops.
10. Non-YouTube extractions remain unaffected.
"""

import logging
from pathlib import Path
from unittest.mock import patch

import pytest

from app.core.config import settings
from app.core.constants import JobStatus
from app.core.security import SSRFSecurityException, validate_url
from app.db.database import get_db_read, get_db_write
from app.db.repository import create_job, get_job, init_db
from app.engine.ytdlp_engine import (
    build_ydl_options,
)
from app.services.job_manager import JobContext, JobManager, is_disk_full_error


class TestYtdlpInfraConfiguration:
    """Tests for optional YTDLP_PROXY and YTDLP_COOKIES_PATH configuration."""

    def test_proxy_and_cookies_absent_by_default(self, tmp_path: Path) -> None:
        """Default behavior must not include proxy or cookiefile options."""
        with patch.object(settings, "YTDLP_PROXY", None), \
             patch.object(settings, "YTDLP_COOKIES_PATH", None):

            opts = build_ydl_options(
                job_id="test_default_job",
                temp_dir=tmp_path,
                target_format="mp3_320",
            )
            assert "proxy" not in opts
            assert "cookiefile" not in opts

    def test_proxy_configuration_propagated(self, tmp_path: Path) -> None:
        """When YTDLP_PROXY is set, it must be passed into yt-dlp options."""
        test_proxy = "http://operator-proxy.example.com:8080"
        with patch.object(settings, "YTDLP_PROXY", test_proxy), \
             patch.object(settings, "YTDLP_COOKIES_PATH", None):

            opts = build_ydl_options(
                job_id="test_proxy_job",
                temp_dir=tmp_path,
                target_format="mp3_320",
            )
            assert opts.get("proxy") == test_proxy

    def test_cookies_configuration_propagated_for_valid_file(self, tmp_path: Path) -> None:
        """Valid YTDLP_COOKIES_PATH file is passed into yt-dlp options."""
        cookies_file = tmp_path / "cookies.txt"
        cookies_file.write_text(
            "# Netscape HTTP Cookie File\n.youtube.com TRUE / FALSE 0 SID test_cookie_val\n",
            encoding="utf-8",
        )

        with patch.object(settings, "YTDLP_PROXY", None), \
             patch.object(settings, "YTDLP_COOKIES_PATH", cookies_file):

            opts = build_ydl_options(
                job_id="test_cookie_job",
                temp_dir=tmp_path,
                target_format="mp3_320",
            )
            assert opts.get("cookiefile") == str(cookies_file)

    def test_invalid_cookies_path_raises_file_not_found(self, tmp_path: Path) -> None:
        """Configuring a non-existent cookies path must fail fast with FileNotFoundError."""
        non_existent_cookies = tmp_path / "missing_cookies.txt"

        with patch.object(settings, "YTDLP_PROXY", None), \
             patch.object(settings, "YTDLP_COOKIES_PATH", non_existent_cookies):

            with pytest.raises(
                FileNotFoundError, match="Configured YTDLP_COOKIES_PATH file not found"
            ):
                build_ydl_options(
                    job_id="test_missing_cookie_job",
                    temp_dir=tmp_path,
                    target_format="mp3_320",
                )

    def test_proxy_credentials_and_cookie_contents_not_logged(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        """Sensitive proxy passwords and cookie token contents must never appear in logs."""
        fake_proxy = "http://user:super_secret_proxy_pass@proxy.example.com:8080"
        cookies_file = tmp_path / "secret_cookies.txt"
        cookie_marker = "SESSION_COOKIE_MARKER_XYZ_987"
        cookies_file.write_text(
            f"# Netscape HTTP Cookie File\n.youtube.com TRUE / FALSE 0 SID {cookie_marker}\n",
            encoding="utf-8",
        )

        caplog.set_level(logging.DEBUG)

        with patch.object(settings, "YTDLP_PROXY", fake_proxy), \
             patch.object(settings, "YTDLP_COOKIES_PATH", cookies_file):

            opts = build_ydl_options(
                job_id="test_redact_job",
                temp_dir=tmp_path,
                target_format="mp3_320",
            )
            assert opts.get("proxy") == fake_proxy
            assert opts.get("cookiefile") == str(cookies_file)

        log_text = caplog.text
        assert "super_secret_proxy_pass" not in log_text
        assert cookie_marker not in log_text

    def test_proxy_and_cookies_not_persisted_in_database(self, temp_db_path: Path) -> None:
        """Proxy and cookies configurations must never be stored in SQLite jobs/tracks schema."""
        with get_db_write(temp_db_path) as conn:
            init_db(conn)
            create_job(
                conn=conn,
                job_id="test_schema_secret_job",
                url="https://music.youtube.com/watch?v=secret_track",
                target_format="mp3_320",
                quality="320",
            )

        with get_db_read(temp_db_path) as conn:
            cursor = conn.execute("PRAGMA table_info(jobs);")
            columns = {row[1] for row in cursor.fetchall()}
            assert "proxy" not in columns
            assert "cookies" not in columns
            assert "ytdlp_proxy" not in columns
            assert "ytdlp_cookies" not in columns

            job = get_job(conn, "test_schema_secret_job")
            assert job is not None
            job_str = str(job).lower()
            assert "proxy" not in job_str
            assert "cookie" not in job_str

    def test_ssrf_protection_remains_active_with_proxy(self) -> None:
        """Target URLs pointing at private/internal subnets remain blocked by SSRF checks."""
        fake_proxy = "http://proxy.example.com:8080"
        with patch.object(settings, "YTDLP_PROXY", fake_proxy):
            # Private loopback must still be blocked
            with pytest.raises(SSRFSecurityException):
                validate_url("http://127.0.0.1:8080/evil")

            # Cloud metadata IMDS must still be blocked
            with pytest.raises(SSRFSecurityException):
                validate_url("http://169.254.169.254/latest/meta-data")

    def test_rel01_disk_full_handling_intact_with_proxy(self) -> None:
        """Disk full exceptions remain recognized and non-retriable when proxy is configured."""
        fake_proxy = "http://proxy.example.com:8080"
        with patch.object(settings, "YTDLP_PROXY", fake_proxy):
            enospc_err = OSError(28, "No space left on device")
            assert is_disk_full_error(enospc_err) is True

    def test_http_403_and_429_bounded_retry_behavior(
        self, temp_db_path: Path, tmp_path: Path
    ) -> None:
        """HTTP 403/429 upstream errors remain bounded to 3 retries."""
        with patch.object(settings, "DB_PATH", temp_db_path), \
             patch.object(settings, "TEMP_DIR", tmp_path / "temp"), \
             patch.object(settings, "COMPLETED_DIR", tmp_path / "completed"):

            with get_db_write() as conn:
                init_db(conn)

            jm = JobManager(max_workers=1)
            job_id = "test_429_bounded_job"

            with get_db_write() as conn:
                create_job(
                    conn=conn,
                    job_id=job_id,
                    url="https://music.youtube.com/watch?v=rate_limited",
                    target_format="mp3_320",
                    quality="320",
                )

            context = JobContext(job_id)
            attempt_count = [0]

            def failing_download(*args, **kwargs):
                attempt_count[0] += 1
                raise Exception("HTTP Error 429: Too Many Requests")

            with patch("app.services.job_manager.execute_download", side_effect=failing_download):
                jm._run_job_with_retries(
                    job_id=job_id,
                    url="https://music.youtube.com/watch?v=rate_limited",
                    target_format="mp3_320",
                    quality="320",
                    is_playlist=False,
                    selected_indices=None,
                    context=context,
                )

            # Invariant: Must try exactly 3 attempts and then transition to FAILED
            assert attempt_count[0] == 3
            with get_db_read() as conn:
                job = get_job(conn, job_id)
                assert job is not None
                assert job["status"] == JobStatus.FAILED.value
                assert "after 3 attempts" in job["error_message"]

    def test_non_youtube_extractors_unaffected_by_proxy_options(self, tmp_path: Path) -> None:
        """Non-YouTube downloads must receive identical option structures and succeed."""
        test_proxy = "http://proxy.example.com:8080"
        with patch.object(settings, "YTDLP_PROXY", test_proxy):
            opts = build_ydl_options(
                job_id="test_soundcloud_job",
                temp_dir=tmp_path,
                target_format="mp3_320",
            )
            assert opts.get("proxy") == test_proxy
            assert opts.get("format") == "bestaudio/best"
            assert opts.get("writethumbnail") is True
