"""Concurrency, Disk Reservation & Circuit Breaker Tests (M44).

Verifies:
1. Atomic in-memory + DB active byte reservation ledger prevents multi-worker
   TOCTOU disk overcommit across concurrent sessions near DISK_FREE_THRESHOLD_MB.
2. In-flight disk writes subtract from remaining reservation without double counting.
3. Reservations roll back deterministically on completion, failure, cancellation,
   submit exception, and startup zombie reconciliation.
4. CircuitBreaker state transitions (CLOSED -> OPEN -> HALF_OPEN -> CLOSED/OPEN),
   concurrent half-open single-probe gating, and HTTP 503 API enforcement.
5. Transient single-job retries and client/SSRF/quota errors do not trip the
   upstream circuit breaker prematurely.
"""

from __future__ import annotations

import threading
from collections import namedtuple
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.core.constants import JobStatus
from app.core.security import InvalidURLException, SSRFSecurityException
from app.db.database import get_db_read, get_db_write
from app.db.repository import create_job
from app.main import app
from app.services.job_manager import (
    CircuitBreaker,
    CircuitBreakerOpenException,
    JobManager,
    StorageLimitExceededException,
    job_manager,
)

_DiskUsage = namedtuple("_DiskUsage", ["total", "used", "free"])


class TestDiskReservationLedgerM44:
    """M44 atomic multi-worker global disk reservation tests."""

    def test_m44_concurrent_submissions_near_threshold_prevent_disk_overcommit(
        self, monkeypatch: pytest.MonkeyPatch, mock_public_dns: None
    ) -> None:
        """4 simultaneous workers across 4 sessions cannot overcommit global headroom."""
        threshold_mb = 2048
        threshold_bytes = threshold_mb * 1024 * 1024
        headroom_bytes = 1_000_000  # Only fits 2 x 400,000 byte reservations
        monkeypatch.setattr(settings, "DISK_FREE_THRESHOLD_MB", threshold_mb)
        monkeypatch.setattr(settings, "MAX_SESSION_STORAGE_BYTES", 100 * 1024 * 1024)

        fake_usage = _DiskUsage(
            total=10 * 1024 * 1024 * 1024,
            used=10 * 1024 * 1024 * 1024 - (threshold_bytes + headroom_bytes),
            free=threshold_bytes + headroom_bytes,
        )
        monkeypatch.setattr("shutil.disk_usage", lambda *_a, **_kw: fake_usage)

        mgr = JobManager(max_workers=4)
        try:
            with patch.object(mgr._executor, "submit", return_value=MagicMock()):
                barrier = threading.Barrier(4)
                admitted: list[str] = []
                rejected: list[Exception] = []
                lock = threading.Lock()

                def worker(idx: int) -> None:
                    barrier.wait(timeout=5)
                    try:
                        jid = mgr.submit_job(
                            url=f"https://www.youtube.com/watch?v=m44_res_{idx}",
                            session_id=f"sess-m44-{idx}",
                            estimated_bytes=400_000,
                        )
                        with lock:
                            admitted.append(jid)
                    except StorageLimitExceededException as exc:
                        with lock:
                            rejected.append(exc)

                threads = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
                for t in threads:
                    t.start()
                for t in threads:
                    t.join(timeout=5)

                assert len(admitted) == 2
                assert len(rejected) == 2
                assert mgr.get_total_reserved_bytes() == 800_000

                # Verify DB persisted reserved_bytes for admitted jobs
                with get_db_read() as conn:
                    rows = conn.execute(
                        "SELECT id, reserved_bytes FROM jobs WHERE reserved_bytes > 0"
                    ).fetchall()
                    assert {r["id"] for r in rows} == set(admitted)
                    assert all(r["reserved_bytes"] == 400_000 for r in rows)

                # Cancelling one job rolls back its reservation and admits a new 400KB job
                assert mgr.cancel_job(admitted[0]) is True
                assert mgr.get_total_reserved_bytes() == 400_000
                with get_db_read() as conn:
                    row0 = conn.execute(
                        "SELECT reserved_bytes FROM jobs WHERE id = ?", (admitted[0],)
                    ).fetchone()
                    assert row0 is not None
                    assert row0["reserved_bytes"] == 0

                jid_next = mgr.submit_job(
                    url="https://www.youtube.com/watch?v=m44_res_next",
                    session_id="sess-m44-next",
                    estimated_bytes=400_000,
                )
                assert jid_next is not None
                assert mgr.get_total_reserved_bytes() == 800_000
        finally:
            mgr.shutdown(wait=True)

    def test_m44_disk_reservation_subtracts_already_written_temp_bytes_and_rolls_back(
        self, monkeypatch: pytest.MonkeyPatch, mock_public_dns: None
    ) -> None:
        """Bytes already written on disk reduce remaining reservation without double counting."""
        threshold_mb = 2048
        threshold_bytes = threshold_mb * 1024 * 1024
        monkeypatch.setattr(settings, "DISK_FREE_THRESHOLD_MB", threshold_mb)
        monkeypatch.setattr(settings, "MAX_SESSION_STORAGE_BYTES", 100 * 1024 * 1024)

        current_free = [threshold_bytes + 1_000_000]
        monkeypatch.setattr(
            "shutil.disk_usage",
            lambda *_a, **_kw: _DiskUsage(
                total=10_000_000_000, used=1_000_000, free=current_free[0]
            ),
        )

        mgr = JobManager(max_workers=2)
        try:
            with patch.object(mgr._executor, "submit", return_value=MagicMock()):
                j1 = mgr.submit_job(
                    url="https://www.youtube.com/watch?v=m44_part1",
                    session_id="sess-partial-1",
                    estimated_bytes=600_000,
                )
                # Simulate j1 having written 300,000 bytes to temp_dir (reducing free by 300KB)
                j1_temp = settings.TEMP_DIR / j1
                j1_temp.mkdir(parents=True, exist_ok=True)
                (j1_temp / "partial.part").write_bytes(b"p" * 300_000)
                current_free[0] -= 300_000

                # Remaining outstanding reservation for j1 is 600K - 300K = 300K;
                # free headroom is 700K -> 700K - 300K = 400K left -> 400K request fits!
                assert mgr.get_total_reserved_bytes() == 300_000
                j2 = mgr.submit_job(
                    url="https://www.youtube.com/watch?v=m44_part2",
                    session_id="sess-partial-2",
                    estimated_bytes=400_000,
                )
                assert j2 is not None
                assert mgr.get_total_reserved_bytes() == 700_000
        finally:
            mgr.shutdown(wait=True)

    def test_m44_reservation_rollback_on_completion_failure_and_startup_reconcile(
        self, monkeypatch: pytest.MonkeyPatch, mock_public_dns: None, temp_db_path: Path
    ) -> None:
        monkeypatch.setattr(settings, "DISK_FREE_THRESHOLD_MB", 10)
        monkeypatch.setattr(settings, "MAX_SESSION_STORAGE_BYTES", 100 * 1024 * 1024)
        mgr = JobManager(max_workers=1)

        def fake_exec(job_id: str, url: str, temp_dir: Path, **kwargs: object) -> dict[str, str]:
            if "fail_job" in url:
                raise RuntimeError("Persistent simulated error")
            (temp_dir / "Done.mp3").write_bytes(b"done")
            return {"title": "Done", "uploader": "Artist"}

        monkeypatch.setattr("app.services.job_manager.execute_download", fake_exec)
        monkeypatch.setattr(settings, "RETRY_BACKOFF_BASE_SECONDS", 0.001)

        try:
            j_ok = mgr.submit_job(
                url="https://www.youtube.com/watch?v=ok_job",
                session_id="sess-rb",
                estimated_bytes=5000,
            )
            ctx_ok = mgr.get_active_context(j_ok)
            if ctx_ok and ctx_ok.future:
                ctx_ok.future.result(timeout=5)
            assert mgr.get_total_reserved_bytes() == 0

            j_fail = mgr.submit_job(
                url="https://www.youtube.com/watch?v=fail_job",
                session_id="sess-rb",
                estimated_bytes=5000,
            )
            ctx_fail = mgr.get_active_context(j_fail)
            if ctx_fail and ctx_fail.future:
                ctx_fail.future.result(timeout=5)
            assert mgr.get_total_reserved_bytes() == 0

            # Startup reconciliation clears orphan reserved_bytes in SQLite
            with get_db_write() as conn:
                create_job(
                    conn,
                    job_id="zombie_reserved_1",
                    url="https://example.com/zombie",
                    target_format="mp3_320",
                    quality="320",
                    session_id="sess-rb",
                    reserved_bytes=123456,
                )
            assert mgr.get_total_reserved_bytes() == 123456
            reconciled = mgr.reconcile_startup_jobs()
            assert reconciled >= 1
            assert mgr.get_total_reserved_bytes() == 0
            with get_db_read() as conn:
                row = conn.execute(
                    "SELECT status, reserved_bytes FROM jobs WHERE id = ?",
                    ("zombie_reserved_1",),
                ).fetchone()
                assert row is not None
                assert row["status"] == JobStatus.FAILED.value
                assert row["reserved_bytes"] == 0
        finally:
            mgr.shutdown(wait=True)

    def test_m44_api_returns_507_on_disk_reservation_exhaustion(
        self, monkeypatch: pytest.MonkeyPatch, mock_public_dns: None
    ) -> None:
        threshold_mb = 2048
        threshold_bytes = threshold_mb * 1024 * 1024
        monkeypatch.setattr(settings, "DISK_FREE_THRESHOLD_MB", threshold_mb)
        monkeypatch.setattr(settings, "MAX_SESSION_STORAGE_BYTES", 100 * 1024 * 1024)
        monkeypatch.setattr(
            "shutil.disk_usage",
            lambda *_a, **_kw: _DiskUsage(
                total=10_000_000_000, used=1_000_000, free=threshold_bytes + 500_000
            ),
        )
        monkeypatch.setattr(job_manager._executor, "submit", MagicMock())

        with TestClient(app) as client:
            res1 = client.post(
                "/api/v1/jobs",
                json={
                    "url": "https://www.youtube.com/watch?v=api_res_1",
                    "estimated_bytes": 400_000,
                },
            )
            assert res1.status_code == 201

            res2 = client.post(
                "/api/v1/jobs",
                json={
                    "url": "https://www.youtube.com/watch?v=api_res_2",
                    "estimated_bytes": 200_000,
                },
            )
            assert res2.status_code == 507
            assert res2.json()["detail"]["code"] == "STORAGE_LIMIT_EXCEEDED"


