"""SONORA API v1 Endpoint Router.

Provides REST and SSE endpoints for metadata inspection, download job submission,
real-time progress event streaming, cancellation, and completed file delivery.
"""

import asyncio
import json
import logging
import math
import threading
import uuid
from collections import deque
from collections.abc import AsyncGenerator, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import quote

from fastapi import (
    APIRouter,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
    status,
)
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field, field_validator

from app.core.config import settings
from app.core.constants import (
    PROFILE_TAXONOMY,
    DownloadProfile,
    ErrorCode,
    JobStatus,
    TrackStatus,
    VideoContainer,
    classify_media_type,
    normalize_media_type,
)
from app.core.logging import install_secret_redaction_filters, redact_secrets
from app.core.security import (
    UPLOAD_ALLOWED_EXTENSIONS,
    InvalidURLException,
    SSRFSecurityException,
    extract_client_ip,
    parse_http_range,
    validate_upload_magic_bytes,
    validate_url,
)
from app.core.session import get_or_create_session_id
from app.db.database import get_db_read
from app.db.repository import (
    _is_timestamp_expired,
    get_job,
    get_job_queue_position,
    get_playlist_history_by_id,
    get_playlist_track_history,
    get_queued_job_positions,
    get_tracks_for_job,
    list_jobs_paginated,
    list_playlist_history,
)
from app.engine.audio_tagger import probe_media_info_with_ffmpeg
from app.engine.janitor import cleanup_job_temp_dir, get_job_temp_dir
from app.engine.sanitizer import safe_path_join, sanitize_filename
from app.engine.ytdlp_engine import ProgressEvent
from app.models.metadata import MetadataOverride, strip_control_characters
from app.services.job_manager import (
    CircuitBreakerOpenException,
    InvalidFormatException,
    JobConflictException,
    JobManager,
    JobNotFoundException,
    PlaylistQuotaExceededException,
    QueueFullException,
    RateLimiter,
    RateLimitExceededException,
    RateLimitStatus,
    StorageLimitExceededException,
    job_manager,
)
from app.services.metadata_service import extract_metadata
from app.services.playlist_sync_service import analyze_playlist_sync

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1", tags=["SONORA Core API"])


def get_job_manager() -> JobManager:
    """Retrieves the active global JobManager instance."""
    install_secret_redaction_filters()
    return job_manager


class MetadataRequest(BaseModel):
    """Payload for pre-download metadata inspection."""

    url: str = Field(..., description="Target media URL to inspect")
    is_playlist: bool = Field(default=False, description="Hint whether URL target is a playlist")
    offset: int = Field(default=0, ge=0, description="Optional 0-based tracklist offset")
    limit: int | None = Field(
        default=None, ge=1, le=500, description="Optional tracklist page size"
    )
    fetch_all: bool = Field(
        default=False, description="Fetch complete paginated playlist up to discovery cap"
    )


class TrackSubmitMeta(BaseModel):
    """Optional pre-registration track metadata supplied on job submission (M25)."""

    index: int = Field(..., ge=1)
    title: str | None = Field(default=None, max_length=500)
    duration_seconds: int = Field(default=0, ge=0)
    id: str | None = Field(default=None, max_length=256)
    url: str | None = Field(default=None, max_length=2048)
    artist: str | None = Field(default=None, max_length=500)


class PlaylistSyncRequest(BaseModel):
    """Payload for Smart Playlist Sync inspection (Commit #12)."""

    url: str = Field(..., description="Playlist URL to compare against persistent history")
    is_playlist: bool = Field(default=True)
    fetch_all: bool = Field(default=True)


class PlaylistSyncDownloadRequest(BaseModel):
    """Payload for Smart Playlist Sync selective/full download (Commit #12/#13)."""

    url: str = Field(..., description="Playlist URL to synchronize")
    mode: Literal["new_only", "retry_failed", "new_and_failed", "full"] = Field(
        default="new_only",
        description="Sync download mode",
    )
    format: str = Field(default="mp3_320")
    quality: str = Field(default="320")
    profile: DownloadProfile | str | None = Field(default=DownloadProfile.STANDARD)
    video_container: str | None = Field(default=None)
    video_resolution: str | None = Field(default=None)
    selected_indices: list[int] | None = Field(default=None)
    metadata_overrides: MetadataOverride | None = Field(default=None)
    track_overrides: dict[int, MetadataOverride] | None = Field(default=None)

    @field_validator("profile", mode="before")
    @classmethod
    def validate_profile(cls, v: Any) -> DownloadProfile | str | None:
        return JobSubmitRequest.validate_profile(v)


class JobSubmitRequest(BaseModel):
    """Payload for submitting a new download job."""

    url: str = Field(..., description="Target media URL")
    format: str = Field(default="mp3_320", description="Selected audio format code")
    quality: str = Field(default="320", description="Quality selection string")
    profile: DownloadProfile | str | None = Field(
        default=DownloadProfile.STANDARD,
        description=(
            "Download profile (audiophile, standard, space_saver, raw_video, "
            "or null/custom for explicit formats)"
        ),
    )
    is_playlist: bool = Field(default=False, description="Whether job is a playlist")
    selected_indices: list[int] | None = Field(
        default=None, description="Selected playlist track indices"
    )
    title: str | None = Field(default=None, description="Optional custom title override")
    artist: str | None = Field(
        default=None, max_length=500, description="Optional artist metadata"
    )
    album: str | None = Field(
        default=None, max_length=500, description="Optional album metadata"
    )
    duration_seconds: int | None = Field(
        default=None, ge=0, description="Optional media duration in seconds"
    )
    estimated_bytes: int | None = Field(
        default=None, ge=0, description="Optional estimated output size in bytes"
    )
    video_container: VideoContainer | str | None = Field(
        default=None, description="Target video container (mp4, mkv, webm)"
    )
    video_resolution: int | str | None = Field(
        default=None, description="Optional maximum video resolution (360p..2160p or best)"
    )
    available_heights: list[int] | None = Field(
        default=None, description="Reported source video heights for anti-upscaling guardrails"
    )
    metadata_overrides: MetadataOverride | None = Field(
        default=None,
        description="Custom metadata and artwork overrides for media item",
    )
    track_overrides: dict[int, MetadataOverride] | None = Field(
        default=None,
        description="Optional per-track metadata overrides for playlist items",
    )
    tracks: list[TrackSubmitMeta] | None = Field(
        default=None,
        description="Optional track list metadata for live per-track status pre-registration",
    )

    @field_validator("artist", "album", mode="before")
    @classmethod
    def sanitize_optional_metadata(cls, v: Any) -> str | None:
        if v is None:
            return None
        if isinstance(v, str):
            return strip_control_characters(v)
        return strip_control_characters(str(v))

    @field_validator("track_overrides", mode="before")
    @classmethod
    def validate_track_overrides(cls, v: Any) -> dict[int, Any] | None:
        if not v:
            return None
        if isinstance(v, dict):
            res: dict[int, Any] = {}
            for k, val in v.items():
                try:
                    int_k = int(k)
                    res[int_k] = val
                except (ValueError, TypeError):
                    raise ValueError(f"Track index key '{k}' must be an integer.") from None
            return res
        return v

    @field_validator("profile", mode="before")
    @classmethod
    def validate_profile(cls, v: Any) -> DownloadProfile | str | None:
        if v is None:
            return None
        if isinstance(v, DownloadProfile):
            return v
        if isinstance(v, str):
            val = v.strip().lower()
            if not val:
                return None
            if val == "custom":
                return "custom"
            try:
                return DownloadProfile(val)
            except ValueError:
                valid_names = ", ".join(p.value for p in DownloadProfile)
                msg = f"Unsupported profile '{v}'. Must be one of: {valid_names}."
                raise ValueError(msg) from None
        return DownloadProfile.STANDARD


