"""Tests for Smart Playlist Sync Engine (Commit #12)."""

from __future__ import annotations

import time
import zipfile
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.engine.ytdlp_engine import build_ydl_options
from app.main import app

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


def _make_entries(start: int, end: int) -> list[dict[str, object]]:
    return [
        {
            "id": f"trk_{i:03d}",
            "playlist_index": i,
            "title": f"Track {i:03d}",
            "uploader": "Artist Sync",
            "duration": 180 + (i % 30),
            "webpage_url": f"https://www.youtube.com/watch?v=trk_{i:03d}",
        }
        for i in range(start, end + 1)
    ]


class TestSmartPlaylistSyncEngine:
    """Verifies 100->105 sync diffing, failed/missing preservation, and conservative matching."""

    def test_100_to_105_track_sync_downloads_only_5_new_and_prevents_duplicates(
        self, monkeypatch: pytest.MonkeyPatch, mock_public_dns: None
    ) -> None:
        pl_url = "https://music.youtube.com/playlist?list=PL_SYNC_100_105"
        current_count = [100]
        exec_calls: list[list[int] | None] = []

        def fake_extract_media_info(
            url: str,
            is_playlist: bool = False,
            playlist_start: int | None = None,
            playlist_end: int | None = None,
        ) -> dict[str, object]:
            all_entries = _make_entries(1, current_count[0])
            s = (playlist_start or 1) - 1
            e = playlist_end or len(all_entries)
            return {
                "_type": "playlist",
                "id": "PL_SYNC_100_105",
                "title": "Mega Sync Playlist",
                "uploader": "Artist Sync",
                "playlist_count": current_count[0],
                "entries": all_entries[s:e],
            }

        def fake_exec(
            job_id: str,
            url: str,
            temp_dir: Path,
            selected_indices: list[int] | None = None,
            **kwargs: object,
        ) -> dict[str, object]:
            exec_calls.append(list(selected_indices) if selected_indices else None)
            entries = []
            for idx in selected_indices or []:
                (temp_dir / f"{idx:03d} - Track {idx:03d}.mp3").write_bytes(b"ID3sync")
                entries.append(
                    {
                        "id": f"trk_{idx:03d}",
                        "playlist_index": idx,
                        "title": f"Track {idx:03d}",
                        "duration": 180 + (idx % 30),
                        "webpage_url": f"https://www.youtube.com/watch?v=trk_{idx:03d}",
                    }
                )
            return {
                "id": "PL_SYNC_100_105",
                "title": "Mega Sync Playlist",
                "uploader": "Artist Sync",
                "entries": entries,
            }

        monkeypatch.setattr(
            "app.services.metadata_service.extract_media_info", fake_extract_media_info
        )
        monkeypatch.setattr("app.services.job_manager.execute_download", fake_exec)
        monkeypatch.setattr("app.services.job_manager.tag_audio_file", lambda **kw: True)

        # 1. First sync check -> unknown playlist, 100 new tracks
        sync_1 = client.post("/api/v1/playlists/sync", json={"url": pl_url})
        assert sync_1.status_code == 200
        d1 = sync_1.json()["data"]
        assert d1["known_playlist"] is False
        assert d1["summary"]["total_online_tracks"] == 100
        assert d1["summary"]["new_count"] == 100
        assert d1["summary"]["downloaded_count"] == 0

        # Download the initial 100 tracks
        dl_1 = client.post(
            "/api/v1/playlists/sync/download",
            json={"url": pl_url, "mode": "new_only"},
        )
        assert dl_1.status_code == 200
        dl_1_data = dl_1.json()["data"]
        assert dl_1_data["up_to_date"] is False
        assert dl_1_data["target_count"] == 100
        _wait_terminal(client, dl_1_data["job_id"])
        assert exec_calls == [list(range(1, 101))]

        # 2. Ten days later: playlist grows to 105 tracks
        current_count[0] = 105
        sync_2 = client.post("/api/v1/playlists/sync", json={"url": pl_url})
        assert sync_2.status_code == 200
        d2 = sync_2.json()["data"]
        assert d2["known_playlist"] is True
        assert d2["summary"]["total_online_tracks"] == 105
        assert d2["summary"]["downloaded_count"] == 100
        assert d2["summary"]["new_count"] == 5
        assert d2["summary"]["failed_count"] == 0
        assert [t["index"] for t in d2["new_tracks"]] == [101, 102, 103, 104, 105]

        # Session B checking the same URL must remain isolated (sees all 105 as new)
        other = TestClient(app)
        other_sync = other.post("/api/v1/playlists/sync", json={"url": pl_url})
        assert other_sync.status_code == 200
        assert other_sync.json()["data"]["known_playlist"] is False
        assert other_sync.json()["data"]["summary"]["new_count"] == 105

        # Verify build_ydl_options sets playlistend >= 105 when selected_indices=[101..105]
        ydl_opts = build_ydl_options(
            job_id="chk",
            temp_dir=settings.TEMP_DIR,
            is_playlist=True,
            selected_indices=[101, 102, 103, 104, 105],
        )
        assert ydl_opts["playlistend"] >= 105
        assert ydl_opts["playlist_items"] == "101,102,103,104,105"

        # 3. Download ONLY the 5 newly added tracks
        dl_2 = client.post(
            "/api/v1/playlists/sync/download",
            json={"url": pl_url, "mode": "new_only"},
        )
        assert dl_2.status_code == 200
        dl_2_data = dl_2.json()["data"]
        assert dl_2_data["up_to_date"] is False
        assert dl_2_data["target_count"] == 5
        _wait_terminal(client, dl_2_data["job_id"])
        assert exec_calls[-1] == [101, 102, 103, 104, 105]

        # 4. Repeated sync right after -> 0 new, up_to_date=True, no duplicate job created
        sync_3 = client.post("/api/v1/playlists/sync", json={"url": pl_url})
        assert sync_3.status_code == 200
        d3 = sync_3.json()["data"]
        assert d3["summary"]["downloaded_count"] == 105
        assert d3["summary"]["new_count"] == 0

        dl_3 = client.post(
            "/api/v1/playlists/sync/download",
            json={"url": pl_url, "mode": "new_only"},
        )
        assert dl_3.status_code == 200
        assert dl_3.json()["data"]["up_to_date"] is True
        assert dl_3.json()["data"]["job_id"] is None
        assert len(exec_calls) == 2

    def test_sync_tracks_failed_missing_online_and_preserves_local_files(
        self, monkeypatch: pytest.MonkeyPatch, mock_public_dns: None
    ) -> None:
        pl_url = "https://www.youtube.com/playlist?list=PL_MISSING_FAIL"
        phase = [1]

        def fake_extract(url, is_playlist=False, playlist_start=None, playlist_end=None):
            if phase[0] == 1:
                return {
                    "_type": "playlist",
                    "id": "PL_MISSING_FAIL",
                    "title": "Curated Set",
                    "uploader": "Host",
                    "playlist_count": 3,
                    "entries": [
                        {"id": "a1", "playlist_index": 1, "title": "Keep Me", "duration": 120},
                        {
                            "id": "a2",
                            "playlist_index": 2,
                            "title": "Removed Later",
                            "duration": 130,
                        },
                        {"id": "a3", "playlist_index": 3, "title": "Fail First", "duration": 140},
                    ],
                }
            # Phase 2: track a2 disappeared online, track a1 shifted to 1, a3 at 2, new a4 at 3
            return {
                "_type": "playlist",
                "id": "PL_MISSING_FAIL",
                "title": "Curated Set",
                "uploader": "Host",
                "playlist_count": 3,
                "entries": [
                    {"id": "a1", "playlist_index": 1, "title": "Keep Me", "duration": 120},
                    {"id": "a3", "playlist_index": 2, "title": "Fail First", "duration": 140},
                    {"id": "a4", "playlist_index": 3, "title": "Brand New", "duration": 150},
                ],
            }

        def fake_exec(job_id, url, temp_dir, selected_indices=None, **kwargs):
            # Initial run: a1 and a2 succeed, a3 fails
            (temp_dir / "001 - Keep Me.mp3").write_bytes(b"ID3a1")
            (temp_dir / "002 - Removed Later.mp3").write_bytes(b"ID3a2")
            return {
                "id": "PL_MISSING_FAIL",
                "title": "Curated Set",
                "uploader": "Host",
                "entries": [
                    {"id": "a1", "playlist_index": 1, "title": "Keep Me", "duration": 120},
                    {"id": "a2", "playlist_index": 2, "title": "Removed Later", "duration": 130},
                    None,
                ],
            }

        monkeypatch.setattr("app.services.metadata_service.extract_media_info", fake_extract)
        monkeypatch.setattr("app.services.job_manager.execute_download", fake_exec)
        monkeypatch.setattr("app.services.job_manager.tag_audio_file", lambda **kw: True)

        dl_1 = client.post(
            "/api/v1/playlists/sync/download",
            json={"url": pl_url, "mode": "full"},
        )
        assert dl_1.status_code == 200
        job_id = dl_1.json()["data"]["job_id"]
        done = _wait_terminal(client, job_id)
        assert done["status"] == "completed"

        job_detail = client.get(f"/api/v1/jobs/{job_id}").json()["data"]
        assert job_detail["file_available"] is True
        archive_files = list((settings.COMPLETED_DIR / job_id).glob("*.zip"))
        assert len(archive_files) == 1
        archive_path = archive_files[0]

        # Phase 2: track a2 disappears online
        phase[0] = 2
        sync_res = client.post("/api/v1/playlists/sync", json={"url": pl_url})
        assert sync_res.status_code == 200
        sync_data = sync_res.json()["data"]

        assert sync_data["summary"]["downloaded_count"] == 1
        assert sync_data["summary"]["failed_count"] == 1
        assert sync_data["summary"]["new_count"] == 1
        assert sync_data["summary"]["missing_online_count"] == 1
        assert sync_data["downloaded_tracks"][0]["id"] == "a1"
        assert sync_data["failed_tracks"][0]["id"] == "a3"
        assert sync_data["new_tracks"][0]["id"] == "a4"
        assert sync_data["missing_online_tracks"][0]["id"] == "a2"

        # Local ZIP containing a2 MUST be completely preserved on disk
        assert archive_path.exists()
        with zipfile.ZipFile(archive_path, "r") as zf:
            assert any("Removed Later" in name for name in zf.namelist())

    def test_conservative_fallback_matching_without_ids_and_distinct_id_guard(
        self, monkeypatch: pytest.MonkeyPatch, mock_public_dns: None
    ) -> None:
        """Without IDs, matches by normalized title+artist+duration; distinct IDs never collide."""
        pl_url = "https://soundcloud.com/curator/sets/no-id-set"

        def fake_exec(job_id, url, temp_dir, selected_indices=None, **kwargs):
            (temp_dir / "001 - Ambient Intro.mp3").write_bytes(b"ID3intro")
            (temp_dir / "002 - ID Track.mp3").write_bytes(b"ID3idtrack")
            return {
                "title": "No ID Set",
                "uploader": "Curator",
                "entries": [
                    {"playlist_index": 1, "title": "Ambient Intro", "duration": 180},
                    {
                        "id": "sc_111",
                        "playlist_index": 2,
                        "title": "Same Title Track",
                        "duration": 200,
                    },
                ],
            }

        monkeypatch.setattr("app.services.job_manager.execute_download", fake_exec)
        monkeypatch.setattr("app.services.job_manager.tag_audio_file", lambda **kw: True)

        sub = client.post(
            "/api/v1/jobs",
            json={
                "url": pl_url,
                "is_playlist": True,
                "selected_indices": [1, 2],
                "title": "No ID Set",
                "artist": "Curator",
                "tracks": [
                    {"index": 1, "title": "Ambient Intro", "duration_seconds": 180},
                    {
                        "index": 2,
                        "id": "sc_111",
                        "title": "Same Title Track",
                        "duration_seconds": 200,
                    },
                ],
            },
        )
        assert sub.status_code == 201
        _wait_terminal(client, sub.json()["data"]["job_id"])

        # Track 1 lacks ID & shifted index (now index 2) with 1s drift -> matched!
        # Track 2 has DIFFERENT platform ID sc_999 even with same title -> treated as NEW!
        sync_meta = {
            "_type": "playlist",
            "id": "/curator/sets/no-id-set",
            "title": "No ID Set",
            "uploader": "Curator",
            "playlist_count": 2,
            "entries": [
                {
                    "id": "sc_999",
                    "playlist_index": 1,
                    "title": "Same Title Track",
                    "artist": "Curator",
                    "duration": 200,
                },
                {
                    "playlist_index": 2,
                    "title": "  ambient   intro ",
                    "artist": "Curator",
                    "duration": 181,
                },
            ],
        }
        with patch("app.services.metadata_service.extract_media_info", return_value=sync_meta):
            sync_res = client.post("/api/v1/playlists/sync", json={"url": pl_url})
        assert sync_res.status_code == 200
        data = sync_res.json()["data"]
        assert data["summary"]["downloaded_count"] == 1
        assert data["summary"]["new_count"] == 1
        assert data["new_tracks"][0]["id"] == "sc_999"
        assert data["downloaded_tracks"][0]["index"] == 2
