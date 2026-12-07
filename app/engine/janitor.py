"""Auralis Storage Lifecycle Management and Automated Janitor Daemon.

Manages isolated scratch/completed job directories, enforces disk space quotas,
and purges expired downloads via background TTL garbage collection.
"""

import logging
import os
import shutil
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.core.config import settings
from app.db.repository import get_expired_jobs, mark_job_expired

logger = logging.getLogger(__name__)


def get_job_temp_dir(job_id: str) -> Path:
    """Returns and ensures creation of an isolated temporary scratchpad for a job."""
    temp_dir = settings.TEMP_DIR / job_id
    temp_dir.mkdir(parents=True, exist_ok=True)
    return temp_dir


def get_job_completed_dir(job_id: str) -> Path:
    """Returns and ensures creation of an isolated directory for completed job files."""
    completed_dir = settings.COMPLETED_DIR / job_id
    completed_dir.mkdir(parents=True, exist_ok=True)
    return completed_dir


def _handle_remove_readonly(func: Any, path: str, exc_info: Any) -> None:
    """Error handler for shutil.rmtree to remove read-only attributes on Windows."""
    import stat

    try:
        os.chmod(path, stat.S_IWRITE)
        func(path)
    except OSError as chmod_err:
        logger.debug("Failed to reset read-only flag or remove '%s': %s", path, chmod_err)


def safe_rmtree(dir_path: Path, max_retries: int = 3) -> bool:
    """Recursively removes a directory with Windows read-only and lock-release retries."""
    if not dir_path.exists():
        return True

    for attempt in range(max_retries):
        try:
            shutil.rmtree(dir_path, onerror=_handle_remove_readonly)
            return not dir_path.exists()
        except OSError:
            if attempt < max_retries - 1:
                time.sleep(0.05 * (attempt + 1))
            else:
                try:
                    shutil.rmtree(dir_path, ignore_errors=True)
                except OSError as cleanup_err:
                    logger.debug(
                        "Fallback safe_rmtree cleanup warning on '%s': %s", dir_path, cleanup_err
                    )
    return not dir_path.exists()


def _resolve_confined_job_dir(base_dir: Path, job_id: str) -> Path | None:
    """Resolves an immediate job subdirectory inside base_dir, rejecting traversal or symlinks."""
    if (
        not isinstance(job_id, str)
        or not job_id
        or job_id.strip() != job_id
        or job_id in (".", "..")
        or any(sep in job_id for sep in ("/", "\\", "\x00"))
    ):
        logger.warning("Rejected unsafe job directory identifier: %r", job_id)
        return None

    try:
        base_resolved = base_dir.resolve()
        candidate = base_dir / job_id
        if candidate.is_symlink():
            logger.warning("Refusing to traverse symlink job directory: %s", candidate)
            return None
        resolved_candidate = candidate.resolve()
        if resolved_candidate.parent != base_resolved:
            logger.warning(
                "Rejected job directory outside storage root: '%s' not directly in '%s'",
                resolved_candidate,
                base_resolved,
            )
            return None
        return candidate
    except OSError as exc:
        logger.warning("Failed to resolve job directory for '%s': %s", job_id, exc)
        return None


def cleanup_job_temp_dir(job_id: str) -> bool:
    """Safely and recursively removes a job's temporary scratch directory."""
    temp_dir = _resolve_confined_job_dir(settings.TEMP_DIR, job_id)
    if temp_dir is None:
        return False
    if temp_dir.exists():
        try:
            success = safe_rmtree(temp_dir)
            if success:
                logger.debug("Cleaned up temp directory for job '%s': %s", job_id, temp_dir)
            return success
        except Exception as e:
            logger.warning("Error removing temp directory for job '%s': %s", job_id, e)
            return False
    return True


def cleanup_job_completed_dir(job_id: str) -> bool:
    """Safely removes a job's completed files directory."""
    completed_dir = _resolve_confined_job_dir(settings.COMPLETED_DIR, job_id)
    if completed_dir is None:
        return False
    if completed_dir.exists():
        try:
            success = safe_rmtree(completed_dir)
            if success:
                logger.info(
                    "Cleaned up completed directory for job '%s': %s", job_id, completed_dir
                )
            return success
        except Exception as e:
            logger.warning("Error removing completed directory for job '%s': %s", job_id, e)
            return False
    return True