def _sanitize_error_message(msg: str | None) -> str:
    """Redacts secrets and strips internal system file paths and tracebacks from error strings."""
    if not msg or not isinstance(msg, str) or not msg.strip():
        return "An internal processing error occurred."
    import re

    cleaned = redact_secrets(msg)
    # Replace Windows and Linux file paths
    cleaned = re.sub(r"[A-Za-z]:\\[^:\n\r]+", "[path]", cleaned)
    cleaned = re.sub(r"/[^\s:\n\r]+", "[path]", cleaned)
    # Truncate raw python tracebacks
    if "Traceback (most recent call last):" in cleaned:
        cleaned = cleaned.split("Traceback (most recent call last):")[0].strip()
    return cleaned or "Download processing failed."


def _check_file_availability(file_path_str: str | None) -> bool:
    """Verifies that a completed file exists on storage and is confined to COMPLETED_DIR."""
    if not file_path_str:
        return False
    try:
        resolved_file = Path(file_path_str).resolve()
        resolved_dir = settings.COMPLETED_DIR.resolve()
        return (
            resolved_file.is_relative_to(resolved_dir)
            and resolved_file.exists()
            and resolved_file.is_file()
        )
    except Exception:
        return False


def _format_job_response(
    job: dict[str, Any],
    tracks: list[dict[str, Any]] | None = None,
    queue_position: int | None = None,
) -> dict[str, Any]:
    """Formats a database job record into an API-safe response dictionary."""
    file_path_str = job.get("file_path")
    file_available = _check_file_availability(file_path_str)

    res = dict(job)
    res.pop("file_path", None)
    res["file_available"] = file_available
    res["download_url"] = f"/api/v1/downloads/{job['id']}/file" if file_available else None
    res.setdefault("artist", None)
    res.setdefault("album", None)
    res.setdefault("duration_seconds", None)
    res.setdefault("downloaded_bytes", None)
    res.setdefault("total_bytes", None)
    res["queue_position"] = queue_position if res.get("status") == JobStatus.QUEUED.value else None
    raw_media_type = res.get("media_type")
    if isinstance(raw_media_type, str) and raw_media_type.strip():
        res["media_type"] = raw_media_type.strip().lower()
    else:
        res["media_type"] = classify_media_type(
            target_format=res.get("format"),
            profile=res.get("profile"),
            is_playlist=bool(res.get("is_playlist")),
            file_path=file_path_str,
        )
    if res.get("error_message"):
        res["error_message"] = _sanitize_error_message(res["error_message"])
    if tracks is not None:
        res["total_tracks"] = len(tracks)
        res["succeeded_tracks"] = sum(
            1 for t in tracks if t.get("status") == TrackStatus.COMPLETED.value
        )
        res["failed_tracks"] = sum(
            1 for t in tracks if t.get("status") == TrackStatus.FAILED.value
        )
    return res


def _validate_media_type_filter(media_type: str | None) -> str | None:
    """Validates and normalizes optional media_type query filter for GET /jobs."""
    try:
        return normalize_media_type(media_type)
    except ValueError as err:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "code": ErrorCode.INVALID_FORMAT.value,
                "message": redact_secrets(str(err)),
            },
        ) from err


def _rate_limit_headers(status_info: RateLimitStatus) -> dict[str, str]:
    """Formats standard X-RateLimit-* headers from a rate-limit admission check."""
    headers = {
        "X-RateLimit-Limit": str(status_info.limit),
        "X-RateLimit-Remaining": str(status_info.remaining),
        "X-RateLimit-Reset": str(status_info.reset_epoch),
    }
    if not status_info.allowed and status_info.retry_after > 0:
        headers["Retry-After"] = str(status_info.retry_after)
    return headers


def _enforce_rate_limit(
    limiter: RateLimiter,
    request: Request,
    response: Response | None = None,
    detail_message: str = "Rate limit exceeded. Please wait before retrying.",
) -> dict[str, str]:
    """Consumes one token for the request client IP and applies/returns rate-limit headers."""
    client_ip = extract_client_ip(request)
    rate_info = limiter.consume(client_ip)
    headers = _rate_limit_headers(rate_info)
    if response is not None:
        for header_name, header_val in headers.items():
            response.headers[header_name] = header_val
    if not rate_info.allowed:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail={
                "code": ErrorCode.RATE_LIMIT_EXCEEDED.value,
                "message": detail_message,
            },
            headers=headers,
        )
    return headers


def _enqueue_sse_event(
    target_queue: asyncio.Queue[ProgressEvent | None],
    event: ProgressEvent | None,
) -> None:
    """Enqueues an SSE event into a bounded queue, evicting oldest buffered item when full."""
    if target_queue.full():
        try:
            target_queue.get_nowait()
        except asyncio.QueueEmpty:
            pass
    try:
        target_queue.put_nowait(event)
    except asyncio.QueueFull:
        pass


class SSEBackpressureBuffer:
    """Thread-safe bounded SSE ring buffer with single-flight event-loop wakeup (M43)."""

    def __init__(self, maxsize: int, loop: asyncio.AbstractEventLoop) -> None:
        self.maxsize = max(1, int(maxsize))
        self._loop = loop
        self._buffer: deque[ProgressEvent] = deque(maxlen=self.maxsize)
        self._lock = threading.Lock()
        self._wake_event = asyncio.Event()
        self._wake_scheduled = False
        self.dropped_count = 0

    def __len__(self) -> int:
        with self._lock:
            return len(self._buffer)

    def push(self, event: ProgressEvent) -> None:
        should_wake = False
        with self._lock:
            if len(self._buffer) >= self.maxsize:
                self.dropped_count += 1
            self._buffer.append(event)
            if not self._wake_scheduled:
                self._wake_scheduled = True
                should_wake = True
        if should_wake:
            try:
                self._loop.call_soon_threadsafe(self._wake_event.set)
            except RuntimeError:
                with self._lock:
                    self._wake_scheduled = False

    async def drain_or_wait(self, timeout: float = 1.0) -> list[ProgressEvent]:
        with self._lock:
            if self._buffer:
                items = list(self._buffer)
                self._buffer.clear()
                self._wake_scheduled = False
                return items
            self._wake_event.clear()
            self._wake_scheduled = False

        await asyncio.wait_for(self._wake_event.wait(), timeout=timeout)
        with self._lock:
            items = list(self._buffer)
            self._buffer.clear()
            self._wake_scheduled = False
            return items


@router.post("/metadata")
async def inspect_metadata(
    payload: MetadataRequest, request: Request, response: Response
) -> dict[str, Any]:
    """Inspects a media URL and returns normalized tracklist metadata."""
    manager = get_job_manager()
    rate_headers = _enforce_rate_limit(
        manager.metadata_rate_limiter,
        request,
        response,
        detail_message="Metadata inspection rate limit exceeded. Please wait before retrying.",
    )
    claimed_probe = False
    cb_outcome_recorded = False
    try:
        validate_url(payload.url, resolve_dns=False)
        claimed_probe = manager.circuit_breaker.before_call()
        # Run blocking metadata extraction in threadpool to keep event loop responsive
        loop = asyncio.get_running_loop()
        if payload.offset == 0 and payload.limit is None and not payload.fetch_all:
            result = await loop.run_in_executor(
                None, extract_metadata, payload.url, payload.is_playlist
            )
        else:
            result = await loop.run_in_executor(
                None,
                lambda: extract_metadata(
                    payload.url,
                    payload.is_playlist,
                    offset=payload.offset,
                    limit=payload.limit,
                    fetch_all=payload.fetch_all,
                ),
            )
        manager.circuit_breaker.record_success()
        cb_outcome_recorded = True
        return {"status": "success", "data": result}
    except CircuitBreakerOpenException as e:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "code": ErrorCode.CIRCUIT_BREAKER_OPEN.value,
                "message": redact_secrets(str(e)),
            },
            headers={**rate_headers, "Retry-After": str(e.retry_after_seconds)},
        ) from e
    except (InvalidURLException, SSRFSecurityException) as e:
        logger.warning("SSRF / Invalid URL rejected in metadata extraction: %s", e)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "code": ErrorCode.SSRF_VIOLATION.value
                if isinstance(e, SSRFSecurityException)
                else ErrorCode.INVALID_URL.value,
                "message": redact_secrets(str(e)),
            },
            headers=rate_headers,
        ) from e
    except Exception as e:
        manager.circuit_breaker.record_failure()
        cb_outcome_recorded = True
        logger.error("Metadata extraction error: %s", e)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail={
                "code": ErrorCode.EXTRACTION_FAILED.value,
                "message": _sanitize_error_message(str(e)),
            },
            headers=rate_headers,
        ) from e
    finally:
        if claimed_probe and not cb_outcome_recorded:
            manager.circuit_breaker.release_probe(claimed_probe)


