"""Auralis Metadata Extraction Service.

Provides pre-download media inspection, tracklist discovery, source stream quality
telemetry, and URL validation with SSRF defense enforcement.
"""

import inspect
import logging
from typing import Any
from urllib.parse import parse_qs, urlparse

from app.core.config import settings
from app.core.security import InvalidURLException, SSRFSecurityException, validate_url
from app.engine.ytdlp_engine import extract_media_info, is_explicit_playlist_url

logger = logging.getLogger(__name__)

_MAX_FULL_DISCOVERY_ITEMS = 1000
_UNAVAILABLE_TITLES = frozenset(
    {
        "[deleted video]",
        "[private video]",
        "[unavailable video]",
        "deleted video",
        "private video",
        "unavailable video",
    }
)
_UNAVAILABLE_AVAILABILITY = frozenset(
    {"private", "unavailable", "premium_only", "subscriber_only", "needs_auth"}
)

_LOSSLESS_AUDIO_CODECS = frozenset(
    {
        "flac",
        "alac",
        "pcm_s16le",
        "pcm_s24le",
        "pcm_s32le",
        "pcm_f32le",
        "wav",
        "aiff",
        "ape",
        "wavpack",
        "dsd",
    }
)


def _normalize_codec_name(raw_codec: Any) -> str | None:
    if not isinstance(raw_codec, str):
        return None
    val = raw_codec.strip().lower()
    if not val or val == "none":
        return None
    if val.startswith("mp4a"):
        return "aac"
    return val


def _extract_source_stream_telemetry(raw_info: dict[str, Any]) -> dict[str, Any]:
    """Extracts source audio codec/bitrate/sample-rate and video heights safely."""
    formats = raw_info.get("formats")
    best_audio: dict[str, Any] | None = None
    best_audio_score = (-1, -1.0)
    heights: set[int] = set()

    if isinstance(formats, list):
        for fmt in formats:
            if not isinstance(fmt, dict):
                continue
            height = fmt.get("height")
            vcodec = str(fmt.get("vcodec") or "").strip().lower()
            acodec_raw = str(fmt.get("acodec") or "").strip().lower()
            if (
                isinstance(height, int | float)
                and not isinstance(height, bool)
                and height > 0
                and vcodec != "none"
                and (vcodec != "" or acodec_raw == "none")
            ):
                heights.add(int(height))

            acodec = _normalize_codec_name(fmt.get("acodec"))
            if not acodec:
                continue
            abr = fmt.get("abr") or fmt.get("tbr") or 0
            try:
                bitrate_val = float(abr)
            except (TypeError, ValueError):
                bitrate_val = 0.0
            audio_only_rank = 1 if vcodec in ("", "none") else 0
            score = (audio_only_rank, bitrate_val)
            if score > best_audio_score:
                best_audio_score = score
                best_audio = fmt

    source_codec = (
        _normalize_codec_name(best_audio.get("acodec"))
        if best_audio
        else _normalize_codec_name(raw_info.get("acodec"))
    )

    raw_abr = (
        best_audio.get("abr") or best_audio.get("tbr")
        if best_audio
        else raw_info.get("abr") or raw_info.get("tbr")
    )
    source_bitrate: float | None = None
    if raw_abr is not None:
        try:
            abr_float = float(raw_abr)
            if abr_float > 0:
                source_bitrate = round(abr_float, 1)
        except (TypeError, ValueError):
            source_bitrate = None

    raw_asr = best_audio.get("asr") if best_audio else raw_info.get("asr")
    source_sample_rate: int | None = None
    if raw_asr is not None:
        try:
            asr_int = int(raw_asr)
            if asr_int > 0:
                source_sample_rate = asr_int
        except (TypeError, ValueError):
            source_sample_rate = None

    is_lossless: bool | None = None
    if source_codec:
        is_lossless = (
            source_codec in _LOSSLESS_AUDIO_CODECS or source_codec.startswith("pcm_")
        )

    if source_codec:
        parts = [f"Source: {source_codec.upper()}"]
        if source_bitrate is not None:
            parts.append(f"~{int(round(source_bitrate))} kbps")
        if source_sample_rate is not None:
            parts.append(f"{source_sample_rate} Hz")
        parts.append("(Lossless)" if is_lossless else "(Lossy)")
        quality_note = " • ".join(parts)
    else:
        quality_note = "Source stream codec/bitrate not reported before download."

    return {
        "source_audio_codec": source_codec,
        "source_audio_bitrate_kbps": source_bitrate,
        "source_sample_rate": source_sample_rate,
        "is_source_lossless": is_lossless,
        "available_video_heights": sorted(heights),
        "source_quality_note": quality_note,
    }


