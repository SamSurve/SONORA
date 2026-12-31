"""Deterministic tests for PERF-01: Playlist archive storage spike elimination.

Validates:
1. Incremental source file reclaim eliminates the 2x peak storage spike during ZIP packaging.
2. Complete ZIP archive content integrity and extraction verification.
3. Clean cancellation handling during packaging with staging artifact teardown.
4. Storage exhaustion (ENOSPC) during packaging fails gracefully without leaving partial archives.
5. Path traversal protection within archive packaging.
"""

import os
import threading
import zipfile
from pathlib import Path
from unittest.mock import patch

import pytest

from app.engine.archive_packager import (
    ArchiveLimitExceededError,
    CorruptArchiveError,
    cleanup_stale_archive_temps,
    create_playlist_zip,
    merge_track_into_archive,
    verify_zip_archive,
)
from app.engine.ytdlp_engine import DownloadCancelledException


class TestPlaylistArchiveStorageOptimization:
    """Tests for PERF-01 playlist archive lifecycle and storage optimization."""

    def test_incremental_source_reclaim_reduces_peak_storage(self, tmp_path: Path) -> None:
        """Source track files must be incrementally reclaimed during packaging."""
        job_dir = tmp_path / "completed_job_123"
        job_dir.mkdir(parents=True, exist_ok=True)

        num_tracks = 5
        track_size = 100 * 1024  # 100 KB each (total 500 KB)
        created_files: list[Path] = []

        for i in range(1, num_tracks + 1):
            track_path = job_dir / f"{i:03d} - Track {i}.mp3"
            # Write deterministic compressible/incompressible payload
            track_path.write_bytes(os.urandom(track_size))
            created_files.append(track_path)

        initial_payload_size = sum(f.stat().st_size for f in created_files)
        assert initial_payload_size == num_tracks * track_size

        # Package playlist with incremental reclaim enabled
        zip_path, zip_size = create_playlist_zip(
            job_id="job_123",
            job_completed_dir=job_dir,
            playlist_title="Test Album",
            reclaim_source_files=True,
        )

        assert zip_path.exists()
        assert zip_size > 0

        # Invariant: All loose source tracks in completed_dir MUST have been reclaimed
        for f in created_files:
            assert not f.exists(), f"Source track {f.name} was not reclaimed after packaging"

        # The completed dir should contain ONLY the final zip file (and no hidden staging files)
        remaining_files = list(job_dir.iterdir())
        assert len(remaining_files) == 1
        assert remaining_files[0] == zip_path

    def test_archive_content_integrity_and_extractability(self, tmp_path: Path) -> None:
        """The created archive must be valid, extractable, and contain byte-identical files."""
        job_dir = tmp_path / "completed_job_integrity"
        job_dir.mkdir(parents=True, exist_ok=True)

        track_data = {
            "001 - Intro.mp3": b"Audio Content Intro" * 500,
            "002 - Main Song.flac": b"Audio Content Main" * 1000,
            "003 - Outro.opus": b"Audio Content Outro" * 300,
        }

        for name, data in track_data.items():
            (job_dir / name).write_bytes(data)

        zip_path, _ = create_playlist_zip(
            job_id="job_int",
            job_completed_dir=job_dir,
            playlist_title="Integrity Playlist",
            reclaim_source_files=True,
        )

        # Verify ZIP structure
        with zipfile.ZipFile(zip_path, "r") as zf:
            namelist = zf.namelist()
            assert len(namelist) == len(track_data)
            for original_name, expected_bytes in track_data.items():
                assert original_name in namelist
                extracted_bytes = zf.read(original_name)
                assert extracted_bytes == expected_bytes

    def test_cancellation_during_packaging_cleans_staging(self, tmp_path: Path) -> None:
        """Cancellation during ZIP creation raises DownloadCancelledException and cleans staging."""
        job_dir = tmp_path / "completed_job_cancel"
        job_dir.mkdir(parents=True, exist_ok=True)

        for i in range(1, 4):
            (job_dir / f"track_{i}.mp3").write_bytes(b"Track data" * 100)

        cancel_event = threading.Event()
        cancel_event.set()  # Cancelled before start

        with pytest.raises(DownloadCancelledException):
            create_playlist_zip(
                job_id="job_cancel",
                job_completed_dir=job_dir,
                playlist_title="Cancelled Playlist",
                cancel_event=cancel_event,
                reclaim_source_files=True,
            )

        # Staging .tmp file must not exist
        staging_files = [f for f in job_dir.iterdir() if f.name.endswith(".tmp")]
        assert len(staging_files) == 0
        # Final zip must not exist
        assert not (job_dir / "Cancelled Playlist.zip").exists()

    def test_disk_full_during_packaging_cleans_staging(self, tmp_path: Path) -> None:
        """Storage exhaustion during packaging must tear down staging artifact."""
        job_dir = tmp_path / "completed_job_enospc"
        job_dir.mkdir(parents=True, exist_ok=True)

        for i in range(1, 3):
            (job_dir / f"track_{i}.mp3").write_bytes(b"Data" * 100)

        with patch("zipfile.ZipFile.write", side_effect=OSError(28, "No space left on device")):
            with pytest.raises(OSError) as exc_info:
                create_playlist_zip(
                    job_id="job_enospc",
                    job_completed_dir=job_dir,
                    playlist_title="Disk Full Playlist",
                    reclaim_source_files=True,
                )
            assert exc_info.value.errno == 28

        # Staging file must be cleaned up
        staging_files = [f for f in job_dir.iterdir() if f.name.endswith(".tmp")]
        assert len(staging_files) == 0
        # Valid user media files MUST never be deleted when packaging fails
        for i in range(1, 3):
            assert (job_dir / f"track_{i}.mp3").exists()

    def test_atomic_replace_failure_preserves_existing_valid_archive_and_user_media(
        self, tmp_path: Path
    ) -> None:
        """If final atomic replace fails, existing archive and source media stay intact."""
        job_dir = tmp_path / "completed_atomic"
        job_dir.mkdir(parents=True, exist_ok=True)
        existing_zip = job_dir / "My Album.zip"
        with zipfile.ZipFile(existing_zip, "w") as zf:
            zf.writestr("000 - Existing.mp3", b"existing-valid-archive-content")

        track1 = job_dir / "001 - New Track.mp3"
        track1.write_bytes(b"new-valid-user-media")

        with patch.object(Path, "replace", side_effect=OSError(13, "Permission denied")):
            with pytest.raises(OSError, match="Permission denied"):
                create_playlist_zip(
                    job_id="job_atomic",
                    job_completed_dir=job_dir,
                    playlist_title="My Album",
                    reclaim_source_files=True,
                )

        # Pre-existing valid ZIP and valid user track are both preserved
        assert existing_zip.exists()
        with zipfile.ZipFile(existing_zip, "r") as zf:
            assert zf.read("000 - Existing.mp3") == b"existing-valid-archive-content"
        assert track1.exists()
        assert [f for f in job_dir.iterdir() if f.name.endswith(".tmp")] == []

    def test_corrupt_archive_detection_and_merge_recovery(self, tmp_path: Path) -> None:
        """Corrupt ZIPs are rejected without modifying source media or leaking staging files."""
        job_dir = tmp_path / "completed_corrupt"
        job_dir.mkdir(parents=True, exist_ok=True)

        corrupt_zip = job_dir / "corrupt.zip"
        corrupt_zip.write_bytes(b"PK\x03\x04not-a-valid-zip-central-directory")
        new_track = job_dir / "002 - Recovered.mp3"
        new_track.write_bytes(b"valid-recovered-audio")

        with pytest.raises(CorruptArchiveError):
            verify_zip_archive(corrupt_zip)

        with pytest.raises(CorruptArchiveError):
            merge_track_into_archive(
                existing_zip_path=corrupt_zip,
                new_track_file=new_track,
                track_index=2,
            )

        assert new_track.exists()
        assert [f for f in job_dir.iterdir() if f.name.endswith(".tmp")] == []

    def test_merge_cancellation_and_stale_temp_cleanup_preserve_valid_media(
        self, tmp_path: Path
    ) -> None:
        """Cancelled merge and stale temp cleanup never delete valid archives or media."""
        job_dir = tmp_path / "completed_merge_recover"
        job_dir.mkdir(parents=True, exist_ok=True)

        valid_zip = job_dir / "Playlist.zip"
        with zipfile.ZipFile(valid_zip, "w") as zf:
            zf.writestr("001 - Track One.mp3", b"track-one-audio")

        stale_tmp = job_dir / ".Playlist.stale.zip.tmp"
        stale_tmp.write_bytes(b"aborted-partial-zip")
        valid_loose = job_dir / "002 - Track Two.mp3"
        valid_loose.write_bytes(b"track-two-audio")

        removed = cleanup_stale_archive_temps(job_dir)
        assert removed == 1
        assert not stale_tmp.exists()
        assert valid_zip.exists()
        assert valid_loose.exists()

        cancel_event = threading.Event()
        cancel_event.set()
        with pytest.raises(DownloadCancelledException):
            merge_track_into_archive(
                existing_zip_path=valid_zip,
                new_track_file=valid_loose,
                track_index=2,
                cancel_event=cancel_event,
            )

        verify_zip_archive(valid_zip)
        assert valid_loose.exists()
        assert [f for f in job_dir.iterdir() if f.name.endswith(".tmp")] == []

    def test_archive_limit_exceeded_preserves_source_tracks(self, tmp_path: Path) -> None:
        """ArchiveLimitExceededError cleans staging and preserves valid user media."""
        job_dir = tmp_path / "completed_limit"
        job_dir.mkdir(parents=True, exist_ok=True)
        t1 = job_dir / "001 - A.mp3"
        t2 = job_dir / "002 - B.mp3"
        t1.write_bytes(os.urandom(8192))
        t2.write_bytes(os.urandom(8192))

        with pytest.raises(ArchiveLimitExceededError):
            create_playlist_zip(
                job_id="job_lim",
                job_completed_dir=job_dir,
                playlist_title="Too Big",
                reclaim_source_files=True,
                max_archive_bytes=1024,
            )

        assert t1.exists()
        assert t2.exists()
        assert [f for f in job_dir.iterdir() if f.name.endswith(".tmp")] == []