@router.post("/jobs", status_code=status.HTTP_201_CREATED)
async def create_download_job(
    payload: JobSubmitRequest, request: Request, response: Response
) -> dict[str, Any]:
    """Submits a new single-track or playlist download job."""
    manager = get_job_manager()
    rate_headers = _enforce_rate_limit(
        manager.rate_limiter,
        request,
        response,
        detail_message="Submission rate limit exceeded. Please wait a minute before retrying.",
    )

    # HIGH-03: Reject empty playlist selections
    if (
        payload.is_playlist
        and payload.selected_indices is not None
        and len(payload.selected_indices) == 0
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "code": ErrorCode.INVALID_URL.value,
                "message": "At least one track must be selected for playlist downloads.",
            },
            headers=rate_headers,
        )

    client_ip = extract_client_ip(request)
    session_id, _ = get_or_create_session_id(request)
    request_id = getattr(request.state, "request_id", None)

    fields_set = payload.model_fields_set
    explicit_format = payload.format if "format" in fields_set else None
    explicit_quality = payload.quality if "quality" in fields_set else None
    explicit_profile = payload.profile if "profile" in fields_set else None

    try:
        job_id = manager.submit_job(
            url=payload.url,
            target_format=explicit_format,
            quality=explicit_quality,
            profile=explicit_profile,
            is_playlist=payload.is_playlist,
            selected_indices=payload.selected_indices,
            title=payload.title,
            client_id=client_ip,
            metadata_overrides=payload.metadata_overrides,
            track_overrides=payload.track_overrides,
            session_id=session_id,
            request_id=request_id,
            check_rate_limit=False,
            artist=payload.artist,
            album=payload.album,
            duration_seconds=payload.duration_seconds,
            estimated_bytes=payload.estimated_bytes,
            video_container=payload.video_container,
            video_resolution=payload.video_resolution,
            available_heights=payload.available_heights,
            tracks=(
                [t.model_dump() for t in payload.tracks] if payload.tracks else None
            ),
        )
        return {
            "status": "success",
            "data": {
                "job_id": job_id,
                "status": JobStatus.QUEUED.value,
                "queue_position": manager.get_queue_position(job_id),
            },
        }
    except RateLimitExceededException as e:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail={
                "code": ErrorCode.RATE_LIMIT_EXCEEDED.value,
                "message": "Submission rate limit exceeded. Please wait a minute before retrying.",
            },
            headers=rate_headers,
        ) from e
    except QueueFullException as e:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail={
                "code": ErrorCode.QUEUE_FULL.value,
                "message": redact_secrets(str(e)),
            },
            headers=rate_headers,
        ) from e
    except PlaylistQuotaExceededException as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "code": ErrorCode.STORAGE_LIMIT_EXCEEDED.value,
                "message": redact_secrets(str(e)),
            },
            headers=rate_headers,
        ) from e
    except StorageLimitExceededException as e:
        raise HTTPException(
            status_code=status.HTTP_507_INSUFFICIENT_STORAGE,
            detail={
                "code": ErrorCode.STORAGE_LIMIT_EXCEEDED.value,
                "message": redact_secrets(str(e)),
            },
            headers=rate_headers,
        ) from e
    except (InvalidURLException, SSRFSecurityException) as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "code": ErrorCode.SSRF_VIOLATION.value
                if isinstance(e, SSRFSecurityException)
                else ErrorCode.INVALID_URL.value,
                "message": redact_secrets(str(e)),
            },
            headers=rate_headers,
        ) from e
    except InvalidFormatException as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "code": ErrorCode.INVALID_FORMAT.value,
                "message": redact_secrets(str(e)),
            },
            headers=rate_headers,
        ) from e
    except CircuitBreakerOpenException as e:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "code": ErrorCode.CIRCUIT_BREAKER_OPEN.value,
                "message": redact_secrets(str(e)),
            },
            headers={**rate_headers, "Retry-After": str(e.retry_after_seconds)},
        ) from e
    except Exception as e:
        logger.error("Failed to submit download job: %s", e)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail={
                "code": ErrorCode.INTERNAL_ERROR.value,
                "message": _sanitize_error_message(str(e)),
            },
            headers=rate_headers,
        ) from e