def _safe_int(value: Any, default: int | None = None) -> int | None:
    if value is None or isinstance(value, bool):
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _detect_platform_and_playlist_id(
    url: str, raw_info: dict[str, Any] | None = None
) -> tuple[str, str]:
    """Extracts a canonical platform name and stable playlist/media identifier."""
    parsed = urlparse(url.strip())
    host = (parsed.hostname or "").lower()
    qs = parse_qs(parsed.query or "")

    platform = "generic"
    if "music.youtube.com" in host:
        platform = "youtube_music"
    elif "youtube.com" in host or "youtu.be" in host:
        platform = "youtube"
    elif "soundcloud.com" in host:
        platform = "soundcloud"
    elif "bandcamp.com" in host:
        platform = "bandcamp"

    info_id = str((raw_info or {}).get("id") or "").strip()
    if platform in ("youtube", "youtube_music"):
        list_vals = qs.get("list")
        if list_vals and list_vals[0].strip():
            return platform, list_vals[0].strip()
    if info_id:
        return platform, info_id
    path_slug = parsed.path.strip("/")
    return platform, path_slug or url.strip()


def _extract_thumbnail_url(raw_info: dict[str, Any], tracks: list[dict[str, Any]]) -> str:
    thumb = raw_info.get("thumbnail")
    if isinstance(thumb, str) and thumb.strip():
        return thumb.strip()
    thumbs = raw_info.get("thumbnails")
    if isinstance(thumbs, list) and thumbs:
        for item in reversed(thumbs):
            if isinstance(item, dict) and isinstance(item.get("url"), str) and item["url"].strip():
                return item["url"].strip()
    for t in tracks:
        t_thumb = t.get("thumbnail_url")
        if isinstance(t_thumb, str) and t_thumb.strip():
            return t_thumb.strip()
    return ""


def _is_entry_unavailable(entry: Any) -> tuple[bool, str | None]:
    if entry is None:
        return True, "Entry removed or unavailable."
    if not isinstance(entry, dict):
        return True, "Invalid playlist entry."
    raw_title = str(entry.get("title") or "").strip()
    if raw_title.lower() in _UNAVAILABLE_TITLES:
        return True, raw_title
    availability = str(entry.get("availability") or "").strip().lower()
    if availability in _UNAVAILABLE_AVAILABILITY:
        return True, f"Availability: {availability}"
    has_locator = bool(
        entry.get("id") or entry.get("url") or entry.get("webpage_url")
    )
    if not has_locator and not raw_title:
        return True, "Missing entry locator."
    return False, None


