"""SONORA API v1 Endpoint Router.

Provides REST and SSE endpoints for metadata inspection, download job submission,
real-time progress event streaming, cancellation, and completed file delivery.
"""

import asyncio
import json
import logging
import math
import threading
from collections import deque
from collections.abc import AsyncGenerator, Iterator
from pathlib import Path
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Query, Request, Response, status
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field, field_validator

from app.core.config import settings
from app.core.constants import (
    PROFILE_TAXONOMY,
    DownloadProfile,
    ErrorCode,
    JobStatus,
    classify_media_type,
    normalize_media_type,
)
from app.core.logging import install_secret_redaction_filters, redact_secrets
from app.core.security import (
    InvalidURLException,
    SSRFSecurityException,
    extract_client_ip,
    parse_http_range,
    validate_url,
)
from app.core.session import get_or_create_session_id
from app.db.database import get_db_read
from app.db.repository import get_job, get_tracks_for_job, list_jobs_paginated
from app.engine.ytdlp_engine import ProgressEvent
from app.models.metadata import MetadataOverride, strip_control_characters
from app.services.job_manager import (
    CircuitBreakerOpenException,
    InvalidFormatException,
    JobConflictException,
    JobManager,
    JobNotFoundException,
    PlaylistQuotaExceededException,
    RateLimiter,
    RateLimitExceededException,
    RateLimitStatus,
    StorageLimitExceededException,
    job_manager,
)
from app.services.metadata_service import extract_metadata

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
    metadata_overrides: MetadataOverride | None = Field(
        default=None,
        description="Custom metadata and artwork overrides for media item",
    )
    track_overrides: dict[int, MetadataOverride] | None = Field(
        default=None,
        description="Optional per-track metadata overrides for playlist items",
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


def _sanitize_error_message(msg: str) -> str:
    """Redacts secrets and strips internal system file paths and tracebacks from error strings."""
    if not msg:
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


def _format_job_response(job: dict[str, Any]) -> dict[str, Any]:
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
        result = await loop.run_in_executor(
            None, extract_metadata, payload.url, payload.is_playlist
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
        )
        return {
            "status": "success",
            "data": {
                "job_id": job_id,
                "status": JobStatus.QUEUED.value,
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

    formatted_items = [_format_job_response(item) for item in items]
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
        tracks = get_tracks_for_job(conn, job_id)

    formatted_job = _format_job_response(job)
    formatted_job["tracks"] = tracks
    return {"status": "success", "data": formatted_job}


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
        tracks = get_tracks_for_job(conn, job_id)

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

    try:
        new_job_id = manager.submit_job(
            url=job["url"],
            target_format=job["format"],
            quality=job["quality"],
            profile=job.get("profile", DownloadProfile.STANDARD.value),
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
        )
        return {
            "status": "success",
            "data": {
                "id": new_job_id,
                "job_id": new_job_id,
                "title": job.get("title"),
                "status": JobStatus.QUEUED.value,
            },
        }
    except RateLimitExceededException as e:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail={"code": ErrorCode.RATE_LIMIT_EXCEEDED.value, "message": redact_secrets(str(e))},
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
    manager.cancel_job(job_id)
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

        try:
            # If no active in-memory context exists, check DB immediately
            if not context:
                with get_db_read() as conn:
                    current_job = get_job(conn, job_id, session_id=session_id)
                if not current_job:
                    return
                current_status = current_job.get("status")
                db_event = {
                    "job_id": job_id,
                    "status": current_status,
                    "stage": current_status,
                    "progress": current_job.get("progress", 0),
                    "speed": current_job.get("speed", 0.0),
                    "eta": current_job.get("eta", 0),
                    "title": current_job.get("title"),
                    "current_title": current_job.get("title"),
                    "current_track": current_job.get("title"),
                    "total_tracks": None,
                    "completed_tracks": None,
                    "track_index": None,
                    "error_message": _sanitize_error_message(
                        current_job.get("error_message", "")
                    ),
                }
                yield f"data: {json.dumps(db_event)}\n\n"
                if current_status in terminal_states:
                    return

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
                        event_data: dict[str, Any] = {
                            "job_id": event.job_id,
                            "status": event.stage,
                            "stage": event.stage,
                            "progress": event.percent,
                            "speed": event.speed_bytes,
                            "eta": event.eta_seconds,
                            "title": safe_track,
                            "current_title": safe_track,
                            "current_track": safe_track,
                            "total_tracks": event.total_tracks,
                            "completed_tracks": event.track_index,
                            "track_index": event.track_index,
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
                        current_status = polled_job.get("status")
                        db_event = {
                            "job_id": job_id,
                            "status": current_status,
                            "stage": current_status,
                            "progress": polled_job.get("progress", 0),
                            "speed": polled_job.get("speed", 0.0),
                            "eta": polled_job.get("eta", 0),
                            "title": polled_job.get("title"),
                            "current_title": polled_job.get("title"),
                            "current_track": polled_job.get("title"),
                            "total_tracks": None,
                            "completed_tracks": None,
                            "track_index": None,
                            "error_message": _sanitize_error_message(
                                polled_job.get("error_message", "")
                            ),
                        }
                        yield f"data: {json.dumps(db_event)}\n\n"
                        if current_status in terminal_states:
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