@router.post("/uploads/jobs", status_code=status.HTTP_201_CREATED)
async def create_upload_conversion_job(
    request: Request,
    response: Response,
    file: Annotated[UploadFile, File(...)],
    format: Annotated[str | None, Form()] = None,
    quality: Annotated[str | None, Form()] = None,
    profile: Annotated[str | None, Form()] = None,
    video_container: Annotated[str | None, Form()] = None,
    video_resolution: Annotated[str | None, Form()] = None,
    title: Annotated[str | None, Form()] = None,
    artist: Annotated[str | None, Form()] = None,
    album: Annotated[str | None, Form()] = None,
    year: Annotated[int | None, Form()] = None,
) -> dict[str, Any]:
    """Accepts a bounded user-owned media file upload and queues conversion/tagging (M23)."""
    manager = get_job_manager()
    rate_headers = _enforce_rate_limit(
        manager.rate_limiter,
        request,
        response,
        detail_message="Submission rate limit exceeded. Please wait a minute before retrying.",
    )

    max_upload_bytes = max(1, int(settings.MAX_UPLOAD_BYTES))
    raw_content_length = request.headers.get("content-length")
    if raw_content_length and raw_content_length.isdigit():
        if int(raw_content_length) > max_upload_bytes + (2 * 1024 * 1024):
            raise HTTPException(
                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                detail={
                    "code": ErrorCode.FILE_TOO_LARGE.value,
                    "message": f"Upload exceeds maximum allowed size of {max_upload_bytes} bytes.",
                },
                headers=rate_headers,
            )

    raw_file_size = getattr(file, "size", None)
    if (
        isinstance(raw_file_size, int)
        and not isinstance(raw_file_size, bool)
        and raw_file_size > max_upload_bytes
    ):
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail={
                "code": ErrorCode.FILE_TOO_LARGE.value,
                "message": f"Upload exceeds maximum allowed size of {max_upload_bytes} bytes.",
            },
            headers=rate_headers,
        )

    raw_filename = Path(file.filename or "").name
    if not raw_filename:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "code": ErrorCode.UNSUPPORTED_MEDIA.value,
                "message": "Uploaded filename cannot be empty.",
            },
            headers=rate_headers,
        )

    ext = Path(raw_filename).suffix.lower()
    if ext not in UPLOAD_ALLOWED_EXTENSIONS:
        allowed = ", ".join(sorted(UPLOAD_ALLOWED_EXTENSIONS))
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "code": ErrorCode.UNSUPPORTED_MEDIA.value,
                "message": (
                    f"Unsupported uploaded media extension '{ext or '(none)'}'. "
                    f"Allowed: {allowed}."
                ),
            },
            headers=rate_headers,
        )

    if year is not None and (year < 1000 or year > 2100):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "code": ErrorCode.INVALID_FORMAT.value,
                "message": "Year must be between 1000 and 2100.",
            },
            headers=rate_headers,
        )

    try:
        v_cont = video_container.strip() if (video_container and video_container.strip()) else None
        v_res = (
            video_resolution.strip() if (video_resolution and video_resolution.strip()) else None
        )
        resolved_profile_str, resolved_fmt, resolved_qual = manager.resolve_format_and_profile(
            target_format=format if (format and format.strip()) else None,
            quality=quality if (quality and quality.strip()) else None,
            profile=profile if (profile and profile.strip()) else None,
            video_container=v_cont,
            video_resolution=v_res,
        )
    except InvalidFormatException as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": ErrorCode.INVALID_FORMAT.value, "message": redact_secrets(str(exc))},
            headers=rate_headers,
        ) from exc

    session_id, _ = get_or_create_session_id(request)
    try:
        manager.preflight_queue_admission(session_id)
    except QueueFullException as exc:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail={
                "code": ErrorCode.QUEUE_FULL.value,
                "message": redact_secrets(str(exc)),
            },
            headers=rate_headers,
        ) from exc

    request_id = getattr(request.state, "request_id", None)
    job_id = str(uuid.uuid4())
    expected_upload_bytes = (
        raw_file_size
        if isinstance(raw_file_size, int)
        and not isinstance(raw_file_size, bool)
        and raw_file_size > 0
        else 0
    )
    try:
        manager.preflight_upload_quota(
            job_id=job_id,
            session_id=session_id,
            expected_bytes=expected_upload_bytes,
        )
    except StorageLimitExceededException as exc:
        raise HTTPException(
            status_code=status.HTTP_507_INSUFFICIENT_STORAGE,
            detail={
                "code": ErrorCode.STORAGE_LIMIT_EXCEEDED.value,
                "message": redact_secrets(str(exc)),
            },
            headers=rate_headers,
        ) from exc

    temp_dir = get_job_temp_dir(job_id)
    safe_stem = sanitize_filename(Path(raw_filename).stem) or "upload_source"
    dest_path = safe_path_join(temp_dir, f"{safe_stem}{ext or '.bin'}")

    bytes_written = 0
    last_quota_checked_bytes = 0
    magic_verified_early = False
    upload_committed = False
    header_buf = bytearray()
    try:
        with open(dest_path, "wb") as out_fh:
            while True:
                chunk = await file.read(65536)
                if not chunk:
                    break
                next_total = bytes_written + len(chunk)
                if next_total > max_upload_bytes:
                    raise HTTPException(
                        status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                        detail={
                            "code": ErrorCode.FILE_TOO_LARGE.value,
                            "message": (
                                f"Upload exceeds maximum allowed size of {max_upload_bytes} bytes."
                            ),
                        },
                        headers=rate_headers,
                    )

                if len(header_buf) < 64:
                    header_buf.extend(chunk[: 64 - len(header_buf)])
                if not magic_verified_early and len(header_buf) >= 64:
                    validate_upload_magic_bytes(raw_filename, bytes(header_buf))
                    magic_verified_early = True

                if (
                    last_quota_checked_bytes == 0
                    or (next_total - last_quota_checked_bytes) >= 262144
                ):
                    manager.update_upload_reservation(
                        job_id=job_id,
                        session_id=session_id,
                        bytes_written=next_total,
                        delta_bytes=next_total - bytes_written,
                    )
                    last_quota_checked_bytes = next_total

                out_fh.write(chunk)
                bytes_written = next_total

        if bytes_written == 0:
            raise InvalidURLException("Uploaded file cannot be empty.")

        if not magic_verified_early:
            validate_upload_magic_bytes(raw_filename, bytes(header_buf))

        manager.update_upload_reservation(
            job_id=job_id,
            session_id=session_id,
            bytes_written=bytes_written,
            delta_bytes=0,
        )

        loop = asyncio.get_running_loop()
        probe = await loop.run_in_executor(None, probe_media_info_with_ffmpeg, dest_path)
        if not probe.get("recognized"):
            raise InvalidURLException("Uploaded file does not contain a valid media stream.")
        if resolved_fmt in {c.value for c in VideoContainer} and not probe.get("has_video"):
            raise InvalidURLException(
                f"Cannot convert audio-only upload to video container '{resolved_fmt}'."
            )

        src_height = probe.get("height")
        source_h_int = src_height if isinstance(src_height, int) and src_height > 0 else None

        is_vid_target = resolved_fmt in {c.value for c in VideoContainer}
        manager.submit_upload_job(
            job_id=job_id,
            source_path=dest_path,
            original_filename=raw_filename,
            uploaded_bytes=bytes_written,
            target_format=resolved_fmt,
            quality=resolved_qual,
            profile=resolved_profile_str,
            video_container=resolved_fmt if is_vid_target else None,
            video_resolution=resolved_qual if is_vid_target else None,
            source_height=source_h_int,
            title=title,
            artist=artist,
            album=album,
            year=year,
            session_id=session_id,
            request_id=request_id,
        )
        upload_committed = True
        return {
            "status": "success",
            "data": {
                "job_id": job_id,
                "status": JobStatus.QUEUED.value,
                "queue_position": manager.get_queue_position(job_id),
            },
        }
    except HTTPException:
        raise
    except QueueFullException as exc:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail={"code": ErrorCode.QUEUE_FULL.value, "message": redact_secrets(str(exc))},
            headers=rate_headers,
        ) from exc
    except InvalidURLException as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": ErrorCode.UNSUPPORTED_MEDIA.value, "message": redact_secrets(str(exc))},
            headers=rate_headers,
        ) from exc
    except InvalidFormatException as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": ErrorCode.INVALID_FORMAT.value, "message": redact_secrets(str(exc))},
            headers=rate_headers,
        ) from exc
    except StorageLimitExceededException as exc:
        raise HTTPException(
            status_code=status.HTTP_507_INSUFFICIENT_STORAGE,
            detail={
                "code": ErrorCode.STORAGE_LIMIT_EXCEEDED.value,
                "message": redact_secrets(str(exc)),
            },
            headers=rate_headers,
        ) from exc
    except CircuitBreakerOpenException as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "code": ErrorCode.CIRCUIT_BREAKER_OPEN.value,
                "message": redact_secrets(str(exc)),
            },
            headers={**rate_headers, "Retry-After": str(exc.retry_after_seconds)},
        ) from exc
    except Exception as exc:
        logger.error("Failed to process uploaded media job: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail={
                "code": ErrorCode.INTERNAL_ERROR.value,
                "message": _sanitize_error_message(str(exc)),
            },
            headers=rate_headers,
        ) from exc
    finally:
        if not upload_committed:
            manager.release_upload_reservation(job_id)
            cleanup_job_temp_dir(job_id)
        await file.close()


@router.get("/jobs")
async def list_download_jobs(
    request: Request,
    page: int = 1,
    page_size: int = 20,
    status: str | None = None,
    profile: str | None = None,
    media_type: str | None = None,
    q: str | None = None,
) -> dict[str, Any]:
    """Returns a paginated list of download jobs scoped strictly to the calling session."""
    session_id, _ = get_or_create_session_id(request)
    validated_media_type = _validate_media_type_filter(media_type)
    if page < 1:
        page = 1
    if page_size < 1:
        page_size = 20
    elif page_size > 100:
        page_size = 100

    offset = (page - 1) * page_size

    with get_db_read() as conn:
        items, total_count = list_jobs_paginated(
            conn,
            limit=page_size,
            offset=offset,
            status=status,
            profile=profile,
            search_query=q,
            session_id=session_id,
            media_type=validated_media_type,
        )
        manager = get_job_manager()
        mem_positions = manager.get_queue_position_map()
        db_positions = (
            get_queued_job_positions(conn)
            if any(
                item.get("status") == JobStatus.QUEUED.value and item["id"] not in mem_positions
                for item in items
            )
            else {}
        )

    formatted_items = [
        _format_job_response(
            item,
            queue_position=(
                mem_positions.get(item["id"]) or db_positions.get(item["id"])
                if item.get("status") == JobStatus.QUEUED.value
                else None
            ),
        )
        for item in items
    ]
    total_pages = math.ceil(total_count / page_size) if total_count > 0 else 1

    return {
        "status": "success",
        "data": {
            "items": formatted_items,
            "pagination": {
                "page": page,
                "page_size": page_size,
                "total_items": total_count,
                "total_pages": total_pages,
                "has_next": page * page_size < total_count,
                "has_prev": page > 1,
            },
        },
    }


@router.get("/jobs/{job_id}")
async def get_job_status(job_id: str, request: Request) -> dict[str, Any]:
    """Retrieves current job status, progress, speed, ETA, and track details for session owner."""
    session_id, _ = get_or_create_session_id(request)
    with get_db_read() as conn:
        job = get_job(conn, job_id, session_id=session_id)
        if not job:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={"code": ErrorCode.JOB_NOT_FOUND.value, "message": "Job not found"},
            )
        tracks = get_tracks_for_job(conn, job_id, session_id=session_id)
        queue_pos: int | None = None
        if job.get("status") == JobStatus.QUEUED.value:
            manager = get_job_manager()
            queue_pos = manager.get_queue_position_map().get(job_id) or get_job_queue_position(
                conn, job_id
            )

    formatted_job = _format_job_response(job, tracks=tracks, queue_position=queue_pos)
    formatted_job["tracks"] = [
        {
            **t,
            "error_message": (
                _sanitize_error_message(t["error_message"])
                if t.get("error_message")
                else None
            ),
        }
        for t in tracks
    ]
    return {"status": "success", "data": formatted_job}


