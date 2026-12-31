"""Tests for Persistent Playlist and Track Download History (Commit #11)."""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.db.database import get_db_read
from app.db.repository import (
    build_stable_track_key,
    detect_playlist_source,
    get_playlist_history_by_source,
    get_playlist_track_history,
    init_db,
)
from app.main import app
from app.services.job_manager import JobManager

client = TestClient(app)


def _wait_terminal(c: TestClient, job_id: str, timeout: float = 15.0) -> dict[str, object]:
    deadline = time.time() + timeout
    while time.time() < deadline:
        res = c.get(f"/api/v1/jobs/{job_id}")
        assert res.status_code == 200
        data = res.json()["data"]
        if data["status"] in ("completed", "failed", "cancelled"):
            return data
        time.sleep(0.05)
    raise AssertionError(f"Job '{job_id}' did not reach terminal state")


class TestPlaylistHistorySchemaAndMigration:
    """Verifies safe SQLite migration, backfill, and stable identifier helpers."""

    def test_legacy_db_migrates_and_backfills_existing_playlist_downloads(
        self, tmp_path: Path
    ) -> None:
        legacy_db = tmp_path / "legacy_sonora.db"
        conn = sqlite3.connect(str(legacy_db))
        conn.row_factory = sqlite3.Row
        # Pre-playlist-history schema (no playlists/playlist_tracks, no tracks.source_track_id)
        conn.executescript(
            """
            CREATE TABLE jobs (
                id TEXT PRIMARY KEY,
                url TEXT NOT NULL,
                title TEXT,
                format TEXT NOT NULL,
                quality TEXT NOT NULL,
                profile TEXT NOT NULL DEFAULT 'standard',
                is_playlist INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'queued',
                progress INTEGER NOT NULL DEFAULT 0,
                speed REAL NOT NULL DEFAULT 0.0,
                eta INTEGER NOT NULL DEFAULT 0,
                file_path TEXT,
                file_size INTEGER,
                error_message TEXT,
                session_id TEXT,
                artist TEXT,
                album TEXT,
                duration_seconds INTEGER,
                media_type TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                completed_at TIMESTAMP,
                expires_at TIMESTAMP
            );
            CREATE TABLE tracks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                job_id TEXT NOT NULL,
                track_index INTEGER NOT NULL,
                track_title TEXT NOT NULL,
                duration INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'pending',
                error_message TEXT
            );
            """
        )
        conn.execute(
            """
            INSERT INTO jobs (
                id, url, title, format, quality, is_playlist, status, progress,
                file_path, session_id, artist, completed_at
            )
            VALUES (
                'legacy-pl-job-1',
                'https://music.youtube.com/playlist?list=PL_LEGACY_99',
                'Legacy Synth Mix',
                'mp3_320',
                '320',
                1,
                'completed',
                100,
                '/data/completed/legacy-pl-job-1/Legacy Synth Mix.zip',
                'legacy-sess-abc',
                'Retro Artist',
                '2026-12-01T10:00:00+00:00'
            )
            """
        )
        conn.execute(
            "INSERT INTO tracks (job_id, track_index, track_title, duration, status) "
            "VALUES ('legacy-pl-job-1', 1, 'Neon Dawn', 210, 'completed')"
        )
        conn.commit()

        # Running init_db twice must migrate and backfill idempotently without duplicating
        init_db(conn)
        init_db(conn)
        conn.commit()

        pl = get_playlist_history_by_source(conn, "legacy-sess-abc", "youtube", "PL_LEGACY_99")
        assert pl is not None
        assert pl["title"] == "Legacy Synth Mix"
        assert pl["archive_path"] == "/data/completed/legacy-pl-job-1/Legacy Synth Mix.zip"

        tracks = get_playlist_track_history(conn, pl["id"], session_id="legacy-sess-abc")
        assert len(tracks) == 1
        assert tracks[0]["title"] == "Neon Dawn"
        assert tracks[0]["status"] == "completed"
        assert tracks[0]["downloaded_at"] == "2026-12-01T10:00:00+00:00"
        conn.close()

    def test_detect_playlist_source_and_stable_track_keys(self) -> None:
        plat1, pid1, _ = detect_playlist_source("https://music.youtube.com/playlist?list=PL_SAME")
        plat2, pid2, _ = detect_playlist_source("https://www.youtube.com/playlist?list=PL_SAME")
        assert plat1 == plat2 == "youtube"
        assert pid1 == pid2 == "PL_SAME"

        key_id = build_stable_track_key("youtube", source_track_id="vidABC", title="Song")
        key_url = build_stable_track_key(
            "youtube",
            track_url="https://www.youtube.com/watch?v=vidABC&list=PL_SAME&index=4",
            title="Song",
        )
        key_meta = build_stable_track_key(
            "youtube", title="  My  Song ", artist="Artist A", duration_seconds=185
        )
        assert key_id == "id:youtube:vidABC"
        assert key_url == "url:youtube:v=vidABC"
        assert key_meta == "meta:my song|artist a|185"


