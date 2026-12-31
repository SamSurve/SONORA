"""SONORA Smart Playlist Sync Engine (Commit #12).

Compares live discovered playlist entries against persistent per-session SQLite
history using stable platform/track identifiers with conservative fallback matching
when platform track IDs are unavailable.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.core.config import settings
from app.db.database import get_db_read, get_db_write
from app.db.repository import (
    build_stable_track_key,
    detect_playlist_source,
    get_playlist_history_by_source,
    get_playlist_track_history,
    mark_playlist_sync_presence,
)
from app.services.metadata_service import extract_metadata

logger = logging.getLogger(__name__)


def _norm_text(value: str | None) -> str:
    return " ".join((value or "").strip().lower().split())


def _is_local_artifact_present(file_path_str: str | None) -> bool:
    if not file_path_str or not isinstance(file_path_str, str):
        return False
    try:
        resolved = Path(file_path_str).resolve()
        completed_root = settings.COMPLETED_DIR.resolve()
        return resolved.is_relative_to(completed_root) and resolved.is_file()
    except OSError:
        return False


def _match_historical_track(
    *,
    platform: str,
    live_track: dict[str, Any],
    by_source_id: dict[str, dict[str, Any]],
    by_track_key: dict[str, dict[str, Any]],
    unmatched_history: list[dict[str, Any]],
) -> dict[str, Any] | None:
    """Matches a live track against persistent history conservatively."""
    live_sid = (
        str(live_track["id"]).strip()
        if isinstance(live_track.get("id"), str) and live_track["id"].strip()
        else None
    )
    live_url = (
        str(live_track["url"]).strip()
        if isinstance(live_track.get("url"), str) and live_track["url"].strip()
        else None
    )
    live_title = str(live_track.get("title") or "").strip()
    live_artist = str(live_track.get("artist") or "").strip() or None
    live_dur = int(live_track.get("duration_seconds") or 0)

    # 1. Exact stable platform track ID match
    if live_sid and live_sid in by_source_id:
        return by_source_id[live_sid]

    # 2. Exact stable track_key match (ID, canonical track URL, or exact metadata key)
    live_key = build_stable_track_key(
        platform,
        source_track_id=live_sid,
        track_url=live_url,
        title=live_title,
        artist=live_artist,
        duration_seconds=live_dur,
    )
    if live_key in by_track_key:
        candidate = by_track_key[live_key]
        hist_sid = (
            str(candidate["source_track_id"]).strip()
            if candidate.get("source_track_id")
            else None
        )
        # Never force-match two distinct non-empty platform IDs
        if not (live_sid and hist_sid and live_sid != hist_sid):
            return candidate

    # 3. Conservative metadata fallback ONLY when reliable IDs are unavailable on at least one side
    norm_live_title = _norm_text(live_title)
    norm_live_artist = _norm_text(live_artist)
    if not norm_live_title:
        return None

    for candidate in unmatched_history:
        hist_sid = (
            str(candidate["source_track_id"]).strip()
            if candidate.get("source_track_id")
            else None
        )
        if live_sid and hist_sid:
            continue
        if _norm_text(candidate.get("title")) != norm_live_title:
            continue
        hist_artist = _norm_text(candidate.get("artist"))
        if norm_live_artist and hist_artist and norm_live_artist != hist_artist:
            continue
        hist_dur = int(candidate.get("duration_seconds") or 0)
        if live_dur > 0 and hist_dur > 0 and abs(live_dur - hist_dur) > 2:
            continue
        return candidate

    return None


def analyze_playlist_sync(
    *,
    url: str,
    session_id: str,
    is_playlist: bool = True,
    fetch_all: bool = True,
) -> dict[str, Any]:
    """Inspects live playlist entries and classifies new/downloaded/failed/missing tracks."""
    meta = extract_metadata(url, is_playlist=is_playlist, fetch_all=fetch_all)
    raw_pid = str(meta.get("playlist_id") or meta.get("id") or "").strip() or None
    platform, source_playlist_id, canonical_url = detect_playlist_source(url, raw_id=raw_pid)

    with get_db_read() as conn:
        existing_playlist = get_playlist_history_by_source(
            conn, session_id=session_id, platform=platform, source_playlist_id=source_playlist_id
        )
        history_rows = (
            get_playlist_track_history(conn, str(existing_playlist["id"]), session_id=session_id)
            if existing_playlist
            else []
        )

    live_tracks = list(meta.get("tracks") or [])
    known_playlist = existing_playlist is not None

    by_source_id: dict[str, dict[str, Any]] = {}
    by_track_key: dict[str, dict[str, Any]] = {}
    for row in history_rows:
        sid = str(row["source_track_id"]).strip() if row.get("source_track_id") else None
        if sid:
            by_source_id[sid] = row
        by_track_key[str(row["track_key"])] = row

    matched_history_ids: set[int] = set()
    unmatched_pool = list(history_rows)

    new_tracks: list[dict[str, Any]] = []
    downloaded_tracks: list[dict[str, Any]] = []
    failed_tracks: list[dict[str, Any]] = []
    classified_tracks: list[dict[str, Any]] = []
    present_track_keys: set[str] = set()

    for live in live_tracks:
        matched = _match_historical_track(
            platform=platform,
            live_track=live,
            by_source_id=by_source_id,
            by_track_key=by_track_key,
            unmatched_history=[
                r for r in unmatched_pool if int(r["id"]) not in matched_history_ids
            ],
        )
        entry = dict(live)
        if matched is not None:
            matched_history_ids.add(int(matched["id"]))
            present_track_keys.add(str(matched["track_key"]))
            hist_status = str(matched.get("status") or "pending")
            entry["history_track_key"] = matched["track_key"]
            entry["downloaded_at"] = matched.get("downloaded_at")
            entry["has_local_file"] = _is_local_artifact_present(matched.get("file_path"))
            entry["error_message"] = matched.get("error_message")

            if hist_status == "completed":
                entry["sync_status"] = "downloaded"
                downloaded_tracks.append(entry)
            elif hist_status == "failed":
                entry["sync_status"] = "failed"
                failed_tracks.append(entry)
            else:
                entry["sync_status"] = "new"
                new_tracks.append(entry)
        else:
            entry["sync_status"] = "new"
            entry["downloaded_at"] = None
            entry["has_local_file"] = False
            entry["error_message"] = None
            new_tracks.append(entry)

        classified_tracks.append(entry)

    missing_online_tracks: list[dict[str, Any]] = []
    for row in history_rows:
        if int(row["id"]) not in matched_history_ids:
            missing_online_tracks.append(
                {
                    "id": row.get("source_track_id"),
                    "track_key": row["track_key"],
                    "index": row.get("track_index"),
                    "title": row["title"],
                    "artist": row.get("artist"),
                    "duration_seconds": row.get("duration_seconds", 0),
                    "status": row["status"],
                    "sync_status": "missing_online",
                    "downloaded_at": row.get("downloaded_at"),
                    "has_local_file": _is_local_artifact_present(row.get("file_path")),
                }
            )

    now_iso = datetime.now(UTC).isoformat()
    if existing_playlist is not None:
        with get_db_write() as conn:
            mark_playlist_sync_presence(
                conn,
                playlist_id=str(existing_playlist["id"]),
                present_track_keys=present_track_keys,
                synced_at=now_iso,
            )

    return {
        "known_playlist": known_playlist,
        "playlist_id": str(existing_playlist["id"]) if existing_playlist else None,
        "platform": platform,
        "source_playlist_id": source_playlist_id,
        "canonical_url": canonical_url,
        "title": meta.get("title") or (existing_playlist or {}).get("title") or "Unknown Playlist",
        "uploader": meta.get("uploader")
        or (existing_playlist or {}).get("uploader")
        or "Unknown Artist",
        "thumbnail_url": meta.get("thumbnail_url")
        or (existing_playlist or {}).get("thumbnail_url")
        or "",
        "duration_seconds": int(meta.get("duration_seconds") or 0),
        "last_synced_at": now_iso if existing_playlist else None,
        "last_downloaded_at": (
            existing_playlist.get("last_downloaded_at") if existing_playlist else None
        ),
        "has_archive_on_disk": (
            _is_local_artifact_present(existing_playlist.get("archive_path"))
            if existing_playlist
            else False
        ),
        "summary": {
            "total_online_tracks": len(live_tracks),
            "new_count": len(new_tracks),
            "downloaded_count": len(downloaded_tracks),
            "failed_count": len(failed_tracks),
            "missing_online_count": len(missing_online_tracks),
            "unavailable_count": int(meta.get("unavailable_count") or 0),
        },
        "new_tracks": new_tracks,
        "downloaded_tracks": downloaded_tracks,
        "failed_tracks": failed_tracks,
        "missing_online_tracks": missing_online_tracks,
        "tracks": classified_tracks,
        "metadata": meta,
    }
