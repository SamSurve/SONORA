"""Tests for Safety Quota and Rate Limiting Enforcement.

Verifies MAX_PLAYLIST_ITEMS enforcement, client_id rate limiting, SSE session caps,
and M37 per-session storage quota accounting and enforcement.
"""

import os
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from app.core.config import settings
from app.core.constants import JobStatus
from app.db.database import get_db_read, get_db_write
from app.db.repository import (
    create_job,
    get_session_db_storage_bytes,
    init_db,
    list_session_storage_jobs,
    mark_job_expired,
    update_job_status,
)
from app.engine.janitor import get_job_storage_bytes, run_janitor_cleanup
from app.services.job_manager import (
    JobManager,
    PlaylistQuotaExceededException,
    RateLimiter,
    RateLimitExceededException,
    StorageLimitExceededException,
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


def test_m37_repository_session_storage_accounting_and_expiry(temp_db_path: Path) -> None:
    """Verifies M37 repository storage queries sum active and unexpired completed jobs only."""
    with patch.object(settings, "DB_PATH", temp_db_path):
        now = datetime.now(UTC)
        future_iso = (now + timedelta(minutes=30)).isoformat()
        past_iso = (now - timedelta(minutes=5)).isoformat()
        past_space_iso = (now - timedelta(minutes=5)).strftime("%Y-%m-%d %H:%M:%S")
        future_space_iso = (now + timedelta(minutes=30)).strftime("%Y-%m-%d %H:%M:%S")

        with get_db_write() as conn:
            init_db(conn)
            # Active job (counts, even if file_size is NULL or set)
            create_job(
                conn,
                "m37-active-1",
                "https://example.com/a1",
                "mp3_320",
                "320",
                expires_at=now + timedelta(minutes=30),
                session_id="sess-a",
            )
            update_job_status(conn, "m37-active-1", status="downloading")

            # Unexpired completed job with ISO T/+00:00
            create_job(
                conn,
                "m37-comp-1",
                "https://example.com/c1",
                "mp3_320",
                "320",
                expires_at=now + timedelta(minutes=30),
                session_id="sess-a",
            )
            update_job_status(conn, "m37-comp-1", status="completed", file_size=1200)

            # Unexpired completed job with space-separated timestamp & NULL expires_at
            create_job(
                conn,
                "m37-comp-space",
                "https://example.com/c2",
                "mp3_320",
                "320",
                expires_at=None,
                session_id="sess-a",
            )
            update_job_status(conn, "m37-comp-space", status="completed", file_size=300)
            conn.execute(
                "UPDATE jobs SET expires_at = ? WHERE id = ?",
                (future_space_iso, "m37-comp-space"),
            )

            create_job(
                conn,
                "m37-comp-null-exp",
                "https://example.com/c3",
                "mp3_320",
                "320",
                expires_at=None,
                session_id="sess-a",
            )
            update_job_status(conn, "m37-comp-null-exp", status="completed", file_size=500)

            # Excluded: past expires_at (both ISO T and space-separated)
            create_job(
                conn,
                "m37-past-exp-1",
                "https://example.com/e1",
                "mp3_320",
                "320",
                session_id="sess-a",
            )
            update_job_status(conn, "m37-past-exp-1", status="completed", file_size=9999)
            conn.execute(
                "UPDATE jobs SET expires_at = ? WHERE id = ?",
                (past_iso, "m37-past-exp-1"),
            )

            create_job(
                conn,
                "m37-past-exp-2",
                "https://example.com/e2",
                "mp3_320",
                "320",
                session_id="sess-a",
            )
            update_job_status(conn, "m37-past-exp-2", status="completed", file_size=8888)
            conn.execute(
                "UPDATE jobs SET expires_at = ? WHERE id = ?",
                (past_space_iso, "m37-past-exp-2"),
            )

            # Excluded: status='expired', 'failed', 'cancelled'
            for jid, st, sz in (
                ("m37-status-exp", "expired", 7777),
                ("m37-status-fail", "failed", 6666),
                ("m37-status-cancel", "cancelled", 5555),
            ):
                create_job(
                    conn,
                    jid,
                    f"https://example.com/{jid}",
                    "mp3_320",
                    "320",
                    expires_at=now + timedelta(minutes=30),
                    session_id="sess-a",
                )
                update_job_status(conn, jid, status=st, file_size=sz)

            # Other session job must never affect sess-a
            create_job(
                conn,
                "m37-other-sess",
                "https://example.com/other",
                "mp3_320",
                "320",
                expires_at=now + timedelta(minutes=30),
                session_id="sess-b",
            )
            update_job_status(conn, "m37-other-sess", status="completed", file_size=50000)

        with get_db_read() as conn:
            rows_a = list_session_storage_jobs(conn, "sess-a", now=now)
            assert {r["id"] for r in rows_a} == {
                "m37-active-1",
                "m37-comp-1",
                "m37-comp-space",
                "m37-comp-null-exp",
            }
            assert get_session_db_storage_bytes(conn, "sess-a", now=now) == 2000
            assert get_session_db_storage_bytes(conn, "sess-b", now=now) == 50000
            assert get_session_db_storage_bytes(conn, "", now=now) == 0
            assert future_iso > past_iso

        # Expiring a completed job frees its DB storage immediately
        with get_db_write() as conn:
            mark_job_expired(conn, "m37-comp-1")
        with get_db_read() as conn:
            assert get_session_db_storage_bytes(conn, "sess-a", now=now) == 800


def test_m37_hybrid_disk_and_db_accounting_without_double_counting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verifies active disk bytes and DB file_size combine without double counting."""
    job_mgr = JobManager(max_workers=1)
    try:
        sess = "sess-hybrid"
        j_comp = "m37-hyb-comp"
        j_act = "m37-hyb-active"

        comp_dir = settings.COMPLETED_DIR / j_comp
        comp_dir.mkdir(parents=True, exist_ok=True)
        comp_file = comp_dir / "track.mp3"
        comp_file.write_bytes(b"a" * 1000)

        temp_dir = settings.TEMP_DIR / j_act
        temp_dir.mkdir(parents=True, exist_ok=True)
        (temp_dir / "partial.part").write_bytes(b"b" * 450)

        # Outside file must be ignored by confined disk helper
        outside = tmp_path / "outside.bin"
        outside.write_bytes(b"x" * 9999)
        assert get_job_storage_bytes("../escape", file_path_str=str(outside)) == 0
        assert get_job_storage_bytes(j_comp) == 1000
        assert get_job_storage_bytes(j_act) == 450

        with get_db_write() as conn:
            create_job(
                conn,
                j_comp,
                "https://example.com/hyb1",
                "mp3_320",
                "320",
                session_id=sess,
            )
            # Both DB file_size=1000 and disk=1000 exist -> must count 1000, not 2000
            update_job_status(
                conn,
                j_comp,
                status="completed",
                file_path=str(comp_file),
                file_size=1000,
            )

            create_job(
                conn,
                j_act,
                "https://example.com/hyb2",
                "mp3_320",
                "320",
                session_id=sess,
            )
            update_job_status(conn, j_act, status="downloading")

        assert job_mgr.get_session_storage_usage(sess) == 1450

        # DB-only completed record (no physical file) also counts cleanly
        j_db_only = "m37-hyb-dbonly"
        with get_db_write() as conn:
            create_job(
                conn,
                j_db_only,
                "https://example.com/hyb3",
                "mp3_320",
                "320",
                session_id=sess,
            )
            update_job_status(conn, j_db_only, status="completed", file_size=550)

        assert job_mgr.get_session_storage_usage(sess) == 2000
    finally:
        job_mgr.shutdown(wait=True)


def test_m37_session_quota_isolation_estimated_bytes_and_zero_quota(
    monkeypatch: pytest.MonkeyPatch, mock_public_dns
) -> None:
    """Verifies quota enforcement, session isolation, estimated_bytes, and <=0 zero-byte quota."""
    monkeypatch.setattr(settings, "MAX_SESSION_STORAGE_BYTES", 1000)
    job_mgr = JobManager(max_workers=1)
    try:
        with patch.object(job_mgr._executor, "submit", return_value=MagicMock()):
            # Seed session A with 600 bytes completed
            with get_db_write() as conn:
                create_job(
                    conn,
                    "m37-iso-a1",
                    "https://www.youtube.com/watch?v=a1",
                    "mp3_320",
                    "320",
                    session_id="sess-alpha",
                )
                update_job_status(conn, "m37-iso-a1", status="completed", file_size=600)

            # Estimated 401 bytes breaches 1000-byte limit
            with pytest.raises(StorageLimitExceededException) as exc_info:
                job_mgr.submit_job(
                    url="https://www.youtube.com/watch?v=a2",
                    session_id="sess-alpha",
                    estimated_bytes=401,
                )
            assert "Download Library" in str(exc_info.value)

            # Estimated 400 bytes fits (600 + 400 == 1000) and reserves active estimate
            jid_a2 = job_mgr.submit_job(
                url="https://www.youtube.com/watch?v=a2",
                session_id="sess-alpha",
                estimated_bytes=400,
            )
            assert jid_a2 is not None
            assert job_mgr.get_session_storage_usage("sess-alpha") == 1000

            # Now session A has hit 1000/1000 -> even estimated_bytes=None is blocked
            with pytest.raises(StorageLimitExceededException):
                job_mgr.submit_job(
                    url="https://www.youtube.com/watch?v=a3",
                    session_id="sess-alpha",
                )

            # Session B remains completely unaffected
            jid_b1 = job_mgr.submit_job(
                url="https://www.youtube.com/watch?v=b1",
                session_id="sess-beta",
                estimated_bytes=900,
            )
            assert jid_b1 is not None

            # Negative estimated_bytes rejected
            with pytest.raises(ValueError, match="negative"):
                job_mgr.enforce_session_storage_quota("sess-beta", estimated_bytes=-1)

            # MAX_SESSION_STORAGE_BYTES <= 0 means zero-byte quota (reject positive usage/need)
            for zero_limit in (0, -512):
                monkeypatch.setattr(settings, "MAX_SESSION_STORAGE_BYTES", zero_limit)
                assert job_mgr.enforce_session_storage_quota("sess-fresh", estimated_bytes=0) == 0
                with pytest.raises(StorageLimitExceededException):
                    job_mgr.enforce_session_storage_quota("sess-fresh", estimated_bytes=1)
                with pytest.raises(StorageLimitExceededException):
                    job_mgr.enforce_session_storage_quota("sess-alpha", estimated_bytes=0)
    finally:
        job_mgr.shutdown(wait=True)


def test_m37_post_download_quota_guard_and_janitor_reclaim(
    monkeypatch: pytest.MonkeyPatch, mock_public_dns
) -> None:
    """Verifies post-download actual-byte enforcement and Janitor expiry freeing quota."""
    monkeypatch.setattr(settings, "MAX_SESSION_STORAGE_BYTES", 3000)
    job_mgr = JobManager(max_workers=1)
    try:
        sess = "sess-postdl"
        attempts = [0]

        def fake_exec(job_id: str, url: str, temp_dir: Path, **kwargs):
            attempts[0] += 1
            if "oversize" in url:
                (temp_dir / "Oversized.mp3").write_bytes(b"x" * 4000)
                return {"title": "Oversized Track", "uploader": "Artist"}
            if "playlist" in url:
                (temp_dir / "001 - P1.mp3").write_bytes(os.urandom(2500))
                (temp_dir / "002 - P2.mp3").write_bytes(os.urandom(2500))
                return {"title": "Oversized Pack", "uploader": "Artist"}
            (temp_dir / "ExactFit.mp3").write_bytes(b"y" * 1000)
            return {"title": "Exact Fit Track", "uploader": "Artist"}

        monkeypatch.setattr("app.services.job_manager.execute_download", fake_exec)

        # 1. Oversized post-download aborts without retries, cleans files, preserves guidance
        oversize_id = job_mgr.submit_job(
            url="https://www.youtube.com/watch?v=oversize1",
            session_id=sess,
        )
        ctx = job_mgr.get_active_context(oversize_id)
        if ctx and ctx.future:
            ctx.future.result(timeout=5)

        assert attempts[0] == 1
        rec = job_mgr.get_job_info(oversize_id, session_id=sess)
        assert rec is not None
        assert rec["status"] == JobStatus.FAILED.value
        assert "Download Library" in (rec["error_message"] or "")
        assert not (settings.COMPLETED_DIR / oversize_id).exists()
        assert not (settings.TEMP_DIR / oversize_id).exists()
        assert job_mgr.get_session_storage_usage(sess) == 0

        # 2. Oversized playlist ZIP post-download also aborts cleanly and cleans completed ZIP
        pl_id = job_mgr.submit_job(
            url="https://www.youtube.com/playlist?list=PLbigpack",
            is_playlist=True,
            selected_indices=[1, 2],
            session_id=sess,
        )
        ctx_pl = job_mgr.get_active_context(pl_id)
        if ctx_pl and ctx_pl.future:
            ctx_pl.future.result(timeout=5)
        pl_rec = job_mgr.get_job_info(pl_id, session_id=sess)
        assert pl_rec is not None
        assert pl_rec["status"] == JobStatus.FAILED.value
        assert not (settings.COMPLETED_DIR / pl_id).exists()
        assert job_mgr.get_session_storage_usage(sess) == 0

        # 3. Job fitting within quota completes, and hitting exact boundary blocks next submit
        fit_id = job_mgr.submit_job(
            url="https://www.youtube.com/watch?v=exactfit1",
            session_id=sess,
        )
        ctx2 = job_mgr.get_active_context(fit_id)
        if ctx2 and ctx2.future:
            ctx2.future.result(timeout=5)

        fit_rec = job_mgr.get_job_info(fit_id, session_id=sess)
        assert fit_rec is not None
        assert fit_rec["status"] == JobStatus.COMPLETED.value
        actual_size = fit_rec["file_size"]
        assert actual_size > 1000
        assert job_mgr.get_session_storage_usage(sess) == actual_size

        # Set limit equal to exact produced size -> hitting quota blocks next submit
        monkeypatch.setattr(settings, "MAX_SESSION_STORAGE_BYTES", actual_size)
        with pytest.raises(StorageLimitExceededException):
            job_mgr.submit_job(
                url="https://www.youtube.com/watch?v=blocked_after_fit",
                session_id=sess,
            )

        # 4. Janitor expiration frees quota immediately
        past_exp = (datetime.now(UTC) - timedelta(minutes=1)).isoformat()
        with get_db_write() as conn:
            conn.execute("UPDATE jobs SET expires_at = ? WHERE id = ?", (past_exp, fit_id))

        purged = run_janitor_cleanup()
        assert purged >= 1
        assert job_mgr.get_session_storage_usage(sess) == 0

        with patch.object(job_mgr._executor, "submit", return_value=MagicMock()):
            after_id = job_mgr.submit_job(
                url="https://www.youtube.com/watch?v=after_janitor",
                session_id=sess,
            )
            assert after_id is not None
    finally:
        job_mgr.shutdown(wait=True)


def test_m37_get_job_storage_bytes_ignores_symlinks_and_counts_flat_confined_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verifies symlinked files/dirs are ignored and legacy flat files in COMPLETED_DIR count."""
    job_id = "m37-symlink-check"
    target_dir = settings.COMPLETED_DIR / job_id
    target_dir.mkdir(parents=True, exist_ok=True)
    real_file = target_dir / "real.mp3"
    real_file.write_bytes(b"r" * 256)

    # Simulated symlink inside completed job dir must be skipped
    fake_link = target_dir / "link.mp3"
    fake_link.write_bytes(b"l" * 4096)
    orig_is_symlink = Path.is_symlink

    def fake_is_symlink(self_path: Path) -> bool:
        if self_path == fake_link:
            return True
        return orig_is_symlink(self_path)

    monkeypatch.setattr(Path, "is_symlink", fake_is_symlink)
    assert get_job_storage_bytes(job_id) == 256

    # Legacy flat file directly under COMPLETED_DIR containing job_id is counted once
    flat_id = "m37-flat-legacy"
    flat_file = settings.COMPLETED_DIR / f"{flat_id}.mp3"
    flat_file.write_bytes(b"f" * 128)
    assert get_job_storage_bytes(flat_id, file_path_str=str(flat_file)) == 128


def test_m37_global_disk_space_guard_preserved(
    monkeypatch: pytest.MonkeyPatch, mock_public_dns
) -> None:
    """Verifies global check_disk_space() continues blocking when host free space is low."""
    monkeypatch.setattr(settings, "MAX_SESSION_STORAGE_BYTES", 10_000_000)
    monkeypatch.setattr("app.services.job_manager.check_disk_space", lambda: False)
    job_mgr = JobManager(max_workers=1)
    try:
        with pytest.raises(StorageLimitExceededException, match="Storage threshold breached"):
            job_mgr.submit_job(
                url="https://www.youtube.com/watch?v=lowdisk1",
                session_id="sess-under-quota",
            )
    finally:
        job_mgr.shutdown(wait=True)


def test_m37_concurrent_completion_enforces_quota_atomically(
    monkeypatch: pytest.MonkeyPatch, mock_public_dns
) -> None:
    """Verifies two simultaneous completions cannot overcommit MAX_SESSION_STORAGE_BYTES."""
    import threading

    monkeypatch.setattr(settings, "MAX_SESSION_STORAGE_BYTES", 3500)
    job_mgr = JobManager(max_workers=2)
    barrier = threading.Barrier(2)

    def fake_exec(job_id: str, url: str, temp_dir: Path, **kwargs):
        barrier.wait(timeout=5)
        (temp_dir / "Track.mp3").write_bytes(b"z" * 1500)
        return {"title": f"Concurrent {url[-1]}", "uploader": "Artist"}

    monkeypatch.setattr("app.services.job_manager.execute_download", fake_exec)
    try:
        sess = "sess-concurrent"
        j1 = job_mgr.submit_job(url="https://www.youtube.com/watch?v=c1", session_id=sess)
        j2 = job_mgr.submit_job(url="https://www.youtube.com/watch?v=c2", session_id=sess)

        for jid in (j1, j2):
            ctx = job_mgr.get_active_context(jid)
            if ctx and ctx.future:
                ctx.future.result(timeout=5)

        r1 = job_mgr.get_job_info(j1, session_id=sess)
        r2 = job_mgr.get_job_info(j2, session_id=sess)
        assert r1 is not None and r2 is not None
        statuses = sorted([r1["status"], r2["status"]])
        assert statuses == [JobStatus.COMPLETED.value, JobStatus.FAILED.value]
        assert job_mgr.get_session_storage_usage(sess) <= 3500
    finally:
        job_mgr.shutdown(wait=True)


def test_m37_completion_respects_active_reservation_and_releases_failed_estimate(
    monkeypatch: pytest.MonkeyPatch, mock_public_dns
) -> None:
    """Verifies completing jobs respect other active reservations and failed jobs release theirs."""
    import threading

    monkeypatch.setattr(settings, "MAX_SESSION_STORAGE_BYTES", 3500)
    job_mgr = JobManager(max_workers=2)
    reserved_started = threading.Event()
    release_reserved = threading.Event()

    def fake_exec(job_id: str, url: str, temp_dir: Path, **kwargs):
        if "primary1" in url:
            reserved_started.set()
            assert release_reserved.wait(timeout=5)
            (temp_dir / "Reserved.mp3").write_bytes(b"r" * 400)
            return {"title": "Reserved Track", "uploader": "Artist"}
        (temp_dir / "Unreserved.mp3").write_bytes(b"u" * 1500)
        return {"title": "Unreserved Track", "uploader": "Artist"}

    monkeypatch.setattr("app.services.job_manager.execute_download", fake_exec)
    try:
        sess = "sess-reserved-completion"
        j_res = job_mgr.submit_job(
            url="https://www.youtube.com/watch?v=primary1",
            session_id=sess,
            estimated_bytes=1500,
        )
        assert reserved_started.wait(timeout=5)

        # Secondary job produces ~2.6 KB (> 2000 remaining after j_res's 1500 reservation)
        j_unres = job_mgr.submit_job(
            url="https://www.youtube.com/watch?v=secondary1",
            session_id=sess,
            estimated_bytes=500,
        )
        ctx_unres = job_mgr.get_active_context(j_unres)
        if ctx_unres and ctx_unres.future:
            ctx_unres.future.result(timeout=5)

        unres_rec = job_mgr.get_job_info(j_unres, session_id=sess)
        assert unres_rec is not None
        assert unres_rec["status"] == JobStatus.FAILED.value
        assert j_unres not in job_mgr._active_estimated_bytes
        assert not (settings.COMPLETED_DIR / j_unres).exists()

        # Unblock reserved job; it stays within quota and completes cleanly
        release_reserved.set()
        ctx_res = job_mgr.get_active_context(j_res)
        if ctx_res and ctx_res.future:
            ctx_res.future.result(timeout=5)

        res_rec = job_mgr.get_job_info(j_res, session_id=sess)
        assert res_rec is not None
        assert res_rec["status"] == JobStatus.COMPLETED.value
        assert job_mgr.get_session_storage_usage(sess) == res_rec["file_size"]
        assert job_mgr.get_session_storage_usage(sess) <= 3500
    finally:
        release_reserved.set()
        job_mgr.shutdown(wait=True)