@router.post("/jobs/{job_id}/tracks/{track_index}/retry")
async def retry_single_track_execution(
    job_id: str, track_index: int, request: Request, response: Response
) -> dict[str, Any]:
    """Retries a single failed track within a session-owned playlist job (M26)."""
    manager = get_job_manager()
    rate_headers = _enforce_rate_limit(
        manager.rate_limiter,
        request,
        response,
        detail_message="Submission rate limit exceeded. Please wait a minute before retrying.",
    )
    session_id, _ = get_or_create_session_id(request)
    request_id = getattr(request.state, "request_id", None)

    try:
        result = manager.retry_failed_track(
            job_id=job_id,
            track_index=track_index,
            session_id=session_id,
            request_id=request_id,
        )
        return {"status": "success", "data": result}
    except JobNotFoundException as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": ErrorCode.JOB_NOT_FOUND.value, "message": redact_secrets(str(exc))},
            headers=rate_headers,
        ) from exc
    except (JobConflictException, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": ErrorCode.INVALID_FORMAT.value, "message": redact_secrets(str(exc))},
            headers=rate_headers,
        ) from exc
    except StorageLimitExceededException as exc:
        raise HTTPException(
            status_code=status.HTTP_507_INSUFFICIENT_STORAGE,
            detail={
                "code": ErrorCode.STORAGE_LIMIT_EXCEEDED.value,
                "message": redact_secrets(str(exc)),
            },
            headers=rate_headers,
        ) from exc
    except CircuitBreakerOpenException as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "code": ErrorCode.CIRCUIT_BREAKER_OPEN.value,
                "message": redact_secrets(str(exc)),
            },
            headers={**rate_headers, "Retry-After": str(exc.retry_after_seconds)},
        ) from exc


@router.post("/jobs/{job_id}/retry")
async def retry_job_execution(
    job_id: str, request: Request, response: Response
) -> dict[str, Any]:
    """Requeues a failed, cancelled, or completed job belonging to the calling session."""
    manager = get_job_manager()
    rate_headers = _enforce_rate_limit(
        manager.rate_limiter,
        request,
        response,
        detail_message="Submission rate limit exceeded. Please wait a minute before retrying.",
    )
    session_id, _ = get_or_create_session_id(request)
    with get_db_read() as conn:
        job = get_job(conn, job_id, session_id=session_id)
        if not job:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={"code": ErrorCode.JOB_NOT_FOUND.value, "message": "Job not found"},
                headers=rate_headers,
            )
        tracks = get_tracks_for_job(conn, job_id, session_id=session_id)

    active_statuses = {
        JobStatus.QUEUED.value,
        JobStatus.FETCHING_METADATA.value,
        JobStatus.DOWNLOADING.value,
        JobStatus.CONVERTING.value,
        JobStatus.TAGGING.value,
    }
    if job.get("status") in active_statuses:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "code": ErrorCode.INTERNAL_ERROR.value,
                "message": "Cannot retry a job that is currently active or in progress",
            },
            headers=rate_headers,
        )

    client_ip = extract_client_ip(request)
    request_id = getattr(request.state, "request_id", None)

    selected_indices = (
        [t["track_index"] for t in tracks]
        if (job.get("is_playlist") and tracks)
        else None
    )

    raw_retry_size = job.get("file_size")
    retry_estimated_bytes = (
        raw_retry_size
        if isinstance(raw_retry_size, int)
        and not isinstance(raw_retry_size, bool)
        and raw_retry_size > 0
        else None
    )

    retry_fmt = job["format"]
    retry_qual = job["quality"]
    retry_prof = job.get("profile", DownloadProfile.STANDARD.value)
    retry_video_container: str | None = None
    retry_video_resolution: str | None = None
    if (
        isinstance(retry_fmt, str)
        and retry_fmt.strip().lower() in {c.value for c in VideoContainer}
    ) or retry_prof == DownloadProfile.RAW_VIDEO.value:
        retry_video_container = retry_fmt
        retry_video_resolution = retry_qual

    try:
        new_job_id = manager.submit_job(
            url=job["url"],
            target_format=retry_fmt,
            quality=retry_qual,
            profile=retry_prof,
            is_playlist=bool(job.get("is_playlist", 0)),
            selected_indices=selected_indices,
            title=job.get("title"),
            client_id=client_ip,
            session_id=session_id,
            request_id=request_id,
            check_rate_limit=False,
            artist=job.get("artist"),
            album=job.get("album"),
            duration_seconds=job.get("duration_seconds"),
            estimated_bytes=retry_estimated_bytes,
            video_container=retry_video_container,
            video_resolution=retry_video_resolution,
            tracks=(
                [
                    {
                        "index": t["track_index"],
                        "title": t["track_title"],
                        "duration_seconds": t.get("duration") or 0,
                    }
                    for t in tracks
                ]
                if tracks
                else None
            ),
        )
        return {
            "status": "success",
            "data": {
                "id": new_job_id,
                "job_id": new_job_id,
                "title": job.get("title"),
                "status": JobStatus.QUEUED.value,
                "queue_position": manager.get_queue_position(new_job_id),
            },
        }
    except RateLimitExceededException as e:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail={"code": ErrorCode.RATE_LIMIT_EXCEEDED.value, "message": redact_secrets(str(e))},
            headers=rate_headers,
        ) from e
    except QueueFullException as e:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail={"code": ErrorCode.QUEUE_FULL.value, "message": redact_secrets(str(e))},
            headers=rate_headers,
        ) from e
    except PlaylistQuotaExceededException as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "code": ErrorCode.STORAGE_LIMIT_EXCEEDED.value,
                "message": redact_secrets(str(e)),
            },
            headers=rate_headers,
        ) from e
    except StorageLimitExceededException as e:
        raise HTTPException(
            status_code=status.HTTP_507_INSUFFICIENT_STORAGE,
            detail={
                "code": ErrorCode.STORAGE_LIMIT_EXCEEDED.value,
                "message": redact_secrets(str(e)),
            },
            headers=rate_headers,
        ) from e
    except (InvalidURLException, SSRFSecurityException) as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "code": ErrorCode.SSRF_VIOLATION.value
                if isinstance(e, SSRFSecurityException)
                else ErrorCode.INVALID_URL.value,
                "message": redact_secrets(str(e)),
            },
            headers=rate_headers,
        ) from e
    except InvalidFormatException as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "code": ErrorCode.INVALID_FORMAT.value,
                "message": redact_secrets(str(e)),
            },
            headers=rate_headers,
        ) from e
    except CircuitBreakerOpenException as e:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "code": ErrorCode.CIRCUIT_BREAKER_OPEN.value,
                "message": redact_secrets(str(e)),
            },
            headers={**rate_headers, "Retry-After": str(e.retry_after_seconds)},
        ) from e
    except Exception as e:
        logger.error("Failed to retry download job '%s': %s", job_id, e)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail={
                "code": ErrorCode.INTERNAL_ERROR.value,
                "message": _sanitize_error_message(str(e)),
            },
            headers=rate_headers,
        ) from e


@router.post("/jobs/{job_id}/cancel")
async def cancel_job_execution(job_id: str, request: Request) -> dict[str, Any]:
    """Cancels a queued or actively downloading job belonging to the calling session."""
    session_id, _ = get_or_create_session_id(request)
    with get_db_read() as conn:
        job = get_job(conn, job_id, session_id=session_id)
    if not job:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": ErrorCode.JOB_NOT_FOUND.value, "message": "Job not found"},
        )

    manager = get_job_manager()
    manager.cancel_job(job_id, session_id=session_id)
    return {
        "status": "success",
        "data": {
            "job_id": job_id,
            "status": JobStatus.CANCELLED.value,
        },
    }


