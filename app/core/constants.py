"""Auralis Constants, Enumerations, and Audio Format Taxonomy.

This module formalizes supported audio formats, processing states, error codes,
and explicit acoustic semantics.
"""

from enum import Enum
from pathlib import Path
from typing import Any, NamedTuple

# Shared canonical media file extensions imported across packager and job pipeline (M19)
MEDIA_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".mp3",
        ".m4a",
        ".aac",
        ".opus",
        ".ogg",
        ".flac",
        ".wav",
        ".mp4",
        ".mkv",
        ".webm",
    }
)

VIDEO_EXTENSIONS: frozenset[str] = frozenset({".mp4", ".mkv", ".webm"})

SUPPORTED_LOSSY_BITRATES: tuple[str, ...] = ("128", "192", "256", "320")
SUPPORTED_VIDEO_HEIGHTS: tuple[int, ...] = (360, 480, 720, 1080, 1440, 2160)


class VideoContainer(str, Enum):
    """Supported video output containers (M21)."""

    MP4 = "mp4"
    MKV = "mkv"
    WEBM = "webm"


class MediaType(str, Enum):
    """High-level media classification for library filtering (M36)."""

    AUDIO = "audio"
    VIDEO = "video"
    ARCHIVE = "archive"


def normalize_media_type(value: str | None) -> str | None:
    """Validates and normalizes an optional media_type filter string (M36)."""
    if value is None:
        return None
    if not isinstance(value, str):
        allowed = ", ".join(m.value for m in MediaType)
        raise ValueError(f"Unsupported media_type '{value}'. Allowed: {allowed}.")
    cleaned = value.strip().lower()
    if not cleaned:
        return None
    try:
        return MediaType(cleaned).value
    except ValueError as exc:
        allowed = ", ".join(m.value for m in MediaType)
        raise ValueError(f"Unsupported media_type '{value}'. Allowed: {allowed}.") from exc


def classify_media_type(
    target_format: str | None = None,
    profile: str | None = None,
    is_playlist: bool = False,
    file_path: str | None = None,
) -> str:
    """Classifies a download job into canonical MediaType ('audio', 'video', or 'archive') (M36)."""
    if file_path and isinstance(file_path, str) and file_path.strip():
        suffix = Path(file_path.strip()).suffix.lower()
        if suffix == ".zip":
            return MediaType.ARCHIVE.value
        if suffix in VIDEO_EXTENSIONS:
            return MediaType.VIDEO.value
        if suffix in MEDIA_EXTENSIONS:
            return MediaType.AUDIO.value

    if is_playlist:
        return MediaType.ARCHIVE.value

    prof_norm = profile.strip().lower() if isinstance(profile, str) else ""
    fmt_norm = target_format.strip().lower() if isinstance(target_format, str) else ""
    video_formats = {c.value for c in VideoContainer}
    if (
        prof_norm == DownloadProfile.RAW_VIDEO.value
        or fmt_norm in video_formats
        or any(fmt_norm.startswith(f"{vc}_") for vc in video_formats)
    ):
        return MediaType.VIDEO.value

    return MediaType.AUDIO.value


class TrackStatus(str, Enum):
    """Lifecycle states for individual playlist or single tracks (M25/M26)."""

    PENDING = "pending"
    DOWNLOADING = "downloading"
    CONVERTING = "converting"
    TAGGING = "tagging"
    COMPLETED = "completed"
    FAILED = "failed"


class AudioSemantics(NamedTuple):
    """Accurate description of audio quality and encoding properties."""

    display_name: str
    extension: str
    is_native: bool
    is_lossy_transcode: bool
    is_lossless_container: bool
    description: str


class AudioFormat(str, Enum):
    """Supported target audio format selections."""

    NATIVE_OPUS = "opus"
    NATIVE_M4A = "m4a"
    AAC = "aac"
    MP3_320 = "mp3_320"
    MP3_256 = "mp3_256"
    MP3_192 = "mp3_192"
    MP3_128 = "mp3_128"
    MP3_VBR = "mp3_vbr"
    FLAC = "flac"
    WAV = "wav"
    OGG = "ogg"


