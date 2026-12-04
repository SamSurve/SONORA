"""Auralis Metadata Extraction Service.

Provides pre-download media inspection, tracklist discovery, source stream quality
telemetry, and URL validation with SSRF defense enforcement.
"""

import logging
from typing import Any

from app.core.security import InvalidURLException, SSRFSecurityException, validate_url
from app.engine.ytdlp_engine import extract_media_info

logger = logging.getLogger(__name__)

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


def extract_metadata(url: str, is_playlist: bool = False) -> dict[str, Any]:
    """Inspects a media URL and returns normalized tracklist metadata with SSRF validation.

    Args:
        url: User-supplied media URL.
        is_playlist: Hint whether target URL is expected to be a playlist.

    Returns:
        Normalized dictionary containing media title, uploader, thumbnail, duration,
        track count, individual track items, and source stream quality telemetry.

    Raises:
        InvalidURLException: Malformed URL or unapproved scheme.
        SSRFSecurityException: Resolved target IP is forbidden.
        RuntimeError: Metadata extraction failed in yt-dlp.
    """
    # 1. Pre-flight SSRF and URL validation
    validate_url(url, resolve_dns=True)

    # 2. Extract media info via yt-dlp
    try:
        raw_info = extract_media_info(url, is_playlist=is_playlist)
    except (SSRFSecurityException, InvalidURLException):
        raise
    except Exception as e:
        logger.error("Failed to extract metadata for URL '%s': %s", url, e)
        raise RuntimeError(f"Metadata extraction failed: {e}") from e

    # 3. Normalize return structure
    entries = raw_info.get("entries") or []
    detected_is_playlist = bool(entries) or raw_info.get("_type") == "playlist" or is_playlist

    tracks: list[dict[str, Any]] = []
    if detected_is_playlist and entries:
        for idx, entry in enumerate(entries, start=1):
            if isinstance(entry, dict):
                tracks.append(
                    {
                        "index": idx,
                        "title": entry.get("title") or f"Track {idx}",
                        "duration_seconds": int(entry.get("duration") or 0),
                        "url": entry.get("url") or entry.get("webpage_url"),
                    }
                )
    else:
        tracks.append(
            {
                "index": 1,
                "title": raw_info.get("title") or "Unknown Title",
                "duration_seconds": int(raw_info.get("duration") or 0),
                "url": url,
            }
        )

    stream_telemetry = _extract_source_stream_telemetry(raw_info)

    return {
        "id": raw_info.get("id") or "",
        "url": url,
        "title": raw_info.get("title") or "Unknown Media",
        "uploader": raw_info.get("uploader") or raw_info.get("channel") or "Unknown Artist",
        "duration_seconds": int(raw_info.get("duration") or 0),
        "thumbnail_url": raw_info.get("thumbnail") or "",
        "is_playlist": detected_is_playlist,
        "track_count": len(tracks),
        "tracks": tracks,
        **stream_telemetry,
    }
