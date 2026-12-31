"""Auralis Playlist ZIP Packaging Utility.

Packages completed playlist tracks into a single compressed ZIP archive with
path traversal protection and incremental disk space reclaim (PERF-01).
"""

import logging
import os
import shutil
import tempfile
import threading
import zipfile
import zlib
from pathlib import Path

from app.core.config import settings
from app.core.constants import MEDIA_EXTENSIONS
from app.engine.sanitizer import sanitize_filename
from app.engine.ytdlp_engine import DownloadCancelledException

logger = logging.getLogger(__name__)

AUDIO_EXTENSIONS = MEDIA_EXTENSIONS


class ArchiveLimitExceededError(ValueError):
    """Raised when archive entry count or archive byte size exceeds configured limits."""


class CorruptArchiveError(zipfile.BadZipFile):
    """Raised when an existing or staged ZIP archive fails integrity verification."""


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


def _create_staging_zip_path(target_dir: Path, prefix_stem: str) -> Path:
    """Creates a unique, same-filesystem staging path inside target_dir."""
    fd, raw_path = tempfile.mkstemp(
        prefix=f".{prefix_stem}.",
        suffix=".zip.tmp",
        dir=str(target_dir),
    )
    os.close(fd)
    return Path(raw_path)


def _fsync_file(path: Path) -> None:
    """Flushes OS file buffers to disk before atomic rename."""
    with open(path, "r+b") as fh:
        fh.flush()
        os.fsync(fh.fileno())


def verify_zip_archive(archive_path: Path) -> None:
    """Verifies a ZIP archive is structurally valid and passes CRC checks.

    Raises:
        FileNotFoundError: If archive_path does not exist.
        CorruptArchiveError: If the archive is unreadable, truncated, or fails CRC checks.
    """
    if not archive_path.exists() or not archive_path.is_file():
        raise FileNotFoundError(f"Archive not found: {archive_path}")
    try:
        with zipfile.ZipFile(archive_path, mode="r") as zf:
            bad_member = zf.testzip()
            if bad_member is not None:
                raise CorruptArchiveError(
                    f"Corrupt archive member '{bad_member}' in '{archive_path.name}'."
                )
    except CorruptArchiveError:
        raise
    except (zipfile.BadZipFile, EOFError, zlib.error, OSError) as exc:
        raise CorruptArchiveError(
            f"Archive '{archive_path.name}' is corrupted or unreadable: {exc}"
        ) from exc