@router.delete("/jobs")
async def bulk_delete_terminal_jobs(
    request: Request,
    status_filter: str | None = Query(default=None, alias="status"),
) -> dict[str, Any]:
    """Safely deletes terminal jobs belonging to the calling session, preserving active jobs."""
    session_id, _ = get_or_create_session_id(request)
    manager = get_job_manager()
    try:
        summary = manager.delete_terminal_jobs(
            session_id=session_id,
            status_filter=status_filter,
        )
        return {"status": "success", "data": summary}
    except JobConflictException as e:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"code": ErrorCode.CONFLICT.value, "message": redact_secrets(str(e))},
        ) from e
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": ErrorCode.INVALID_FORMAT.value, "message": redact_secrets(str(e))},
        ) from e


@router.delete("/jobs/{job_id}")
async def delete_download_job(job_id: str, request: Request) -> dict[str, Any]:
    """Safely deletes a non-active job and its disk files for the calling session."""
    session_id, _ = get_or_create_session_id(request)
    manager = get_job_manager()
    try:
        manager.delete_job(job_id=job_id, session_id=session_id)
        return {
            "status": "success",
            "data": {
                "job_id": job_id,
                "deleted": True,
            },
        }
    except JobNotFoundException as e:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": ErrorCode.JOB_NOT_FOUND.value, "message": "Job not found"},
        ) from e
    except JobConflictException as e:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"code": ErrorCode.CONFLICT.value, "message": redact_secrets(str(e))},
        ) from e


