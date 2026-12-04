"""Auralis Playlist ZIP Packaging Utility.

Packages completed playlist tracks into a single compressed ZIP archive with
path traversal protection and incremental disk space reclaim (PERF-01).
"""

import logging
import threading
import zipfile
from pathlib import Path

from app.core.config import settings
from app.core.constants import MEDIA_EXTENSIONS
from app.engine.sanitizer import sanitize_filename
from app.engine.ytdlp_engine import DownloadCancelledException

logger = logging.getLogger(__name__)

AUDIO_EXTENSIONS = MEDIA_EXTENSIONS


class ArchiveLimitExceededError(ValueError):
    """Raised when archive entry count or archive byte size exceeds configured limits."""


def _unique_arcname(raw_name: str, seen_names: set[str]) -> str:
    """Sanitizes an archive entry filename and deduplicates collisions."""
    p = Path(raw_name)
    stem = sanitize_filename(p.stem)
    suffix = p.suffix.lower()
    candidate = f"{stem}{suffix}"
    counter = 1
    while candidate.lower() in seen_names:
        candidate = f"{stem}_{counter}{suffix}"
        counter += 1
    seen_names.add(candidate.lower())
    return candidate


def create_playlist_zip(
    job_id: str,
    job_completed_dir: Path,
    playlist_title: str | None = None,
    cancel_event: threading.Event | None = None,
    reclaim_source_files: bool = True,
    max_archive_bytes: int | None = None,
    max_archive_entries: int | None = None,
) -> tuple[Path, int]:
    """Compresses all finalized audio and media tracks in a job directory into a ZIP archive.

    Guarantees that:
    1. Only finalized audio and media files belonging to the job are packaged.
    2. Path traversal within the archive is strictly prevented.
    3. Temporary, partial, or hidden files are excluded.
    4. Writes to an atomic staging archive (.{title}.zip.tmp) to avoid exposing partial files.
    5. Reclaims source files incrementally after compression to eliminate 2x disk spikes (PERF-01).
    6. Enforces MAX_ARCHIVE_ENTRIES and MAX_ARCHIVE_BYTES bounds with atomic cleanup on failure.
    7. Aborts cleanly and purges temporary artifacts if cancel_event is set or an exception occurs.

    Args:
        job_id: Unique job identifier.
        job_completed_dir: Canonical directory containing completed tracks for this job.
        playlist_title: Optional title used for naming the zip file.
        cancel_event: Optional cancellation token event.
        reclaim_source_files: If True, deletes each source track right after ZIP embedding.
        max_archive_bytes: Optional override for settings.MAX_ARCHIVE_BYTES.
        max_archive_entries: Optional override for settings.MAX_ARCHIVE_ENTRIES.

    Returns:
        tuple (Path to created zip file, total file size in bytes)

    Raises:
        FileNotFoundError: If the directory does not exist or has no media tracks.
        ValueError: If directory traversal is detected.
        ArchiveLimitExceededError: If entry count or byte size exceeds limits.
        DownloadCancelledException: If cancelled during packaging.
    """
    if not job_completed_dir.exists() or not job_completed_dir.is_dir():
        raise FileNotFoundError(
            f"Completed directory for job '{job_id}' not found: {job_completed_dir}"
        )

    resolved_base = job_completed_dir.resolve()

    # Collect media files, sorting by track index if possible
    media_files: list[Path] = []
    for item in sorted(job_completed_dir.iterdir()):
        if (
            item.is_file()
            and item.suffix.lower() in MEDIA_EXTENSIONS
            and not item.name.startswith(".")
        ):
            # Traversal check: ensure each item is strictly within resolved_base
            resolved_item = item.resolve()
            try:
                resolved_item.relative_to(resolved_base)
            except ValueError as e:
                raise ValueError(
                    f"Path traversal detected: '{item}' is outside '{job_completed_dir}'"
                ) from e
            media_files.append(item)

    if not media_files:
        raise FileNotFoundError(
            f"No finalized media tracks found in '{job_completed_dir}' to archive."
        )

    entry_limit = (
        max_archive_entries if max_archive_entries is not None else settings.MAX_ARCHIVE_ENTRIES
    )
    byte_limit = (
        max_archive_bytes if max_archive_bytes is not None else settings.MAX_ARCHIVE_BYTES
    )
    if entry_limit > 0 and len(media_files) > entry_limit:
        raise ArchiveLimitExceededError(
            f"Archive entry count {len(media_files)} exceeds maximum limit of {entry_limit}."
        )

    # Name the ZIP archive safely
    clean_title = sanitize_filename(playlist_title or f"playlist_{job_id[:8]}")
    final_zip_path = job_completed_dir / f"{clean_title}.zip"
    staging_zip_path = job_completed_dir / f".{clean_title}.zip.tmp"

    logger.info(
        "Packaging %d tracks into ZIP archive: %s (staging: %s)",
        len(media_files),
        final_zip_path,
        staging_zip_path,
    )

    if staging_zip_path.exists():
        try:
            staging_zip_path.unlink()
        except OSError:
            pass

    seen_arcnames: set[str] = set()
    try:
        with zipfile.ZipFile(
            staging_zip_path,
            mode="w",
            compression=zipfile.ZIP_DEFLATED,
            compresslevel=6,
        ) as zf:
            for media_file in media_files:
                if cancel_event and cancel_event.is_set():
                    raise DownloadCancelledException(f"Packaging for job '{job_id}' cancelled.")

                safe_arcname = _unique_arcname(media_file.name, seen_arcnames)
                zf.write(media_file, arcname=safe_arcname)

                if byte_limit > 0 and staging_zip_path.exists():
                    current_zip_bytes = staging_zip_path.stat().st_size
                    if current_zip_bytes > byte_limit:
                        raise ArchiveLimitExceededError(
                            f"Archive size {current_zip_bytes} exceeds limit of {byte_limit} bytes."
                        )

                # Incremental disk space reclaim: purge source track immediately after embedding
                if reclaim_source_files:
                    try:
                        media_file.unlink()
                    except OSError as e:
                        logger.debug(
                            "Could not unlink source file '%s' during packaging: %s",
                            media_file,
                            e,
                        )

        if cancel_event and cancel_event.is_set():
            raise DownloadCancelledException(f"Packaging for job '{job_id}' cancelled.")

        staged_size = staging_zip_path.stat().st_size
        if byte_limit > 0 and staged_size > byte_limit:
            raise ArchiveLimitExceededError(
                f"Final archive size {staged_size} exceeds limit of {byte_limit} bytes."
            )

        # Atomic move from staging to final delivery artifact
        if final_zip_path.exists():
            final_zip_path.unlink()
        staging_zip_path.replace(final_zip_path)

    except Exception:
        if staging_zip_path.exists():
            try:
                staging_zip_path.unlink()
            except OSError:
                pass
        raise

    total_size = final_zip_path.stat().st_size
    logger.info("Successfully created ZIP archive: %s (%d bytes)", final_zip_path, total_size)
    return final_zip_path, total_size
