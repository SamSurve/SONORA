"""TDD Tests for M26 — Playlist Failure Recording and Track Retry.

Verifies:
1. Partial-failure playlist execution matches surviving tracks by canonical track_index
   (never positional selected_indices[idx - 1]), so track 3 is never mislabeled as track 2
   and receives its exact track_overrides[3] metadata and 003 filename prefix.
2. Failed playlist tracks are recorded in SQLite tracks table with status='failed' and
   non-empty error_message, while surviving tracks are packaged in the completed ZIP.
3. POST /api/v1/jobs/{job_id}/tracks/{track_index}/retry retries ONLY the failed track
   without re-downloading completed ones, merges it into the completed archive, marks the
   track completed, and enforces session isolation + non-failed track guards.
4. Frontend Details modal renders failed track errors and Retry Track button.
"""

import threading
import time
import zipfile

import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.db.database import get_db_read, get_db_write
from app.db.repository import (
    add_track_to_job,
    create_job,
    get_job,
    get_tracks_for_job,
    update_job_status,
    update_track_status,
)
from app.engine.ytdlp_engine import DownloadCancelledException
from app.main import app
from app.services.job_manager import JobConflictException, JobManager

client = TestClient(app)


def _wait_job_terminal(job_id: str, timeout: float = 15.0) -> dict[str, object]:
    deadline = time.time() + timeout
    while time.time() < deadline:
        res = client.get(f"/api/v1/jobs/{job_id}")
        assert res.status_code == 200
        data = res.json()["data"]
        if data["status"] in ("completed", "failed", "cancelled"):
            return data
        time.sleep(0.05)
    raise AssertionError(f"Job '{job_id}' did not reach terminal state within {timeout}s")


class TestM26CanonicalMatchingAndPartialFailure:
    """Verifies canonical track matching and failed track DB recording."""

    def test_partial_failure_playlist_preserves_canonical_indices_and_records_failed_track(
        self, monkeypatch: pytest.MonkeyPatch, mock_public_dns: None
    ) -> None:
        tagged_calls: list[dict[str, object]] = []

        def fake_tag(**kwargs: object) -> bool:
            tagged_calls.append(kwargs)
            return True

        def fake_exec(job_id, url, temp_dir, selected_indices=None, **kwargs):
            # Simulate track 2 failing under ignoreerrors=True while tracks 1 & 3 succeed
            (temp_dir / "001 - First Song.mp3").write_bytes(b"ID3track1")
            (temp_dir / "003 - Third Song.mp3").write_bytes(b"ID3track3")
            return {
                "title": "Partial Mix",
                "uploader": "Mixer",
                "entries": [
                    {"playlist_index": 1, "title": "First Song", "duration": 100},
                    None,
                    {"playlist_index": 3, "title": "Third Song", "duration": 200},
                ],
            }

        monkeypatch.setattr("app.services.job_manager.execute_download", fake_exec)
        monkeypatch.setattr("app.services.job_manager.tag_audio_file", fake_tag)

        mgr = JobManager(max_workers=1)
        try:
            jid = mgr.submit_job(
                url="https://www.youtube.com/playlist?list=PLm26_partial",
                is_playlist=True,
                selected_indices=[1, 2, 3],
                tracks=[
                    {"index": 1, "title": "First Song", "duration_seconds": 100},
                    {"index": 2, "title": "Broken Second", "duration_seconds": 150},
                    {"index": 3, "title": "Third Song", "duration_seconds": 200},
                ],
                track_overrides={
                    2: {"title": "Override Two"},
                    3: {"title": "Override Three"},
                },
            )
            ctx = mgr.get_active_context(jid)
            if ctx and ctx.future:
                ctx.future.result(timeout=10.0)
        finally:
            mgr.shutdown(wait=True)

        # Surviving track 3 must receive track_number=3 and Override Three (NOT track 2!)
        by_num = {call["track_number"]: call for call in tagged_calls}
        assert set(by_num.keys()) == {1, 3}
        assert by_num[3]["title"] == "Override Three"

        with get_db_read() as conn:
            tracks = {t["track_index"]: t for t in get_tracks_for_job(conn, jid)}
        assert tracks[1]["status"] == "completed"
        assert tracks[2]["status"] == "failed"
        assert tracks[2]["error_message"]
        assert tracks[3]["status"] == "completed"

        # Verify ZIP contains 001 and 003 (never 002)
        completed_dir = settings.COMPLETED_DIR / jid
        zips = list(completed_dir.glob("*.zip"))
        assert len(zips) == 1
        with zipfile.ZipFile(zips[0], "r") as zf:
            names = sorted(zf.namelist())
        assert any(n.startswith("001 - ") for n in names)
        assert any(n.startswith("003 - ") for n in names)
        assert not any(n.startswith("002 - ") for n in names)