@router.get("/jobs/{job_id}/events")
async def stream_job_events(job_id: str, request: Request) -> StreamingResponse:
    """Server-Sent Events (SSE) streaming progress and status events for session owner."""
    session_id, _ = get_or_create_session_id(request)
    manager = get_job_manager()
    rate_headers = _enforce_rate_limit(
        manager.sse_rate_limiter,
        request,
        detail_message="SSE connection rate limit exceeded. Please wait before retrying.",
    )
    # Strict pre-flight authorization before opening the SSE stream
    with get_db_read() as conn:
        job = get_job(conn, job_id, session_id=session_id)
    if not job:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": ErrorCode.JOB_NOT_FOUND.value, "message": "Job not found"},
            headers=rate_headers,
        )

    if not manager.acquire_sse_slot(session_id):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail={
                "code": ErrorCode.RATE_LIMIT_EXCEEDED.value,
                "message": "Maximum concurrent SSE connections exceeded for this session.",
            },
            headers={**rate_headers, "Retry-After": "5"},
        )

    context = manager.get_active_context(job_id)
    slot_released = False

    def _release_sse_slot_once() -> None:
        nonlocal slot_released
        if not slot_released:
            slot_released = True
            manager.release_sse_slot(session_id)

    async def event_generator() -> AsyncGenerator[str, None]:
        queue_maxsize = max(1, int(settings.SSE_QUEUE_MAXSIZE))
        loop = asyncio.get_running_loop()
        buffer = SSEBackpressureBuffer(maxsize=queue_maxsize, loop=loop)

        def on_event(event: ProgressEvent) -> None:
            buffer.push(event)

        if context:
            context.add_listener(on_event)

        terminal_states = {
            JobStatus.COMPLETED.value,
            JobStatus.FAILED.value,
            JobStatus.CANCELLED.value,
            JobStatus.EXPIRED.value,
        }

        def _build_db_sse_event(job_row: dict[str, Any]) -> dict[str, Any]:
            current_status = job_row.get("status")
            db_queue_pos: int | None = None
            with get_db_read() as t_conn:
                raw_tracks = get_tracks_for_job(t_conn, job_id, session_id=session_id)
                if current_status == JobStatus.QUEUED.value:
                    db_queue_pos = (
                        manager.get_queue_position_map().get(job_id)
                        or get_job_queue_position(t_conn, job_id)
                    )
            safe_tracks = [
                {
                    "track_index": t["track_index"],
                    "track_title": t["track_title"],
                    "status": t["status"],
                    "error_message": (
                        _sanitize_error_message(t["error_message"])
                        if t.get("error_message")
                        else None
                    ),
                }
                for t in raw_tracks
            ]
            total_tracks = (
                len(safe_tracks) if safe_tracks else (None if job_row.get("is_playlist") else 1)
            )
            completed_tracks = (
                sum(1 for t in safe_tracks if t["status"] == TrackStatus.COMPLETED.value)
                if safe_tracks
                else (1 if current_status == JobStatus.COMPLETED.value else 0)
            )
            active_track_idx = next(
                (
                    t["track_index"]
                    for t in safe_tracks
                    if t["status"]
                    in (
                        TrackStatus.DOWNLOADING.value,
                        TrackStatus.CONVERTING.value,
                        TrackStatus.TAGGING.value,
                    )
                ),
                None,
            )
            if active_track_idx is None and safe_tracks:
                if current_status == JobStatus.COMPLETED.value:
                    active_track_idx = safe_tracks[-1]["track_index"]
            raw_error = job_row.get("error_message")
            if isinstance(raw_error, str) and raw_error.strip():
                safe_error: str | None = _sanitize_error_message(raw_error)
            elif current_status == JobStatus.FAILED.value:
                safe_error = _sanitize_error_message("")
            else:
                safe_error = None

            return {
                "job_id": job_id,
                "status": current_status,
                "stage": current_status,
                "progress": job_row.get("progress", 0),
                "speed": job_row.get("speed", 0.0),
                "eta": job_row.get("eta", 0),
                "queue_position": db_queue_pos,
                "downloaded_bytes": job_row.get("downloaded_bytes"),
                "total_bytes": job_row.get("total_bytes"),
                "file_size": job_row.get("file_size"),
                "title": job_row.get("title"),
                "current_title": job_row.get("title"),
                "current_track": job_row.get("title"),
                "total_tracks": total_tracks,
                "completed_tracks": completed_tracks,
                "track_index": active_track_idx,
                "tracks": safe_tracks,
                "error_message": safe_error,
            }

        try:
            # If no active in-memory context exists, check DB immediately
            if not context:
                with get_db_read() as conn:
                    current_job = get_job(conn, job_id, session_id=session_id)
                if not current_job:
                    return
                db_event = _build_db_sse_event(current_job)
                yield f"data: {json.dumps(db_event)}\n\n"
                if db_event["status"] in terminal_states:
                    return
            elif context.last_event is None:
                initial_qpos = manager.get_queue_position(job_id)
                if initial_qpos is not None:
                    with get_db_read() as q_conn:
                        queued_row = get_job(q_conn, job_id, session_id=session_id)
                    if queued_row and queued_row.get("status") == JobStatus.QUEUED.value:
                        queued_ev = _build_db_sse_event(queued_row)
                        queued_ev["queue_position"] = initial_qpos
                        yield f"data: {json.dumps(queued_ev)}\n\n"

            while True:
                try:
                    # Wait for coalesced events with timeout to periodically poll DB status
                    events = await buffer.drain_or_wait(timeout=1.0)
                    reached_terminal = False
                    for event in events:
                        is_failed_stage = event.stage == JobStatus.FAILED.value
                        safe_track = (
                            _sanitize_error_message(event.current_track)
                            if is_failed_stage
                            else (
                                redact_secrets(event.current_track)
                                if isinstance(event.current_track, str)
                                else event.current_track
                            )
                        )
                        with get_db_read() as t_conn:
                            live_tracks = get_tracks_for_job(
                                t_conn, event.job_id, session_id=session_id
                            )
                        safe_live_tracks = [
                            {
                                "track_index": t["track_index"],
                                "track_title": t["track_title"],
                                "status": t["status"],
                                "error_message": (
                                    _sanitize_error_message(t["error_message"])
                                    if t.get("error_message")
                                    else None
                                ),
                            }
                            for t in live_tracks
                        ]
                        event_data: dict[str, Any] = {
                            "job_id": event.job_id,
                            "status": event.stage,
                            "stage": event.stage,
                            "progress": event.percent,
                            "speed": event.speed_bytes,
                            "eta": event.eta_seconds,
                            "queue_position": (
                                event.queue_position
                                if event.queue_position is not None
                                else (
                                    manager.get_queue_position(event.job_id)
                                    if event.stage == JobStatus.QUEUED.value
                                    else None
                                )
                            ),
                            "downloaded_bytes": event.downloaded_bytes,
                            "total_bytes": event.total_bytes,
                            "file_size": event.file_size,
                            "title": safe_track,
                            "current_title": safe_track,
                            "current_track": safe_track,
                            "total_tracks": (
                                event.total_tracks
                                if event.total_tracks is not None
                                else (len(safe_live_tracks) if safe_live_tracks else None)
                            ),
                            "completed_tracks": (
                                sum(
                                    1
                                    for t in safe_live_tracks
                                    if t["status"] == TrackStatus.COMPLETED.value
                                )
                                if safe_live_tracks
                                else event.track_index
                            ),
                            "track_index": event.track_index,
                            "tracks": safe_live_tracks,
                        }
                        if is_failed_stage:
                            event_data["error_message"] = safe_track
                        yield f"data: {json.dumps(event_data)}\n\n"
                        if event.stage in terminal_states:
                            reached_terminal = True
                            break
                    if reached_terminal:
                        break
                except TimeoutError:
                    # Check DB status periodically with session verification
                    with get_db_read() as conn:
                        polled_job = get_job(conn, job_id, session_id=session_id)
                    if polled_job:
                        db_event = _build_db_sse_event(polled_job)
                        yield f"data: {json.dumps(db_event)}\n\n"
                        if db_event["status"] in terminal_states:
                            break
                    else:
                        break
        except asyncio.CancelledError:
            logger.debug("SSE client disconnected for job '%s'", job_id)
            raise
        finally:
            if context:
                context.remove_listener(on_event)
            _release_sse_slot_once()

    try:
        return StreamingResponse(
            event_generator(),
            media_type="text/event-stream",
            headers={
                **rate_headers,
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )
    except BaseException:
        _release_sse_slot_once()
        raise


def _build_content_disposition(filename: str) -> str:
    """Formats attachment Content-Disposition matching Starlette FileResponse."""
    encoded = quote(filename)
    if encoded != filename:
        return f"attachment; filename*=utf-8''{encoded}"
    return f'attachment; filename="{filename}"'


def _iter_file_range(
    file_path: Path, start: int, length: int, chunk_size: int = 65536
) -> Iterator[bytes]:
    """Streams a bounded byte slice from disk without buffering the full file."""
    with open(file_path, "rb") as fh:
        fh.seek(start)
        remaining = length
        while remaining > 0:
            chunk = fh.read(min(chunk_size, remaining))
            if not chunk:
                break
            remaining -= len(chunk)
            yield chunk


@router.get("/downloads/{job_id}/file")
async def download_job_file(job_id: str, request: Request) -> Response:
    """Delivers the completed audio track or playlist ZIP archive to verified session owner."""
    manager = get_job_manager()
    rate_headers = _enforce_rate_limit(
        manager.download_rate_limiter,
        request,
        detail_message="Download rate limit exceeded. Please wait before retrying.",
    )
    session_id, _ = get_or_create_session_id(request)
    with get_db_read() as conn:
        job = get_job(conn, job_id, session_id=session_id)

    if not job:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": ErrorCode.JOB_NOT_FOUND.value, "message": "Job not found"},
            headers=rate_headers,
        )

    if job.get("status") != JobStatus.COMPLETED.value:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "code": ErrorCode.INTERNAL_ERROR.value,
                "message": f"Job is not completed yet (current status: {job.get('status')})",
            },
            headers=rate_headers,
        )

    if _is_timestamp_expired(job.get("expires_at"), datetime.now(UTC)):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={
                "code": ErrorCode.JOB_NOT_FOUND.value,
                "message": "Completed file has expired",
            },
            headers=rate_headers,
        )

    file_path_str = job.get("file_path")
    if not file_path_str:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={
                "code": ErrorCode.JOB_NOT_FOUND.value,
                "message": "Completed file path missing",
            },
            headers=rate_headers,
        )

    file_path = Path(file_path_str)
    # Security: Verify that the resolved file path is strictly confined to settings.COMPLETED_DIR
    try:
        resolved_file = file_path.resolve()
        resolved_completed_dir = settings.COMPLETED_DIR.resolve()
        if not resolved_file.is_relative_to(resolved_completed_dir):
            logger.warning(
                "Directory traversal attempt detected in download delivery: '%s' not in '%s'",
                resolved_file,
                resolved_completed_dir,
            )
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail={"code": ErrorCode.JOB_NOT_FOUND.value, "message": "Access denied."},
                headers=rate_headers,
            )
    except (ValueError, RuntimeError) as e:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={"code": ErrorCode.JOB_NOT_FOUND.value, "message": "Invalid file path."},
            headers=rate_headers,
        ) from e

    if not resolved_file.exists() or not resolved_file.is_file():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={
                "code": ErrorCode.JOB_NOT_FOUND.value,
                "message": "Completed file no longer exists on storage",
            },
            headers=rate_headers,
        )

    # Determine accurate media type & clean attachment filename (M19 MIME matrix)
    ext = resolved_file.suffix.lower()
    mime_map = {
        ".zip": "application/zip",
        ".mp3": "audio/mpeg",
        ".m4a": "audio/mp4",
        ".aac": "audio/aac",
        ".opus": "audio/opus",
        ".ogg": "audio/ogg",
        ".flac": "audio/flac",
        ".wav": "audio/wav",
        ".mp4": "video/mp4",
        ".mkv": "video/x-matroska",
        ".webm": "video/webm",
    }
    media_type = mime_map.get(ext, "application/octet-stream")
    filename = resolved_file.name

    range_header = request.headers.get("range")
    if range_header is not None:
        file_size = resolved_file.stat().st_size
        try:
            start, end = parse_http_range(range_header, file_size)
        except ValueError as err:
            raise HTTPException(
                status_code=status.HTTP_416_REQUESTED_RANGE_NOT_SATISFIABLE,
                detail={
                    "code": "RANGE_NOT_SATISFIABLE",
                    "message": redact_secrets(str(err)),
                },
                headers={
                    **rate_headers,
                    "Content-Range": f"bytes */{file_size}",
                    "Accept-Ranges": "bytes",
                },
            ) from err

        content_length = end - start + 1
        return StreamingResponse(
            _iter_file_range(resolved_file, start, content_length),
            status_code=status.HTTP_206_PARTIAL_CONTENT,
            media_type=media_type,
            headers={
                **rate_headers,
                "Accept-Ranges": "bytes",
                "Content-Range": f"bytes {start}-{end}/{file_size}",
                "Content-Length": str(content_length),
                "Content-Disposition": _build_content_disposition(filename),
            },
        )

    return FileResponse(
        path=resolved_file,
        filename=filename,
        media_type=media_type,
        headers={**rate_headers, "Accept-Ranges": "bytes"},
    )


@router.get("/playlists")
async def list_saved_playlists(
    request: Request,
    page: int = 1,
    page_size: int = 20,
) -> dict[str, Any]:
    """Lists persistent playlist download history scoped to the calling session."""
    session_id, _ = get_or_create_session_id(request)
    safe_page = max(1, page)
    safe_size = max(1, min(100, page_size))
    offset = (safe_page - 1) * safe_size

    with get_db_read() as conn:
        items, total_count = list_playlist_history(
            conn, session_id=session_id, limit=safe_size, offset=offset
        )

    sanitized_items = []
    for item in items:
        row = dict(item)
        row.pop("archive_path", None)
        sanitized_items.append(row)

    total_pages = math.ceil(total_count / safe_size) if total_count > 0 else 1
    return {
        "status": "success",
        "data": {
            "items": sanitized_items,
            "pagination": {
                "page": safe_page,
                "page_size": safe_size,
                "total_items": total_count,
                "total_pages": total_pages,
                "has_next": safe_page * safe_size < total_count,
                "has_prev": safe_page > 1,
            },
        },
    }