def _sum_directory_bytes(dir_path: Path) -> int:
    """Safely sums sizes of regular non-symlink files confined within dir_path."""
    if not dir_path.exists() or dir_path.is_symlink() or not dir_path.is_dir():
        return 0

    total = 0
    try:
        resolved_root = dir_path.resolve()
        for root, _dirs, files in os.walk(dir_path, followlinks=False):
            root_path = Path(root)
            if root_path.is_symlink():
                continue
            for fname in files:
                fpath = root_path / fname
                try:
                    if fpath.is_symlink():
                        continue
                    resolved_file = fpath.resolve()
                    if not resolved_file.is_relative_to(resolved_root):
                        continue
                    if resolved_file.is_file():
                        total += resolved_file.stat().st_size
                except OSError:
                    continue
    except OSError:
        return total
    return total


def get_job_storage_bytes(job_id: str, file_path_str: str | None = None) -> int:
    """Computes actual disk bytes held by a job across temp and completed directories (M37)."""
    total = 0

    temp_dir = _resolve_confined_job_dir(settings.TEMP_DIR, job_id)
    if temp_dir is not None:
        total += _sum_directory_bytes(temp_dir)

    completed_dir = _resolve_confined_job_dir(settings.COMPLETED_DIR, job_id)
    if completed_dir is not None:
        total += _sum_directory_bytes(completed_dir)

    # Also account for legacy flat files stored directly under COMPLETED_DIR/{job_id}*
    if file_path_str and isinstance(file_path_str, str):
        try:
            candidate = Path(file_path_str)
            if not candidate.is_symlink():
                completed_root = settings.COMPLETED_DIR.resolve()
                resolved_file = candidate.resolve()
                if (
                    resolved_file.parent == completed_root
                    and resolved_file.is_file()
                    and job_id in resolved_file.name
                ):
                    total += resolved_file.stat().st_size
        except OSError:
            pass

    return total


def get_disk_free_bytes(target_path: Path | None = None) -> int | None:
    """Returns free filesystem bytes on target_path, or None if OS query fails."""
    check_dir = target_path or settings.COMPLETED_DIR
    check_dir.mkdir(parents=True, exist_ok=True)
    try:
        return int(shutil.disk_usage(check_dir).free)
    except Exception as e:
        logger.error("Failed to query disk free bytes on '%s': %s", check_dir, e)
        return None


def check_disk_space(target_path: Path | None = None, min_free_mb: int | None = None) -> bool:
    """Checks if the filesystem hosting media storage has sufficient free space.

    Args:
        target_path: Path to inspect (defaults to settings.COMPLETED_DIR).
        min_free_mb: Required free space in MB (defaults to settings.DISK_FREE_THRESHOLD_MB).

    Returns:
        True if free space >= min_free_mb, False otherwise.
    """
    check_dir = target_path or settings.COMPLETED_DIR
    check_dir.mkdir(parents=True, exist_ok=True)

    threshold_mb = min_free_mb if min_free_mb is not None else settings.DISK_FREE_THRESHOLD_MB
    threshold_bytes = threshold_mb * 1024 * 1024

    try:
        usage = shutil.disk_usage(check_dir)
        is_sufficient = usage.free >= threshold_bytes
        if not is_sufficient:
            logger.warning(
                "Disk space threshold breached on '%s': %d MB free < %d MB required.",
                check_dir,
                usage.free // (1024 * 1024),
                threshold_mb,
            )
        return is_sufficient
    except Exception as e:
        logger.error("Failed to query disk usage on '%s': %s", check_dir, e)
        return True  # Fallback gracefully if OS permissions block disk_usage