# Formal acoustic taxonomy mapping
AUDIO_TAXONOMY: dict[AudioFormat, AudioSemantics] = {
    AudioFormat.NATIVE_OPUS: AudioSemantics(
        display_name="Direct Stream Copy (Opus)",
        extension="opus",
        is_native=True,
        is_lossy_transcode=False,
        is_lossless_container=False,
        description=(
            "Direct container extraction (~50-160 kbps Opus). Zero re-encoding; "
            "zero generational loss; fastest download."
        ),
    ),
    AudioFormat.NATIVE_M4A: AudioSemantics(
        display_name="Direct Stream Copy (M4A/AAC)",
        extension="m4a",
        is_native=True,
        is_lossy_transcode=False,
        is_lossless_container=False,
        description=(
            "Direct container extraction (~128-256 kbps AAC). Native stream copy; "
            "broad Apple device compatibility."
        ),
    ),
    AudioFormat.AAC: AudioSemantics(
        display_name="AAC (ADTS Container)",
        extension="aac",
        is_native=False,
        is_lossy_transcode=True,
        is_lossless_container=False,
        description=(
            "Standalone ADTS AAC stream at selectable bitrates (128-320 kbps). "
            "Broad hardware decoder support."
        ),
    ),
    AudioFormat.MP3_320: AudioSemantics(
        display_name="MP3 320 kbps (High Compatibility)",
        extension="mp3",
        is_native=False,
        is_lossy_transcode=True,
        is_lossless_container=False,
        description=(
            "Lossy-to-lossy transcode at 320 kbps CBR. Does not increase acoustic "
            "fidelity of lossy source, but provides universal compatibility."
        ),
    ),
    AudioFormat.MP3_256: AudioSemantics(
        display_name="MP3 256 kbps (Balanced)",
        extension="mp3",
        is_native=False,
        is_lossy_transcode=True,
        is_lossless_container=False,
        description="Lossy-to-lossy transcode at 256 kbps CBR. Balanced storage and quality.",
    ),
    AudioFormat.MP3_192: AudioSemantics(
        display_name="MP3 192 kbps (Standard Compact)",
        extension="mp3",
        is_native=False,
        is_lossy_transcode=True,
        is_lossless_container=False,
        description="Lossy-to-lossy transcode at 192 kbps CBR. Good fidelity at moderate size.",
    ),
    AudioFormat.MP3_128: AudioSemantics(
        display_name="MP3 128 kbps (Compact)",
        extension="mp3",
        is_native=False,
        is_lossy_transcode=True,
        is_lossless_container=False,
        description="Lossy-to-lossy transcode at 128 kbps CBR for small file sizes.",
    ),
    AudioFormat.MP3_VBR: AudioSemantics(
        display_name="MP3 VBR V0 (Optimized)",
        extension="mp3",
        is_native=False,
        is_lossy_transcode=True,
        is_lossless_container=False,
        description="Variable bitrate (~245 kbps). High perceptual quality with reduced file size.",
    ),
    AudioFormat.FLAC: AudioSemantics(
        display_name="FLAC (Lossless Container)",
        extension="flac",
        is_native=False,
        is_lossy_transcode=False,
        is_lossless_container=True,
        description=(
            "Decodes source audio to PCM and encapsulates in FLAC. Does NOT restore "
            "frequencies discarded by source lossy compression, but prevents further "
            "codec compression artifacts."
        ),
    ),
    AudioFormat.WAV: AudioSemantics(
        display_name="WAV (Uncompressed PCM)",
        extension="wav",
        is_native=False,
        is_lossy_transcode=False,
        is_lossless_container=True,
        description=(
            "Decodes source audio to uncompressed 16-bit PCM WAV. Does NOT restore "
            "frequencies discarded by lossy source compression."
        ),
    ),
    AudioFormat.OGG: AudioSemantics(
        display_name="OGG Vorbis",
        extension="ogg",
        is_native=False,
        is_lossy_transcode=True,
        is_lossless_container=False,
        description=(
            "Open Vorbis audio container at selectable bitrates (128-320 kbps). "
            "Wide open-source and game/desktop player compatibility."
        ),
    ),
}