class TestM26IndividualTrackRetry:
    """Verifies POST /api/v1/jobs/{job_id}/tracks/{track_index}/retry recovery."""

    def test_retry_single_failed_track_recovers_into_zip_without_redownloading_completed(
        self, monkeypatch: pytest.MonkeyPatch, mock_public_dns: None
    ) -> None:
        exec_calls: list[list[int] | None] = []

        def fake_exec(job_id, url, temp_dir, selected_indices=None, **kwargs):
            exec_calls.append(selected_indices)
            if selected_indices == [1, 2]:
                # Initial run: track 1 succeeds, track 2 fails
                (temp_dir / "001 - Track One.mp3").write_bytes(b"ID3one")
                return {
                    "title": "Retryable Album",
                    "uploader": "Artist",
                    "entries": [
                        {"playlist_index": 1, "title": "Track One", "duration": 100},
                        None,
                    ],
                }
            # Track retry run: ONLY track 2 is requested
            assert selected_indices == [2]
            (temp_dir / "002 - Track Two Recovered.mp3").write_bytes(b"ID3two")
            return {
                "title": "Retryable Album",
                "uploader": "Artist",
                "entries": [
                    {"playlist_index": 2, "title": "Track Two Recovered", "duration": 120}
                ],
            }

        monkeypatch.setattr("app.services.job_manager.execute_download", fake_exec)
        monkeypatch.setattr("app.services.job_manager.tag_audio_file", lambda **kw: True)

        res = client.post(
            "/api/v1/jobs",
            json={
                "url": "https://www.youtube.com/playlist?list=PLm26_retry",
                "is_playlist": True,
                "selected_indices": [1, 2],
                "title": "Retryable Album",
                "tracks": [
                    {"index": 1, "title": "Track One", "duration_seconds": 100},
                    {"index": 2, "title": "Track Two", "duration_seconds": 120},
                ],
            },
        )
        assert res.status_code == 201
        job_id = res.json()["data"]["job_id"]
        initial_done = _wait_job_terminal(job_id)
        assert initial_done["status"] == "completed"
        assert initial_done["failed_tracks"] == 1
        assert initial_done["succeeded_tracks"] == 1

        # Retrying already-completed track 1 must be rejected with 400
        res_bad = client.post(f"/api/v1/jobs/{job_id}/tracks/1/retry")
        assert res_bad.status_code == 400

        # Cross-session retry must be rejected with 404
        other = TestClient(app)
        assert other.post(f"/api/v1/jobs/{job_id}/tracks/2/retry").status_code == 404

        # Retry failed track 2
        res_retry = client.post(f"/api/v1/jobs/{job_id}/tracks/2/retry")
        assert res_retry.status_code == 200, res_retry.text
        recovered = _wait_job_terminal(job_id)
        assert recovered["status"] == "completed"
        assert recovered["failed_tracks"] == 0
        assert recovered["succeeded_tracks"] == 2

        # Verify ONLY [1, 2] and [2] were ever executed (track 1 was NOT re-downloaded!)
        assert exec_calls == [[1, 2], [2]]

        # Verify downloaded ZIP now contains both 001 and 002
        dl = client.get(f"/api/v1/downloads/{job_id}/file")
        assert dl.status_code == 200
        tmp_zip = settings.TEMP_DIR / "verify_recovered.zip"
        tmp_zip.write_bytes(dl.content)
        with zipfile.ZipFile(tmp_zip, "r") as zf:
            names = sorted(zf.namelist())
        assert any(n.startswith("001 - ") for n in names)
        assert any(n.startswith("002 - ") for n in names)

    def test_frontend_modal_wires_per_track_retry_button(self) -> None:
        js = client.get("/static/js/app.js").text
        assert "/tracks/" in js
        assert "Retry Track" in js


