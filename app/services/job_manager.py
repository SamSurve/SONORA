"""Auralis Job Management Service.

Coordinates background execution via ThreadPoolExecutor, persists lifecycle state in
SQLite, enforces cooperative cancellation tokens, manages retries, enforces quotas and rate limits,
and broadcasts progress events.
"""

import errno
import logging
import math
import re
import shutil
import sqlite3
import subprocess
import threading
import time
import uuid
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, NamedTuple

from app.core.config import settings
from app.core.constants import (
    MEDIA_EXTENSIONS,
    PROFILE_TAXONOMY,
    AudioFormat,
    DownloadProfile,
    JobStatus,
    TrackStatus,
    VideoContainer,
    classify_media_type,
    parse_and_validate_audio_target,
    parse_and_validate_video_target,
)
from app.core.logging import redact_secrets
from app.core.security import (
    InvalidURLException,
    SSRFSecurityException,
    validate_url,
)
from app.db.database import get_db_read, get_db_write
from app.db.repository import (
    ACTIVE_JOB_STATUSES,
    TERMINAL_JOB_STATUSES,
    add_track_to_job,
    build_stable_track_key,
    count_active_jobs_for_session,
    count_queued_jobs,
    create_job,
    decrement_track_retry_count,
    delete_job_record,
    delete_terminal_jobs_by_ids,
    detect_playlist_source,
    fail_unfinished_tracks_for_job,
    get_active_job_ids,
    get_job,
    get_job_ids_with_unfinished_tracks,
    get_job_queue_position,
    get_queued_job_positions,
    get_tracks_for_job,
    increment_track_retry_count,
    list_active_disk_reservations,
    list_session_storage_jobs,
    list_terminal_jobs_for_session,
    update_job_status,
    update_track_status,
    upsert_playlist_history,
    upsert_playlist_track_history,
)
from app.engine.archive_packager import (
    cleanup_stale_archive_temps,
    create_playlist_zip,
    merge_track_into_archive,
)
from app.engine.audio_tagger import (
    convert_audio,
    remux_or_convert_video,
    tag_audio_file,
)
from app.engine.ffmpeg_locator import get_ffmpeg_path
from app.engine.janitor import (
    check_disk_space,
    cleanup_job_completed_dir,
    cleanup_job_temp_dir,
    get_disk_free_bytes,
    get_job_completed_dir,
    get_job_storage_bytes,
    get_job_temp_dir,
)
from app.engine.sanitizer import format_track_filename, safe_path_join, sanitize_filename
from app.engine.ytdlp_engine import (
    DownloadCancelledException,
    ProgressEvent,
    execute_download,
)
from app.models.metadata import (
    MetadataOverride,
    save_artwork_to_isolated_temp,
    strip_control_characters,
)

logger = logging.getLogger(__name__)


def _parse_non_negative_int(value: Any) -> int | None:
    """Converts a numeric duration value into a non-negative integer, or returns None."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int | float) and value >= 0:
        return int(value)
    return None


def _extract_track_durations(
    info: dict[str, Any], selected_indices: list[int] | None = None
) -> dict[int, int]:
    """Maps playlist track indices to non-negative durations from yt-dlp info entries."""
    durations: dict[int, int] = {}
    entries = info.get("entries")
    if not isinstance(entries, list):
        return durations

    for pos, entry in enumerate(entries, start=1):
        if not isinstance(entry, dict):
            continue
        dur = _parse_non_negative_int(entry.get("duration"))
        if dur is None:
            continue
        raw_idx = entry.get("playlist_index")
        if isinstance(raw_idx, int) and not isinstance(raw_idx, bool) and raw_idx > 0:
            t_idx = raw_idx
        elif selected_indices and len(entries) == len(selected_indices):
            t_idx = selected_indices[pos - 1]
        else:
            t_idx = pos
        durations[t_idx] = dur
    return durations


def _format_storage_bytes(num_bytes: int) -> str:
    """Formats a byte count into a concise human-readable unit string."""
    value = max(0, int(num_bytes))
    if value < 1024:
        return f"{value} B"
    if value < 1024 * 1024:
        return f"{value / 1024:.1f} KB"
    if value < 1024 * 1024 * 1024:
        return f"{value / (1024 * 1024):.1f} MB"
    return f"{value / (1024 * 1024 * 1024):.2f} GB"


class StorageLimitExceededException(Exception):
    """Raised when server disk free space or per-session storage quota is exceeded."""

    def __init__(self, message: str, *, is_session_quota: bool = False) -> None:
        super().__init__(message)
        self.is_session_quota = is_session_quota


class PlaylistQuotaExceededException(Exception):
    """Raised when a playlist job exceeds maximum allowed track items."""


class RateLimitExceededException(Exception):
    """Raised when a client identity breaches submission rate limits."""


class QueueFullException(Exception):
    """Raised when global queued jobs or per-session active jobs limit is reached (M30)."""


class InvalidFormatException(ValueError):
    """Raised when target audio format, bitrate, or profile pairing is invalid."""


class JobNotFoundException(Exception):
    """Raised when a target job does not exist or is outside the caller's session."""


class JobConflictException(Exception):
    """Raised when an operation conflicts with an active, cancelling, or locked job."""


class CircuitBreakerOpenException(Exception):
    """Raised when the upstream/FFmpeg error circuit breaker is open."""

    def __init__(self, message: str, *, retry_after_seconds: int = 60) -> None:
        super().__init__(message)
        self.retry_after_seconds = max(1, int(retry_after_seconds))