class TestPlaylistHistoryPersistenceLifecycle:
    """Verifies playlist history persists across completions, restarts, and job expiration."""

    def test_playlist_history_survives_job_deletion_and_restart_and_isolates_sessions(
        self, monkeypatch: pytest.MonkeyPatch, mock_public_dns: None
    ) -> None:
        pl_url = "https://music.youtube.com/playlist?list=PL_PERSIST_1"

        def fake_exec(job_id, url, temp_dir, selected_indices=None, **kwargs):
            if selected_indices == [1, 2]:
                (temp_dir / "001 - First Song.mp3").write_bytes(b"ID3first")
                return {
                    "id": "PL_PERSIST_1",
                    "title": "Persistent Mix",
                    "uploader": "Curator",
                    "entries": [
                        {
                            "id": "yt_111",
                            "playlist_index": 1,
                            "title": "First Song",
                            "duration": 180,
                            "webpage_url": "https://www.youtube.com/watch?v=yt_111",
                        },
                        None,
                    ],
                }
            assert selected_indices == [2]
            (temp_dir / "002 - Second Song.mp3").write_bytes(b"ID3second")
            return {
                "id": "PL_PERSIST_1",
                "title": "Persistent Mix",
                "uploader": "Curator",
                "entries": [
                    {
                        "id": "yt_222",
                        "playlist_index": 2,
                        "title": "Second Song",
                        "duration": 200,
                        "webpage_url": "https://www.youtube.com/watch?v=yt_222",
                    }
                ],
            }

        monkeypatch.setattr("app.services.job_manager.execute_download", fake_exec)
        monkeypatch.setattr("app.services.job_manager.tag_audio_file", lambda **kw: True)

        res = client.post(
            "/api/v1/jobs",
            json={
                "url": pl_url,
                "is_playlist": True,
                "selected_indices": [1, 2],
                "title": "Persistent Mix",
                "tracks": [
                    {
                        "index": 1,
                        "id": "yt_111",
                        "title": "First Song",
                        "duration_seconds": 180,
                        "url": "https://www.youtube.com/watch?v=yt_111",
                    },
                    {
                        "index": 2,
                        "id": "yt_222",
                        "title": "Second Song",
                        "duration_seconds": 200,
                        "url": "https://www.youtube.com/watch?v=yt_222",
                    },
                ],
            },
        )
        assert res.status_code == 201
        job_id = res.json()["data"]["job_id"]
        done = _wait_terminal(client, job_id)
        assert done["status"] == "completed"

        # Check persisted playlist history after partial completion
        pl_list = client.get("/api/v1/playlists").json()["data"]["items"]
        assert len(pl_list) == 1
        playlist_id = pl_list[0]["id"]
        assert pl_list[0]["source_playlist_id"] == "PL_PERSIST_1"
        assert pl_list[0]["downloaded_count"] == 1
        assert pl_list[0]["failed_count"] == 1
        assert "archive_path" not in pl_list[0]

        # Cross-session access must be rejected with 404
        other_client = TestClient(app)
        assert other_client.get("/api/v1/playlists").json()["data"]["items"] == []
        assert other_client.get(f"/api/v1/playlists/{playlist_id}").status_code == 404

        # Retry track 2 -> history updates track 2 to completed
        assert client.post(f"/api/v1/jobs/{job_id}/tracks/2/retry").status_code == 200
        _wait_terminal(client, job_id)

        detail = client.get(f"/api/v1/playlists/{playlist_id}").json()["data"]
        assert len(detail["tracks"]) == 2
        assert [t["status"] for t in detail["tracks"]] == ["completed", "completed"]
        assert [t["source_track_id"] for t in detail["tracks"]] == ["yt_111", "yt_222"]
        assert all(t["has_local_file"] is True for t in detail["tracks"])

        # Delete the ephemeral download job AND simulate server restart (reconcile_startup_jobs)
        assert client.delete(f"/api/v1/jobs/{job_id}").status_code == 200
        assert client.get(f"/api/v1/jobs/{job_id}").status_code == 404

        restarted_mgr = JobManager(max_workers=1)
        try:
            # Playlist history survives job deletion and server restart
            session_id = client.cookies.get(settings.SESSION_COOKIE_NAME)
            assert session_id
            with get_db_read() as conn:
                persisted = get_playlist_history_by_source(
                    conn, session_id, "youtube", "PL_PERSIST_1"
                )
                assert persisted is not None
                persisted_tracks = get_playlist_track_history(
                    conn, persisted["id"], session_id=session_id
                )
                assert [t["source_track_id"] for t in persisted_tracks] == ["yt_111", "yt_222"]
                assert all(t["status"] == "completed" for t in persisted_tracks)
        finally:
            restarted_mgr.shutdown(wait=True)

        # Also verify API still serves the persisted playlist after job deletion
        after_del = client.get(f"/api/v1/playlists/{playlist_id}")
        assert after_del.status_code == 200
        assert len(after_del.json()["data"]["tracks"]) == 2
        assert all(t["has_local_file"] is False for t in after_del.json()["data"]["tracks"])
