"""Tests for Safety Quota and Rate Limiting Enforcement.

Verifies MAX_PLAYLIST_ITEMS enforcement and client_id rate limiting in JobManager.
"""

import time
from unittest.mock import MagicMock, patch

import pytest

from app.services.job_manager import (
    JobManager,
    PlaylistQuotaExceededException,
    RateLimiter,
    RateLimitExceededException,
)


def test_playlist_max_items_quota_enforcement() -> None:
    """Verifies that playlist requests exceeding MAX_PLAYLIST_ITEMS are rejected."""
    job_mgr = JobManager(max_workers=2)

    # 105 items exceeds default limit of 100
    excessive_indices = list(range(1, 106))

    try:
        with pytest.raises(PlaylistQuotaExceededException) as exc_info:
            job_mgr.submit_job(
                url="https://music.youtube.com/playlist?list=PLtest",
                is_playlist=True,
                selected_indices=excessive_indices,
            )
        assert "exceed maximum allowed limit" in str(exc_info.value)
    finally:
        job_mgr.shutdown(wait=True)


def test_client_id_rate_limiting_enforcement() -> None:
    """Verifies that rapid submissions from a single client_id breach rate limits."""
    job_mgr = JobManager(max_workers=2)
    client = "192.168.1.50"

    mock_addr = [(2, 1, 6, "", ("142.250.190.46", 443))]
    try:
        with (
            patch("socket.getaddrinfo", return_value=mock_addr),
            patch.object(job_mgr._executor, "submit", return_value=MagicMock()),
        ):
            # Submit 10 allowed requests
            for _ in range(10):
                job_id = job_mgr.submit_job(
                    url="https://music.youtube.com/watch?v=valid_track",
                    client_id=client,
                )
                assert job_id is not None

            # 11th request should breach rate limit
            with pytest.raises(RateLimitExceededException) as exc_info:
                job_mgr.submit_job(
                    url="https://music.youtube.com/watch?v=valid_track",
                    client_id=client,
                )
            assert f"Rate limit exceeded for client '{client}'" in str(exc_info.value)

            # A different client identity should still be allowed
            other_client = "192.168.1.51"
            other_job_id = job_mgr.submit_job(
                url="https://music.youtube.com/watch?v=valid_track",
                client_id=other_client,
            )
            assert other_job_id is not None
    finally:
        job_mgr.shutdown(wait=True)


def test_rate_limiter_stale_history_pruning() -> None:
    """Verifies MED-01: Inactive client history keys are pruned upon window expiration."""
    limiter = RateLimiter(max_requests=5, window_seconds=10)

    # Seed client with timestamp older than window
    limiter._history["stale_client_1"] = [100.0]
    limiter._history["active_client"] = [time.time()]

    # Explicit prune
    limiter.prune(force=True)

    assert "stale_client_1" not in limiter._history
    assert "active_client" in limiter._history


def test_rate_limiter_capacity_bounding() -> None:
    """Verifies MED-01: RateLimiter bounds total tracked clients to max_tracked_clients."""
    limiter = RateLimiter(max_requests=5, window_seconds=60, max_tracked_clients=10)

    for i in range(25):
        limiter.is_allowed(f"client_{i}")

    assert len(limiter._history) <= 10


def test_rate_limiter_fails_closed_on_empty_or_none_client_id() -> None:
    """Verifies M34: RateLimiter does not fail open for None, empty, or whitespace IDs."""
    limiter = RateLimiter(max_requests=2, window_seconds=60)

    for raw_id in (None, "", "   "):
        limiter.reset()
        assert limiter.is_allowed(raw_id) is True
        assert limiter.is_allowed(raw_id) is True
        assert limiter.is_allowed(raw_id) is False

        status_info = limiter.consume(raw_id)
        assert status_info.allowed is False
        assert status_info.limit == 2
        assert status_info.remaining == 0
        assert status_info.retry_after >= 1


def test_rate_limiter_consume_reports_remaining_and_reset_epoch() -> None:
    """Verifies M34: RateLimiter.consume returns accurate X-RateLimit telemetry."""
    limiter = RateLimiter(max_requests=3, window_seconds=60)
    now = int(time.time())

    first = limiter.consume("203.0.113.10")
    assert first.allowed is True
    assert first.limit == 3
    assert first.remaining == 2
    assert first.reset_epoch >= now
    assert first.retry_after == 0

    second = limiter.consume("203.0.113.10")
    assert second.allowed is True
    assert second.remaining == 1

    third = limiter.consume("203.0.113.10")
    assert third.allowed is True
    assert third.remaining == 0

    blocked = limiter.consume("203.0.113.10")
    assert blocked.allowed is False
    assert blocked.limit == 3
    assert blocked.remaining == 0
    assert blocked.reset_epoch >= now
    assert 1 <= blocked.retry_after <= 60


def test_job_manager_submit_job_enforces_limit_when_client_id_none(monkeypatch) -> None:
    """Verifies M34: JobManager enforces submission limits even when client_id is None."""
    from app.core.config import settings

    monkeypatch.setattr(settings, "RATE_LIMIT_PER_MINUTE", 2)
    job_mgr = JobManager(max_workers=1)
    mock_addr = [(2, 1, 6, "", ("142.250.190.46", 443))]
    try:
        with (
            patch("socket.getaddrinfo", return_value=mock_addr),
            patch.object(job_mgr._executor, "submit", return_value=MagicMock()),
        ):
            assert job_mgr.submit_job(url="https://music.youtube.com/watch?v=anon1") is not None
            assert job_mgr.submit_job(url="https://music.youtube.com/watch?v=anon2") is not None
            with pytest.raises(RateLimitExceededException):
                job_mgr.submit_job(url="https://music.youtube.com/watch?v=anon3")
    finally:
        job_mgr.shutdown(wait=True)


def test_job_manager_sse_session_slot_limits(monkeypatch) -> None:
    """Verifies M34: JobManager tracks concurrent SSE slots per session up to cap."""
    from app.core.config import settings

    monkeypatch.setattr(settings, "MAX_SSE_PER_SESSION", 2)
    job_mgr = JobManager(max_workers=1)
    try:
        assert job_mgr.acquire_sse_slot("session-a") is True
        assert job_mgr.acquire_sse_slot("session-a") is True
        assert job_mgr.acquire_sse_slot("session-a") is False
        assert job_mgr.acquire_sse_slot("session-b") is True

        job_mgr.release_sse_slot("session-a")
        assert job_mgr.acquire_sse_slot("session-a") is True

        # Idempotent / over-release guard keeps count non-negative
        job_mgr.release_sse_slot("session-missing")
        job_mgr.release_sse_slot("session-a")
        job_mgr.release_sse_slot("session-a")
        job_mgr.release_sse_slot("session-a")
        assert job_mgr.acquire_sse_slot("session-a") is True
    finally:
        job_mgr.shutdown(wait=True)