def cleanup_stale_archive_temps(directory: Path) -> int:
    """Removes orphaned staging '*.zip.tmp' files without touching valid media or archives."""
    if not directory.exists() or not directory.is_dir() or directory.is_symlink():
        return 0
    removed = 0
    resolved_dir = directory.resolve()
    try:
        for entry in directory.iterdir():
            if not entry.is_file() or entry.is_symlink():
                continue
            if not (entry.name.startswith(".") and entry.name.endswith(".zip.tmp")):
                continue
            try:
                if not entry.resolve().is_relative_to(resolved_dir):
                    continue
                entry.unlink(missing_ok=True)
                removed += 1
            except OSError as exc:
                logger.debug("Could not remove stale archive temp '%s': %s", entry, exc)
    except OSError as exc:
        logger.debug("Could not scan '%s' for stale archive temps: %s", directory, exc)
    return removed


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
    4. Writes to a unique same-directory staging archive (.{title}.*.zip.tmp) and verifies
       CRC integrity + fsync before atomic replace() onto the final path.
    5. Reclaims source files ONLY after the final archive is verified and atomically committed,
       so disk-full, cancellation, or write failures never delete valid user media.
    6. Enforces MAX_ARCHIVE_ENTRIES and MAX_ARCHIVE_BYTES bounds with atomic cleanup on failure.
    """
    if not job_completed_dir.exists() or not job_completed_dir.is_dir():
        raise FileNotFoundError(
            f"Completed directory for job '{job_id}' not found: {job_completed_dir}"
        )

    resolved_base = job_completed_dir.resolve()
    cleanup_stale_archive_temps(job_completed_dir)

    # Collect media files, sorting by track index if possible
    media_files: list[Path] = []
    for item in sorted(job_completed_dir.iterdir()):
        if (
            item.is_file()
            and item.suffix.lower() in MEDIA_EXTENSIONS
            and not item.name.startswith(".")
        ):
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

    clean_title = sanitize_filename(playlist_title or f"playlist_{job_id[:8]}")
    final_zip_path = job_completed_dir / f"{clean_title}.zip"
    staging_zip_path = _create_staging_zip_path(job_completed_dir, clean_title)

    logger.info(
        "Packaging %d tracks into ZIP archive: %s (staging: %s)",
        len(media_files),
        final_zip_path,
        staging_zip_path,
    )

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

        if cancel_event and cancel_event.is_set():
            raise DownloadCancelledException(f"Packaging for job '{job_id}' cancelled.")

        staged_size = staging_zip_path.stat().st_size
        if byte_limit > 0 and staged_size > byte_limit:
            raise ArchiveLimitExceededError(
                f"Final archive size {staged_size} exceeds limit of {byte_limit} bytes."
            )

        verify_zip_archive(staging_zip_path)
        _fsync_file(staging_zip_path)

        # Atomic move onto final delivery artifact without unlinking existing valid archive first
        staging_zip_path.replace(final_zip_path)

    except BaseException:
        if staging_zip_path.exists():
            try:
                staging_zip_path.unlink()
            except OSError:
                pass
        raise

    # Only reclaim loose source tracks AFTER the final archive is verified & atomically committed
    if reclaim_source_files:
        for media_file in media_files:
            try:
                media_file.unlink(missing_ok=True)
            except OSError as e:
                logger.debug(
                    "Could not unlink source file '%s' after packaging: %s",
                    media_file,
                    e,
                )

    total_size = final_zip_path.stat().st_size
    logger.info("Successfully created ZIP archive: %s (%d bytes)", final_zip_path, total_size)
    return final_zip_path, total_size


def merge_track_into_archive(
    existing_zip_path: Path,
    new_track_file: Path,
    track_index: int | None = None,
    max_archive_bytes: int | None = None,
    max_archive_entries: int | None = None,
    cancel_event: threading.Event | None = None,
) -> tuple[Path, int]:
    """Safely merges a newly recovered track file into an existing playlist ZIP archive (M26)."""
    if not existing_zip_path.exists() or not existing_zip_path.is_file():
        raise FileNotFoundError(f"Existing ZIP archive not found: {existing_zip_path}")
    if not new_track_file.exists() or not new_track_file.is_file():
        raise FileNotFoundError(f"Track file not found: {new_track_file}")

    # Verify the source archive is intact before attempting merge
    verify_zip_archive(existing_zip_path)
    cleanup_stale_archive_temps(existing_zip_path.parent)

    entry_limit = (
        max_archive_entries if max_archive_entries is not None else settings.MAX_ARCHIVE_ENTRIES
    )
    byte_limit = (
        max_archive_bytes if max_archive_bytes is not None else settings.MAX_ARCHIVE_BYTES
    )

    staging_zip_path = _create_staging_zip_path(
        existing_zip_path.parent, f"{existing_zip_path.stem}.merge"
    )

    seen_arcnames: set[str] = set()
    replace_prefix = (
        f"{track_index:03d} - " if track_index is not None and track_index > 0 else None
    )
    entry_count = 0

    try:
        with (
            zipfile.ZipFile(existing_zip_path, mode="r") as src_zf,
            zipfile.ZipFile(
                staging_zip_path,
                mode="w",
                compression=zipfile.ZIP_DEFLATED,
                compresslevel=6,
            ) as dst_zf,
        ):
            for info in src_zf.infolist():
                if cancel_event and cancel_event.is_set():
                    raise DownloadCancelledException("Archive merge cancelled.")
                if info.is_dir():
                    continue
                member_name = Path(info.filename).name
                if not member_name or ".." in Path(info.filename).parts:
                    continue
                if replace_prefix and member_name.startswith(replace_prefix):
                    continue
                if member_name.lower() == new_track_file.name.lower():
                    continue
                entry_count += 1
                if entry_limit > 0 and entry_count > entry_limit:
                    raise ArchiveLimitExceededError(
                        f"Archive entry count {entry_count} exceeds limit of {entry_limit}."
                    )
                safe_name = _unique_arcname(member_name, seen_arcnames)
                with (
                    src_zf.open(info, mode="r") as src_member,
                    dst_zf.open(safe_name, mode="w", force_zip64=True) as dst_member,
                ):
                    shutil.copyfileobj(src_member, dst_member, 65536)

                if byte_limit > 0 and staging_zip_path.exists():
                    cur_size = staging_zip_path.stat().st_size
                    if cur_size > byte_limit:
                        raise ArchiveLimitExceededError(
                            f"Merged archive size {cur_size} exceeds limit of {byte_limit} bytes."
                        )

            if cancel_event and cancel_event.is_set():
                raise DownloadCancelledException("Archive merge cancelled.")

            entry_count += 1
            if entry_limit > 0 and entry_count > entry_limit:
                raise ArchiveLimitExceededError(
                    f"Archive entry count {entry_count} exceeds limit of {entry_limit}."
                )
            new_arcname = _unique_arcname(new_track_file.name, seen_arcnames)
            dst_zf.write(new_track_file, arcname=new_arcname)

        if cancel_event and cancel_event.is_set():
            raise DownloadCancelledException("Archive merge cancelled.")

        staged_size = staging_zip_path.stat().st_size
        if byte_limit > 0 and staged_size > byte_limit:
            raise ArchiveLimitExceededError(
                f"Merged archive size {staged_size} exceeds limit of {byte_limit} bytes."
            )

        verify_zip_archive(staging_zip_path)
        _fsync_file(staging_zip_path)
        staging_zip_path.replace(existing_zip_path)
    except BaseException:
        if staging_zip_path.exists():
            try:
                staging_zip_path.unlink()
            except OSError:
                pass
        raise

    return existing_zip_path, existing_zip_path.stat().st_size
