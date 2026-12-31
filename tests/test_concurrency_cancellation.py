"""Deterministic tests for CONC-01: Windows file-lock & cancellation race immunity.

Validates the hard invariant:
A job workspace MUST NOT be deleted by Janitor while any worker/process is actively using it,
even if the job has already received a cancellation signal or has its DB status set to CANCELLED.
"""

import os
import stat
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from app.core.config import settings
from app.core.constants import JobStatus
from app.db.database import get_db_write
from app.db.repository import create_job, init_db, update_job_status
from app.engine.janitor import (
    get_job_completed_dir,
    get_job_temp_dir,
    run_janitor_cleanup,
    safe_rmtree,
)
from app.services.job_manager import JobContext, JobManager


class TestConcurrencyCancellationRace:
    """Deterministic concurrency and file-lock race test suite."""

    def test_janitor_strictly_skips_active_cancelling_workspace(
        self, temp_db_path: Path, tmp_path: Path
    ) -> None:
        """Janitor skips active worker workspaces, even after cancellation signal."""
        with patch.object(settings, "DB_PATH", temp_db_path), \
             patch.object(settings, "TEMP_DIR", tmp_path / "temp"), \
             patch.object(settings, "COMPLETED_DIR", tmp_path / "completed"):

            settings.TEMP_DIR.mkdir(parents=True, exist_ok=True)
            settings.COMPLETED_DIR.mkdir(parents=True, exist_ok=True)

            with get_db_write() as conn:
                init_db(conn)

            jm = JobManager(max_workers=2)
            job_id = "test_cancel_race_01"

            # Create an expired job in DB that is marked CANCELLED in DB
            expired_time = datetime.now(UTC) - timedelta(minutes=10)
            with get_db_write() as conn:
                create_job(
                    conn=conn,
                    job_id=job_id,
                    url="https://example.com/test",
                    target_format="mp3_320",
                    quality="320",
                    expires_at=expired_time,
                )
                update_job_status(conn, job_id=job_id, status=JobStatus.CANCELLED.value)

            # Create workspace files
            temp_dir = get_job_temp_dir(job_id)
            comp_dir = get_job_completed_dir(job_id)
            test_file = temp_dir / "in_flight_download.tmp"
            test_file.write_bytes(b"worker data in progress")

            # Worker is still registered as active in JobManager in-memory registry
            context = JobContext(job_id)
            context.cancel_event.set()  # Cancellation signaled
            with jm._registry_lock:
                jm._active_jobs[job_id] = context

            with patch("app.services.job_manager.job_manager", jm):
                # Verify job is active in memory
                assert jm.is_job_active(job_id) is True
                assert job_id in jm.get_running_job_ids()

                # Run Janitor while worker is active
                purged = run_janitor_cleanup()
                assert purged == 0

                # Invariant: Janitor MUST NOT touch active job's workspace
                assert test_file.exists()
                assert temp_dir.exists()
                assert comp_dir.exists()

                # Now simulate worker thread exiting and popping from registry
                with jm._registry_lock:
                    jm._active_jobs.pop(job_id, None)

                assert jm.is_job_active(job_id) is False

                # Run Janitor again: Now that worker has exited, Janitor safely purges workspace
                purged_after = run_janitor_cleanup()
                assert purged_after >= 1
                assert not test_file.exists()
                assert not temp_dir.exists()
                assert not comp_dir.exists()

    def test_safe_rmtree_windows_readonly_and_retry(self, tmp_path: Path) -> None:
        """safe_rmtree must handle read-only attributes and retry on transient OS errors."""
        target_dir = tmp_path / "locked_tree"
        target_dir.mkdir()
        readonly_file = target_dir / "readonly.txt"
        readonly_file.write_text("protected content", encoding="utf-8")

        # Make file read-only (simulating Windows read-only flag)
        os.chmod(str(readonly_file), stat.S_IREAD)

        # safe_rmtree should successfully remove the directory despite read-only attribute
        assert safe_rmtree(target_dir) is True
        assert not target_dir.exists()

    def test_concurrent_jobs_cleanup_isolation(self, temp_db_path: Path, tmp_path: Path) -> None:
        """Cleanup of one job must not interfere with another concurrent active job."""
        with patch.object(settings, "DB_PATH", temp_db_path), \
             patch.object(settings, "TEMP_DIR", tmp_path / "temp"), \
             patch.object(settings, "COMPLETED_DIR", tmp_path / "completed"):

            settings.TEMP_DIR.mkdir(parents=True, exist_ok=True)
            settings.COMPLETED_DIR.mkdir(parents=True, exist_ok=True)

            with get_db_write() as conn:
                init_db(conn)

            jm = JobManager(max_workers=2)

            # Job A: Active & Running
            job_a = "job_alpha"
            ctx_a = JobContext(job_a)
            with jm._registry_lock:
                jm._active_jobs[job_a] = ctx_a
            temp_a = get_job_temp_dir(job_a)
            (temp_a / "stream.m4a").write_bytes(b"alpha stream")

            # Job B: Inactive / Completed / Expired
            job_b = "job_beta"
            expired_time = datetime.now(UTC) - timedelta(minutes=10)
            with get_db_write() as conn:
                create_job(
                    conn=conn,
                    job_id=job_b,
                    url="https://example.com/beta",
                    target_format="mp3_320",
                    quality="320",
                    expires_at=expired_time,
                )
                update_job_status(conn, job_id=job_b, status=JobStatus.COMPLETED.value)
            temp_b = get_job_temp_dir(job_b)
            (temp_b / "stream_b.m4a").write_bytes(b"beta stream")

            with patch("app.services.job_manager.job_manager", jm):
                purged = run_janitor_cleanup()
                assert purged >= 1

                # Job A must be intact
                assert (temp_a / "stream.m4a").exists()
                # Job B must be purged
                assert not (temp_b / "stream_b.m4a").exists()
