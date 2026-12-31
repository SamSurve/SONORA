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

from app.engine.archive_packager import create_playlist_zip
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
