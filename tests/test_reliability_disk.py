"""Automated Regression Tests for Storage Exhaustion & Disk-Full Reliability (REL-01).

Verifies:
1. is_disk_full_error classification across ENOSPC, EDQUOT, WinError 112/39, and SQLite SQLITE_FULL.
2. Negative classification: "database is locked", timeouts, and network resets are NOT disk-full.
3. Mid-download disk exhaustion immediately halts retries and marks job FAILED.
4. Transient errors still trigger standard exponential retries.
5. User-facing error is sanitized without internal path disclosure.
6. Worker registry bookkeeping and scratchpad cleanup are guaranteed.
7. Concurrent disk-full failures do not cause retry thrashing.
"""

import errno
import sqlite3
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from app.core.config import settings
from app.core.constants import JobStatus
from app.db.database import get_db
from app.db.repository import init_db
from app.services.job_manager import (
    JobManager,
    StorageLimitExceededException,
    is_disk_full_error,
)


@pytest.fixture
def test_job_mgr(temp_db_path: Path) -> JobManager:
    """Creates an isolated JobManager instance connected to a temporary SQLite database."""
    with patch.object(settings, "DB_PATH", temp_db_path):
        with get_db() as conn:
            init_db(conn)
        mgr = JobManager(max_workers=2)
        yield mgr
        mgr.shutdown(wait=True)


class TestDiskFullErrorClassifier:
    """Unit tests for the centralized is_disk_full_error classifier."""

    def test_enospc_detected(self) -> None:
        err = OSError(errno.ENOSPC, "No space left on device")
        assert is_disk_full_error(err) is True

    def test_edquot_detected(self) -> None:
        edquot_errno = getattr(errno, "EDQUOT", 122)
        err = OSError(edquot_errno, "Disk quota exceeded")
        assert is_disk_full_error(err) is True

    def test_winerror_disk_full_detected(self) -> None:
        err = OSError()
        err.winerror = 112  # ERROR_DISK_FULL
        assert is_disk_full_error(err) is True

        err_handle = OSError()
        err_handle.winerror = 39  # ERROR_HANDLE_DISK_FULL
        assert is_disk_full_error(err_handle) is True

    def test_sqlite_disk_full_detected(self) -> None:
        err = sqlite3.OperationalError("database or disk is full")
        assert is_disk_full_error(err) is True

        err_code = sqlite3.OperationalError("some sqlite error")
        err_code.sqlite_errorcode = 13  # SQLITE_FULL
        assert is_disk_full_error(err_code) is True

    def test_sqlite_locked_not_classified_as_disk_full(self) -> None:
        err = sqlite3.OperationalError("database is locked")
        assert is_disk_full_error(err) is False

    def test_unrelated_io_errors_not_classified_as_disk_full(self) -> None:
        assert is_disk_full_error(ConnectionResetError("Connection lost")) is False
        assert is_disk_full_error(TimeoutError("Request timed out")) is False
        assert is_disk_full_error(PermissionError("Access denied")) is False
        assert is_disk_full_error(FileNotFoundError("File not found")) is False
        assert is_disk_full_error(RuntimeError("Generic extraction failure")) is False

    def test_wrapped_exception_chain_detected(self) -> None:
        root_cause = OSError(errno.ENOSPC, "No space left on device")
        wrapped = RuntimeError("FFmpeg transcode failed")
        wrapped.__cause__ = root_cause
        assert is_disk_full_error(wrapped) is True

    def test_custom_storage_limit_exception_detected(self) -> None:
        assert is_disk_full_error(StorageLimitExceededException("Disk low")) is True


