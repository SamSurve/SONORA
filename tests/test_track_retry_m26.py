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

import time
import zipfile

import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.db.database import get_db_read
from app.db.repository import get_tracks_for_job
from app.main import app
from app.services.job_manager import JobManager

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
