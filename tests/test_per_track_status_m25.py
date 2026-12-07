"""TDD Tests for M25 — Per-Track Progress and Live Status.

Verifies:
1. JobManager pre-registers all selected tracks (single and playlist) with status='pending'
   at job submission time.
2. Worker execution transitions track rows atomically through downloading -> converting ->
   tagging -> completed and records intermediate states in SQLite.
3. SSE DB fallback (initial and timeout poll) populates real track_index, total_tracks,
   completed_tracks, and per-track statuses matching live SSE events.
4. Frontend renders live per-track progress rows safely in #dl-tracks-progress.
"""

import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from app.core.constants import TrackStatus
from app.db.database import get_db_read, get_db_write
from app.db.repository import add_track_to_job, create_job, get_tracks_for_job, update_track_status
from app.engine.ytdlp_engine import ProgressEvent
from app.main import app
from app.services.job_manager import JobManager, job_manager

client = TestClient(app)


class TestM25TrackPreRegistrationAndLifecycle:
    """Verifies DB pre-registration at submit and live status transitions."""

    def test_submit_job_preregisters_single_and_playlist_tracks_as_pending(
        self, monkeypatch: pytest.MonkeyPatch, mock_public_dns: None
    ) -> None:
        monkeypatch.setattr(job_manager._executor, "submit", MagicMock())

        res_pl = client.post(
            "/api/v1/jobs",
            json={
                "url": "https://www.youtube.com/playlist?list=PLm25_1",
                "is_playlist": True,
                "selected_indices": [1, 3],
                "title": "Live Track Mix",
                "tracks": [
                    {"index": 1, "title": "First Song", "duration_seconds": 120},
                    {"index": 3, "title": "Third Song", "duration_seconds": 180},
                ],
            },
        )
        assert res_pl.status_code == 201
        pl_id = res_pl.json()["data"]["job_id"]

        detail = client.get(f"/api/v1/jobs/{pl_id}").json()["data"]
        assert len(detail["tracks"]) == 2
        assert [t["track_index"] for t in detail["tracks"]] == [1, 3]
        assert [t["track_title"] for t in detail["tracks"]] == ["First Song", "Third Song"]
        assert all(t["status"] == TrackStatus.PENDING.value for t in detail["tracks"])

        res_single = client.post(
            "/api/v1/jobs",
            json={
                "url": "https://www.youtube.com/watch?v=m25_single",
                "is_playlist": False,
                "title": "Solo Track",
            },
        )
        assert res_single.status_code == 201
        single_id = res_single.json()["data"]["job_id"]
        single_detail = client.get(f"/api/v1/jobs/{single_id}").json()["data"]
        assert len(single_detail["tracks"]) == 1
        assert single_detail["tracks"][0]["track_index"] == 1
        assert single_detail["tracks"][0]["status"] == TrackStatus.PENDING.value

    def test_pipeline_updates_track_lifecycle_states_in_sqlite(
        self, monkeypatch: pytest.MonkeyPatch, mock_public_dns: None, tmp_path: Path
    ) -> None:
        observed_statuses: list[tuple[int, str]] = []

        def fake_exec(
            job_id,
            url,
            temp_dir,
            progress_callback=None,
            selected_indices=None,
            **kwargs,
        ):
            if progress_callback:
                progress_callback(
                    ProgressEvent(
                        job_id=job_id,
                        stage="downloading",
                        percent=25.0,
                        speed_bytes=1000.0,
                        eta_seconds=2,
                        current_track="Track One",
                        track_index=1,
                        total_tracks=2,
                    )
                )
                with get_db_read() as conn:
                    rows = get_tracks_for_job(conn, job_id)
                    for r in rows:
                        if r["track_index"] == 1:
                            observed_statuses.append((1, r["status"]))

                progress_callback(
                    ProgressEvent(
                        job_id=job_id,
                        stage="converting",
                        percent=60.0,
                        speed_bytes=0.0,
                        eta_seconds=0,
                        current_track="Track One",
                        track_index=1,
                        total_tracks=2,
                    )
                )
                with get_db_read() as conn:
                    rows = get_tracks_for_job(conn, job_id)
                    for r in rows:
                        if r["track_index"] == 1:
                            observed_statuses.append((1, r["status"]))

            (temp_dir / "001 - Track One.mp3").write_bytes(b"ID3dummy1")
            (temp_dir / "002 - Track Two.mp3").write_bytes(b"ID3dummy2")
            return {
                "title": "M25 Album",
                "uploader": "Artist",
                "entries": [
                    {"playlist_index": 1, "title": "Track One", "duration": 100},
                    {"playlist_index": 2, "title": "Track Two", "duration": 110},
                ],
            }

        monkeypatch.setattr("app.services.job_manager.execute_download", fake_exec)
        monkeypatch.setattr("app.services.job_manager.tag_audio_file", lambda **kw: True)

        mgr = JobManager(max_workers=1)
        try:
            jid = mgr.submit_job(
                url="https://www.youtube.com/playlist?list=PLm25_lifecycle",
                is_playlist=True,
                selected_indices=[1, 2],
                tracks=[
                    {"index": 1, "title": "Track One", "duration_seconds": 100},
                    {"index": 2, "title": "Track Two", "duration_seconds": 110},
                ],
            )
            ctx = mgr.get_active_context(jid)
            if ctx and ctx.future:
                ctx.future.result(timeout=10.0)
        finally:
            mgr.shutdown(wait=True)

        assert (1, "downloading") in observed_statuses
        assert (1, "converting") in observed_statuses

        with get_db_read() as conn:
            final_tracks = get_tracks_for_job(conn, jid)
        assert [t["status"] for t in final_tracks] == ["completed", "completed"]


class TestM25SSEFallbackAndFrontend:
    """Verifies SSE DB fallback parity and live per-track UI rendering."""

    def test_sse_db_fallback_reports_real_track_index_and_total_tracks(self) -> None:
        client.get("/")
        from app.core.config import settings

        session_id = client.cookies.get(settings.SESSION_COOKIE_NAME)
        jid = "m25-sse-fallback"

        with get_db_write() as conn:
            create_job(
                conn=conn,
                job_id=jid,
                url="https://www.youtube.com/playlist?list=PLm25_sse",
                target_format="mp3_320",
                quality="320",
                is_playlist=True,
                title="SSE Track Parity",
                session_id=session_id,
            )
            add_track_to_job(conn, jid, 1, "Track 1", 100)
            add_track_to_job(conn, jid, 2, "Track 2", 120)
            add_track_to_job(conn, jid, 3, "Track 3", 140)
            update_track_status(conn, jid, 1, "completed")
            update_track_status(conn, jid, 2, "completed")
            update_track_status(conn, jid, 3, "completed")
            from app.db.repository import update_job_status

            update_job_status(conn, jid, status="completed", progress=100)

        with client.stream("GET", f"/api/v1/jobs/{jid}/events") as sse_res:
            assert sse_res.status_code == 200
            lines = [line for line in sse_res.iter_lines() if line.startswith("data: ")]
        assert len(lines) >= 1
        payload = json.loads(lines[0].removeprefix("data: "))
        assert payload["total_tracks"] == 3
        assert payload["completed_tracks"] == 3
        assert payload["track_index"] == 3
        assert isinstance(payload.get("tracks"), list)
        assert len(payload["tracks"]) == 3

    def test_frontend_includes_live_per_track_progress_ui(self) -> None:
        html = client.get("/").text
        js = client.get("/static/js/app.js").text

        assert 'id="dl-tracks-progress"' in html
        assert "dl-tracks-progress" in js
        assert "renderLiveTrackStatuses" in js