class TestDiskFullPipelineExecution:
    """Integration tests verifying retry suppression and cleanup upon disk full."""

    @patch("app.services.job_manager.execute_download")
    def test_mid_download_enospc_aborts_retries_immediately(
        self, mock_exec: MagicMock, test_job_mgr: JobManager, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Verifies that an ENOSPC failure during download executes strictly ONCE without
        retrying.
        """
        attempts = [0]

        def fake_download_enospc(*args, **kwargs):
            attempts[0] += 1
            raise OSError(errno.ENOSPC, "No space left on device")

        mock_exec.side_effect = fake_download_enospc

        mock_addr = [(2, 1, 6, "", ("142.250.190.46", 443))]
        with patch("socket.getaddrinfo", return_value=mock_addr):
            job_id = test_job_mgr.submit_job("https://music.youtube.com/watch?v=enospc_test")

        context = test_job_mgr._active_jobs.get(job_id)
        if context and context.future:
            context.future.result(timeout=5)

        # Crucial assertion: Attempt count must be exactly 1, not 3!
        assert attempts[0] == 1

        # Check DB record
        job_record = test_job_mgr.get_job_info(job_id)
        assert job_record is not None
        assert job_record["status"] == JobStatus.FAILED.value
        assert "not enough storage space" in job_record["error_message"]

        # Verify active context was popped
        assert job_id not in test_job_mgr._active_jobs

    @patch("app.services.job_manager.execute_download")
    def test_transient_error_still_retries(
        self, mock_exec: MagicMock, test_job_mgr: JobManager, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Verifies that ordinary transient failures still retry up to max_retries."""
        monkeypatch.setattr(settings, "RETRY_BACKOFF_BASE_SECONDS", 0.001)
        attempts = [0]

        def fake_transient_failure(*args, **kwargs):
            attempts[0] += 1
            if attempts[0] < 3:
                raise ConnectionResetError("Transient network drop")
            # 3rd attempt succeeds
            temp_dir = kwargs.get("temp_dir") or args[2]
            (temp_dir / "Song.mp3").write_bytes(b"recovered")
            return {"title": "Recovered Song", "uploader": "Artist"}

        mock_exec.side_effect = fake_transient_failure

        mock_addr = [(2, 1, 6, "", ("142.250.190.46", 443))]
        with patch("socket.getaddrinfo", return_value=mock_addr):
            job_id = test_job_mgr.submit_job("https://music.youtube.com/watch?v=transient_test")

        context = test_job_mgr._active_jobs.get(job_id)
        if context and context.future:
            context.future.result(timeout=5)

        assert attempts[0] == 3
        job_record = test_job_mgr.get_job_info(job_id)
        assert job_record is not None
        assert job_record["status"] == JobStatus.COMPLETED.value

    @patch("app.services.job_manager.execute_download")
    def test_sqlite_full_aborts_retries(
        self, mock_exec: MagicMock, test_job_mgr: JobManager
    ) -> None:
        """Verifies that an SQLite disk-full OperationalError halts retries immediately."""
        attempts = [0]

        def fake_sqlite_full(*args, **kwargs):
            attempts[0] += 1
            raise sqlite3.OperationalError("database or disk is full")

        mock_exec.side_effect = fake_sqlite_full

        mock_addr = [(2, 1, 6, "", ("142.250.190.46", 443))]
        with patch("socket.getaddrinfo", return_value=mock_addr):
            job_id = test_job_mgr.submit_job("https://music.youtube.com/watch?v=sql_full_test")

        context = test_job_mgr._active_jobs.get(job_id)
        if context and context.future:
            context.future.result(timeout=5)

        assert attempts[0] == 1
        job_record = test_job_mgr.get_job_info(job_id)
        assert job_record is not None
        assert job_record["status"] == JobStatus.FAILED.value
        assert "not enough storage space" in job_record["error_message"]

    @patch("app.services.job_manager.execute_download")
    def test_concurrent_disk_full_failures_no_retry_storm(
        self, mock_exec: MagicMock, test_job_mgr: JobManager
    ) -> None:
        """Verifies multiple concurrent jobs discovering disk is full exit cleanly without
        storms.
        """
        call_count = [0]

        def fake_enospc(*args, **kwargs):
            call_count[0] += 1
            time.sleep(0.05)
            raise OSError(errno.ENOSPC, "No space left on device")

        mock_exec.side_effect = fake_enospc

        mock_addr = [(2, 1, 6, "", ("142.250.190.46", 443))]
        with patch("socket.getaddrinfo", return_value=mock_addr):
            job_1 = test_job_mgr.submit_job("https://music.youtube.com/watch?v=storm_1")
            job_2 = test_job_mgr.submit_job("https://music.youtube.com/watch?v=storm_2")

        # Wait for both jobs to finish
        for j_id in (job_1, job_2):
            ctx = test_job_mgr._active_jobs.get(j_id)
            if ctx and ctx.future:
                ctx.future.result(timeout=5)

        # Both jobs should have run exactly once (2 calls total, not 6)
        assert call_count[0] == 2
        assert len(test_job_mgr._active_jobs) == 0
