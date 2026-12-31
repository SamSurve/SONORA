"""Tests for Startup Reconciliation and Zombie Job Recovery.

Verifies that jobs left in active non-terminal states across server restarts
are safely transitioned to FAILED status and their scratchpads purged.
"""

from pathlib import Path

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
from app.services.job_manager import JobManager


def test_reconcile_startup_zombie_jobs(tmp_path: Path, monkeypatch) -> None:
    """Verifies that non-terminal jobs left in SQLite are recovered on boot."""
    db_file = tmp_path / "test_zombie.db"
    monkeypatch.setattr(settings, "DB_PATH", db_file)
    monkeypatch.setattr(settings, "TEMP_DIR", tmp_path / "temp")
    monkeypatch.setattr(settings, "COMPLETED_DIR", tmp_path / "completed")

    # Create active non-terminal jobs in database
    with get_db_write(db_file) as conn:
        create_job(conn, "zombie_1", "https://music.youtube.com/watch?v=z1", "mp3", "320")
        update_job_status(conn, "zombie_1", "downloading", progress=45)

        create_job(conn, "zombie_2", "https://music.youtube.com/watch?v=z2", "mp3", "320")
        update_job_status(conn, "zombie_2", "converting", progress=90)

        create_job(conn, "completed_1", "https://music.youtube.com/watch?v=c1", "mp3", "320")
        update_job_status(conn, "completed_1", "completed", progress=100)

    # Create scratchpad directories for the zombie job
    z1_temp = settings.TEMP_DIR / "zombie_1"
    z1_temp.mkdir(parents=True, exist_ok=True)
    (z1_temp / "partial.opus").write_bytes(b"ephemeral_data")

    # Instantiate JobManager (triggers reconcile_startup_jobs)
    job_mgr = JobManager(max_workers=2)

    try:
        with get_db_read(db_file) as conn:
            z1_data = get_job(conn, "zombie_1")
            z2_data = get_job(conn, "zombie_2")
            c1_data = get_job(conn, "completed_1")

            assert z1_data["status"] == "failed"
            assert "interrupted by server restart" in z1_data["error_message"].lower()

            assert z2_data["status"] == "failed"
            assert "interrupted by server restart" in z2_data["error_message"].lower()

            # Completed jobs remain intact
            assert c1_data["status"] == "completed"

        # Scratchpad directory should be cleaned up
        assert not z1_temp.exists()
    finally:
        job_mgr.shutdown(wait=False)