class TestCircuitBreakerM44:
    """M44 circuit breaker state machine, isolation, and API enforcement tests."""

    def test_m44_circuit_breaker_trip_half_open_probe_and_reset(self) -> None:
        clock = [100.0]
        breaker = CircuitBreaker(
            threshold=3,
            cooldown_seconds=30,
            time_fn=lambda: clock[0],
        )

        # Closed state accepts calls; 2 failures do not trip
        breaker.before_call()
        breaker.record_failure()
        breaker.before_call()
        breaker.record_failure()
        assert breaker.state == "closed"

        # 3rd consecutive failure trips OPEN
        breaker.record_failure()
        assert breaker.state == "open"
        with pytest.raises(CircuitBreakerOpenException) as exc_info:
            breaker.before_call()
        assert exc_info.value.retry_after_seconds == 30

        # Advancing past cooldown opens exactly ONE half-open probe
        clock[0] = 131.0
        breaker.before_call()
        assert breaker.state == "half_open"

        # Concurrent second call while probe in flight is rejected cleanly
        with pytest.raises(CircuitBreakerOpenException):
            breaker.before_call()

        # Probe failure immediately re-trips OPEN for another cooldown
        breaker.record_failure()
        assert breaker.state == "open"
        with pytest.raises(CircuitBreakerOpenException):
            breaker.before_call()

        # After second cooldown, probe success resets breaker to CLOSED
        clock[0] = 162.0
        breaker.before_call()
        assert breaker.state == "half_open"
        breaker.record_success()
        assert breaker.state == "closed"
        assert breaker.consecutive_failures == 0
        breaker.before_call()

    def test_m44_single_job_transient_retries_not_blocked_and_persistent_failures_trip(
        self, monkeypatch: pytest.MonkeyPatch, mock_public_dns: None
    ) -> None:
        monkeypatch.setattr(settings, "CIRCUIT_BREAKER_THRESHOLD", 2)
        monkeypatch.setattr(settings, "CIRCUIT_BREAKER_COOLDOWN_SECONDS", 60)
        monkeypatch.setattr(settings, "RETRY_BACKOFF_BASE_SECONDS", 0.001)

        mgr = JobManager(max_workers=1)
        try:
            # 1. Single job with 2 transient errors succeeds on 3rd attempt (threshold=2 intact!)
            transient_attempts = [0]

            def fake_transient(job_id: str, url: str, temp_dir: Path, **kw: object) -> dict:
                if "transient_ok" in url:
                    transient_attempts[0] += 1
                    if transient_attempts[0] < 3:
                        raise ConnectionResetError("Temporary glitch")
                    (temp_dir / "OK.mp3").write_bytes(b"ok")
                    return {"title": "OK", "uploader": "Artist"}
                raise RuntimeError("Upstream 503 outage")

            monkeypatch.setattr("app.services.job_manager.execute_download", fake_transient)

            j_ok = mgr.submit_job(url="https://www.youtube.com/watch?v=transient_ok")
            ctx_ok = mgr.get_active_context(j_ok)
            if ctx_ok and ctx_ok.future:
                ctx_ok.future.result(timeout=5)
            assert transient_attempts[0] == 3
            assert mgr.get_job_info(j_ok)["status"] == JobStatus.COMPLETED.value
            assert mgr.circuit_breaker.state == "closed"

            # 2. Client/SSRF/SQL errors do not trip the upstream breaker
            with pytest.raises(SSRFSecurityException):
                mgr.submit_job(url="http://127.0.0.1/secret")
            with pytest.raises(InvalidURLException):
                mgr.submit_job(url="not-a-url")
            assert mgr.circuit_breaker.consecutive_failures == 0

            # 3. Two persistent upstream job failures trip the circuit breaker
            for idx in range(2):
                jid = mgr.submit_job(url=f"https://www.youtube.com/watch?v=outage_{idx}")
                ctx = mgr.get_active_context(jid)
                if ctx and ctx.future:
                    ctx.future.result(timeout=5)
                assert mgr.get_job_info(jid)["status"] == JobStatus.FAILED.value

            assert mgr.circuit_breaker.state == "open"

            # 4. Subsequent submit_job fails fast with CircuitBreakerOpenException
            with pytest.raises(CircuitBreakerOpenException):
                mgr.submit_job(url="https://www.youtube.com/watch?v=blocked_by_cb")
        finally:
            mgr.shutdown(wait=True)

    def test_m44_api_returns_503_when_circuit_breaker_open(
        self, monkeypatch: pytest.MonkeyPatch, mock_public_dns: None
    ) -> None:
        monkeypatch.setattr(settings, "CIRCUIT_BREAKER_THRESHOLD", 2)
        monkeypatch.setattr(settings, "CIRCUIT_BREAKER_COOLDOWN_SECONDS", 45)
        monkeypatch.setattr(settings, "RETRY_BACKOFF_BASE_SECONDS", 0.001)
        monkeypatch.setattr(
            "app.services.job_manager.execute_download",
            MagicMock(side_effect=RuntimeError("Seed failure")),
        )
        monkeypatch.setattr(
            "app.services.metadata_service.extract_media_info",
            MagicMock(side_effect=RuntimeError("Upstream unavailable")),
        )

        with TestClient(app) as client:
            # Seed a failed job in this client's session so retry exercises the circuit breaker
            seed_res = client.post(
                "/api/v1/jobs",
                json={"url": "https://www.youtube.com/watch?v=cb_seed_retry"},
            )
            assert seed_res.status_code == 201
            seed_job_id = seed_res.json()["data"]["job_id"]
            ctx = job_manager.get_active_context(seed_job_id)
            if ctx and ctx.future:
                ctx.future.result(timeout=5)
            job_manager.circuit_breaker.reset()

            # 2 upstream metadata failures trip the breaker
            r1 = client.post(
                "/api/v1/metadata",
                json={"url": "https://www.youtube.com/watch?v=cb_meta_1"},
            )
            assert r1.status_code == 500
            r2 = client.post(
                "/api/v1/metadata",
                json={"url": "https://www.youtube.com/watch?v=cb_meta_2"},
            )
            assert r2.status_code == 500

            # 3rd metadata call and job submission fail fast with HTTP 503 + Retry-After
            r3 = client.post(
                "/api/v1/metadata",
                json={"url": "https://www.youtube.com/watch?v=cb_meta_3"},
            )
            assert r3.status_code == 503
            assert int(r3.headers.get("retry-after", "0")) >= 1

            r_job = client.post(
                "/api/v1/jobs",
                json={"url": "https://www.youtube.com/watch?v=cb_job_blocked"},
            )
            assert r_job.status_code == 503
            assert int(r_job.headers.get("retry-after", "0")) >= 1

            # Retry endpoint also fails fast with HTTP 503 + Retry-After when breaker open
            r_retry = client.post(f"/api/v1/jobs/{seed_job_id}/retry")
            assert r_retry.status_code == 503
            assert int(r_retry.headers.get("retry-after", "0")) >= 1

            # Simulate cooldown expiry and recovery -> half-open probe closes breaker
            job_manager.circuit_breaker._open_until = (
                job_manager.circuit_breaker._time_fn() - 1.0
            )
            monkeypatch.setattr(
                "app.services.metadata_service.extract_media_info",
                MagicMock(
                    return_value={
                        "title": "Recovered Track",
                        "uploader": "Artist",
                        "duration": 180,
                        "is_playlist": False,
                    }
                ),
            )
            r_recover = client.post(
                "/api/v1/metadata",
                json={"url": "https://www.youtube.com/watch?v=cb_meta_recover"},
            )
            assert r_recover.status_code == 200
            assert job_manager.circuit_breaker.state == "closed"

    def test_m44_half_open_probe_recovers_via_job_submission_and_releases_non_upstream_aborts(
        self, monkeypatch: pytest.MonkeyPatch, mock_public_dns: None, tmp_path: Path
    ) -> None:
        monkeypatch.setattr(settings, "CIRCUIT_BREAKER_THRESHOLD", 2)
        monkeypatch.setattr(settings, "CIRCUIT_BREAKER_COOLDOWN_SECONDS", 30)
        monkeypatch.setattr(settings, "RETRY_BACKOFF_BASE_SECONDS", 0.001)

        with TestClient(app) as client:
            # Trip breaker via 2 upstream metadata errors
            monkeypatch.setattr(
                "app.services.metadata_service.extract_media_info",
                MagicMock(side_effect=RuntimeError("Upstream outage")),
            )
            for idx in range(2):
                assert (
                    client.post(
                        "/api/v1/metadata",
                        json={"url": f"https://www.youtube.com/watch?v=trip_{idx}"},
                    ).status_code
                    == 500
                )
            assert job_manager.circuit_breaker.state == "open"

            # Advance past cooldown -> SSRF metadata target must NOT wedge half-open probe
            job_manager.circuit_breaker._open_until = (
                job_manager.circuit_breaker._time_fn() - 1.0
            )
            r_ssrf = client.post(
                "/api/v1/metadata",
                json={"url": "http://127.0.0.1/internal-ssrf-probe"},
            )
            assert r_ssrf.status_code == 400
            assert job_manager.circuit_breaker._half_open_in_flight is False

            # Simulate submit_job failing on storage quota while holding half-open probe
            monkeypatch.setattr(settings, "MAX_SESSION_STORAGE_BYTES", 10)
            r_quota = client.post(
                "/api/v1/jobs",
                json={
                    "url": "https://www.youtube.com/watch?v=quota_probe",
                    "estimated_bytes": 100_000,
                },
            )
            assert r_quota.status_code == 507
            assert job_manager.circuit_breaker._half_open_in_flight is False

            # Restore quota limit and download handler -> job submission probe closes breaker
            monkeypatch.setattr(settings, "MAX_SESSION_STORAGE_BYTES", 100_000_000)

            def fake_ok_download(job_id: str, url: str, temp_dir: Path, **kw: object) -> dict:
                (temp_dir / "Recovered.mp3").write_bytes(b"ok-audio")
                return {"title": "Recovered", "uploader": "Artist"}

            monkeypatch.setattr("app.services.job_manager.execute_download", fake_ok_download)
            monkeypatch.setattr(
                "app.services.job_manager.tag_audio_file", lambda *a, **kw: None
            )

            r_ok_job = client.post(
                "/api/v1/jobs",
                json={"url": "https://www.youtube.com/watch?v=job_probe_ok"},
            )
            assert r_ok_job.status_code == 201
            ok_job_id = r_ok_job.json()["data"]["job_id"]
            ctx = job_manager.get_active_context(ok_job_id)
            if ctx and ctx.future:
                ctx.future.result(timeout=5)

            assert job_manager.get_job_info(ok_job_id)["status"] == JobStatus.COMPLETED.value
            assert job_manager.circuit_breaker.state == "closed"
            assert job_manager.circuit_breaker.consecutive_failures == 0
            assert job_manager.circuit_breaker._half_open_in_flight is False