@router.get("/playlists/{playlist_id}")
async def get_saved_playlist_detail(playlist_id: str, request: Request) -> dict[str, Any]:
    """Retrieves persistent playlist metadata and per-track history for session owner."""
    session_id, _ = get_or_create_session_id(request)
    with get_db_read() as conn:
        playlist = get_playlist_history_by_id(conn, playlist_id, session_id=session_id)
        if not playlist:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={"code": ErrorCode.JOB_NOT_FOUND.value, "message": "Playlist not found"},
            )
        tracks = get_playlist_track_history(conn, playlist_id, session_id=session_id)

    clean_pl = dict(playlist)
    clean_pl.pop("archive_path", None)
    clean_tracks = []
    for t in tracks:
        t_dict = dict(t)
        t_dict["has_local_file"] = _check_file_availability(t_dict.pop("file_path", None))
        if t_dict.get("error_message"):
            t_dict["error_message"] = _sanitize_error_message(t_dict["error_message"])
        clean_tracks.append(t_dict)

    clean_pl["tracks"] = clean_tracks
    return {"status": "success", "data": clean_pl}


@router.post("/playlists/sync")
async def sync_playlist_status(
    payload: PlaylistSyncRequest, request: Request, response: Response
) -> dict[str, Any]:
    """Compares live playlist entries against persistent session history (Commit #12)."""
    manager = get_job_manager()
    rate_headers = _enforce_rate_limit(
        manager.metadata_rate_limiter,
        request,
        response,
        detail_message="Metadata inspection rate limit exceeded. Please wait before retrying.",
    )
    session_id, _ = get_or_create_session_id(request)
    try:
        validate_url(payload.url, resolve_dns=False)
        loop = asyncio.get_running_loop()
        result = await loop.run_in_executor(
            None,
            lambda: analyze_playlist_sync(
                url=payload.url,
                session_id=session_id,
                is_playlist=payload.is_playlist,
                fetch_all=payload.fetch_all,
            ),
        )
        return {"status": "success", "data": result}
    except (InvalidURLException, SSRFSecurityException) as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "code": ErrorCode.SSRF_VIOLATION.value
                if isinstance(e, SSRFSecurityException)
                else ErrorCode.INVALID_URL.value,
                "message": redact_secrets(str(e)),
            },
            headers=rate_headers,
        ) from e
    except Exception as e:
        logger.error("Playlist sync inspection failed: %s", e)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail={
                "code": ErrorCode.EXTRACTION_FAILED.value,
                "message": _sanitize_error_message(str(e)),
            },
            headers=rate_headers,
        ) from e


@router.post("/playlists/sync/download", status_code=status.HTTP_200_OK)
async def download_synced_playlist(
    payload: PlaylistSyncDownloadRequest, request: Request, response: Response
) -> dict[str, Any]:
    """Queues a sync download job for new, failed, or full playlist tracks without duplicates."""
    manager = get_job_manager()
    rate_headers = _enforce_rate_limit(
        manager.rate_limiter,
        request,
        response,
        detail_message="Submission rate limit exceeded. Please wait a minute before retrying.",
    )
    session_id, _ = get_or_create_session_id(request)
    client_ip = extract_client_ip(request)
    request_id = getattr(request.state, "request_id", None)

    try:
        validate_url(payload.url, resolve_dns=False)
        loop = asyncio.get_running_loop()
        sync_result = await loop.run_in_executor(
            None,
            lambda: analyze_playlist_sync(
                url=payload.url,
                session_id=session_id,
                is_playlist=True,
                fetch_all=True,
            ),
        )
    except (InvalidURLException, SSRFSecurityException) as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "code": ErrorCode.SSRF_VIOLATION.value
                if isinstance(e, SSRFSecurityException)
                else ErrorCode.INVALID_URL.value,
                "message": redact_secrets(str(e)),
            },
            headers=rate_headers,
        ) from e
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail={
                "code": ErrorCode.EXTRACTION_FAILED.value,
                "message": _sanitize_error_message(str(e)),
            },
            headers=rate_headers,
        ) from e

    if payload.mode == "new_only":
        candidates = list(sync_result["new_tracks"])
    elif payload.mode == "retry_failed":
        candidates = list(sync_result["failed_tracks"])
    elif payload.mode == "new_and_failed":
        candidates = list(sync_result["new_tracks"]) + list(sync_result["failed_tracks"])
    else:
        candidates = list(sync_result["tracks"])

    if payload.selected_indices is not None:
        allowed_set = {int(i) for i in payload.selected_indices if int(i) >= 1}
        candidates = [t for t in candidates if int(t["index"]) in allowed_set]

    # Deduplicate by canonical track index while preserving order
    seen_indices: set[int] = set()
    target_tracks: list[dict[str, Any]] = []
    for t in candidates:
        idx = int(t["index"])
        if idx not in seen_indices:
            seen_indices.add(idx)
            target_tracks.append(t)

    if not target_tracks:
        return {
            "status": "success",
            "data": {
                "up_to_date": True,
                "job_id": None,
                "mode": payload.mode,
                "target_count": 0,
                "skipped_downloaded_count": sync_result["summary"]["downloaded_count"],
                "summary": sync_result["summary"],
            },
        }

    fields_set = payload.model_fields_set
    explicit_format = payload.format if "format" in fields_set else None
    explicit_quality = payload.quality if "quality" in fields_set else None
    explicit_profile = payload.profile if "profile" in fields_set else None

    try:
        job_id = manager.submit_job(
            url=payload.url,
            target_format=explicit_format,
            quality=explicit_quality,
            profile=explicit_profile,
            is_playlist=True,
            selected_indices=[int(t["index"]) for t in target_tracks],
            title=sync_result["title"],
            client_id=client_ip,
            metadata_overrides=payload.metadata_overrides,
            track_overrides=payload.track_overrides,
            session_id=session_id,
            request_id=request_id,
            check_rate_limit=False,
            artist=sync_result["uploader"],
            album=sync_result["title"],
            video_container=payload.video_container,
            video_resolution=payload.video_resolution,
            tracks=[
                {
                    "index": int(t["index"]),
                    "id": t.get("id"),
                    "url": t.get("url"),
                    "artist": t.get("artist"),
                    "title": t.get("title"),
                    "duration_seconds": int(t.get("duration_seconds") or 0),
                }
                for t in target_tracks
            ],
        )
        return {
            "status": "success",
            "data": {
                "up_to_date": False,
                "job_id": job_id,
                "status": JobStatus.QUEUED.value,
                "mode": payload.mode,
                "target_count": len(target_tracks),
                "queue_position": manager.get_queue_position(job_id),
                "summary": sync_result["summary"],
            },
        }
    except PlaylistQuotaExceededException as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "code": ErrorCode.STORAGE_LIMIT_EXCEEDED.value,
                "message": redact_secrets(str(e)),
            },
            headers=rate_headers,
        ) from e
    except QueueFullException as e:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail={"code": ErrorCode.QUEUE_FULL.value, "message": redact_secrets(str(e))},
            headers=rate_headers,
        ) from e
    except StorageLimitExceededException as e:
        raise HTTPException(
            status_code=status.HTTP_507_INSUFFICIENT_STORAGE,
            detail={
                "code": ErrorCode.STORAGE_LIMIT_EXCEEDED.value,
                "message": redact_secrets(str(e)),
            },
            headers=rate_headers,
        ) from e
    except CircuitBreakerOpenException as e:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "code": ErrorCode.CIRCUIT_BREAKER_OPEN.value,
                "message": redact_secrets(str(e)),
            },
            headers={**rate_headers, "Retry-After": str(e.retry_after_seconds)},
        ) from e
    except InvalidFormatException as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": ErrorCode.INVALID_FORMAT.value, "message": redact_secrets(str(e))},
            headers=rate_headers,
        ) from e


@router.get("/profiles")
async def list_download_profiles() -> dict[str, Any]:
    """Returns available download profiles with descriptive metadata."""
    profiles = [
        {
            "id": p.value,
            "display_name": sem.display_name,
            "description": sem.description,
            "extension": sem.extension,
            "is_video": sem.is_video,
            "bitrate_kbps": sem.bitrate_kbps,
        }
        for p, sem in PROFILE_TAXONOMY.items()
    ]
    return {"status": "success", "data": profiles}