_FORMAT_SPEC_TABLE: dict[str, tuple[str, str, frozenset[str]]] = {
    "mp3_320": ("mp3", "320", frozenset({"320"})),
    "mp3_256": ("mp3", "256", frozenset({"256"})),
    "mp3_192": ("mp3", "192", frozenset({"192"})),
    "mp3_128": ("mp3", "128", frozenset({"128"})),
    "mp3_vbr": ("mp3", "v0", frozenset({"v0", "0"})),
    "mp3": ("mp3", "320", frozenset({"128", "192", "256", "320", "v0", "0"})),
    "m4a": ("m4a", "best", frozenset({"best", "native", "128", "192", "256", "320"})),
    "native_m4a": ("m4a", "best", frozenset({"best", "native", "128", "192", "256", "320"})),
    "aac": ("aac", "256", frozenset({"best", "128", "192", "256", "320"})),
    "opus": ("opus", "best", frozenset({"best", "native", "128", "192", "256", "320"})),
    "native_opus": ("opus", "best", frozenset({"best", "native", "128", "192", "256", "320"})),
    "ogg": ("ogg", "192", frozenset({"best", "128", "192", "256", "320"})),
    "flac": ("flac", "lossless", frozenset({"lossless", "best"})),
    "wav": ("wav", "lossless", frozenset({"lossless", "best"})),
    "mp4": ("mp4", "best", frozenset({"best", "lossless", "320"})),
}


def parse_and_validate_audio_target(
    target_format: AudioFormat | str,
    quality: str | None = None,
) -> tuple[str, str, str]:
    """Validates and normalizes target format and quality/bitrate into canonical tokens.

    Returns:
        Tuple of (base_codec, normalized_quality, canonical_format_code).

    Raises:
        ValueError: If target_format or quality is unsupported or incompatible.
    """
    if isinstance(target_format, AudioFormat):
        fmt_norm = target_format.value
    elif isinstance(target_format, str) and target_format.strip():
        fmt_norm = target_format.strip().lower()
    else:
        raise ValueError(f"Unsupported or empty target format: {target_format!r}")

    if fmt_norm not in _FORMAT_SPEC_TABLE:
        supported = ", ".join(sorted({"mp3", "m4a", "aac", "flac", "wav", "opus", "ogg"}))
        raise ValueError(
            f"Unsupported audio format '{target_format}'. Supported formats: {supported}."
        )

    base_codec, default_qual, allowed_quals = _FORMAT_SPEC_TABLE[fmt_norm]

    if quality is None or (isinstance(quality, str) and not quality.strip()):
        norm_q = default_qual
    else:
        q_raw = str(quality).strip().lower()
        if q_raw not in allowed_quals:
            allowed_display = ", ".join(sorted(allowed_quals))
            raise ValueError(
                f"Unsupported quality/bitrate '{quality}' for format '{fmt_norm}'. "
                f"Allowed values: {allowed_display}."
            )
        if base_codec == "mp3" and q_raw == "0":
            norm_q = "v0"
        elif base_codec in ("flac", "wav") and q_raw == "best":
            norm_q = "lossless"
        elif q_raw == "native":
            norm_q = "best"
        else:
            norm_q = q_raw

    if base_codec == "mp3":
        canonical_code = "mp3_vbr" if norm_q == "v0" else f"mp3_{norm_q}"
    else:
        canonical_code = base_codec

    return base_codec, norm_q, canonical_code


def parse_and_validate_video_target(
    container: VideoContainer | str,
    resolution: int | str | None = None,
    available_heights: list[int] | None = None,
) -> tuple[str, int | None]:
    """Validates video container and optional max target resolution without upscaling (M21/M22).

    Returns:
        Tuple of (canonical_container, validated_height_or_none).

    Raises:
        ValueError: If container/resolution is unsupported or exceeds available source heights.
    """
    if isinstance(container, VideoContainer):
        cont_norm = container.value
    elif isinstance(container, str) and container.strip():
        cont_norm = container.strip().lower()
    else:
        raise ValueError(f"Unsupported or empty video container: {container!r}")

    if cont_norm not in {c.value for c in VideoContainer}:
        supported = ", ".join(c.value for c in VideoContainer)
        raise ValueError(
            f"Unsupported video container '{container}'. Supported containers: {supported}."
        )

    parsed_height: int | None = None
    if resolution is not None and str(resolution).strip():
        res_str = str(resolution).strip().lower().rstrip("p")
        if res_str not in ("best", "auto", "native"):
            try:
                parsed_height = int(res_str)
            except ValueError as exc:
                raise ValueError(
                    f"Invalid video resolution '{resolution}'. Allowed heights: "
                    f"{', '.join(f'{h}p' for h in SUPPORTED_VIDEO_HEIGHTS)}."
                ) from exc
            if parsed_height not in SUPPORTED_VIDEO_HEIGHTS:
                raise ValueError(
                    f"Unsupported video resolution '{parsed_height}p'. Allowed heights: "
                    f"{', '.join(f'{h}p' for h in SUPPORTED_VIDEO_HEIGHTS)}."
                )
            if available_heights:
                max_source = max(available_heights)
                if parsed_height > max_source:
                    raise ValueError(
                        f"Requested resolution {parsed_height}p exceeds available source "
                        f"maximum ({max_source}p); upscaling is prohibited."
                    )

    return cont_norm, parsed_height