def _normalize_playlist_entries(
    raw_entries: list[Any],
    offset: int,
    fallback_uploader: str,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Normalizes playlist entries, filtering unavailable tracks while preserving order."""
    available_tracks: list[dict[str, Any]] = []
    unavailable_tracks: list[dict[str, Any]] = []
    seen_indices: set[int] = set()

    for pos, entry in enumerate(raw_entries, start=1):
        raw_index = (
            _safe_int(entry.get("playlist_index")) if isinstance(entry, dict) else None
        )
        canonical_idx = raw_index if (raw_index is not None and raw_index >= 1) else (offset + pos)
        while canonical_idx in seen_indices:
            canonical_idx += 1
        seen_indices.add(canonical_idx)

        is_unavail, reason = _is_entry_unavailable(entry)
        if is_unavail:
            raw_title = (
                str(entry.get("title") or "").strip()
                if isinstance(entry, dict)
                else ""
            )
            unavailable_tracks.append(
                {
                    "index": canonical_idx,
                    "title": raw_title or f"Unavailable Track {canonical_idx}",
                    "reason": reason or "Unavailable",
                }
            )
            continue

        assert isinstance(entry, dict)
        track_id = str(entry.get("id") or "").strip() or None
        track_url = entry.get("url") or entry.get("webpage_url")
        track_artist = (
            entry.get("artist")
            or entry.get("uploader")
            or entry.get("channel")
            or fallback_uploader
        )
        track_thumb = ""
        if isinstance(entry.get("thumbnail"), str) and entry["thumbnail"].strip():
            track_thumb = entry["thumbnail"].strip()
        elif isinstance(entry.get("thumbnails"), list) and entry["thumbnails"]:
            last_th = entry["thumbnails"][-1]
            if isinstance(last_th, dict) and isinstance(last_th.get("url"), str):
                track_thumb = last_th["url"].strip()

        available_tracks.append(
            {
                "index": canonical_idx,
                "id": track_id,
                "title": str(entry.get("title") or "").strip() or f"Track {canonical_idx}",
                "artist": str(track_artist).strip() if track_artist else fallback_uploader,
                "duration_seconds": max(0, _safe_int(entry.get("duration"), 0) or 0),
                "url": track_url,
                "thumbnail_url": track_thumb,
                "available": True,
            }
        )

    available_tracks.sort(key=lambda t: int(t["index"]))
    return available_tracks, unavailable_tracks


def _call_extract_media_info(
    url: str,
    *,
    is_playlist: bool,
    playlist_start: int | None = None,
    playlist_end: int | None = None,
) -> dict[str, Any]:
    """Invokes extract_media_info while preserving 2-arg test-double compatibility."""
    if playlist_start is None and playlist_end is None:
        return extract_media_info(url, is_playlist=is_playlist)
    try:
        params = inspect.signature(extract_media_info).parameters
        accepts_kwargs = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
        if accepts_kwargs or ("playlist_start" in params and "playlist_end" in params):
            return extract_media_info(
                url,
                is_playlist=is_playlist,
                playlist_start=playlist_start,
                playlist_end=playlist_end,
            )
    except (TypeError, ValueError):
        pass
    return extract_media_info(url, is_playlist=is_playlist)


def extract_metadata(
    url: str,
    is_playlist: bool = False,
    *,
    offset: int = 0,
    limit: int | None = None,
    fetch_all: bool = False,
) -> dict[str, Any]:
    """Inspects a media URL and returns normalized tracklist metadata with SSRF validation.

    Supports paginated and complete playlist discovery, unavailable-entry filtering,
    and canonical ordering/count metadata.
    """
    # 1. Pre-flight SSRF and URL validation
    validate_url(url, resolve_dns=True)

    safe_offset = max(0, int(offset))
    effective_is_playlist = bool(is_playlist or is_explicit_playlist_url(url))

    # 2. Extract media info via yt-dlp (preserve exact 2-arg call for default mode)
    try:
        if safe_offset == 0 and limit is None and not fetch_all:
            raw_info = _call_extract_media_info(url, is_playlist=is_playlist)
        else:
            page_limit = (
                max(1, min(int(limit), _MAX_FULL_DISCOVERY_ITEMS))
                if limit is not None
                else max(1, int(settings.MAX_PLAYLIST_ITEMS))
            )
            if fetch_all:
                page_limit = _MAX_FULL_DISCOVERY_ITEMS
            raw_info = _call_extract_media_info(
                url,
                is_playlist=effective_is_playlist,
                playlist_start=safe_offset + 1,
                playlist_end=safe_offset + page_limit,
            )
    except (SSRFSecurityException, InvalidURLException):
        raise
    except Exception as e:
        logger.error("Failed to extract metadata for URL '%s': %s", url, e)
        raise RuntimeError(f"Metadata extraction failed: {e}") from e

    # 3. Materialize entries (yt-dlp can yield generators) & detect playlist mode
    raw_entries_obj = raw_info.get("entries")
    raw_entries: list[Any] = list(raw_entries_obj) if raw_entries_obj is not None else []
    detected_is_playlist = (
        bool(raw_entries)
        or raw_info.get("_type") in ("playlist", "multi_video")
        or effective_is_playlist
    )

    # If fetch_all=True and upstream reported more entries than returned in page 1, paginate
    reported_total = _safe_int(raw_info.get("playlist_count"))
    if (
        fetch_all
        and detected_is_playlist
        and reported_total is not None
        and reported_total > safe_offset + len(raw_entries)
        and len(raw_entries) > 0
    ):
        target_cap = min(reported_total, _MAX_FULL_DISCOVERY_ITEMS)
        cursor_offset = safe_offset + len(raw_entries)
        chunk_size = max(1, int(settings.MAX_PLAYLIST_ITEMS))
        while cursor_offset < target_cap:
            next_end = min(target_cap, cursor_offset + chunk_size)
            try:
                page_info = _call_extract_media_info(
                    url,
                    is_playlist=True,
                    playlist_start=cursor_offset + 1,
                    playlist_end=next_end,
                )
            except Exception as page_err:
                logger.warning(
                    "Paginated playlist discovery stopped at offset %d: %s",
                    cursor_offset,
                    page_err,
                )
                break
            page_entries = list(page_info.get("entries") or [])
            if not page_entries:
                break
            raw_entries.extend(page_entries)
            cursor_offset += len(page_entries)

    fallback_uploader = str(
        raw_info.get("uploader")
        or raw_info.get("channel")
        or raw_info.get("playlist_uploader")
        or "Unknown Artist"
    ).strip()

    tracks: list[dict[str, Any]] = []
    unavailable_tracks: list[dict[str, Any]] = []

    if detected_is_playlist:
        if raw_entries:
            tracks, unavailable_tracks = _normalize_playlist_entries(
                raw_entries,
                offset=safe_offset,
                fallback_uploader=fallback_uploader,
            )
    else:
        tracks.append(
            {
                "index": 1,
                "id": str(raw_info.get("id") or "").strip() or None,
                "title": raw_info.get("title") or "Unknown Title",
                "artist": fallback_uploader,
                "duration_seconds": max(0, _safe_int(raw_info.get("duration"), 0) or 0),
                "url": url,
                "thumbnail_url": _extract_thumbnail_url(raw_info, []),
                "available": True,
            }
        )

    stream_telemetry = _extract_source_stream_telemetry(raw_info)
    platform, playlist_id = _detect_platform_and_playlist_id(url, raw_info)

    raw_duration = _safe_int(raw_info.get("duration"), 0) or 0
    total_duration = (
        raw_duration
        if raw_duration > 0
        else sum(int(t.get("duration_seconds") or 0) for t in tracks)
    )
    discovered_total = len(tracks) + len(unavailable_tracks)
    total_track_count = (
        max(reported_total, safe_offset + discovered_total)
        if (detected_is_playlist and reported_total is not None)
        else (discovered_total if detected_is_playlist else len(tracks))
    )
    has_more = bool(
        detected_is_playlist and total_track_count > (safe_offset + discovered_total)
    )
    next_offset = (safe_offset + discovered_total) if has_more else None

    return {
        "id": raw_info.get("id") or playlist_id or "",
        "playlist_id": playlist_id if detected_is_playlist else None,
        "platform": platform,
        "url": url,
        "title": raw_info.get("playlist_title") or raw_info.get("title") or "Unknown Media",
        "uploader": fallback_uploader,
        "duration_seconds": total_duration,
        "thumbnail_url": _extract_thumbnail_url(raw_info, tracks),
        "is_playlist": detected_is_playlist,
        "track_count": len(tracks),
        "total_track_count": total_track_count,
        "unavailable_count": len(unavailable_tracks),
        "unavailable_tracks": unavailable_tracks,
        "offset": safe_offset,
        "has_more": has_more,
        "next_offset": next_offset,
        "tracks": tracks,
        **stream_telemetry,
    }