class TestTrackRetryCancellationAndRaceSafety:
    """Regression tests for race-safe retry, cancellation, rollback, and retry counters."""

    def test_cancelled_single_track_retry_preserves_cancelled_and_rolls_back_counter(
        self, monkeypatch: pytest.MonkeyPatch, mock_public_dns: None
    ) -> None:
        started = threading.Event()
        release = threading.Event()

        def fake_exec(job_id, url, temp_dir, selected_indices=None, cancel_event=None, **kwargs):
            if selected_indices == [1, 2]:
                (temp_dir / "001 - Track One.mp3").write_bytes(b"ID3one")
                return {
                    "title": "Cancel Test Album",
                    "uploader": "Artist",
                    "entries": [
                        {"playlist_index": 1, "title": "Track One", "duration": 100},
                        None,
                    ],
                }
            started.set()
            release.wait(timeout=5)
            if cancel_event is not None and cancel_event.is_set():
                raise DownloadCancelledException("Cancelled during retry")
            raise AssertionError("Expected cancellation during retry")

        monkeypatch.setattr("app.services.job_manager.execute_download", fake_exec)
        monkeypatch.setattr("app.services.job_manager.tag_audio_file", lambda **kw: True)

        res = client.post(
            "/api/v1/jobs",
            json={
                "url": "https://www.youtube.com/playlist?list=PL_cancel_retry",
                "is_playlist": True,
                "selected_indices": [1, 2],
                "title": "Cancel Test Album",
                "tracks": [
                    {"index": 1, "title": "Track One", "duration_seconds": 100},
                    {"index": 2, "title": "Track Two", "duration_seconds": 120},
                ],
            },
        )
        assert res.status_code == 201
        job_id = res.json()["data"]["job_id"]
        initial = _wait_job_terminal(job_id)
        assert initial["status"] == "completed"
        assert initial["failed_tracks"] == 1

        from app.api.v1.endpoints import get_job_manager

        mgr = get_job_manager()
        failures_before = mgr.circuit_breaker.consecutive_failures

        retry_res = client.post(f"/api/v1/jobs/{job_id}/tracks/2/retry")
        assert retry_res.status_code == 200
        assert started.wait(timeout=5)

        cancel_res = client.post(f"/api/v1/jobs/{job_id}/cancel")
        assert cancel_res.status_code == 200
        release.set()

        terminal = _wait_job_terminal(job_id)
        assert terminal["status"] == "cancelled"
        assert mgr.circuit_breaker.consecutive_failures == failures_before

        with get_db_read() as conn:
            job_row = get_job(conn, job_id)
            assert job_row is not None
            assert job_row["status"] == "cancelled"
            assert job_row["file_path"] and zipfile.is_zipfile(job_row["file_path"])
            tracks = {t["track_index"]: t for t in get_tracks_for_job(conn, job_id)}
            assert tracks[1]["status"] == "completed"
            assert tracks[2]["status"] == "failed"
            assert tracks[2]["retry_count"] == 0

    def test_retry_failed_track_rolls_back_db_on_executor_submit_failure(
        self, monkeypatch: pytest.MonkeyPatch, mock_public_dns: None
    ) -> None:
        mgr = JobManager(max_workers=1)
        try:
            job_id = "submit_fail_retry_job"
            with get_db_write() as conn:
                create_job(
                    conn,
                    job_id,
                    "https://music.youtube.com/playlist?list=PL_SUBMIT_FAIL",
                    "mp3_320",
                    "320",
                    is_playlist=True,
                    session_id="sess-rollback",
                )
                update_job_status(
                    conn,
                    job_id,
                    status="completed",
                    progress=100,
                    error_message="1 succeeded, 1 failed (retry failed tracks individually).",
                )
                add_track_to_job(conn, job_id, 1, "Track 1")
                add_track_to_job(conn, job_id, 2, "Track 2")
                update_track_status(conn, job_id, 1, "completed")
                update_track_status(
                    conn, job_id, 2, "failed", error_message="Original HTTP 503", retry_count=1
                )

            def _boom(*_args, **_kwargs):
                raise RuntimeError("Executor shut down")

            monkeypatch.setattr(mgr._executor, "submit", _boom)

            with pytest.raises(RuntimeError, match="Executor shut down"):
                mgr.retry_failed_track(job_id, 2, session_id="sess-rollback")

            assert mgr.is_job_active(job_id) is False
            with get_db_read() as conn:
                job_row = get_job(conn, job_id)
                assert job_row is not None
                assert job_row["status"] == "completed"
                assert "1 succeeded" in (job_row["error_message"] or "")
                tracks = {t["track_index"]: t for t in get_tracks_for_job(conn, job_id)}
                assert tracks[2]["status"] == "failed"
                assert tracks[2]["error_message"] == "Original HTTP 503"
                assert tracks[2]["retry_count"] == 1
        finally:
            mgr.shutdown(wait=True)

    def test_concurrent_track_retry_is_rejected_and_counter_increments(
        self, monkeypatch: pytest.MonkeyPatch, mock_public_dns: None
    ) -> None:
        mgr = JobManager(max_workers=2)
        entered = threading.Event()
        unblock = threading.Event()
        try:
            job_id = "concurrent_retry_job"
            with get_db_write() as conn:
                create_job(
                    conn,
                    job_id,
                    "https://music.youtube.com/playlist?list=PL_CONC",
                    "mp3_320",
                    "320",
                    is_playlist=True,
                    session_id="sess-conc",
                )
                update_job_status(conn, job_id, status="completed", progress=100)
                add_track_to_job(conn, job_id, 1, "Track 1")
                update_track_status(conn, job_id, 1, "failed", error_message="Transient err")

            def _slow_exec(*_args, **_kwargs):
                entered.set()
                unblock.wait(timeout=5)
                raise RuntimeError("Upstream fail again")

            monkeypatch.setattr("app.services.job_manager.execute_download", _slow_exec)

            first = mgr.retry_failed_track(job_id, 1, session_id="sess-conc")
            assert first["retry_count"] == 1
            assert entered.wait(timeout=5)

            with pytest.raises(JobConflictException):
                mgr.retry_failed_track(job_id, 1, session_id="sess-conc")

            unblock.set()
            ctx = mgr.get_active_context(job_id)
            if ctx and ctx.future:
                ctx.future.result(timeout=5)

            with get_db_read() as conn:
                tracks = get_tracks_for_job(conn, job_id)
                assert tracks[0]["status"] == "failed"
                assert tracks[0]["retry_count"] == 1
        finally:
            unblock.set()
            mgr.shutdown(wait=True)

    def test_parent_job_cancellation_marks_unfinished_child_tracks_failed(
        self, monkeypatch: pytest.MonkeyPatch, mock_public_dns: None
    ) -> None:
        mgr = JobManager(max_workers=1)
        try:
            job_id = "cancel_parent_tracks_job"
            with get_db_write() as conn:
                create_job(
                    conn,
                    job_id,
                    "https://music.youtube.com/playlist?list=PL_CANCEL_CHILDREN",
                    "mp3_320",
                    "320",
                    is_playlist=True,
                    session_id="sess-c",
                )
                add_track_to_job(conn, job_id, 1, "Track 1")
                add_track_to_job(conn, job_id, 2, "Track 2")
                update_track_status(conn, job_id, 1, "completed")
                update_track_status(conn, job_id, 2, "downloading")

            assert mgr.cancel_job(job_id) is True
            # Cancelling a second time after terminal state returns False
            assert mgr.cancel_job(job_id) is False

            with get_db_read() as conn:
                job_row = get_job(conn, job_id)
                assert job_row is not None
                assert job_row["status"] == "cancelled"
                tracks = {t["track_index"]: t for t in get_tracks_for_job(conn, job_id)}
                assert tracks[1]["status"] == "completed"
                assert tracks[2]["status"] == "failed"
        finally:
            mgr.shutdown(wait=True)