class CircuitBreaker:
    """Thread-safe consecutive-failure circuit breaker with half-open probe gating (M44)."""

    def __init__(
        self,
        threshold: int = 5,
        cooldown_seconds: int = 60,
        threshold_resolver: Callable[[], int] | None = None,
        cooldown_resolver: Callable[[], int] | None = None,
        time_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        self._threshold = threshold
        self._cooldown_seconds = cooldown_seconds
        self._threshold_resolver = threshold_resolver
        self._cooldown_resolver = cooldown_resolver
        self._time_fn = time_fn
        self._lock = threading.Lock()
        self.state = "closed"
        self.consecutive_failures = 0
        self._open_until = 0.0
        self._half_open_in_flight = False

    @property
    def threshold(self) -> int:
        if self._threshold_resolver is not None:
            return int(self._threshold_resolver())
        return int(self._threshold)

    @property
    def cooldown_seconds(self) -> int:
        if self._cooldown_resolver is not None:
            return int(self._cooldown_resolver())
        return int(self._cooldown_seconds)

    def before_call(self) -> bool:
        """Permits execution or raises CircuitBreakerOpenException when open/probing.

        Returns True if this invocation claimed the single half-open probe slot.
        """
        if self.threshold <= 0:
            return False
        now = self._time_fn()
        with self._lock:
            if self.state == "closed":
                return False
            if self.state == "open":
                if now < self._open_until:
                    retry_after = max(1, math.ceil(self._open_until - now))
                    raise CircuitBreakerOpenException(
                        "Upstream media service is temporarily unavailable due to repeated "
                        f"failures. Please retry in {retry_after} seconds.",
                        retry_after_seconds=retry_after,
                    )
                self.state = "half_open"
                self._half_open_in_flight = True
                return True
            if self.state == "half_open":
                if self._half_open_in_flight:
                    retry_after = max(1, self.cooldown_seconds)
                    raise CircuitBreakerOpenException(
                        "Upstream media recovery probe is currently in progress. "
                        "Please retry shortly.",
                        retry_after_seconds=retry_after,
                    )
                self._half_open_in_flight = True
                return True
        return False

    def release_probe(self, claimed_probe: bool = True) -> None:
        """Releases a half-open probe slot aborted before upstream success/failure."""
        if not claimed_probe:
            return
        with self._lock:
            if self.state == "half_open":
                self._half_open_in_flight = False

    def record_success(self) -> None:
        """Resets failure counters and closes the circuit breaker."""
        with self._lock:
            self.state = "closed"
            self.consecutive_failures = 0
            self._open_until = 0.0
            self._half_open_in_flight = False

    def record_failure(self) -> None:
        """Increments failure tracking and opens the circuit when threshold is reached."""
        thresh = self.threshold
        if thresh <= 0:
            return
        cooldown = max(1, self.cooldown_seconds)
        now = self._time_fn()
        with self._lock:
            was_half_open = self.state == "half_open"
            self._half_open_in_flight = False
            if was_half_open:
                self.state = "open"
                self._open_until = now + cooldown
                logger.warning(
                    "Circuit breaker half-open probe failed; re-opening for %ds.", cooldown
                )
                return

            self.consecutive_failures += 1
            if self.consecutive_failures >= thresh:
                self.state = "open"
                self._open_until = now + cooldown
                logger.warning(
                    "Circuit breaker tripped OPEN after %d consecutive failures (cooldown=%ds).",
                    self.consecutive_failures,
                    cooldown,
                )

    def reset(self) -> None:
        """Resets the circuit breaker to clean closed state."""
        with self._lock:
            self.state = "closed"
            self.consecutive_failures = 0
            self._open_until = 0.0
            self._half_open_in_flight = False


DISK_FULL_ERRNOS = {
    errno.ENOSPC,  # 28: No space left on device
}
if hasattr(errno, "EDQUOT"):
    DISK_FULL_ERRNOS.add(errno.EDQUOT)  # 122: Disk quota exceeded
if hasattr(errno, "EFBIG"):
    DISK_FULL_ERRNOS.add(errno.EFBIG)  # 27: File too large

# Windows error codes: ERROR_DISK_FULL = 112, HANDLE_DISK_FULL = 39, FILE_SYSTEM_LIMITATION = 665
DISK_FULL_WINERRORS = {112, 39, 665}

DISK_FULL_MESSAGE_PATTERNS = (
    "no space left on device",
    "not enough space on the disk",
    "there is not enough space on the disk",
    "disk is full",
    "disk full",
    "database or disk is full",
    "space limit exceeded",
    "storage threshold breached",
    "storage limit exceeded",
)


def is_disk_full_error(exc: BaseException | None) -> bool:
    """Recursively checks if an exception or its causes indicate disk full or quota exhaustion.

    Distinguishes genuine storage exhaustion from ordinary transient errors, database locks,
    network dropouts, and unrelated I/O failures.
    """
    if exc is None:
        return False

    visited: set[int] = set()
    current: BaseException | None = exc

    while current is not None and id(current) not in visited:
        visited.add(id(current))

        # 1. Custom Sonora Storage Exceptions
        if isinstance(current, StorageLimitExceededException):
            return True

        # 2. Direct OSError with standard errno or winerror
        if isinstance(current, OSError):
            if current.errno in DISK_FULL_ERRNOS:
                return True
            winerror = getattr(current, "winerror", None)
            if winerror in DISK_FULL_WINERRORS:
                return True

        # 3. SQLite disk-full error codes (SQLITE_FULL = 13)
        if isinstance(current, sqlite3.OperationalError | sqlite3.DatabaseError):
            sqlite_code = getattr(current, "sqlite_errorcode", None)
            if sqlite_code == 13 or getattr(current, "sqlite_errorname", None) == "SQLITE_FULL":
                return True
            err_str = str(current).lower()
            if "database or disk is full" in err_str or "disk is full" in err_str:
                return True

        # 4. Message inspection for wrapped subprocess / tool errors (FFmpeg, yt-dlp, zipfile)
        msg = str(current).lower()
        if any(pattern in msg for pattern in DISK_FULL_MESSAGE_PATTERNS):
            if "database is locked" not in msg and "locked" not in msg:
                return True

        # 5. Handle ExceptionGroup (Python 3.11+)
        if hasattr(current, "exceptions"):
            for sub_exc in current.exceptions:
                if is_disk_full_error(sub_exc):
                    return True

        # Walk causal chain
        current = current.__cause__ or current.__context__

    return False


class RateLimitStatus(NamedTuple):
    """Structured admission and header metadata from a rate-limit check."""

    allowed: bool
    limit: int
    remaining: int
    reset_epoch: int
    retry_after: int


class RateLimiter:
    """Thread-safe rolling window rate limiter per client identity with bounded storage."""

    def __init__(
        self,
        max_requests: int = 10,
        window_seconds: int = 60,
        max_tracked_clients: int = 10000,
        max_requests_resolver: Callable[[], int] | None = None,
    ) -> None:
        self._max_requests = max_requests
        self._max_requests_resolver = max_requests_resolver
        self.window_seconds = window_seconds
        self.max_tracked_clients = max_tracked_clients
        self._history: dict[str, list[float]] = {}
        self._last_prune_time = time.time()
        self._linked_resets: list[Callable[[], None]] = []
        self._lock = threading.Lock()

    @property
    def max_requests(self) -> int:
        if self._max_requests_resolver is not None:
            return int(self._max_requests_resolver())
        return self._max_requests

    @max_requests.setter
    def max_requests(self, value: int) -> None:
        self._max_requests = int(value)
        self._max_requests_resolver = None

    @staticmethod
    def _normalize_client_id(client_id: str | None) -> str:
        """Normalizes empty/None client identifiers to a shared fail-closed key."""
        if isinstance(client_id, str):
            cleaned = client_id.strip()
            if cleaned:
                return cleaned
        return "__anonymous__"

    def link_reset(self, callback: Callable[[], None]) -> None:
        """Registers a dependent reset hook invoked when this limiter resets."""
        with self._lock:
            if callback not in self._linked_resets:
                self._linked_resets.append(callback)

    def _prune_expired_locked(self, cutoff: float) -> None:
        """Evicts expired client history records and bounds total client count."""
        stale_clients = [
            client_id
            for client_id, timestamps in self._history.items()
            if not timestamps or timestamps[-1] <= cutoff
        ]
        for client_id in stale_clients:
            self._history.pop(client_id, None)

        if len(self._history) > self.max_tracked_clients:
            sorted_clients = sorted(
                self._history.items(),
                key=lambda item: item[1][-1] if item[1] else 0.0,
            )
            excess = len(self._history) - self.max_tracked_clients
            for client_id, _ in sorted_clients[:excess]:
                self._history.pop(client_id, None)

    def prune(self, force: bool = False) -> None:
        """Explicitly purges expired client rate-limit histories."""
        now = time.time()
        cutoff = now - self.window_seconds
        with self._lock:
            if force or (now - self._last_prune_time >= self.window_seconds):
                self._prune_expired_locked(cutoff)
                self._last_prune_time = now

    def reset(self) -> None:
        """Clears all tracked client request histories and linked limiters."""
        with self._lock:
            self._history.clear()
            self._last_prune_time = time.time()
            linked = list(self._linked_resets)
        for callback in linked:
            callback()

    def consume(self, client_id: str | None) -> RateLimitStatus:
        """Consumes one rolling-window slot and returns structured header telemetry."""
        client_key = self._normalize_client_id(client_id)
        limit = max(0, int(self.max_requests))
        now = time.time()
        cutoff = now - self.window_seconds
        with self._lock:
            # Periodic or capacity-triggered cleanup to prevent unbounded memory growth
            if (
                now - self._last_prune_time >= self.window_seconds
                or len(self._history) >= self.max_tracked_clients
            ):
                self._prune_expired_locked(cutoff)
                self._last_prune_time = now

            timestamps = self._history.get(client_key, [])
            valid_timestamps = [t for t in timestamps if t > cutoff]
            if len(valid_timestamps) >= limit:
                self._history[client_key] = valid_timestamps
                oldest = valid_timestamps[0] if valid_timestamps else now
                reset_at = oldest + self.window_seconds
                retry_after = max(1, math.ceil(reset_at - now))
                return RateLimitStatus(
                    allowed=False,
                    limit=limit,
                    remaining=0,
                    reset_epoch=math.ceil(reset_at),
                    retry_after=retry_after,
                )

            valid_timestamps.append(now)
            self._history[client_key] = valid_timestamps
            if len(self._history) > self.max_tracked_clients:
                self._prune_expired_locked(cutoff)
            reset_at = valid_timestamps[0] + self.window_seconds
            remaining = max(0, limit - len(valid_timestamps))
            return RateLimitStatus(
                allowed=True,
                limit=limit,
                remaining=remaining,
                reset_epoch=math.ceil(reset_at),
                retry_after=0,
            )

    def is_allowed(self, client_id: str | None) -> bool:
        """Checks and records a rate-limited request without failing open on empty IDs."""
        return self.consume(client_id).allowed


class JobContext:
    """Thread-safe context tracking an active background job."""

    def __init__(self, job_id: str, request_id: str | None = None) -> None:
        self.job_id = job_id
        self.request_id = request_id
        self.cancel_event = threading.Event()
        self.future: Future[Any] | None = None
        self.listeners: list[Callable[[ProgressEvent], None]] = []
        self._lock = threading.Lock()
        self.last_event: ProgressEvent | None = None

    def add_listener(self, callback: Callable[[ProgressEvent], None]) -> None:
        with self._lock:
            if callback not in self.listeners:
                self.listeners.append(callback)
            last = self.last_event
        if last is not None:
            try:
                callback(last)
            except Exception as e:
                logger.debug("Replay listener callback exception for job '%s': %s", self.job_id, e)

    def remove_listener(self, callback: Callable[[ProgressEvent], None]) -> None:
        with self._lock:
            if callback in self.listeners:
                self.listeners.remove(callback)

    def emit(self, event: ProgressEvent) -> None:
        if isinstance(event.current_track, str):
            event.current_track = redact_secrets(event.current_track)
        with self._lock:
            self.last_event = event
            current_listeners = list(self.listeners)
        for listener in current_listeners:
            try:
                listener(event)
            except Exception as e:
                logger.debug("Listener callback exception for job '%s': %s", self.job_id, e)


class JobManager:
    """Manages background download jobs, concurrency limits, and persistence."""

    def __init__(self, max_workers: int | None = None) -> None:
        self.max_workers = max_workers or settings.MAX_CONCURRENT_WORKERS
        self._executor = ThreadPoolExecutor(
            max_workers=self.max_workers,
            thread_name_prefix="auralis-worker",
        )
        self._active_jobs: dict[str, JobContext] = {}
        self._registry_lock = threading.Lock()
        self._queued_order: list[str] = []
        self._queue_lock = threading.Lock()
        self._active_estimated_bytes: dict[str, int] = {}
        self._inflight_upload_reservations: dict[str, tuple[str | None, int]] = {}
        self._quota_lock = threading.RLock()
        self.rate_limiter = RateLimiter(
            max_requests=settings.RATE_LIMIT_PER_MINUTE,
            window_seconds=60,
            max_requests_resolver=lambda: settings.RATE_LIMIT_PER_MINUTE,
        )
        self.metadata_rate_limiter = RateLimiter(
            max_requests=settings.METADATA_RATE_LIMIT_PER_MINUTE,
            window_seconds=60,
            max_requests_resolver=lambda: settings.METADATA_RATE_LIMIT_PER_MINUTE,
        )
        self.download_rate_limiter = RateLimiter(
            max_requests=settings.DOWNLOAD_RATE_LIMIT_PER_MINUTE,
            window_seconds=60,
            max_requests_resolver=lambda: settings.DOWNLOAD_RATE_LIMIT_PER_MINUTE,
        )
        self.sse_rate_limiter = RateLimiter(
            max_requests=settings.DOWNLOAD_RATE_LIMIT_PER_MINUTE,
            window_seconds=60,
            max_requests_resolver=lambda: settings.DOWNLOAD_RATE_LIMIT_PER_MINUTE,
        )
        self.circuit_breaker = CircuitBreaker(
            threshold=settings.CIRCUIT_BREAKER_THRESHOLD,
            cooldown_seconds=settings.CIRCUIT_BREAKER_COOLDOWN_SECONDS,
            threshold_resolver=lambda: settings.CIRCUIT_BREAKER_THRESHOLD,
            cooldown_resolver=lambda: settings.CIRCUIT_BREAKER_COOLDOWN_SECONDS,
        )
        self._sse_connections_by_session: dict[str, int] = {}
        self._sse_lock = threading.Lock()
        self.rate_limiter.link_reset(self.metadata_rate_limiter.reset)
        self.rate_limiter.link_reset(self.download_rate_limiter.reset)
        self.rate_limiter.link_reset(self.sse_rate_limiter.reset)
        self.rate_limiter.link_reset(self.reset_sse_slots)
        self.rate_limiter.link_reset(self.circuit_breaker.reset)
        logger.info("JobManager initialized with %d worker threads.", self.max_workers)

        # Reconcile orphaned active jobs from previous process execution
        self.reconcile_startup_jobs()

    @property
    def worker_pool(self) -> ThreadPoolExecutor:
        """Exposes the active ThreadPoolExecutor for health/readiness probes."""
        return self._executor

    def ensure_worker_pool(self) -> None:
        """Recreates the worker ThreadPoolExecutor if it was previously shut down."""
        with self._registry_lock:
            if getattr(self._executor, "_shutdown", False):
                self._executor = ThreadPoolExecutor(
                    max_workers=self.max_workers,
                    thread_name_prefix="auralis-worker",
                )
                logger.info("Re-initialized JobManager worker pool (%d workers).", self.max_workers)

    def reset_sse_slots(self) -> None:
        """Clears active per-session SSE stream counters."""
        with self._sse_lock:
            self._sse_connections_by_session.clear()

    def acquire_sse_slot(self, session_id: str | None) -> bool:
        """Claims one concurrent SSE connection slot for a session up to MAX_SSE_PER_SESSION."""
        session_key = RateLimiter._normalize_client_id(session_id)
        max_slots = max(0, int(settings.MAX_SSE_PER_SESSION))
        with self._sse_lock:
            current = self._sse_connections_by_session.get(session_key, 0)
            if current >= max_slots:
                return False
            self._sse_connections_by_session[session_key] = current + 1
            return True

    def release_sse_slot(self, session_id: str | None) -> None:
        """Releases one concurrent SSE connection slot for a session safely."""
        session_key = RateLimiter._normalize_client_id(session_id)
        with self._sse_lock:
            current = self._sse_connections_by_session.get(session_key, 0)
            if current <= 1:
                self._sse_connections_by_session.pop(session_key, None)
            else:
                self._sse_connections_by_session[session_key] = current - 1

    @staticmethod
    def _record_playlist_history_locked(
        *,
        conn: sqlite3.Connection,
        session_id: str,
        job_id: str,
        url: str,
        title: str | None,
        uploader: str | None,
        thumbnail_url: str | None,
        archive_path: str | None,
        raw_info: dict[str, Any] | None = None,
    ) -> None:
        """Persists playlist & per-track download history after successful completion."""
        if not isinstance(session_id, str) or not session_id.strip():
            return
        info_dict = raw_info or {}
        platform, source_pid, canonical_url = detect_playlist_source(
            url, raw_id=str(info_dict.get("id") or "") or None
        )
        now_iso = datetime.now(UTC).isoformat()
        pl_row = upsert_playlist_history(
            conn,
            session_id=session_id.strip(),
            platform=platform,
            source_playlist_id=source_pid,
            canonical_url=canonical_url,
            title=title,
            uploader=uploader,
            thumbnail_url=thumbnail_url,
            last_job_id=job_id,
            archive_path=archive_path,
            synced_at=now_iso,
            downloaded_at=now_iso,
        )
        entry_by_index: dict[int, dict[str, Any]] = {}
        for pos, entry in enumerate(info_dict.get("entries") or [], start=1):
            if not isinstance(entry, dict):
                continue
            raw_idx = entry.get("playlist_index")
            e_idx = int(raw_idx) if isinstance(raw_idx, int) and raw_idx >= 1 else pos
            entry_by_index[e_idx] = entry

        for t_row in get_tracks_for_job(conn, job_id):
            t_idx = int(t_row["track_index"])
            entry = entry_by_index.get(t_idx, {})
            src_id = (
                t_row.get("source_track_id")
                or (str(entry["id"]).strip() if entry.get("id") else None)
            )
            t_url = (
                t_row.get("track_url")
                or entry.get("webpage_url")
                or entry.get("url")
            )
            t_artist = (
                t_row.get("artist")
                or entry.get("artist")
                or entry.get("uploader")
                or uploader
            )
            t_title = str(t_row.get("track_title") or entry.get("title") or f"Track {t_idx}")
            t_dur = int(t_row.get("duration") or entry.get("duration") or 0)
            t_key = build_stable_track_key(
                platform,
                source_track_id=src_id,
                track_url=t_url,
                title=t_title,
                artist=t_artist,
                duration_seconds=t_dur,
            )
            t_status = "completed" if t_row["status"] == TrackStatus.COMPLETED.value else "failed"
            upsert_playlist_track_history(
                conn,
                playlist_id=str(pl_row["id"]),
                source_track_id=src_id,
                track_key=t_key,
                track_url=t_url,
                track_index=t_idx,
                title=t_title,
                artist=t_artist,
                duration_seconds=t_dur,
                status=t_status,
                file_path=archive_path if t_status == "completed" else None,
                error_message=t_row.get("error_message"),
                last_job_id=job_id,
                seen_at=now_iso,
                downloaded_at=now_iso if t_status == "completed" else None,
                is_present_online=True,
            )

    @staticmethod
    def _has_valid_completed_artifact(file_path_str: str | None) -> bool:
        """Returns True if file_path_str points to a non-empty file inside COMPLETED_DIR."""
        if not file_path_str or not isinstance(file_path_str, str):
            return False
        try:
            candidate = Path(file_path_str)
            if candidate.is_symlink():
                return False
            completed_root = settings.COMPLETED_DIR.resolve()
            resolved = candidate.resolve()
            return (
                resolved.is_relative_to(completed_root)
                and resolved.is_file()
                and resolved.stat().st_size > 0
            )
        except OSError:
            return False

    @staticmethod
    def _cleanup_retry_temp_dirs_for_job(job_id: str) -> None:
        """Removes any '{job_id}_retry_*' scratchpads inside TEMP_DIR."""
        if not settings.TEMP_DIR.exists():
            return
        prefix = f"{job_id}_retry_"
        try:
            for item in settings.TEMP_DIR.iterdir():
                if item.is_dir() and item.name.startswith(prefix):
                    cleanup_job_temp_dir(item.name)
        except OSError as exc:
            logger.debug("Retry temp cleanup scan warning for '%s': %s", job_id, exc)

    def reconcile_startup_jobs(self) -> int:
        """Reconciles non-terminal active jobs and unfinished tracks safely and idempotently.

        Marks orphaned active jobs and unfinished child tracks as FAILED while preserving
        valid terminal states, protecting completed files on disk, and leaving any live
        in-memory worker jobs untouched.
        """
        reconciled_count = 0
        running_ids = self.get_running_job_ids()
        with self._quota_lock:
            for tracked_id in list(self._active_estimated_bytes.keys()):
                if tracked_id not in running_ids:
                    self._active_estimated_bytes.pop(tracked_id, None)
            self._inflight_upload_reservations.clear()

        try:
            with get_db_read() as conn:
                orphaned_active_ids = get_active_job_ids(conn) - running_ids
                unfinished_track_job_ids = (
                    get_job_ids_with_unfinished_tracks(conn) - running_ids - orphaned_active_ids
                )

            for job_id in sorted(orphaned_active_ids):
                try:
                    has_valid_artifact = False
                    updated_job = False
                    with get_db_write() as conn:
                        job_row = get_job(conn, job_id)
                        if not job_row or job_row.get("status") in TERMINAL_JOB_STATUSES:
                            continue
                        has_valid_artifact = self._has_valid_completed_artifact(
                            job_row.get("file_path")
                        )
                        fail_unfinished_tracks_for_job(
                            conn,
                            job_id=job_id,
                            error_message="Job interrupted by server restart",
                        )
                        if has_valid_artifact:
                            update_job_status(
                                conn,
                                job_id=job_id,
                                status=JobStatus.COMPLETED.value,
                                progress=100,
                                speed=0.0,
                                eta=0,
                                error_message="Track retry interrupted by server restart",
                            )
                        else:
                            update_job_status(
                                conn,
                                job_id=job_id,
                                status=JobStatus.FAILED.value,
                                error_message="Job interrupted by server restart",
                            )
                        updated_job = True

                    if updated_job:
                        self._dequeue_job_order(job_id)
                        cleanup_job_temp_dir(job_id)
                        self._cleanup_retry_temp_dirs_for_job(job_id)
                        if not has_valid_artifact:
                            cleanup_job_completed_dir(job_id)
                        reconciled_count += 1
                        logger.info(
                            "Reconciled orphaned startup job '%s' -> %s.",
                            job_id,
                            JobStatus.COMPLETED.value
                            if has_valid_artifact
                            else JobStatus.FAILED.value,
                        )
                except Exception as e:
                    logger.error("Error reconciling startup job '%s': %s", job_id, e)

            for job_id in sorted(unfinished_track_job_ids):
                try:
                    updated_tracks = 0
                    with get_db_write() as conn:
                        job_row = get_job(conn, job_id)
                        if job_row and job_row.get("status") in ACTIVE_JOB_STATUSES:
                            continue
                        updated_tracks = fail_unfinished_tracks_for_job(
                            conn,
                            job_id=job_id,
                            error_message="Track interrupted by server restart",
                        )
                    if updated_tracks > 0:
                        cleanup_job_temp_dir(job_id)
                        self._cleanup_retry_temp_dirs_for_job(job_id)
                        reconciled_count += 1
                        logger.info(
                            "Reconciled %d unfinished child tracks for terminal job '%s'.",
                            updated_tracks,
                            job_id,
                        )
                except Exception as e:
                    logger.error(
                        "Error reconciling unfinished tracks for job '%s': %s", job_id, e
                    )

            # Purge any orphaned *_retry_* scratchpads and stale *.zip.tmp files for inactive jobs
            with get_db_read() as conn:
                still_active = get_active_job_ids(conn) | running_ids
            if settings.TEMP_DIR.exists():
                for item in settings.TEMP_DIR.iterdir():
                    if item.is_dir() and "_retry_" in item.name:
                        parent_job_id = item.name.split("_retry_", 1)[0]
                        if parent_job_id not in still_active:
                            cleanup_job_temp_dir(item.name)
            if settings.COMPLETED_DIR.exists():
                for item in settings.COMPLETED_DIR.iterdir():
                    if item.is_dir() and item.name not in still_active:
                        cleanup_stale_archive_temps(item)
        except Exception as e:
            logger.error("Failed to query orphaned startup jobs: %s", e)
        return reconciled_count

    _FORMAT_DEFAULT_QUALITY: dict[str, str] = {
        "mp3_320": "320",
        "mp3": "320",
        "mp3_256": "256",
        "mp3_vbr": "v0",
        "flac": "lossless",
        "m4a": "best",
        "native_m4a": "best",
        "opus": "best",
        "native_opus": "best",
        "wav": "lossless",
        "mp4": "best",
    }

    @classmethod
    def resolve_format_and_profile(
        cls,
        target_format: AudioFormat | str | None = None,
        quality: str | None = None,
        profile: DownloadProfile | str | None = None,
        video_container: VideoContainer | str | None = None,
        video_resolution: int | str | None = None,
        available_heights: list[int] | None = None,
    ) -> tuple[str, str, str]:
        """Resolves validated (profile, format, quality) strings for execution and DB."""
        fmt_raw: str | None = None
        if isinstance(target_format, AudioFormat):
            fmt_raw = target_format.value
        elif isinstance(target_format, str):
            fmt_raw = target_format.strip().lower()
            if not fmt_raw:
                raise InvalidFormatException("Target format cannot be empty.")

        qual_raw: str | None = None
        if isinstance(quality, str):
            qual_raw = quality.strip()
            if not qual_raw:
                raise InvalidFormatException("Target quality cannot be empty.")
        elif quality is not None:
            qual_raw = str(quality).strip()

        prof_enum: DownloadProfile | None = None
        if isinstance(profile, DownloadProfile):
            prof_enum = profile
        elif isinstance(profile, str):
            val = profile.strip().lower()
            if val and val != "custom":
                try:
                    prof_enum = DownloadProfile(val)
                except ValueError as exc:
                    valid_profiles = ", ".join(p.value for p in DownloadProfile)
                    raise InvalidFormatException(
                        f"Unsupported profile '{profile}'. Must be one of: {valid_profiles}."
                    ) from exc

        video_containers = {c.value for c in VideoContainer}
        v_cont_raw: str | None = None
        if isinstance(video_container, VideoContainer):
            v_cont_raw = video_container.value
        elif isinstance(video_container, str) and video_container.strip():
            v_cont_raw = video_container.strip().lower()
        elif video_container is not None:
            raise InvalidFormatException(f"Unsupported video container: {video_container!r}")

        v_res_raw: str | None = None
        if video_resolution is not None and str(video_resolution).strip():
            v_res_raw = str(video_resolution).strip()

        is_video_request = (
            prof_enum == DownloadProfile.RAW_VIDEO
            or v_cont_raw is not None
            or v_res_raw is not None
            or (fmt_raw in video_containers)
        )

        if is_video_request:
            if prof_enum in (DownloadProfile.AUDIOPHILE, DownloadProfile.SPACE_SAVER):
                raise InvalidFormatException(
                    f"Video options are incompatible with profile '{prof_enum.value}'."
                )
            if fmt_raw is not None and fmt_raw not in video_containers:
                if prof_enum == DownloadProfile.RAW_VIDEO:
                    raise InvalidFormatException(
                        f"Format '{fmt_raw}' is incompatible with profile 'raw_video'."
                    )
                raise InvalidFormatException(
                    f"Video resolution/container requires a video container, got '{fmt_raw}'."
                )
            chosen_cont = v_cont_raw or fmt_raw or VideoContainer.MP4.value
            no_height_tokens = ("best", "auto", "native", "lossless", "320")
            chosen_res = (
                v_res_raw
                if v_res_raw is not None
                else (
                    None
                    if qual_raw is None or qual_raw.lower() in no_height_tokens
                    else qual_raw
                )
            )
            try:
                cont_norm, parsed_height = parse_and_validate_video_target(
                    chosen_cont, chosen_res, available_heights=available_heights
                )
            except ValueError as exc:
                raise InvalidFormatException(redact_secrets(str(exc))) from exc
            resolved_qual = f"{parsed_height}p" if parsed_height is not None else "best"
            return DownloadProfile.RAW_VIDEO.value, cont_norm, resolved_qual

        # Validate explicit format/quality up front or defer to preset profile semantics
        is_non_standard_explicit = fmt_raw is not None and (
            fmt_raw not in ("mp3_320", "mp3")
            or (qual_raw is not None and qual_raw.lower() in ("128", "192", "256", "v0", "0"))
        )

        # 1. Explicit non-default format overrides missing/STANDARD/custom profile
        if prof_enum in (None, DownloadProfile.STANDARD) and is_non_standard_explicit:
            assert fmt_raw is not None
            try:
                base_codec, norm_q, canonical_code = parse_and_validate_audio_target(
                    fmt_raw, qual_raw
                )
            except ValueError as exc:
                raise InvalidFormatException(redact_secrets(str(exc))) from exc

            if canonical_code == "flac":
                return DownloadProfile.AUDIOPHILE.value, "flac", norm_q
            if canonical_code == "mp4":
                return DownloadProfile.RAW_VIDEO.value, "mp4", norm_q
            if base_codec == "m4a" and norm_q == "128":
                return DownloadProfile.SPACE_SAVER.value, "m4a", "128"
            return "custom", canonical_code, norm_q

        # 2. Explicit preset profile (AUDIOPHILE, SPACE_SAVER, RAW_VIDEO, STANDARD)
        if prof_enum is not None:
            semantics = PROFILE_TAXONOMY[prof_enum]
            preset_format = (
                semantics.audio_format.value
                if isinstance(semantics.audio_format, AudioFormat)
                else str(semantics.audio_format)
            )
            legacy_compatible = prof_enum == DownloadProfile.AUDIOPHILE and fmt_raw == "flac_auto"
            allowed_preset_formats: set[str] = {preset_format}
            if prof_enum == DownloadProfile.SPACE_SAVER:
                allowed_preset_formats.add("native_m4a")
            elif prof_enum == DownloadProfile.AUDIOPHILE:
                allowed_preset_formats.add("flac_auto")
            elif prof_enum == DownloadProfile.STANDARD:
                allowed_preset_formats.add("mp3")

            if fmt_raw is not None and fmt_raw not in allowed_preset_formats:
                raise InvalidFormatException(
                    f"Format '{fmt_raw}' is incompatible with profile '{prof_enum.value}'."
                )

            preset_quality = semantics.bitrate_kbps or (
                "lossless" if preset_format == "flac" else "best"
            )
            if qual_raw is not None and not (legacy_compatible and qual_raw.lower() == "auto"):
                if (
                    prof_enum == DownloadProfile.SPACE_SAVER
                    and qual_raw.lower() not in ("128",)
                ) or (
                    prof_enum == DownloadProfile.STANDARD
                    and qual_raw.lower() not in ("320",)
                ) or (
                    prof_enum == DownloadProfile.AUDIOPHILE
                    and qual_raw.lower() not in ("lossless", "best")
                ) or (
                    prof_enum == DownloadProfile.RAW_VIDEO
                    and qual_raw.lower() not in ("best", "lossless", "320")
                ):
                    raise InvalidFormatException(
                        f"Quality '{qual_raw}' is incompatible with profile '{prof_enum.value}'."
                    )

            if prof_enum == DownloadProfile.STANDARD and fmt_raw in ("mp3", "mp3_320"):
                preset_format = fmt_raw
            return prof_enum.value, preset_format, preset_quality

        # 3. Default fallback (no profile given, either omitted format or mp3_320/mp3)
        final_target = fmt_raw or AudioFormat.MP3_320.value
        try:
            _, norm_q, canonical_code = parse_and_validate_audio_target(final_target, qual_raw)
        except ValueError as exc:
            raise InvalidFormatException(redact_secrets(str(exc))) from exc
        resolved_profile = (
            DownloadProfile.STANDARD.value if canonical_code == "mp3_320" else "custom"
        )
        return resolved_profile, canonical_code, norm_q

    def get_session_storage_usage(
        self,
        session_id: str | None,
        exclude_job_id: str | None = None,
        include_active_disk: bool = True,
    ) -> int:
        """Computes active + unexpired completed bytes for session_id without double-counting."""
        if not isinstance(session_id, str) or not session_id.strip():
            return 0
        norm_session = session_id.strip()

        with get_db_read() as conn:
            jobs = list_session_storage_jobs(conn, norm_session)

        with self._quota_lock:
            active_estimates = dict(self._active_estimated_bytes)
            inflight_uploads = dict(self._inflight_upload_reservations)

        seen_job_ids: set[str] = set()
        total_bytes = 0
        for job in jobs:
            jid = str(job["id"])
            seen_job_ids.add(jid)
            if exclude_job_id and jid == exclude_job_id:
                continue
            raw_db_size = job.get("file_size")
            db_size = (
                raw_db_size
                if isinstance(raw_db_size, int)
                and not isinstance(raw_db_size, bool)
                and raw_db_size > 0
                else 0
            )
            is_active = job.get("status") in ACTIVE_JOB_STATUSES
            # At completion commit time (include_active_disk=False), uncommitted temp/staging
            # bytes from other in-flight jobs must not mutually block the first job to commit;
            # only finalized completed outputs and explicit submit-time reservations count.
            disk_size = (
                0
                if (is_active and not include_active_disk)
                else get_job_storage_bytes(jid, file_path_str=job.get("file_path"))
            )
            reserved = active_estimates.get(jid, 0) if is_active else 0
            total_bytes += max(db_size, disk_size, reserved)

        for jid, (sid, r_bytes) in inflight_uploads.items():
            if jid in seen_job_ids or (exclude_job_id and jid == exclude_job_id):
                continue
            if not isinstance(sid, str) or sid.strip() != norm_session:
                continue
            disk_size = get_job_storage_bytes(jid) if include_active_disk else 0
            total_bytes += max(r_bytes, disk_size)
        return total_bytes

    def enforce_session_storage_quota(
        self,
        session_id: str | None,
        estimated_bytes: int | None = None,
        exclude_job_id: str | None = None,
        include_active_disk: bool = True,
    ) -> int:
        """Enforces per-session MAX_SESSION_STORAGE_BYTES quota (M37).

        Returns current used bytes (excluding exclude_job_id) when permitted.
        Raises StorageLimitExceededException when quota is reached or exceeded.
        """
        need = 0
        if estimated_bytes is not None:
            if isinstance(estimated_bytes, bool):
                raise ValueError("estimated_bytes cannot be a boolean.")
            need = int(estimated_bytes)
            if need < 0:
                raise ValueError("estimated_bytes cannot be negative.")

        if not isinstance(session_id, str) or not session_id.strip():
            return 0

        limit_bytes = max(0, int(settings.MAX_SESSION_STORAGE_BYTES))
        with self._quota_lock:
            used_bytes = self.get_session_storage_usage(
                session_id,
                exclude_job_id=exclude_job_id,
                include_active_disk=include_active_disk,
            )
            projected_bytes = used_bytes + need
            at_positive_cap = (
                exclude_job_id is None and limit_bytes > 0 and used_bytes >= limit_bytes
            )
            if projected_bytes > limit_bytes or at_positive_cap:
                need_part = (
                    f"; {_format_storage_bytes(need)} needed" if need > 0 else ""
                )
                msg = (
                    f"Session storage quota exceeded "
                    f"({_format_storage_bytes(used_bytes)} used of "
                    f"{_format_storage_bytes(limit_bytes)} limit{need_part}). "
                    "Please delete old or expired items in your Download Library to free space."
                )
                raise StorageLimitExceededException(msg, is_session_quota=True)
            return used_bytes

    def get_total_reserved_bytes(self, exclude_job_id: str | None = None) -> int:
        """Computes remaining outstanding disk reservations across active in-memory & DB jobs."""
        with self._quota_lock:
            mem_reserves = dict(self._active_estimated_bytes)
            inflight_reserves = {
                jid: r_bytes
                for jid, (_sid, r_bytes) in self._inflight_upload_reservations.items()
            }

        db_rows: list[dict[str, Any]] = []
        try:
            with get_db_read() as conn:
                db_rows = list_active_disk_reservations(conn)
        except Exception as exc:
            logger.debug("Skipping DB reservation query during disk check: %s", exc)

        combined: dict[str, tuple[int, str | None]] = {}
        for row in db_rows:
            jid = str(row["id"])
            if exclude_job_id and jid == exclude_job_id:
                continue
            r_bytes = int(row.get("reserved_bytes") or 0)
            if r_bytes > 0:
                combined[jid] = (r_bytes, row.get("file_path"))

        for jid, mem_bytes in mem_reserves.items():
            if exclude_job_id and jid == exclude_job_id:
                continue
            if mem_bytes > 0:
                prev_bytes, prev_path = combined.get(jid, (0, None))
                combined[jid] = (max(prev_bytes, mem_bytes), prev_path)

        for jid, upload_bytes in inflight_reserves.items():
            if exclude_job_id and jid == exclude_job_id:
                continue
            if upload_bytes > 0:
                prev_bytes, prev_path = combined.get(jid, (0, None))
                combined[jid] = (max(prev_bytes, upload_bytes), prev_path)

        total_outstanding = 0
        for jid, (reserved, fpath) in combined.items():
            already_on_disk = get_job_storage_bytes(jid, file_path_str=fpath)
            total_outstanding += max(0, reserved - already_on_disk)
        return total_outstanding

    def preflight_upload_quota(
        self,
        job_id: str,
        session_id: str | None,
        expected_bytes: int = 0,
    ) -> None:
        """Atomically validates and optionally reserves expected upload bytes before disk writes."""
        need = max(0, int(expected_bytes))
        with self._quota_lock:
            self._enforce_global_disk_reservation_locked(need_bytes=need, exclude_job_id=job_id)
            self.enforce_session_storage_quota(
                session_id=session_id,
                estimated_bytes=need,
                exclude_job_id=job_id,
            )
            self._inflight_upload_reservations[job_id] = (session_id, need)

    def update_upload_reservation(
        self,
        job_id: str,
        session_id: str | None,
        bytes_written: int,
        delta_bytes: int = 0,
    ) -> None:
        """Updates an in-flight upload reservation and enforces disk/session quotas mid-stream."""
        total_need = max(0, int(bytes_written))
        pending_delta = max(0, int(delta_bytes))
        with self._quota_lock:
            self._enforce_global_disk_reservation_locked(
                need_bytes=pending_delta, exclude_job_id=job_id
            )
            self.enforce_session_storage_quota(
                session_id=session_id,
                estimated_bytes=total_need,
                exclude_job_id=job_id,
            )
            prev = self._inflight_upload_reservations.get(job_id, (session_id, 0))[1]
            self._inflight_upload_reservations[job_id] = (session_id, max(prev, total_need))

    def release_upload_reservation(self, job_id: str) -> None:
        """Releases any transient in-flight upload byte reservation on abort or completion."""
        with self._quota_lock:
            self._inflight_upload_reservations.pop(job_id, None)

    def _enforce_global_disk_reservation_locked(
        self, need_bytes: int = 0, exclude_job_id: str | None = None
    ) -> None:
        """Enforces global free disk floor plus active multi-worker byte reservations (M44)."""
        if not check_disk_space():
            msg = (
                f"Storage threshold breached. "
                f"Minimum {settings.DISK_FREE_THRESHOLD_MB} MB required."
            )
            raise StorageLimitExceededException(msg)

        free_bytes = get_disk_free_bytes()
        if free_bytes is None:
            return

        threshold_bytes = max(0, int(settings.DISK_FREE_THRESHOLD_MB)) * 1024 * 1024
        outstanding_reserved = self.get_total_reserved_bytes(exclude_job_id=exclude_job_id)
        if (need_bytes > 0 or outstanding_reserved > 0) and (
            free_bytes - outstanding_reserved - need_bytes < threshold_bytes
        ):
            msg = (
                f"Storage threshold breached with active reservations "
                f"({_format_storage_bytes(outstanding_reserved)} reserved, "
                f"minimum {settings.DISK_FREE_THRESHOLD_MB} MB free required)."
            )
            raise StorageLimitExceededException(msg)

    def submit_job(
        self,
        url: str,
        target_format: AudioFormat | str | None = None,
        quality: str | None = None,
        is_playlist: bool = False,
        selected_indices: list[int] | None = None,
        title: str | None = None,
        client_id: str | None = None,
        profile: DownloadProfile | str | None = None,
        metadata_overrides: MetadataOverride | None = None,
        track_overrides: dict[int, MetadataOverride] | None = None,
        session_id: str | None = None,
        request_id: str | None = None,
        check_rate_limit: bool = True,
        artist: str | None = None,
        album: str | None = None,
        duration_seconds: int | None = None,
        estimated_bytes: int | None = None,
        video_container: VideoContainer | str | None = None,
        video_resolution: int | str | None = None,
        available_heights: list[int] | None = None,
        tracks: list[dict[str, Any]] | None = None,
    ) -> str:
        """Submits a new download job for execution.

        1. Enforces client-level rate limits (if client_id is provided) and job quotas.
        2. Validates URL against deep SSRF rules.
        3. Enforces global disk thresholds and per-session storage quotas.
        4. Initializes job and track state in SQLite with session ownership.
        5. Dispatches task to worker pool with resolved metadata overrides.

        Returns:
            job_id: Generated UUID string for tracking.
        """
        # Validate estimated_bytes upfront
        normalized_estimate: int | None = None
        if estimated_bytes is not None:
            if isinstance(estimated_bytes, bool):
                raise ValueError("estimated_bytes cannot be a boolean.")
            normalized_estimate = int(estimated_bytes)
            if normalized_estimate < 0:
                raise ValueError("estimated_bytes cannot be negative.")

        # Validate format/profile pairing before rate limit & external DNS checks (M20/M21)
        resolved_profile_str, format_str, quality_str = self.resolve_format_and_profile(
            target_format=target_format,
            quality=quality,
            profile=profile,
            video_container=video_container,
            video_resolution=video_resolution,
            available_heights=available_heights,
        )
        effective_video_container: str | None = (
            format_str if resolved_profile_str == DownloadProfile.RAW_VIDEO.value else None
        )
        effective_video_resolution: int | str | None = (
            quality_str if resolved_profile_str == DownloadProfile.RAW_VIDEO.value else None
        )

        if is_playlist and selected_indices is not None:
            selected_indices = list(
                dict.fromkeys(int(i) for i in selected_indices if int(i) >= 1)
            )
        elif is_playlist and selected_indices is None and tracks:
            derived: list[int] = []
            for t_item in tracks:
                if isinstance(t_item, dict) and t_item.get("index") is not None:
                    try:
                        val = int(t_item["index"])
                        if val >= 1:
                            derived.append(val)
                    except (TypeError, ValueError):
                        continue
            if derived:
                selected_indices = list(dict.fromkeys(derived))

        # Quota enforcement
        if is_playlist and selected_indices and len(selected_indices) > settings.MAX_PLAYLIST_ITEMS:
            msg = (
                f"Selected playlist items ({len(selected_indices)}) exceed maximum "
                f"allowed limit of {settings.MAX_PLAYLIST_ITEMS}."
            )
            raise PlaylistQuotaExceededException(msg)

        if check_rate_limit:
            raw_client = (
                client_id.strip() if isinstance(client_id, str) and client_id.strip() else None
            )
            effective_client = raw_client or RateLimiter._normalize_client_id(session_id)
            rate_status = self.rate_limiter.consume(effective_client)
            if not rate_status.allowed:
                msg = (
                    f"Rate limit exceeded for client '{effective_client}'. "
                    f"Maximum {rate_status.limit} requests/min."
                )
                raise RateLimitExceededException(msg)

        # Step 1: Strict URL & SSRF Validation (Inherits Phase 1 security)
        validate_url(url, resolve_dns=True)

        # Reject early when upstream/FFmpeg circuit breaker is open (M44)
        claimed_probe = self.circuit_breaker.before_call()

        job_id = str(uuid.uuid4())
        expires_at = datetime.now(UTC) + timedelta(minutes=settings.JOB_TTL_MINUTES)

        # Determine initial job metadata
        clean_explicit_title = strip_control_characters(title)
        initial_title = (
            metadata_overrides.title
            if metadata_overrides and metadata_overrides.title
            else (clean_explicit_title or "Preparing download...")
        )
        initial_artist = (
            metadata_overrides.artist
            if metadata_overrides and metadata_overrides.artist
            else strip_control_characters(artist)
        )
        initial_album = (
            metadata_overrides.album
            if metadata_overrides and metadata_overrides.album
            else strip_control_characters(album)
        )
        initial_duration = _parse_non_negative_int(duration_seconds)
        initial_media_type = classify_media_type(
            target_format=format_str,
            profile=resolved_profile_str,
            is_playlist=is_playlist,
        )

        # Step 2 & 3: Enforce global disk + per-session quota and persist initial SQLite row
        try:
            with self._quota_lock:
                self._enforce_global_disk_reservation_locked(need_bytes=normalized_estimate or 0)

                self.enforce_session_storage_quota(
                    session_id=session_id,
                    estimated_bytes=normalized_estimate,
                )

                with get_db_write() as conn:
                    self._enforce_queue_admission_locked(conn, session_id)
                    create_job(
                        conn=conn,
                        job_id=job_id,
                        url=url,
                        target_format=format_str,
                        quality=quality_str,
                        profile=resolved_profile_str,
                        is_playlist=is_playlist,
                        title=initial_title,
                        expires_at=expires_at,
                        session_id=session_id,
                        artist=initial_artist,
                        album=initial_album,
                        duration_seconds=initial_duration,
                        media_type=initial_media_type,
                        reserved_bytes=normalized_estimate or 0,
                    )
                    track_meta_by_idx: dict[int, dict[str, Any]] = {}
                    if tracks:
                        for t_item in tracks:
                            if isinstance(t_item, dict) and t_item.get("index") is not None:
                                try:
                                    track_meta_by_idx[int(t_item["index"])] = t_item
                                except (TypeError, ValueError):
                                    continue

                    if is_playlist:
                        prereg_indices = (
                            list(selected_indices)
                            if selected_indices
                            else sorted(track_meta_by_idx.keys())
                        )
                    else:
                        prereg_indices = [1]

                    for t_idx in prereg_indices:
                        t_meta = track_meta_by_idx.get(t_idx, {})
                        raw_t_title = (
                            t_meta.get("title")
                            if isinstance(t_meta.get("title"), str) and t_meta.get("title")
                            else (initial_title if not is_playlist else f"Track {t_idx}")
                        )
                        t_title = strip_control_characters(str(raw_t_title)) or f"Track {t_idx}"
                        t_dur = _parse_non_negative_int(
                            t_meta.get("duration_seconds")
                            if t_meta.get("duration_seconds") is not None
                            else (initial_duration if not is_playlist else 0)
                        ) or 0
                        add_track_to_job(
                            conn=conn,
                            job_id=job_id,
                            track_index=t_idx,
                            track_title=t_title,
                            duration=t_dur,
                            source_track_id=(
                                str(t_meta["id"]).strip()
                                if t_meta.get("id")
                                else None
                            ),
                            track_url=(
                                str(t_meta["url"]).strip()
                                if t_meta.get("url")
                                else None
                            ),
                            artist=(
                                strip_control_characters(str(t_meta["artist"]))
                                if t_meta.get("artist")
                                else None
                            ),
                        )
                if normalized_estimate and normalized_estimate > 0:
                    self._active_estimated_bytes[job_id] = normalized_estimate
        except Exception:
            self.circuit_breaker.release_probe(claimed_probe)
            raise

        try:
            # Save any provided custom artwork into isolated scratchpad
            temp_dir = get_job_temp_dir(job_id)
            global_art_path: Path | None = None
            if metadata_overrides and metadata_overrides.artwork:
                try:
                    global_art_path = save_artwork_to_isolated_temp(
                        metadata_overrides.artwork, temp_dir, "custom_artwork_global"
                    )
                except Exception as e:
                    logger.warning(
                        "Failed to save global custom artwork for job '%s': %s", job_id, e
                    )

            track_art_paths: dict[int, Path] = {}
            normalized_track_overrides: dict[int, MetadataOverride] | None = None
            if track_overrides:
                normalized_track_overrides = {}
                for t_idx, raw_t_ov in track_overrides.items():
                    t_ov = (
                        MetadataOverride(**raw_t_ov)
                        if isinstance(raw_t_ov, dict)
                        else raw_t_ov
                    )
                    normalized_track_overrides[int(t_idx)] = t_ov
                    if t_ov.artwork:
                        try:
                            t_path = save_artwork_to_isolated_temp(
                                t_ov.artwork, temp_dir, f"custom_artwork_track_{t_idx}"
                            )
                            track_art_paths[int(t_idx)] = t_path
                        except Exception as e:
                            logger.warning(
                                "Failed to save custom artwork for track %d in job '%s': %s",
                                t_idx,
                                job_id,
                                e,
                            )
            track_overrides = normalized_track_overrides

            # Step 4: Register Context & Dispatch Worker
            context = JobContext(job_id, request_id=request_id)
            with self._registry_lock:
                self._active_jobs[job_id] = context
            self._enqueue_job_order(job_id)

            future = self._executor.submit(
                self._run_job_with_retries,
                job_id=job_id,
                url=url,
                target_format=format_str,
                quality=quality_str,
                is_playlist=is_playlist,
                selected_indices=selected_indices,
                context=context,
                profile=resolved_profile_str,
                metadata_overrides=metadata_overrides,
                track_overrides=track_overrides,
                global_art_path=global_art_path,
                track_art_paths=track_art_paths,
                explicit_title=clean_explicit_title,
                initial_artist=initial_artist,
                initial_album=initial_album,
                initial_duration=initial_duration,
                session_id=session_id,
                cb_probe_claimed=claimed_probe,
                cb_admitted=True,
                video_container=effective_video_container,
                video_resolution=effective_video_resolution,
                available_heights=available_heights,
            )
            context.future = future
        except Exception:
            self.circuit_breaker.release_probe(claimed_probe)
            self._dequeue_job_order(job_id, emit_updates=False)
            with self._quota_lock:
                self._active_estimated_bytes.pop(job_id, None)
            with self._registry_lock:
                self._active_jobs.pop(job_id, None)
            try:
                with get_db_write() as conn:
                    fail_unfinished_tracks_for_job(
                        conn,
                        job_id=job_id,
                        error_message="Job submission failed prior to execution.",
                    )
                    update_job_status(
                        conn,
                        job_id=job_id,
                        status=JobStatus.FAILED.value,
                        error_message="Job submission failed prior to execution.",
                    )
            except Exception as rollback_err:
                logger.debug("Failed to roll back failed submission '%s': %s", job_id, rollback_err)
            raise

        logger.info(
            "Enqueued job '%s' (profile=%s, format=%s) for URL: %s",
            job_id,
            resolved_profile_str,
            format_str,
            url,
        )
        return job_id

    def submit_upload_job(
        self,
        job_id: str,
        source_path: Path,
        original_filename: str,
        uploaded_bytes: int,
        target_format: AudioFormat | str | None = None,
        quality: str | None = None,
        profile: DownloadProfile | str | None = None,
        video_container: VideoContainer | str | None = None,
        video_resolution: int | str | None = None,
        source_height: int | None = None,
        title: str | None = None,
        artist: str | None = None,
        album: str | None = None,
        year: int | None = None,
        session_id: str | None = None,
        request_id: str | None = None,
    ) -> str:
        """Enqueues a verified user-owned uploaded media conversion/remux job (M23)."""
        avail = [source_height] if source_height is not None and source_height > 0 else None
        resolved_profile_str, format_str, quality_str = self.resolve_format_and_profile(
            target_format=target_format,
            quality=quality,
            profile=profile,
            video_container=video_container,
            video_resolution=video_resolution,
            available_heights=avail,
        )
        claimed_probe = self.circuit_breaker.before_call()
        expires_at = datetime.now(UTC) + timedelta(minutes=settings.JOB_TTL_MINUTES)

        clean_name = sanitize_filename(Path(original_filename).stem) or "Uploaded Media"
        final_title = strip_control_characters(title) or clean_name
        final_artist = strip_control_characters(artist) or "Uploaded Media"
        final_album = strip_control_characters(album)
        need_bytes = max(0, int(uploaded_bytes))
        initial_media_type = classify_media_type(
            target_format=format_str,
            profile=resolved_profile_str,
            is_playlist=False,
        )

        try:
            with self._quota_lock:
                self._inflight_upload_reservations.pop(job_id, None)
                self._enforce_global_disk_reservation_locked(
                    need_bytes=0, exclude_job_id=job_id
                )
                self.enforce_session_storage_quota(
                    session_id=session_id,
                    estimated_bytes=need_bytes,
                    exclude_job_id=job_id,
                )
                with get_db_write() as conn:
                    self._enforce_queue_admission_locked(conn, session_id)
                    create_job(
                        conn=conn,
                        job_id=job_id,
                        url=f"upload://{sanitize_filename(Path(original_filename).name)}",
                        target_format=format_str,
                        quality=quality_str,
                        profile=resolved_profile_str,
                        is_playlist=False,
                        title=final_title,
                        expires_at=expires_at,
                        session_id=session_id,
                        artist=final_artist,
                        album=final_album,
                        media_type=initial_media_type,
                        reserved_bytes=need_bytes,
                    )
                if need_bytes > 0:
                    self._active_estimated_bytes[job_id] = need_bytes
        except Exception:
            self.circuit_breaker.release_probe(claimed_probe)
            raise

        try:
            context = JobContext(job_id, request_id=request_id)
            with self._registry_lock:
                self._active_jobs[job_id] = context
            self._enqueue_job_order(job_id)
            future = self._executor.submit(
                self._run_upload_job,
                job_id=job_id,
                source_path=source_path,
                target_format=format_str,
                quality=quality_str,
                profile=resolved_profile_str,
                source_height=source_height,
                title=final_title,
                artist=final_artist,
                album=final_album,
                year=year,
                session_id=session_id,
                context=context,
                cb_probe_claimed=claimed_probe,
            )
            context.future = future
        except Exception:
            self.circuit_breaker.release_probe(claimed_probe)
            self._dequeue_job_order(job_id, emit_updates=False)
            with self._quota_lock:
                self._active_estimated_bytes.pop(job_id, None)
            with self._registry_lock:
                self._active_jobs.pop(job_id, None)
            try:
                with get_db_write() as conn:
                    update_job_status(
                        conn,
                        job_id=job_id,
                        status=JobStatus.FAILED.value,
                        error_message="Upload job submission failed prior to execution.",
                    )
            except Exception as rollback_err:
                logger.debug("Upload rollback error '%s': %s", job_id, rollback_err)
            raise

        return job_id

    def _run_upload_job(
        self,
        job_id: str,
        source_path: Path,
        target_format: str,
        quality: str,
        profile: str,
        source_height: int | None,
        title: str,
        artist: str,
        album: str | None,
        year: int | None,
        session_id: str | None,
        context: JobContext,
        cb_probe_claimed: bool = False,
    ) -> None:
        """Executes conversion/remuxing + tagging for a verified uploaded media file."""
        temp_dir = get_job_temp_dir(job_id)
        completed_dir = get_job_completed_dir(job_id)
        cb_outcome_recorded = False
        token = None
        if context.request_id:
            from app.core.logging import reset_request_id, set_request_id

            token = set_request_id(context.request_id)

        try:
            self._dequeue_job_order(job_id)
            if context.cancel_event.is_set():
                self._record_final_state(job_id, JobStatus.CANCELLED, "Job was cancelled by user.")
                return

            with get_db_write() as conn:
                update_job_status(
                    conn, job_id=job_id, status=JobStatus.CONVERTING.value, progress=25
                )
            context.emit(
                ProgressEvent(
                    job_id=job_id,
                    stage="converting",
                    percent=25.0,
                    speed_bytes=0.0,
                    eta_seconds=0,
                    current_track=title,
                )
            )

            is_video = target_format in {c.value for c in VideoContainer}
            if is_video:
                out_ext = f".{target_format}"
                temp_out = temp_dir / f"converted_upload{out_ext}"
                max_h = None if quality in ("best", "lossless", "auto") else quality
                remux_or_convert_video(
                    input_file=source_path,
                    output_file=temp_out,
                    target_container=target_format,
                    max_height=max_h,
                    source_height=source_height,
                )
            else:
                base_codec, _, _ = parse_and_validate_audio_target(target_format, quality)
                temp_out = temp_dir / f"converted_upload.{base_codec}"
                convert_audio(
                    input_file=source_path,
                    output_file=temp_out,
                    target_format=target_format,
                    quality_kbps=quality,
                )

            if context.cancel_event.is_set():
                raise DownloadCancelledException("Cancelled after conversion.")

            with get_db_write() as conn:
                update_job_status(conn, job_id=job_id, status=JobStatus.TAGGING.value, progress=85)
            context.emit(
                ProgressEvent(
                    job_id=job_id,
                    stage="tagging",
                    percent=85.0,
                    speed_bytes=0.0,
                    eta_seconds=0,
                    current_track=title,
                )
            )

            safe_dest_name = format_track_filename(title=title, extension=temp_out.suffix)
            dest_file = safe_path_join(completed_dir, safe_dest_name)
            shutil.move(temp_out, dest_file)
            tag_audio_file(
                file_path=dest_file,
                title=title,
                artist=artist,
                album=album or title,
                year=year,
            )

            total_size = dest_file.stat().st_size
            cleanup_job_temp_dir(job_id)
            final_media_type = classify_media_type(
                target_format=target_format,
                profile=profile,
                is_playlist=False,
                file_path=str(dest_file),
            )

            with self._quota_lock:
                try:
                    self._enforce_global_disk_reservation_locked(
                        need_bytes=0, exclude_job_id=job_id
                    )
                    if session_id:
                        self.enforce_session_storage_quota(
                            session_id=session_id,
                            estimated_bytes=total_size,
                            exclude_job_id=job_id,
                            include_active_disk=False,
                        )
                except StorageLimitExceededException:
                    self._active_estimated_bytes.pop(job_id, None)
                    cleanup_job_completed_dir(job_id)
                    raise

                with get_db_write() as conn:
                    update_job_status(
                        conn=conn,
                        job_id=job_id,
                        status=JobStatus.COMPLETED.value,
                        progress=100,
                        speed=0.0,
                        eta=0,
                        file_path=str(dest_file),
                        file_size=total_size,
                        downloaded_bytes=total_size,
                        total_bytes=total_size,
                        title=title,
                        artist=artist,
                        album=album or title,
                        media_type=final_media_type,
                    )
                self._active_estimated_bytes.pop(job_id, None)

            context.emit(
                ProgressEvent(
                    job_id=job_id,
                    stage="completed",
                    percent=100.0,
                    speed_bytes=0.0,
                    eta_seconds=0,
                    current_track=title,
                    downloaded_bytes=total_size,
                    total_bytes=total_size,
                    file_size=total_size,
                )
            )
            self.circuit_breaker.record_success()
            cb_outcome_recorded = True
            with self._registry_lock:
                self._active_jobs.pop(job_id, None)
        except DownloadCancelledException:
            self._record_final_state(job_id, JobStatus.CANCELLED, "Job was cancelled by user.")
        except Exception as exc:
            if not is_disk_full_error(exc):
                self.circuit_breaker.record_failure()
                cb_outcome_recorded = True
            raw_err = redact_secrets(str(exc))
            clean_err = re.sub(r"[A-Za-z]:\\[^\s]+", "[path]", raw_err)
            self._record_final_state(
                job_id, JobStatus.FAILED, f"Upload conversion failed: {clean_err}"
            )
        finally:
            if not cb_outcome_recorded:
                self.circuit_breaker.release_probe(cb_probe_claimed)
            if token is not None:
                reset_request_id(token)

    def cancel_job(self, job_id: str, session_id: str | None = None) -> bool:
        """Cooperatively signals an active job to cancel and updates its state atomically."""
        if session_id is not None:
            if not isinstance(session_id, str) or not session_id.strip():
                return False
            with get_db_read() as conn:
                owned = get_job(conn, job_id, session_id=session_id)
            if not owned:
                return False

        self._dequeue_job_order(job_id)
        with self._registry_lock:
            context = self._active_jobs.get(job_id)

        if not context:
            cancelled_from_db = False
            has_valid_artifact = False
            with self._quota_lock:
                with get_db_write() as conn:
                    job = get_job(conn, job_id, session_id=session_id)
                    if job and job["status"] in ACTIVE_JOB_STATUSES:
                        has_valid_artifact = self._has_valid_completed_artifact(
                            job.get("file_path")
                        )
                        self._active_estimated_bytes.pop(job_id, None)
                        fail_unfinished_tracks_for_job(
                            conn,
                            job_id=job_id,
                            error_message="Job was cancelled by user.",
                        )
                        update_job_status(
                            conn,
                            job_id=job_id,
                            status=JobStatus.CANCELLED.value,
                            error_message="Job was cancelled by user.",
                        )
                        cancelled_from_db = True
            if cancelled_from_db:
                cleanup_job_temp_dir(job_id)
                self._cleanup_retry_temp_dirs_for_job(job_id)
                if not has_valid_artifact:
                    cleanup_job_completed_dir(job_id)
                return True
            return False

        # Release reservation and update DB status atomically if job has not already finished
        transitioned = False
        with self._quota_lock:
            with get_db_write() as conn:
                current_job = get_job(conn, job_id, session_id=session_id)
                if current_job and current_job["status"] in ACTIVE_JOB_STATUSES:
                    logger.info("Signaling cancellation for job '%s'.", job_id)
                    context.cancel_event.set()
                    self._active_estimated_bytes.pop(job_id, None)
                    fail_unfinished_tracks_for_job(
                        conn,
                        job_id=job_id,
                        error_message="Job was cancelled by user.",
                    )
                    update_job_status(
                        conn,
                        job_id=job_id,
                        status=JobStatus.CANCELLED.value,
                        error_message="Job was cancelled by user.",
                    )
                    transitioned = True

        if not transitioned:
            return False

        # Note: We do NOT perform immediate rmtree here while worker thread holds open file handles.
        # Worker thread will exit cooperatively via DownloadCancelledException and clean up.
        context.emit(
            ProgressEvent(
                job_id=job_id,
                stage="cancelled",
                percent=0.0,
                speed_bytes=0.0,
                eta_seconds=0,
                current_track="Cancelled",
            )
        )
        return True

    def subscribe(self, job_id: str, callback: Callable[[ProgressEvent], None]) -> None:
        """Registers a subscriber callback for real-time progress events."""
        with self._registry_lock:
            context = self._active_jobs.get(job_id)
        if context:
            context.add_listener(callback)

    def unsubscribe(self, job_id: str, callback: Callable[[ProgressEvent], None]) -> None:
        """Removes a subscriber callback."""
        with self._registry_lock:
            context = self._active_jobs.get(job_id)
        if context:
            context.remove_listener(callback)

    def _enforce_queue_admission_locked(
        self, conn: sqlite3.Connection, session_id: str | None
    ) -> None:
        """Enforces MAX_QUEUED_JOBS globally and MAX_ACTIVE_JOBS_PER_SESSION per session."""
        max_queued = max(0, int(settings.MAX_QUEUED_JOBS))
        if max_queued > 0 and count_queued_jobs(conn) >= max_queued:
            raise QueueFullException(
                f"Download queue is full ({max_queued} queued jobs maximum). "
                "Please wait for queued jobs to start before submitting more."
            )
        clean_session = session_id.strip() if isinstance(session_id, str) else ""
        max_session_active = max(0, int(settings.MAX_ACTIVE_JOBS_PER_SESSION))
        if clean_session and max_session_active > 0:
            active_for_session = count_active_jobs_for_session(conn, clean_session)
            if active_for_session >= max_session_active:
                raise QueueFullException(
                    f"Maximum active jobs per session ({max_session_active}) reached. "
                    "Please wait for an active download to finish."
                )

    def preflight_queue_admission(self, session_id: str | None) -> None:
        """Fast preflight queue capacity check before buffering large uploads."""
        with get_db_read() as conn:
            self._enforce_queue_admission_locked(conn, session_id)

    def _enqueue_job_order(self, job_id: str) -> int:
        """Appends a newly queued job to deterministic FIFO queue tracking."""
        with self._queue_lock:
            if job_id not in self._queued_order:
                self._queued_order.append(job_id)
            return self._queued_order.index(job_id) + 1

    def _dequeue_job_order(self, job_id: str, *, emit_updates: bool = True) -> None:
        """Removes job_id from FIFO queue tracking and emits updated positions."""
        repositioned: list[tuple[str, int]] = []
        with self._queue_lock:
            if job_id not in self._queued_order:
                return
            self._queued_order.remove(job_id)
            if emit_updates and self._queued_order:
                repositioned = [
                    (queued_id, idx) for idx, queued_id in enumerate(self._queued_order, start=1)
                ]

        if not emit_updates or not repositioned:
            return

        contexts_to_notify: list[tuple[JobContext, int]] = []
        with self._registry_lock:
            for queued_id, pos in repositioned:
                ctx = self._active_jobs.get(queued_id)
                if ctx is not None and ctx.listeners:
                    contexts_to_notify.append((ctx, pos))

        for ctx, pos in contexts_to_notify:
            prev = ctx.last_event
            if prev is not None and prev.stage != JobStatus.QUEUED.value:
                continue
            ctx.emit(
                ProgressEvent(
                    job_id=ctx.job_id,
                    stage=JobStatus.QUEUED.value,
                    percent=0.0,
                    speed_bytes=0.0,
                    eta_seconds=0,
                    current_track=prev.current_track if prev else "Queued",
                    queue_position=pos,
                )
            )

    def get_queue_position(self, job_id: str) -> int | None:
        """Returns live 1-based FIFO queue position for job_id if waiting in queue."""
        with self._queue_lock:
            try:
                return self._queued_order.index(job_id) + 1
            except ValueError:
                pass
        with get_db_read() as conn:
            job = get_job(conn, job_id)
            if not job or job.get("status") != JobStatus.QUEUED.value:
                return None
            return get_job_queue_position(conn, job_id)

    def get_queue_position_map(self, conn: sqlite3.Connection | None = None) -> dict[str, int]:
        """Returns 1-based FIFO queue positions for queued jobs, with DB fallback."""
        with self._queue_lock:
            in_mem = {jid: idx for idx, jid in enumerate(self._queued_order, start=1)}
        if conn is not None:
            db_map = get_queued_job_positions(conn)
            for jid, pos in db_map.items():
                in_mem.setdefault(jid, pos)
        return in_mem

    def get_active_context(self, job_id: str) -> JobContext | None:
        """Retrieves active JobContext for a given job ID if registered."""
        with self._registry_lock:
            return self._active_jobs.get(job_id)

    def get_running_job_ids(self) -> set[str]:
        """Returns a snapshot of in-memory active job IDs."""
        with self._registry_lock:
            return set(self._active_jobs.keys())

    def is_job_active(self, job_id: str) -> bool:
        """Checks if a job is currently active in memory."""
        with self._registry_lock:
            return job_id in self._active_jobs

    def _run_job_with_retries(
        self,
        job_id: str,
        url: str,
        target_format: str,
        quality: str,
        is_playlist: bool,
        selected_indices: list[int] | None,
        context: JobContext,
        profile: DownloadProfile | str | None = DownloadProfile.STANDARD,
        metadata_overrides: MetadataOverride | None = None,
        track_overrides: dict[int, MetadataOverride] | None = None,
        global_art_path: Path | None = None,
        track_art_paths: dict[int, Path] | None = None,
        explicit_title: str | None = None,
        initial_artist: str | None = None,
        initial_album: str | None = None,
        initial_duration: int | None = None,
        session_id: str | None = None,
        cb_probe_claimed: bool = False,
        cb_admitted: bool = False,
        video_container: VideoContainer | str | None = None,
        video_resolution: int | str | None = None,
        available_heights: list[int] | None = None,
    ) -> None:
        """Worker wrapper implementing bounded retries with exponential backoff."""
        max_retries = 3
        backoff_base_sec = settings.RETRY_BACKOFF_BASE_SECONDS
        probe_held = cb_probe_claimed
        cb_outcome_recorded = False

        token = None
        if context.request_id:
            from app.core.logging import reset_request_id, set_request_id

            token = set_request_id(context.request_id)

        try:
            self._dequeue_job_order(job_id)
            for attempt in range(1, max_retries + 1):
                if context.cancel_event.is_set():
                    logger.info("Job '%s' cancelled prior to attempt %d.", job_id, attempt)
                    self._record_final_state(
                        job_id, JobStatus.CANCELLED, "Job was cancelled by user."
                    )
                    return

                if attempt == 1:
                    with get_db_write() as conn:
                        update_job_status(
                            conn, job_id=job_id, status=JobStatus.FETCHING_METADATA.value
                        )

                if not (attempt == 1 and cb_admitted) and not probe_held:
                    try:
                        if self.circuit_breaker.before_call():
                            probe_held = True
                    except CircuitBreakerOpenException as cb_err:
                        logger.warning(
                            "Aborting worker retry loop for job '%s' due to open circuit breaker.",
                            job_id,
                        )
                        self._record_final_state(job_id, JobStatus.FAILED, str(cb_err))
                        return

                try:
                    self._execute_job_pipeline(
                        job_id=job_id,
                        url=url,
                        target_format=target_format,
                        quality=quality,
                        is_playlist=is_playlist,
                        selected_indices=selected_indices,
                        context=context,
                        profile=profile,
                        metadata_overrides=metadata_overrides,
                        track_overrides=track_overrides,
                        global_art_path=global_art_path,
                        track_art_paths=track_art_paths,
                        explicit_title=explicit_title,
                        initial_artist=initial_artist,
                        initial_album=initial_album,
                        initial_duration=initial_duration,
                        session_id=session_id,
                        video_container=video_container,
                        video_resolution=video_resolution,
                        available_heights=available_heights,
                    )
                    # Succeeded
                    self.circuit_breaker.record_success()
                    cb_outcome_recorded = True
                    return

                except DownloadCancelledException:
                    logger.info("Job '%s' terminated via cooperative cancellation.", job_id)
                    self._record_final_state(
                        job_id, JobStatus.CANCELLED, "Job was cancelled by user."
                    )
                    return

                except (SSRFSecurityException, InvalidURLException) as sec_err:
                    # Permanent security violations are NEVER retried
                    logger.error("Permanent security failure in job '%s': %s", job_id, sec_err)
                    self._record_final_state(
                        job_id,
                        JobStatus.FAILED,
                        f"Security violation: {redact_secrets(str(sec_err))}",
                    )
                    return

                except Exception as exc:
                    if context.cancel_event.is_set():
                        logger.info("Job '%s' interrupted by cancellation: %s", job_id, exc)
                        self._record_final_state(
                            job_id, JobStatus.CANCELLED, "Job was cancelled by user."
                        )
                        return

                    # Permanent storage/disk exhaustion: NEVER retry (REL-01 / M37)
                    if is_disk_full_error(exc):
                        logger.critical(
                            "Job '%s' failed due to storage/disk-full exhaustion (attempt %d/%d). "
                            "Aborting retries to prevent worker thrashing: %s",
                            job_id,
                            attempt,
                            max_retries,
                            exc,
                        )
                        if isinstance(exc, StorageLimitExceededException) and exc.is_session_quota:
                            safe_error = redact_secrets(str(exc))
                        else:
                            safe_error = (
                                "Download failed because there is not enough storage space."
                            )
                        self._record_final_state(
                            job_id,
                            JobStatus.FAILED,
                            safe_error,
                        )
                        return

                    logger.error(
                        "Job '%s' attempt %d/%d failed with error: %s",
                        job_id,
                        attempt,
                        max_retries,
                        exc,
                        exc_info=True,
                    )
                    if attempt == max_retries:
                        self.circuit_breaker.record_failure()
                        cb_outcome_recorded = True
                        logger.error(
                            "Job '%s' exhausted all %d retry attempts.", job_id, max_retries
                        )
                        # Include error summary while redacting secrets and local paths
                        raw_err = redact_secrets(str(exc))
                        clean_err = re.sub(r"[A-Za-z]:\\[^\s]+", "[path]", raw_err)
                        safe_error = f"Download failed after {max_retries} attempts: {clean_err}"
                        self._record_final_state(
                            job_id,
                            JobStatus.FAILED,
                            safe_error,
                        )
                        return

                    # Bounded backoff with immediate cancellation interruption (HIGH-06)
                    sleep_duration = backoff_base_sec * (2 ** (attempt - 1))
                    if context.cancel_event.wait(timeout=sleep_duration):
                        logger.info("Job '%s' cancelled during retry backoff.", job_id)
                        self._record_final_state(
                            job_id, JobStatus.CANCELLED, "Job was cancelled by user."
                        )
                        return
        finally:
            if not cb_outcome_recorded:
                self.circuit_breaker.release_probe(probe_held)
            if token is not None:
                reset_request_id(token)

    def _execute_job_pipeline(
        self,
        job_id: str,
        url: str,
        target_format: str,
        quality: str,
        is_playlist: bool,
        selected_indices: list[int] | None,
        context: JobContext,
        profile: DownloadProfile | str | None = DownloadProfile.STANDARD,
        metadata_overrides: MetadataOverride | None = None,
        track_overrides: dict[int, MetadataOverride] | None = None,
        global_art_path: Path | None = None,
        track_art_paths: dict[int, Path] | None = None,
        explicit_title: str | None = None,
        initial_artist: str | None = None,
        initial_album: str | None = None,
        initial_duration: int | None = None,
        session_id: str | None = None,
        video_container: VideoContainer | str | None = None,
        video_resolution: int | str | None = None,
        available_heights: list[int] | None = None,
    ) -> None:
        """Executes the full media lifecycle: download -> tag -> package -> complete."""
        temp_dir = get_job_temp_dir(job_id)
        completed_dir = get_job_completed_dir(job_id)

        # Update status to DOWNLOADING
        with get_db_write() as conn:
            update_job_status(conn, job_id=job_id, status=JobStatus.DOWNLOADING.value, progress=0)

        # Bounded SQLite progress write coalescing:
        # Volatile in-memory progress events are emitted immediately for real-time SSE telemetry.
        # Durable SQLite writes are coalesced to at most once per 1.5s, >= 5% delta, or >= 99%.
        last_db_write_time = [0.0]
        last_db_write_percent = [-1.0]
        last_track_status: dict[int, str] = {}

        def _resolve_progress_track_index(raw_idx: int | None) -> int | None:
            if not is_playlist:
                return 1
            if raw_idx is None:
                return None
            if selected_indices:
                if raw_idx in selected_indices:
                    return raw_idx
                if 1 <= raw_idx <= len(selected_indices):
                    return selected_indices[raw_idx - 1]
            return raw_idx

        def _progress_bridge(event: ProgressEvent) -> None:
            mapped_track_idx = _resolve_progress_track_index(event.track_index)
            if mapped_track_idx is not None:
                event.track_index = mapped_track_idx
                if is_playlist and selected_indices:
                    event.total_tracks = len(selected_indices)
                elif not is_playlist:
                    event.total_tracks = 1

            context.emit(event)

            if mapped_track_idx is not None and event.stage in (
                TrackStatus.DOWNLOADING.value,
                TrackStatus.CONVERTING.value,
            ):
                if last_track_status.get(mapped_track_idx) != event.stage:
                    last_track_status[mapped_track_idx] = event.stage
                    try:
                        with get_db_write() as conn:
                            update_track_status(
                                conn,
                                job_id=job_id,
                                track_index=mapped_track_idx,
                                status=event.stage,
                            )
                    except Exception as track_err:
                        logger.debug("Track status DB update error: %s", track_err)

            now = time.time()
            percent_delta = abs(event.percent - last_db_write_percent[0])
            time_delta = now - last_db_write_time[0]

            if (
                (time_delta >= 1.5 and percent_delta >= 1.0)
                or percent_delta >= 5.0
                or event.percent >= 99.0
            ):
                last_db_write_time[0] = now
                last_db_write_percent[0] = event.percent
                try:
                    with get_db_write() as conn:
                        update_job_status(
                            conn,
                            job_id=job_id,
                            status=JobStatus.DOWNLOADING.value,
                            progress=int(event.percent),
                            speed=event.speed_bytes,
                            eta=event.eta_seconds,
                            downloaded_bytes=event.downloaded_bytes,
                            total_bytes=event.total_bytes,
                        )
                except Exception as e:
                    logger.debug("Progress DB write coalescing error: %s", e)

        # Step 1: Run yt-dlp inside isolated scratchpad
        info = execute_download(
            job_id=job_id,
            url=url,
            temp_dir=temp_dir,
            target_format=target_format,
            is_playlist=is_playlist,
            selected_indices=selected_indices,
            progress_callback=_progress_bridge,
            cancel_event=context.cancel_event,
            profile=profile,
            quality=quality,
            video_container=video_container,
            video_resolution=video_resolution,
            available_heights=available_heights,
        )

        if context.cancel_event.is_set():
            raise DownloadCancelledException("Cancelled after download.")

        # Step 2: Media Processing & Metadata Tagging
        try:
            with get_db_write() as conn:
                update_job_status(conn, job_id=job_id, status=JobStatus.TAGGING.value, progress=95)
        except Exception as e:
            logger.debug("Tagging state DB update: %s", e)

        context.emit(
            ProgressEvent(
                job_id=job_id,
                stage="tagging",
                percent=95.0,
                speed_bytes=0.0,
                eta_seconds=0,
                current_track="Embedding metadata & artwork...",
            )
        )

        # Locate fallback artwork if downloaded by yt-dlp
        default_artwork_path: Path | None = None
        for img_ext in (".jpg", ".jpeg", ".png", ".webp"):
            for candidate in temp_dir.glob(f"*{img_ext}"):
                if not candidate.name.startswith("custom_artwork"):
                    default_artwork_path = candidate
                    break
            if default_artwork_path:
                break

        # Discover media files produced in scratchpad using centralized MEDIA_EXTENSIONS (M19)
        downloaded_media_files = [
            f for f in temp_dir.iterdir() if f.is_file() and f.suffix.lower() in MEDIA_EXTENSIONS
        ]

        if not downloaded_media_files:
            with get_db_write() as conn:
                for t_row in get_tracks_for_job(conn, job_id):
                    if t_row["status"] != TrackStatus.COMPLETED.value:
                        update_track_status(
                            conn,
                            job_id=job_id,
                            track_index=t_row["track_index"],
                            status=TrackStatus.FAILED.value,
                            error_message="No downloadable media produced for track.",
                        )
            raise FileNotFoundError(
                f"No media files found in scratchpad '{temp_dir}' after download."
            )

        # Ensure standalone ADTS .aac output container when 'aac' target was requested
        if str(target_format).strip().lower() == "aac":
            aac_files: list[Path] = []
            ffmpeg_bin = get_ffmpeg_path()
            for media_file in sorted(downloaded_media_files):
                if media_file.suffix.lower() == ".aac":
                    aac_files.append(media_file)
                    continue
                target_aac = media_file.with_suffix(".aac")
                copy_res = subprocess.run(  # noqa: S603
                    [
                        ffmpeg_bin,
                        "-y",
                        "-nostdin",
                        "-protocol_whitelist",
                        "file,pipe",
                        "-i",
                        str(media_file.resolve()),
                        "-vn",
                        "-c:a",
                        "copy",
                        "-f",
                        "adts",
                        str(target_aac),
                    ],
                    capture_output=True,
                    text=True,
                    shell=False,
                    check=False,
                    timeout=180,
                )
                if copy_res.returncode != 0 or not target_aac.exists():
                    convert_audio(
                        media_file,
                        target_aac,
                        target_format="aac",
                        quality_kbps=quality,
                    )
                if media_file.exists():
                    media_file.unlink()
                aac_files.append(target_aac)
            downloaded_media_files = aac_files

        # Process each media file, tag, and move to completed directory
        final_files: list[Path] = []
        scraped_title = (
            strip_control_characters(str(info.get("title"))) if info.get("title") else None
        )
        raw_artist = info.get("artist") or info.get("uploader") or info.get("channel")
        scraped_artist = strip_control_characters(str(raw_artist)) if raw_artist else None
        scraped_album = (
            strip_control_characters(str(info.get("album"))) if info.get("album") else None
        )
        album_name = scraped_album or scraped_title or "Unknown Album"
        uploader = initial_artist or scraped_artist or "Unknown Artist"
        track_durations = _extract_track_durations(info, selected_indices)
        completed_track_durations: list[int] = []
        last_track_artist: str | None = None
        last_track_user_album: str | None = None
        scraped_year = info.get("release_year")
        if scraped_year is None and info.get("upload_date"):
            date_str = str(info.get("upload_date"))
            if len(date_str) >= 4 and date_str[:4].isdigit():
                scraped_year = int(date_str[:4])

        surviving_entries: list[dict[str, Any]] = [
            e
            for e in (info.get("entries") or [])
            if isinstance(e, dict)
        ]
        succeeded_track_indices: set[int] = set()
        seen_final_track_nums: set[int] = set()

        for idx, src_file in enumerate(sorted(downloaded_media_files), start=1):
            if context.cancel_event.is_set():
                raise DownloadCancelledException("Cancelled during tagging.")

            raw_stem = src_file.stem
            prefix_match = re.match(r"^(\d{3})\s*-\s*(.*)$", raw_stem)
            parsed_prefix_idx: int | None = None
            if is_playlist and prefix_match:
                parsed_prefix_idx = int(prefix_match.group(1))
                clean_track_title = sanitize_filename(prefix_match.group(2))
            elif is_playlist and len(raw_stem) > 5 and raw_stem[:3].isdigit():
                parsed_prefix_idx = int(raw_stem[:3])
                clean_track_title = sanitize_filename(raw_stem[6:])
            else:
                clean_track_title = sanitize_filename(raw_stem)

            if is_playlist:
                if selected_indices:
                    if parsed_prefix_idx is not None and parsed_prefix_idx in selected_indices:
                        track_num = parsed_prefix_idx
                    elif (
                        parsed_prefix_idx is not None
                        and 1 <= parsed_prefix_idx <= len(selected_indices)
                        and len(downloaded_media_files) == len(selected_indices)
                    ):
                        track_num = selected_indices[parsed_prefix_idx - 1]
                    elif idx <= len(surviving_entries) and isinstance(
                        surviving_entries[idx - 1].get("playlist_index"), int
                    ):
                        track_num = int(surviving_entries[idx - 1]["playlist_index"])
                    elif parsed_prefix_idx is not None:
                        track_num = parsed_prefix_idx
                    elif idx <= len(selected_indices):
                        track_num = selected_indices[idx - 1]
                    else:
                        track_num = idx
                elif parsed_prefix_idx is not None:
                    track_num = parsed_prefix_idx
                else:
                    track_num = idx
                succeeded_track_indices.add(track_num)
            else:
                track_num = idx

            if is_playlist and track_num in seen_final_track_nums:
                logger.debug(
                    "Skipping duplicate media artifact for job '%s' track %d: %s",
                    job_id,
                    track_num,
                    src_file.name,
                )
                continue
            seen_final_track_nums.add(track_num)

            # Resolve per-track or global metadata overrides
            track_override: MetadataOverride | None = None
            if track_overrides:
                track_override = track_overrides.get(track_num) or track_overrides.get(idx)

            user_title: str | None = None
            if track_override and track_override.title:
                user_title = track_override.title
            elif metadata_overrides and metadata_overrides.title and not is_playlist:
                user_title = metadata_overrides.title

            user_artist: str | None = None
            if track_override and track_override.artist:
                user_artist = track_override.artist
            elif metadata_overrides and metadata_overrides.artist:
                user_artist = metadata_overrides.artist

            user_album: str | None = None
            if track_override and track_override.album:
                user_album = track_override.album
            elif metadata_overrides and metadata_overrides.album:
                user_album = metadata_overrides.album
            elif initial_album:
                user_album = initial_album

            user_year: int | None = None
            if track_override and track_override.year is not None:
                user_year = track_override.year
            elif metadata_overrides and metadata_overrides.year is not None:
                user_year = metadata_overrides.year

            # Resolve artwork with precedence:
            # 1. Per-track custom artwork
            # 2. Global custom artwork
            # 3. Downloaded yt-dlp per-track artwork
            # 4. Downloaded fallback thumbnail
            custom_track_art: Path | None = None
            if track_art_paths:
                custom_track_art = track_art_paths.get(track_num) or track_art_paths.get(idx)
            if not custom_track_art and global_art_path and global_art_path.exists():
                custom_track_art = global_art_path

            track_artwork: Path | None = None
            if custom_track_art and custom_track_art.exists():
                track_artwork = custom_track_art
            else:
                for img_ext in (".jpg", ".jpeg", ".png", ".webp"):
                    candidate = src_file.with_suffix(img_ext)
                    if candidate.exists() and not candidate.name.startswith("custom_artwork"):
                        track_artwork = candidate
                        break
                if not track_artwork:
                    track_artwork = default_artwork_path

            # Resolved final metadata values adhering to precedence
            final_title = user_title or clean_track_title or "Unknown Title"
            final_artist = user_artist or uploader or "Unknown Artist"
            final_album = user_album or (album_name if is_playlist else final_title)
            final_year = user_year if user_year is not None else scraped_year
            last_track_artist = final_artist
            last_track_user_album = user_album

            # Structure clean, safe destination filename
            safe_dest_name = format_track_filename(
                title=final_title,
                extension=src_file.suffix,
                track_index=track_num if is_playlist else None,
            )
            dest_file = safe_path_join(completed_dir, safe_dest_name)
            shutil.move(src_file, dest_file)
            final_files.append(dest_file)

            # Tag audio/video file and update per-track DB status (M25)
            try:
                with get_db_write() as conn:
                    update_track_status(
                        conn,
                        job_id=job_id,
                        track_index=track_num if is_playlist else 1,
                        status=TrackStatus.TAGGING.value,
                    )
            except Exception as track_err:
                logger.debug("Track tagging DB update error: %s", track_err)

            tag_audio_file(
                file_path=dest_file,
                title=final_title,
                artist=final_artist,
                album=final_album,
                track_number=track_num if is_playlist else None,
                artwork_path=track_artwork,
                year=final_year,
            )

            track_duration = track_durations.get(track_num)
            if track_duration is None:
                track_duration = track_durations.get(idx, 0)
            if track_duration > 0:
                completed_track_durations.append(track_duration)

            db_track_idx = track_num if is_playlist else 1
            with get_db_write() as conn:
                add_track_to_job(
                    conn=conn,
                    job_id=job_id,
                    track_index=db_track_idx,
                    track_title=final_title,
                    duration=track_duration,
                )
                update_track_status(
                    conn,
                    job_id=job_id,
                    track_index=db_track_idx,
                    status=TrackStatus.COMPLETED.value,
                )

        # Record failed playlist tracks explicitly (M26)
        partial_failure_note: str | None = None
        if is_playlist:
            with get_db_write() as conn:
                existing_tracks = get_tracks_for_job(conn, job_id)
                expected_indices: list[int] = list(selected_indices or [])
                for t_row in existing_tracks:
                    if t_row["track_index"] not in expected_indices:
                        expected_indices.append(t_row["track_index"])
                failed_missing = [
                    exp_idx
                    for exp_idx in expected_indices
                    if exp_idx not in succeeded_track_indices
                ]
                for fail_idx in failed_missing:
                    if not any(t["track_index"] == fail_idx for t in existing_tracks):
                        add_track_to_job(conn, job_id, fail_idx, f"Track {fail_idx}", 0)
                    update_track_status(
                        conn,
                        job_id=job_id,
                        track_index=fail_idx,
                        status=TrackStatus.FAILED.value,
                        error_message="Track failed or unavailable during playlist extraction.",
                    )
                if failed_missing:
                    partial_failure_note = (
                        f"{len(succeeded_track_indices)} succeeded, "
                        f"{len(failed_missing)} failed (retry failed tracks individually)."
                    )

        # Step 3: Archive packaging (Package ZIP for playlists or multi-file downloads)
        final_delivery_path: Path
        if is_playlist or len(final_files) > 1:
            if not check_disk_space():
                raise StorageLimitExceededException(
                    f"Storage threshold breached before archive packaging for job '{job_id}'."
                )
            playlist_album = (
                metadata_overrides.album
                if metadata_overrides and metadata_overrides.album
                else (initial_album or album_name)
            )
            zip_title = playlist_album if is_playlist else (scraped_title or "download")
            zip_path, zip_size = create_playlist_zip(
                job_id=job_id,
                job_completed_dir=completed_dir,
                playlist_title=zip_title,
                cancel_event=context.cancel_event,
                reclaim_source_files=True,
            )
            final_delivery_path = zip_path
            total_size = zip_size
        else:
            final_delivery_path = final_files[0]
            total_size = final_delivery_path.stat().st_size

        # Step 4: Scratchpad Cleanup
        cleanup_job_temp_dir(job_id)

        if context.cancel_event.is_set():
            raise DownloadCancelledException("Cancelled before completion.")

        # Step 5: Mark Job Completed in SQLite with rich metadata
        profile_str = profile.value if isinstance(profile, DownloadProfile) else profile
        final_media_type = classify_media_type(
            target_format=target_format,
            profile=profile_str,
            is_playlist=is_playlist,
            file_path=str(final_delivery_path),
        )
        media_title = (
            metadata_overrides.title
            if (metadata_overrides and metadata_overrides.title)
            else (explicit_title or scraped_title or final_delivery_path.stem)
        )
        if is_playlist or len(final_files) > 1:
            final_job_artist = (
                metadata_overrides.artist
                if metadata_overrides and metadata_overrides.artist
                else (initial_artist or scraped_artist or "Unknown Artist")
            )
            final_job_album = (
                metadata_overrides.album
                if metadata_overrides and metadata_overrides.album
                else (initial_album or scraped_album or scraped_title or "Unknown Album")
            )
        else:
            final_job_artist = last_track_artist or uploader
            final_job_album = last_track_user_album or scraped_album

        top_duration = _parse_non_negative_int(info.get("duration"))
        if top_duration is not None and (top_duration > 0 or not is_playlist):
            final_duration_seconds: int | None = top_duration
        elif completed_track_durations:
            final_duration_seconds = sum(completed_track_durations)
        elif track_durations:
            final_duration_seconds = sum(track_durations.values())
        else:
            final_duration_seconds = initial_duration

        with self._quota_lock:
            try:
                self._enforce_global_disk_reservation_locked(need_bytes=0, exclude_job_id=job_id)
                if session_id:
                    self.enforce_session_storage_quota(
                        session_id=session_id,
                        estimated_bytes=total_size,
                        exclude_job_id=job_id,
                        include_active_disk=False,
                    )
            except StorageLimitExceededException:
                self._active_estimated_bytes.pop(job_id, None)
                cleanup_job_completed_dir(job_id)
                raise

            with get_db_write() as conn:
                if context.cancel_event.is_set():
                    raise DownloadCancelledException("Cancelled before completion.")
                update_job_status(
                    conn=conn,
                    job_id=job_id,
                    status=JobStatus.COMPLETED.value,
                    progress=100,
                    speed=0.0,
                    eta=0,
                    file_path=str(final_delivery_path),
                    file_size=total_size,
                    downloaded_bytes=total_size,
                    total_bytes=total_size,
                    title=media_title,
                    artist=final_job_artist,
                    album=final_job_album,
                    duration_seconds=final_duration_seconds,
                    media_type=final_media_type,
                    error_message=partial_failure_note,
                )
                if is_playlist and session_id:
                    self._record_playlist_history_locked(
                        conn=conn,
                        session_id=session_id,
                        job_id=job_id,
                        url=url,
                        title=media_title,
                        uploader=final_job_artist,
                        thumbnail_url=info.get("thumbnail"),
                        archive_path=str(final_delivery_path),
                        raw_info=info,
                    )
            self._active_estimated_bytes.pop(job_id, None)

        context.emit(
            ProgressEvent(
                job_id=job_id,
                stage="completed",
                percent=100.0,
                speed_bytes=0.0,
                eta_seconds=0,
                current_track=media_title,
                downloaded_bytes=total_size,
                total_bytes=total_size,
                file_size=total_size,
            )
        )
        logger.info(
            "Job '%s' completed successfully: %s (%d bytes)",
            job_id,
            final_delivery_path,
            total_size,
        )

        with self._registry_lock:
            self._active_jobs.pop(job_id, None)

    def _record_final_state(
        self, job_id: str, status: JobStatus, error_msg: str | None = None
    ) -> None:
        """Updates terminal state in SQLite and cleans up temp and completed directories."""
        safe_error_msg = redact_secrets(error_msg) if error_msg else error_msg
        with self._quota_lock:
            self._active_estimated_bytes.pop(job_id, None)
        cleanup_job_temp_dir(job_id)
        if status in (JobStatus.CANCELLED, JobStatus.FAILED):
            cleanup_job_completed_dir(job_id)

        try:
            with get_db_write() as conn:
                existing_job = get_job(conn, job_id)
                if (
                    existing_job
                    and existing_job.get("status") == JobStatus.CANCELLED.value
                    and status != JobStatus.CANCELLED
                ):
                    status = JobStatus.CANCELLED
                    safe_error_msg = (
                        existing_job.get("error_message") or "Job was cancelled by user."
                    )
                if status in (JobStatus.FAILED, JobStatus.CANCELLED):
                    fail_unfinished_tracks_for_job(
                        conn,
                        job_id=job_id,
                        error_message=safe_error_msg
                        or (
                            "Job was cancelled by user."
                            if status == JobStatus.CANCELLED
                            else "Job failed."
                        ),
                    )
                update_job_status(
                    conn,
                    job_id=job_id,
                    status=status.value,
                    error_message=safe_error_msg,
                )
        except Exception as e:
            logger.error("Failed to record terminal state for job '%s': %s", job_id, e)

        self._dequeue_job_order(job_id)
        with self._registry_lock:
            context = self._active_jobs.pop(job_id, None)

        if context:
            context.emit(
                ProgressEvent(
                    job_id=job_id,
                    stage=status.value,
                    percent=0.0,
                    speed_bytes=0.0,
                    eta_seconds=0,
                    current_track=safe_error_msg or status.value,
                )
            )

    def get_job_info(
        self, job_id: str, session_id: str | None = None
    ) -> dict[str, Any] | None:
        """Retrieves job status from SQLite, optionally checking session ownership."""
        if session_id is not None and (not isinstance(session_id, str) or not session_id.strip()):
            return None
        with get_db_read() as conn:
            return get_job(conn, job_id, session_id=session_id)

    def retry_failed_track(
        self,
        job_id: str,
        track_index: int,
        session_id: str | None = None,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        """Retries a single failed track in an existing playlist job safely and atomically."""
        if not isinstance(session_id, str) or not session_id.strip():
            raise JobNotFoundException("Job not found")

        # Verify ownership BEFORE probing in-memory active state to prevent cross-session disclosure
        with get_db_read() as conn:
            job = get_job(conn, job_id, session_id=session_id)
            if not job:
                raise JobNotFoundException("Job not found")
            tracks = get_tracks_for_job(conn, job_id, session_id=session_id)

        context = JobContext(job_id, request_id=request_id)
        with self._registry_lock:
            if job_id in self._active_jobs:
                raise JobConflictException(
                    "Cannot retry an individual track while the job is currently active."
                )
            self._active_jobs[job_id] = context

        claimed_probe = False
        db_transitioned = False
        prior_job_status = JobStatus.COMPLETED.value
        prior_job_error: str | None = None
        prior_track_error: str | None = None
        prior_retry_count = 0

        try:
            if job.get("status") in ACTIVE_JOB_STATUSES:
                raise JobConflictException(
                    "Cannot retry an individual track while the job is currently active."
                )

            target_track = next(
                (t for t in tracks if t.get("track_index") == track_index), None
            )
            if not target_track:
                raise JobNotFoundException(f"Track {track_index} not found in job '{job_id}'.")
            if target_track.get("status") != TrackStatus.FAILED.value:
                raise ValueError(
                    f"Track {track_index} is '{target_track.get('status')}', not failed."
                )

            validate_url(job["url"], resolve_dns=True)
            claimed_probe = self.circuit_breaker.before_call()

            with self._quota_lock:
                self._enforce_global_disk_reservation_locked(need_bytes=0, exclude_job_id=job_id)
                self.enforce_session_storage_quota(
                    session_id=session_id,
                    estimated_bytes=0,
                    exclude_job_id=job_id,
                )
                with get_db_write() as conn:
                    fresh_job = get_job(conn, job_id, session_id=session_id)
                    if not fresh_job:
                        raise JobNotFoundException("Job not found")
                    if fresh_job.get("status") in ACTIVE_JOB_STATUSES:
                        raise JobConflictException(
                            "Cannot retry an individual track while the job is currently active."
                        )
                    fresh_tracks = get_tracks_for_job(conn, job_id)
                    fresh_track = next(
                        (t for t in fresh_tracks if t.get("track_index") == track_index), None
                    )
                    if not fresh_track:
                        raise JobNotFoundException(
                            f"Track {track_index} not found in job '{job_id}'."
                        )
                    if fresh_track.get("status") != TrackStatus.FAILED.value:
                        raise ValueError(
                            f"Track {track_index} is '{fresh_track.get('status')}', not failed."
                        )

                    prior_job_status = str(fresh_job.get("status") or JobStatus.COMPLETED.value)
                    prior_job_error = fresh_job.get("error_message")
                    prior_track_error = fresh_track.get("error_message")
                    prior_retry_count = int(fresh_track.get("retry_count") or 0)
                    job = fresh_job
                    target_track = fresh_track

                    new_retry_count = increment_track_retry_count(conn, job_id, track_index)
                    update_track_status(
                        conn,
                        job_id=job_id,
                        track_index=track_index,
                        status=TrackStatus.DOWNLOADING.value,
                        error_message="",
                    )
                    update_job_status(
                        conn,
                        job_id=job_id,
                        status=JobStatus.DOWNLOADING.value,
                        error_message="",
                    )
                    db_transitioned = True

            future = self._executor.submit(
                self._run_single_track_retry,
                job=job,
                track=target_track,
                context=context,
                session_id=session_id,
                cb_probe_claimed=claimed_probe,
                prior_track_error=prior_track_error,
            )
            context.future = future
        except Exception:
            self.circuit_breaker.release_probe(claimed_probe)
            if db_transitioned:
                try:
                    with get_db_write() as conn:
                        update_track_status(
                            conn,
                            job_id=job_id,
                            track_index=track_index,
                            status=TrackStatus.FAILED.value,
                            error_message=prior_track_error or "Track retry failed to start.",
                            retry_count=prior_retry_count,
                        )
                        update_job_status(
                            conn,
                            job_id=job_id,
                            status=prior_job_status,
                            error_message=prior_job_error or "",
                        )
                except Exception as rollback_err:
                    logger.error(
                        "Failed to roll back track retry state for '%s' track %d: %s",
                        job_id,
                        track_index,
                        rollback_err,
                    )
            with self._registry_lock:
                if self._active_jobs.get(job_id) is context:
                    self._active_jobs.pop(job_id, None)
            raise

        return {
            "job_id": job_id,
            "track_index": track_index,
            "status": TrackStatus.DOWNLOADING.value,
            "retry_count": new_retry_count,
        }

    def _run_single_track_retry(
        self,
        job: dict[str, Any],
        track: dict[str, Any],
        context: JobContext,
        session_id: str | None = None,
        cb_probe_claimed: bool = False,
        prior_track_error: str | None = None,
    ) -> None:
        """Worker task downloading and merging a single failed track into the parent output."""
        job_id = str(job["id"])
        track_index = int(track["track_index"])
        retry_temp_dir = get_job_temp_dir(f"{job_id}_retry_{track_index}")
        completed_dir = get_job_completed_dir(job_id)
        cb_outcome_recorded = False
        staged_track: Path | None = None
        token = None
        if context.request_id:
            from app.core.logging import reset_request_id, set_request_id

            token = set_request_id(context.request_id)

        def _cleanup_retry_temp() -> None:
            cleanup_job_temp_dir(f"{job_id}_retry_{track_index}")

        def _handle_cancelled_retry() -> None:
            if staged_track and staged_track.exists():
                try:
                    staged_track.unlink()
                except OSError:
                    pass
            with get_db_write() as conn:
                decrement_track_retry_count(conn, job_id, track_index)
                update_track_status(
                    conn,
                    job_id=job_id,
                    track_index=track_index,
                    status=TrackStatus.FAILED.value,
                    error_message=prior_track_error or "Track retry cancelled by user.",
                )
                current_job = get_job(conn, job_id)
                cancel_msg = (
                    (current_job.get("error_message") if current_job else None)
                    or "Job was cancelled by user."
                )
                update_job_status(
                    conn,
                    job_id=job_id,
                    status=JobStatus.CANCELLED.value,
                    error_message=cancel_msg,
                )
            context.emit(
                ProgressEvent(
                    job_id=job_id,
                    stage=JobStatus.CANCELLED.value,
                    percent=0.0,
                    speed_bytes=0.0,
                    eta_seconds=0,
                    current_track="Cancelled",
                    track_index=track_index,
                )
            )

        try:
            if context.cancel_event.is_set():
                raise DownloadCancelledException("Job was cancelled by user.")

            profile_str = str(job.get("profile") or DownloadProfile.STANDARD.value)
            format_str = str(job.get("format") or "mp3_320")
            quality_str = str(job.get("quality") or "320")
            is_video = format_str.lower() in {c.value for c in VideoContainer}

            def _track_progress(event: ProgressEvent) -> None:
                event.track_index = track_index
                context.emit(event)

            info = execute_download(
                job_id=job_id,
                url=job["url"],
                temp_dir=retry_temp_dir,
                target_format=format_str,
                is_playlist=True,
                selected_indices=[track_index],
                progress_callback=_track_progress,
                cancel_event=context.cancel_event,
                profile=profile_str,
                quality=quality_str,
                video_container=format_str if is_video else None,
                video_resolution=quality_str if is_video else None,
            )

            if context.cancel_event.is_set():
                raise DownloadCancelledException("Job was cancelled by user.")

            downloaded = [
                f
                for f in sorted(retry_temp_dir.iterdir())
                if f.is_file() and f.suffix.lower() in MEDIA_EXTENSIONS
            ]
            if not downloaded:
                raise FileNotFoundError(f"Track {track_index} did not produce a media file.")

            src_file = downloaded[0]
            if format_str.strip().lower() == "aac" and src_file.suffix.lower() != ".aac":
                ffmpeg_bin = get_ffmpeg_path()
                target_aac = src_file.with_suffix(".aac")
                copy_res = subprocess.run(  # noqa: S603
                    [
                        ffmpeg_bin,
                        "-y",
                        "-nostdin",
                        "-protocol_whitelist",
                        "file,pipe",
                        "-i",
                        str(src_file.resolve()),
                        "-vn",
                        "-c:a",
                        "copy",
                        "-f",
                        "adts",
                        str(target_aac),
                    ],
                    capture_output=True,
                    text=True,
                    shell=False,
                    check=False,
                    timeout=180,
                )
                if copy_res.returncode != 0 or not target_aac.exists():
                    convert_audio(
                        src_file, target_aac, target_format="aac", quality_kbps=quality_str
                    )
                if src_file.exists():
                    src_file.unlink()
                src_file = target_aac

            raw_stem = src_file.stem
            prefix_match = re.match(r"^(\d{3})\s*-\s*(.*)$", raw_stem)
            clean_title = (
                sanitize_filename(prefix_match.group(2))
                if prefix_match
                else sanitize_filename(raw_stem)
            )
            final_title = (
                clean_title
                or str(track.get("track_title") or "")
                or f"Track {track_index}"
            )
            final_artist = str(job.get("artist") or info.get("uploader") or "Unknown Artist")
            final_album = str(job.get("album") or job.get("title") or "Unknown Album")

            safe_dest_name = format_track_filename(
                title=final_title,
                extension=src_file.suffix,
                track_index=track_index,
            )
            staged_track = safe_path_join(completed_dir, safe_dest_name)
            shutil.move(src_file, staged_track)
            tag_audio_file(
                file_path=staged_track,
                title=final_title,
                artist=final_artist,
                album=final_album,
                track_number=track_index,
            )

            if context.cancel_event.is_set():
                raise DownloadCancelledException("Job was cancelled by user.")

            existing_file_str = job.get("file_path")
            existing_path = Path(existing_file_str) if existing_file_str else None
            if (
                existing_path
                and existing_path.exists()
                and existing_path.suffix.lower() == ".zip"
                and existing_path.resolve().is_relative_to(settings.COMPLETED_DIR.resolve())
            ):
                final_delivery_path, total_size = merge_track_into_archive(
                    existing_zip_path=existing_path,
                    new_track_file=staged_track,
                    track_index=track_index,
                    cancel_event=context.cancel_event,
                )
                if staged_track.exists():
                    staged_track.unlink()
            else:
                final_delivery_path, total_size = create_playlist_zip(
                    job_id=job_id,
                    job_completed_dir=completed_dir,
                    playlist_title=str(job.get("album") or job.get("title") or "playlist"),
                    cancel_event=context.cancel_event,
                    reclaim_source_files=True,
                )

            with self._quota_lock:
                with get_db_write() as conn:
                    if context.cancel_event.is_set():
                        raise DownloadCancelledException("Cancelled before completion.")
                    current_retry_row = next(
                        (
                            t
                            for t in get_tracks_for_job(conn, job_id)
                            if t["track_index"] == track_index
                        ),
                        None,
                    )
                    preserved_retry_count = int(
                        (current_retry_row or {}).get("retry_count") or 0
                    )
                    add_track_to_job(
                        conn=conn,
                        job_id=job_id,
                        track_index=track_index,
                        track_title=final_title,
                        duration=int(track.get("duration") or 0),
                    )
                    update_track_status(
                        conn,
                        job_id=job_id,
                        track_index=track_index,
                        status=TrackStatus.COMPLETED.value,
                        error_message="",
                        retry_count=preserved_retry_count,
                    )
                    all_tracks = get_tracks_for_job(conn, job_id)
                    remaining_failed = sum(
                        1 for t in all_tracks if t["status"] == TrackStatus.FAILED.value
                    )
                    remaining_ok = sum(
                        1 for t in all_tracks if t["status"] == TrackStatus.COMPLETED.value
                    )
                    note = (
                        f"{remaining_ok} succeeded, {remaining_failed} failed "
                        "(retry failed tracks individually)."
                        if remaining_failed > 0
                        else ""
                    )
                    update_job_status(
                        conn,
                        job_id=job_id,
                        status=JobStatus.COMPLETED.value,
                        progress=100,
                        speed=0.0,
                        eta=0,
                        file_path=str(final_delivery_path),
                        file_size=total_size,
                        downloaded_bytes=total_size,
                        total_bytes=total_size,
                        error_message=note,
                    )
                    if session_id and bool(job.get("is_playlist", 1)):
                        self._record_playlist_history_locked(
                            conn=conn,
                            session_id=session_id,
                            job_id=job_id,
                            url=str(job["url"]),
                            title=str(job.get("title") or final_title),
                            uploader=str(job.get("artist") or final_artist),
                            thumbnail_url=info.get("thumbnail"),
                            archive_path=str(final_delivery_path),
                            raw_info=info,
                        )

            self.circuit_breaker.record_success()
            cb_outcome_recorded = True
            context.emit(
                ProgressEvent(
                    job_id=job_id,
                    stage="completed",
                    percent=100.0,
                    speed_bytes=0.0,
                    eta_seconds=0,
                    current_track=str(job.get("title") or final_title),
                    track_index=track_index,
                    total_tracks=len(all_tracks),
                    downloaded_bytes=total_size,
                    total_bytes=total_size,
                    file_size=total_size,
                )
            )
        except DownloadCancelledException:
            logger.info(
                "Single-track retry cancelled for job '%s' track %d.", job_id, track_index
            )
            _handle_cancelled_retry()
        except Exception as exc:
            if context.cancel_event.is_set():
                logger.info(
                    "Single-track retry interrupted by cancellation for job '%s' track %d.",
                    job_id,
                    track_index,
                )
                _handle_cancelled_retry()
                return
            if not is_disk_full_error(exc):
                self.circuit_breaker.record_failure()
                cb_outcome_recorded = True
            raw_err = redact_secrets(str(exc))
            clean_err = re.sub(r"[A-Za-z]:\\[^\s]+", "[path]", raw_err)
            has_existing = self._has_valid_completed_artifact(job.get("file_path"))
            with get_db_write() as conn:
                update_track_status(
                    conn,
                    job_id=job_id,
                    track_index=track_index,
                    status=TrackStatus.FAILED.value,
                    error_message=clean_err,
                )
                update_job_status(
                    conn,
                    job_id=job_id,
                    status=(
                        JobStatus.COMPLETED.value if has_existing else JobStatus.FAILED.value
                    ),
                    error_message=f"Track {track_index} retry failed: {clean_err}",
                )
            context.emit(
                ProgressEvent(
                    job_id=job_id,
                    stage=(
                        JobStatus.COMPLETED.value if has_existing else JobStatus.FAILED.value
                    ),
                    percent=100.0 if has_existing else 0.0,
                    speed_bytes=0.0,
                    eta_seconds=0,
                    current_track=clean_err,
                    track_index=track_index,
                )
            )
        finally:
            _cleanup_retry_temp()
            if not cb_outcome_recorded:
                self.circuit_breaker.release_probe(cb_probe_claimed)
            with self._registry_lock:
                if self._active_jobs.get(job_id) is context:
                    self._active_jobs.pop(job_id, None)
            if token is not None:
                reset_request_id(token)

    @staticmethod
    def _cleanup_job_storage(job_id: str, file_path_str: str | None = None) -> bool:
        """Safely reclaims completed and temp directories (plus confined single-file artifacts)."""
        completed_ok = cleanup_job_completed_dir(job_id)
        temp_ok = cleanup_job_temp_dir(job_id)

        if file_path_str:
            try:
                candidate = Path(file_path_str)
                completed_root = settings.COMPLETED_DIR.resolve()
                if not candidate.is_symlink():
                    resolved_file = candidate.resolve()
                    if (
                        resolved_file.parent == completed_root
                        and resolved_file.is_file()
                        and job_id in resolved_file.name
                    ):
                        resolved_file.unlink(missing_ok=True)
            except OSError as exc:
                logger.warning("Failed to remove legacy file for job '%s': %s", job_id, exc)
                completed_ok = False

        return completed_ok and temp_ok

    def delete_job(self, job_id: str, session_id: str | None) -> bool:
        """Safely deletes a session-owned terminal job, its tracks, and physical storage."""
        if not session_id:
            raise JobNotFoundException("Job not found")

        with get_db_read() as conn:
            job = get_job(conn, job_id, session_id=session_id)
        if not job:
            raise JobNotFoundException("Job not found")

        if job.get("status") in ACTIVE_JOB_STATUSES or job_id in self.get_running_job_ids():
            raise JobConflictException(
                "Cannot delete an active or cancelling job. Wait for it to finish first."
            )

        if not self._cleanup_job_storage(job_id, job.get("file_path")):
            raise JobConflictException(
                "Could not remove job files from storage because they are currently in use."
            )

        if job_id in self.get_running_job_ids():
            raise JobConflictException(
                "Cannot delete an active or cancelling job. Wait for it to finish first."
            )

        with get_db_write() as conn:
            deleted = delete_job_record(conn, job_id, session_id=session_id)
            if not deleted:
                existing = get_job(conn, job_id, session_id=session_id)
                if existing and existing.get("status") in ACTIVE_JOB_STATUSES:
                    raise JobConflictException(
                        "Cannot delete an active or cancelling job. Wait for it to finish first."
                    )
                raise JobNotFoundException("Job not found")

        logger.info("Safely deleted job '%s' and reclaimed storage.", job_id)
        return True

    def delete_terminal_jobs(
        self,
        session_id: str | None,
        status_filter: str | None = None,
    ) -> dict[str, Any]:
        """Bulk-deletes session-owned terminal jobs while skipping active/cancelling workers."""
        if not session_id:
            return {
                "deleted_count": 0,
                "deleted_job_ids": [],
                "skipped_active_count": 0,
                "failed_count": 0,
            }

        norm_status: str | None = None
        if status_filter is not None and status_filter.strip():
            norm_status = status_filter.strip().lower()
            if norm_status in ACTIVE_JOB_STATUSES:
                raise JobConflictException(
                    f"Cannot bulk-delete jobs in active status '{norm_status}'."
                )
            if norm_status not in TERMINAL_JOB_STATUSES:
                allowed = ", ".join(TERMINAL_JOB_STATUSES)
                raise ValueError(
                    f"Unsupported terminal status filter '{status_filter}'. Allowed: {allowed}."
                )

        with get_db_read() as conn:
            candidates = list_terminal_jobs_for_session(
                conn, session_id=session_id, status=norm_status
            )
            active_db_count = (
                count_active_jobs_for_session(conn, session_id=session_id)
                if norm_status is None
                else 0
            )

        running_ids = self.get_running_job_ids()
        skipped_running = 0
        failed_count = 0
        reclaimed_candidates: list[str] = []

        for job in candidates:
            jid = job["id"]
            if jid in running_ids:
                skipped_running += 1
                continue
            if self._cleanup_job_storage(jid, job.get("file_path")):
                reclaimed_candidates.append(jid)
            else:
                failed_count += 1

        final_running_ids = self.get_running_job_ids()
        eligible_ids: list[str] = []
        for jid in reclaimed_candidates:
            if jid in final_running_ids:
                skipped_running += 1
            else:
                eligible_ids.append(jid)

        deleted_ids: list[str] = []
        if eligible_ids:
            with get_db_write() as conn:
                deleted_ids = delete_terminal_jobs_by_ids(conn, eligible_ids, session_id=session_id)

        return {
            "deleted_count": len(deleted_ids),
            "deleted_job_ids": deleted_ids,
            "skipped_active_count": active_db_count + skipped_running,
            "failed_count": failed_count,
        }

    def shutdown(self, wait: bool = True) -> None:
        """Gracefully terminates the worker thread pool."""
        logger.info("Shutting down JobManager worker pool...")
        with self._queue_lock:
            pending_queued_ids = list(self._queued_order)
            self._queued_order.clear()
        with self._registry_lock:
            active_contexts = list(self._active_jobs.values())
        for ctx in active_contexts:
            ctx.cancel_event.set()
        self._executor.shutdown(wait=wait, cancel_futures=True)
        for ctx in active_contexts:
            is_unstarted = ctx.job_id in pending_queued_ids or (
                ctx.future is not None and ctx.future.cancelled()
            )
            if is_unstarted:
                with self._quota_lock:
                    self._active_estimated_bytes.pop(ctx.job_id, None)
                with get_db_write() as conn:
                    row = get_job(conn, ctx.job_id)
                    if row and row.get("status") == JobStatus.QUEUED.value:
                        update_job_status(
                            conn,
                            job_id=ctx.job_id,
                            status=JobStatus.CANCELLED.value,
                            error_message="Job cancelled due to server shutdown.",
                        )
                with self._registry_lock:
                    self._active_jobs.pop(ctx.job_id, None)


# Singleton instance for application-wide service usage
job_manager = JobManager()