def classify_audio_conversion(
    target_format: str,
    target_quality: str | None = None,
    source_codec: str | None = None,
    source_bitrate_kbps: float | int | None = None,
    is_source_lossless: bool | None = None,
) -> dict[str, Any]:
    """Classifies conversion behavior and produces honest acoustic quality disclosures."""
    base_codec, norm_q, canonical_code = parse_and_validate_audio_target(
        target_format, target_quality
    )
    src_codec_norm = source_codec.strip().lower() if isinstance(source_codec, str) else ""

    if base_codec == "mp4":
        return {
            "target_format": canonical_code,
            "target_bitrate_kbps": norm_q,
            "classification": "video_passthrough",
            "will_upsample_bitrate": False,
            "is_lossy_to_lossless": False,
            "disclosure": "Preserves video and audio streams in an MP4 container.",
            "warning": None,
        }

    # Check direct stream copy eligibility for Opus and M4A
    if base_codec in ("opus", "m4a") and norm_q == "best":
        compatible = (
            not src_codec_norm
            or (base_codec == "opus" and "opus" in src_codec_norm)
            or (base_codec == "m4a" and ("aac" in src_codec_norm or "mp4a" in src_codec_norm))
        )
        if compatible:
            return {
                "target_format": canonical_code,
                "target_bitrate_kbps": norm_q,
                "classification": "direct_copy",
                "will_upsample_bitrate": False,
                "is_lossy_to_lossless": False,
                "disclosure": (
                    f"Direct Stream Copy to {base_codec.upper()} preserves original source audio "
                    "without re-encoding generation loss."
                ),
                "warning": None,
            }
        return {
            "target_format": canonical_code,
            "target_bitrate_kbps": norm_q,
            "classification": "lossy_transcode",
            "will_upsample_bitrate": False,
            "is_lossy_to_lossless": False,
            "disclosure": (
                f"Source codec ({src_codec_norm}) differs from {base_codec.upper()}, so FFmpeg "
                "must transcode instead of stream copying."
            ),
            "warning": (
                f"Source audio is {src_codec_norm}, so converting to {base_codec.upper()} "
                "requires lossy re-encoding."
            ),
        }

    if base_codec in ("flac", "wav"):
        if is_source_lossless is True:
            return {
                "target_format": canonical_code,
                "target_bitrate_kbps": norm_q,
                "classification": "lossless_encapsulation",
                "will_upsample_bitrate": False,
                "is_lossy_to_lossless": False,
                "disclosure": (
                    f"Preserves lossless source audio cleanly inside {base_codec.upper()}."
                ),
                "warning": None,
            }
        src_desc = (
            f"~{int(round(source_bitrate_kbps))} kbps {src_codec_norm or 'lossy'}"
            if source_bitrate_kbps
            else (src_codec_norm or "lossy streamed")
        )
        return {
            "target_format": canonical_code,
            "target_bitrate_kbps": norm_q,
            "classification": "lossless_encapsulation",
            "will_upsample_bitrate": False,
            "is_lossy_to_lossless": True,
            "disclosure": (
                f"Decodes {src_desc} audio to PCM and saves as {base_codec.upper()}; avoids new "
                "compression loss but cannot restore discarded high frequencies."
            ),
            "warning": (
                f"Lossy-to-{base_codec.upper()} encapsulation: does not increase fidelity or "
                f"restore frequencies lost in the {src_desc} source."
            ),
        }

    # Lossy transcode path (MP3, OGG, AAC, or bitrate-capped M4A/OPUS)
    numeric_target = 245 if norm_q == "v0" else (int(norm_q) if norm_q.isdigit() else None)
    will_upsample = bool(
        numeric_target is not None
        and source_bitrate_kbps is not None
        and source_bitrate_kbps > 0
        and numeric_target > float(source_bitrate_kbps) + 8.0
    )
    warning_msg: str | None = None
    if will_upsample and source_bitrate_kbps is not None:
        warning_msg = (
            f"Target bitrate ({norm_q.upper() if norm_q == 'v0' else f'{norm_q} kbps'}) "
            f"exceeds source bitrate (~{int(round(source_bitrate_kbps))} kbps); re-encoding "
            "cannot recover lost acoustic detail."
        )

    bitrate_label = "VBR V0 (~245 kbps)" if norm_q == "v0" else f"{norm_q} kbps"
    return {
        "target_format": canonical_code,
        "target_bitrate_kbps": norm_q,
        "classification": "lossy_transcode",
        "will_upsample_bitrate": will_upsample,
        "is_lossy_to_lossless": False,
        "disclosure": (
            f"Lossy transcode to {base_codec.upper()} at {bitrate_label}. Preserves device "
            "compatibility without enhancing source quality."
        ),
        "warning": warning_msg,
    }