def test_reconcile_startup_updates_unfinished_tracks_and_is_idempotent(
    tmp_path: Path, monkeypatch
) -> None:
    """Verifies unfinished tracks fail, terminal states stay intact, and runs are idempotent."""
    db_file = tmp_path / "test_tracks_recovery.db"
    monkeypatch.setattr(settings, "DB_PATH", db_file)
    monkeypatch.setattr(settings, "TEMP_DIR", tmp_path / "temp")
    monkeypatch.setattr(settings, "COMPLETED_DIR", tmp_path / "completed")

    completed_dir = settings.COMPLETED_DIR / "completed_job"
    completed_dir.mkdir(parents=True, exist_ok=True)
    completed_file = completed_dir / "track.mp3"
    completed_file.write_bytes(b"valid-audio-bytes")

    with get_db_write(db_file) as conn:
        # Interrupted playlist job with mixed track states
        create_job(
            conn,
            "playlist_zombie",
            "https://music.youtube.com/playlist?list=PL1",
            "mp3_320",
            "320",
            is_playlist=True,
        )
        update_job_status(conn, "playlist_zombie", "downloading", progress=50)
        add_track_to_job(conn, "playlist_zombie", 1, "Track 1")
        add_track_to_job(conn, "playlist_zombie", 2, "Track 2")
        add_track_to_job(conn, "playlist_zombie", 3, "Track 3")
        add_track_to_job(conn, "playlist_zombie", 4, "Track 4")
        update_track_status(conn, "playlist_zombie", 1, "completed")
        update_track_status(conn, "playlist_zombie", 2, "downloading")
        # Track 3 remains 'pending'
        update_track_status(conn, "playlist_zombie", 4, "failed", error_message="HTTP 403")

        # Already-cancelled job with a dangling 'converting' track
        create_job(conn, "cancelled_job", "https://music.youtube.com/watch?v=x1", "mp3_320", "320")
        update_job_status(
            conn, "cancelled_job", "cancelled", error_message="Job was cancelled by user."
        )
        add_track_to_job(conn, "cancelled_job", 1, "Cancelled Track")
        update_track_status(conn, "cancelled_job", 1, "converting")

        # Completed job whose file must never be deleted
        create_job(conn, "completed_job", "https://music.youtube.com/watch?v=c1", "mp3_320", "320")
        update_job_status(
            conn,
            "completed_job",
            "completed",
            progress=100,
            file_path=str(completed_file),
            file_size=completed_file.stat().st_size,
        )

    retry_temp = settings.TEMP_DIR / "playlist_zombie_retry_2"
    retry_temp.mkdir(parents=True, exist_ok=True)
    (retry_temp / "partial.part").write_bytes(b"partial")

    job_mgr = JobManager(max_workers=2)
    try:
        with get_db_read(db_file) as conn:
            pz = get_job(conn, "playlist_zombie")
            assert pz["status"] == "failed"

            pz_tracks = {t["track_index"]: t for t in get_tracks_for_job(conn, "playlist_zombie")}
            assert pz_tracks[1]["status"] == "completed"
            assert pz_tracks[2]["status"] == "failed"
            assert "interrupted" in (pz_tracks[2]["error_message"] or "").lower()
            assert pz_tracks[3]["status"] == "failed"
            assert "interrupted" in (pz_tracks[3]["error_message"] or "").lower()
            assert pz_tracks[4]["status"] == "failed"
            assert pz_tracks[4]["error_message"] == "HTTP 403"

            cj = get_job(conn, "cancelled_job")
            assert cj["status"] == "cancelled"
            assert cj["error_message"] == "Job was cancelled by user."
            cj_tracks = get_tracks_for_job(conn, "cancelled_job")
            assert cj_tracks[0]["status"] == "failed"

            comp = get_job(conn, "completed_job")
            assert comp["status"] == "completed"

        assert completed_file.exists()
        assert not retry_temp.exists()

        # Repeated reconciliation is safe and returns 0
        assert job_mgr.reconcile_startup_jobs() == 0
        assert completed_file.exists()
    finally:
        job_mgr.shutdown(wait=True)


def test_reconcile_startup_protects_completed_archive_during_interrupted_track_retry(
    tmp_path: Path, monkeypatch
) -> None:
    """Verifies an interrupted single-track retry preserves the existing completed archive."""
    db_file = tmp_path / "test_retry_recovery.db"
    monkeypatch.setattr(settings, "DB_PATH", db_file)
    monkeypatch.setattr(settings, "TEMP_DIR", tmp_path / "temp")
    monkeypatch.setattr(settings, "COMPLETED_DIR", tmp_path / "completed")

    job_id = "retry_zombie_pl"
    archive_dir = settings.COMPLETED_DIR / job_id
    archive_dir.mkdir(parents=True, exist_ok=True)
    archive_file = archive_dir / "My Playlist.zip"
    archive_file.write_bytes(b"PK\x03\x04valid-zip-content")

    retry_temp = settings.TEMP_DIR / f"{job_id}_retry_2"
    retry_temp.mkdir(parents=True, exist_ok=True)
    (retry_temp / "tmp.webm").write_bytes(b"partial")

    with get_db_write(db_file) as conn:
        create_job(
            conn,
            job_id,
            "https://music.youtube.com/playlist?list=PL_RETRY",
            "mp3_320",
            "320",
            is_playlist=True,
        )
        # Job had completed ZIP, then single-track retry set job + track 2 to 'downloading'
        update_job_status(
            conn,
            job_id,
            "downloading",
            progress=50,
            file_path=str(archive_file),
            file_size=archive_file.stat().st_size,
        )
        add_track_to_job(conn, job_id, 1, "Track 1")
        add_track_to_job(conn, job_id, 2, "Track 2")
        update_track_status(conn, job_id, 1, "completed")
        update_track_status(conn, job_id, 2, "downloading")

    job_mgr = JobManager(max_workers=2)
    try:
        with get_db_read(db_file) as conn:
            job_row = get_job(conn, job_id)
            assert job_row["status"] == "completed"
            assert job_row["file_path"] == str(archive_file)
            tracks = {t["track_index"]: t for t in get_tracks_for_job(conn, job_id)}
            assert tracks[1]["status"] == "completed"
            assert tracks[2]["status"] == "failed"

        assert archive_file.exists()
        assert not retry_temp.exists()
        assert job_mgr.reconcile_startup_jobs() == 0
    finally:
        job_mgr.shutdown(wait=True)