def run_janitor_cleanup() -> int:
    """Executes a complete cleanup cycle for expired downloads and orphan temporary files.

    Synchronizes with JobManager active worker registry to prevent deleting workspaces
    while background download/transcode workers hold open file handles.

    Returns:
        Number of expired jobs/directories purged.
    """
    purged_count = 0
    now_iso = datetime.now(UTC).isoformat()
    active_job_ids: set[str] = set()
    expired_jobs: list[dict[str, str]] = []

    # 1. Query active and expired jobs from DB + in-memory JobManager registry
    try:
        from app.db.database import get_db_read
        from app.db.repository import get_active_job_ids
        from app.services.job_manager import job_manager

        with get_db_read() as conn:
            db_active_ids = get_active_job_ids(conn)
            expired_jobs = get_expired_jobs(conn, before_iso=now_iso)

        mem_active_ids = job_manager.get_running_job_ids()
        active_job_ids = db_active_ids | mem_active_ids
    except Exception as e:
        logger.error("Janitor database scan encountered an error: %s", e)

    # 2. Perform filesystem deletions strictly for inactive expired jobs
    for job in expired_jobs:
        job_id = job["id"]
        # HARD INVARIANT (CONC-01): Never delete workspace while worker thread is active
        if job_id in active_job_ids:
            logger.debug(
                "Skipping Janitor purge for active/cancelling job '%s'", job_id
            )
            continue

        cleanup_job_completed_dir(job_id)
        cleanup_job_temp_dir(job_id)

        # Update database status in a short write transaction
        try:
            from app.db.database import get_db_write

            with get_db_write() as conn:
                mark_job_expired(conn, job_id)
            purged_count += 1
            logger.info(
                "Janitor purged expired job '%s' (expired at %s)",
                job_id,
                job.get("expires_at"),
            )
        except Exception as e:
            logger.error("Failed to mark job '%s' as expired in database: %s", job_id, e)

    # 3. Purge orphaned scratch folders in data/temp older than 30 minutes (excluding active jobs)
    now_ts = time.time()
    temp_cutoff_ts = now_ts - 1800  # 30 minutes
    if settings.TEMP_DIR.exists():
        for item in settings.TEMP_DIR.iterdir():
            if item.is_dir():
                if item.name in active_job_ids:
                    continue  # Strictly protect active worker workspaces
                try:
                    if item.stat().st_mtime < temp_cutoff_ts:
                        safe_rmtree(item)
                        logger.info("Janitor purged orphaned temp folder: %s", item)
                        purged_count += 1
                except Exception as e:
                    logger.debug("Could not inspect/remove temp folder '%s': %s", item, e)

    # 4. Purge orphaned completed folders older than TTL (excluding active jobs)
    completed_cutoff_ts = now_ts - (settings.JOB_TTL_MINUTES * 60)
    if settings.COMPLETED_DIR.exists():
        for item in settings.COMPLETED_DIR.iterdir():
            if item.is_dir():
                if item.name in active_job_ids:
                    continue  # Strictly protect active worker workspaces
                try:
                    if item.stat().st_mtime < completed_cutoff_ts:
                        safe_rmtree(item)
                        logger.info("Janitor purged orphaned completed folder: %s", item)
                        purged_count += 1
                except Exception as e:
                    logger.debug("Could not inspect/remove completed folder '%s': %s", item, e)

    return purged_count


class JanitorDaemon(threading.Thread):
    """Background daemon thread that periodically triggers storage cleanup."""

    def __init__(self, interval_seconds: int = 300) -> None:
        super().__init__(name="AuralisJanitorDaemon", daemon=True)
        self.interval_seconds = interval_seconds
        self._stop_event = threading.Event()

    def run(self) -> None:
        logger.info("Janitor daemon started with interval %ds.", self.interval_seconds)
        while not self._stop_event.is_set():
            try:
                run_janitor_cleanup()
            except Exception as e:
                logger.error("Unhandled exception in janitor cleanup cycle: %s", e)
            self._stop_event.wait(timeout=self.interval_seconds)
        logger.info("Janitor daemon stopped.")

    def stop(self) -> None:
        """Signals the daemon thread to terminate."""
        self._stop_event.set()