class DownloadProfile(str, Enum):
    """Supported user-selectable download profiles."""

    AUDIOPHILE = "audiophile"
    STANDARD = "standard"
    SPACE_SAVER = "space_saver"
    RAW_VIDEO = "raw_video"


class ProfileSemantics(NamedTuple):
    """Accurate description of a download profile's media specifications."""

    name: str
    display_name: str
    description: str
    extension: str
    is_video: bool
    audio_format: AudioFormat | str
    bitrate_kbps: str | None


PROFILE_TAXONOMY: dict[DownloadProfile, ProfileSemantics] = {
    DownloadProfile.AUDIOPHILE: ProfileSemantics(
        name="audiophile",
        display_name="Audiophile",
        description="Lossless FLAC extraction preserving original source acoustic quality.",
        extension="flac",
        is_video=False,
        audio_format=AudioFormat.FLAC,
        bitrate_kbps=None,
    ),
    DownloadProfile.STANDARD: ProfileSemantics(
        name="standard",
        display_name="Standard",
        description="Universal compatibility MP3 transcode at 320 kbps CBR.",
        extension="mp3",
        is_video=False,
        audio_format=AudioFormat.MP3_320,
        bitrate_kbps="320",
    ),
    DownloadProfile.SPACE_SAVER: ProfileSemantics(
        name="space_saver",
        display_name="Space Saver",
        description="Lightweight and efficient M4A/AAC audio transcode at 128 kbps.",
        extension="m4a",
        is_video=False,
        audio_format="m4a",
        bitrate_kbps="128",
    ),
    DownloadProfile.RAW_VIDEO: ProfileSemantics(
        name="raw_video",
        display_name="Raw Video",
        description="Preserves full video and audio stream in an MP4 container.",
        extension="mp4",
        is_video=True,
        audio_format="mp4",
        bitrate_kbps=None,
    ),
}


class JobStatus(str, Enum):
    """Lifecycle states for download and conversion jobs."""

    QUEUED = "queued"
    FETCHING_METADATA = "fetching_metadata"
    DOWNLOADING = "downloading"
    CONVERTING = "converting"
    TAGGING = "tagging"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    EXPIRED = "expired"


class ErrorCode(str, Enum):
    """Standardized API and engine error codes."""

    INVALID_URL = "INVALID_URL"
    INVALID_FORMAT = "INVALID_FORMAT"
    SSRF_VIOLATION = "SSRF_VIOLATION"
    JOB_NOT_FOUND = "JOB_NOT_FOUND"
    STORAGE_LIMIT_EXCEEDED = "STORAGE_LIMIT_EXCEEDED"
    EXTRACTION_FAILED = "EXTRACTION_FAILED"
    FFMPEG_NOT_FOUND = "FFMPEG_NOT_FOUND"
    DOWNLOAD_CANCELLED = "DOWNLOAD_CANCELLED"
    RATE_LIMIT_EXCEEDED = "RATE_LIMIT_EXCEEDED"
    QUEUE_FULL = "QUEUE_FULL"
    UNSUPPORTED_MEDIA = "UNSUPPORTED_MEDIA"
    FILE_TOO_LARGE = "FILE_TOO_LARGE"
    CONFLICT = "CONFLICT"
    CIRCUIT_BREAKER_OPEN = "CIRCUIT_BREAKER_OPEN"
    INTERNAL_ERROR = "INTERNAL_ERROR"
