"""Auralis Media Processing and Audio Tagging Engine.

Provides metadata injection, cover artwork embedding across MP3, M4A, FLAC, and Opus,
and safe FFmpeg audio conversion without shell execution.
"""

import base64
import logging
import re
import subprocess
from pathlib import Path

from mutagen.flac import FLAC, Picture
from mutagen.id3 import APIC, ID3, TALB, TDRC, TIT2, TPE1, TRCK, TYER, ID3NoHeaderError
from mutagen.mp4 import MP4, MP4Cover
from mutagen.oggopus import OggOpus
from mutagen.oggvorbis import OggVorbis
from mutagen.wave import WAVE

from app.core.constants import (
    AudioFormat,
    VideoContainer,
    parse_and_validate_audio_target,
    parse_and_validate_video_target,
)
from app.engine.ffmpeg_locator import get_ffmpeg_path

logger = logging.getLogger(__name__)


def _validate_local_ffmpeg_input(input_file: Path) -> Path:
    """Ensures FFmpeg inputs are local regular files (no URI or flag injection)."""
    raw_str = str(input_file).replace("\\", "/")
    if (
        "://" in raw_str
        or re.match(r"^[a-zA-Z]{2,}:/", raw_str)
        or raw_str.lstrip().startswith("-")
    ):
        raise ValueError(f"FFmpeg input must be a local regular file path, got: {input_file!r}")
    if not input_file.exists():
        raise FileNotFoundError(f"Input file does not exist: {input_file}")
    if not input_file.is_file():
        raise ValueError(f"FFmpeg input must be a local regular file: {input_file}")
    return input_file.resolve()


def convert_audio(
    input_file: Path,
    output_file: Path,
    target_format: AudioFormat | str,
    quality_kbps: str | None = None,
) -> Path:
    """Transcodes an input audio/video file to the specified audio format using FFmpeg.

    Executes strictly with shell=False and rejects unsupported targets with ValueError.

    Args:
        input_file: Source audio or video file.
        output_file: Target output audio file path.
        target_format: AudioFormat enum or string (e.g. 'mp3_320', 'flac', 'opus', 'ogg', 'aac').
        quality_kbps: Optional bitrate/quality selector (e.g. '128', '192', '256', '320', 'v0').

    Returns:
        Path to the converted output file.

    Raises:
        ValueError: If target_format or quality_kbps is unsupported or invalid.
        RuntimeError: If FFmpeg transcode fails.
        FileNotFoundError: If input file is missing.
    """
    resolved_input = _validate_local_ffmpeg_input(input_file)

    base_codec, norm_q, _ = parse_and_validate_audio_target(target_format, quality_kbps)
    ffmpeg_bin = get_ffmpeg_path()
    output_file.parent.mkdir(parents=True, exist_ok=True)

    # Base command: overwrite output, disable stdin interaction, restrict to local file/pipe
    cmd: list[str] = [
        ffmpeg_bin,
        "-y",
        "-nostdin",
        "-protocol_whitelist",
        "file,pipe",
        "-i",
        str(resolved_input),
        "-vn",
    ]

    if base_codec == "mp3":
        cmd.extend(["-c:a", "libmp3lame"])
        if norm_q == "v0":
            cmd.extend(["-q:a", "0"])
        else:
            cmd.extend(["-b:a", f"{norm_q}k"])
    elif base_codec == "flac":
        cmd.extend(["-c:a", "flac"])
    elif base_codec == "wav":
        cmd.extend(["-c:a", "pcm_s16le"])
    elif base_codec == "opus":
        bitrate = "160k" if norm_q in ("best", "native") else f"{norm_q}k"
        cmd.extend(["-c:a", "libopus", "-b:a", bitrate])
    elif base_codec == "ogg":
        bitrate = "192k" if norm_q in ("best", "native") else f"{norm_q}k"
        cmd.extend(["-c:a", "libvorbis", "-b:a", bitrate])
    elif base_codec == "m4a":
        bitrate = "256k" if norm_q in ("best", "native") else f"{norm_q}k"
        cmd.extend(["-c:a", "aac", "-b:a", bitrate])
    elif base_codec == "aac":
        bitrate = "256k" if norm_q in ("best", "native") else f"{norm_q}k"
        cmd.extend(["-c:a", "aac", "-b:a", bitrate, "-f", "adts"])
    else:
        raise ValueError(f"Unsupported audio conversion target: {target_format!r}")

    cmd.append(str(output_file))

    logger.debug("Executing FFmpeg conversion: %s", " ".join(cmd))
    result = subprocess.run(  # noqa: S603
        cmd,
        capture_output=True,
        text=True,
        check=False,
        shell=False,
        timeout=180,
    )

    if result.returncode != 0:
        logger.error("FFmpeg conversion failed: %s", result.stderr)
        raise RuntimeError(f"FFmpeg conversion failed: {result.stderr.strip()}")

    return output_file


def probe_media_info_with_ffmpeg(input_file: Path) -> dict[str, int | bool | None]:
    """Probes local media file container streams via FFmpeg without ffprobe dependency."""
    resolved_input = _validate_local_ffmpeg_input(input_file)
    ffmpeg_bin = get_ffmpeg_path()
    probe = subprocess.run(  # noqa: S603
        [
            ffmpeg_bin,
            "-nostdin",
            "-protocol_whitelist",
            "file,pipe",
            "-i",
            str(resolved_input),
        ],
        capture_output=True,
        text=True,
        check=False,
        shell=False,
        timeout=15,
    )
    stderr = probe.stderr or ""
    has_video = "Video:" in stderr
    has_audio = "Audio:" in stderr
    height: int | None = None
    for line in stderr.splitlines():
        if "Video:" in line:
            match = re.search(r"\b(\d{2,5})x(\d{2,5})\b", line)
            if match:
                height = int(match.group(2))
                break
    return {
        "has_video": has_video,
        "has_audio": has_audio,
        "height": height,
        "recognized": has_video or has_audio,
    }


def remux_or_convert_video(
    input_file: Path,
    output_file: Path,
    target_container: VideoContainer | str,
    max_height: int | str | None = None,
    source_height: int | None = None,
) -> Path:
    """Remuxes or safely downscales a local video file with anti-upscaling and SAR/DAR safety.

    Prefers stream-copy (-c copy) when compatible and not downscaling; enforces
    -protocol_whitelist file,pipe, -nostdin, shell=False, and rejects requests above source height.
    """
    resolved_input = _validate_local_ffmpeg_input(input_file)
    avail = [source_height] if source_height is not None and source_height > 0 else None
    cont_norm, parsed_height = parse_and_validate_video_target(
        target_container, max_height, available_heights=avail
    )

    effective_src_height = source_height
    if effective_src_height is None and parsed_height is not None:
        probed = probe_media_info_with_ffmpeg(resolved_input)
        probed_h = probed.get("height")
        if isinstance(probed_h, int) and probed_h > 0:
            effective_src_height = probed_h
            parse_and_validate_video_target(
                cont_norm, parsed_height, available_heights=[effective_src_height]
            )

    ffmpeg_bin = get_ffmpeg_path()
    output_file.parent.mkdir(parents=True, exist_ok=True)
    src_ext = resolved_input.suffix.lower().lstrip(".")

    needs_downscale = bool(
        parsed_height is not None
        and effective_src_height is not None
        and effective_src_height > parsed_height
    )
    can_try_copy = not needs_downscale and (
        (cont_norm in ("mp4", "mkv") and src_ext in ("mp4", "mov", "mkv", "m4v"))
        or (cont_norm == "webm" and src_ext == "webm")
    )

    if can_try_copy:
        copy_cmd: list[str] = [
            ffmpeg_bin,
            "-y",
            "-nostdin",
            "-protocol_whitelist",
            "file,pipe",
            "-i",
            str(resolved_input),
            "-c",
            "copy",
        ]
        if cont_norm == "mp4":
            copy_cmd.extend(["-movflags", "+faststart"])
        copy_cmd.append(str(output_file))

        copy_res = subprocess.run(  # noqa: S603
            copy_cmd,
            capture_output=True,
            text=True,
            check=False,
            shell=False,
            timeout=300,
        )
        if copy_res.returncode == 0 and output_file.exists() and output_file.stat().st_size > 0:
            return output_file

    # Re-encode / downscale path: never upscale and always preserve SAR/DAR
    vf_filter = (
        f"scale=-2:min(ih,{parsed_height}),setsar=sar"
        if parsed_height is not None
        else "setsar=sar"
    )
    transcode_cmd: list[str] = [
        ffmpeg_bin,
        "-y",
        "-nostdin",
        "-protocol_whitelist",
        "file,pipe",
        "-i",
        str(resolved_input),
        "-vf",
        vf_filter,
    ]
    if cont_norm == "webm":
        transcode_cmd.extend(["-c:v", "libvpx-vp9", "-crf", "30", "-b:v", "0", "-c:a", "libopus"])
    else:
        transcode_cmd.extend(["-c:v", "libx264", "-preset", "medium", "-c:a", "aac"])
        if cont_norm == "mp4":
            transcode_cmd.extend(["-movflags", "+faststart"])
    transcode_cmd.append(str(output_file))

    result = subprocess.run(  # noqa: S603
        transcode_cmd,
        capture_output=True,
        text=True,
        check=False,
        shell=False,
        timeout=300,
    )
    if result.returncode != 0:
        logger.error("FFmpeg video processing failed: %s", result.stderr)
        raise RuntimeError(f"FFmpeg video processing failed: {result.stderr.strip()}")
    return output_file


def _detect_image_mime(image_path: Path) -> str:
    """Infers MIME type from image file extension."""
    ext = image_path.suffix.lower()
    if ext in (".jpg", ".jpeg"):
        return "image/jpeg"
    elif ext == ".png":
        return "image/png"
    elif ext == ".webp":
        return "image/webp"
    return "image/jpeg"


def tag_audio_file(
    file_path: Path,
    title: str,
    artist: str = "Unknown Artist",
    album: str | None = None,
    track_number: int | None = None,
    artwork_path: Path | None = None,
    year: int | str | None = None,
) -> bool:
    """Injects metadata tags and embeds cover art into an audio file.

    Supports MP3 (ID3v2.3), M4A (MP4/AAC), FLAC, Ogg/Opus, and WAV (RIFF/ID3).

    Returns:
        True if tagging succeeded or was partially applied; False on error.
    """
    if not file_path.exists():
        logger.warning("Tagging skipped; file not found: %s", file_path)
        return False

    album_title = album or title
    ext = file_path.suffix.lower()

    artwork_data: bytes | None = None
    mime_type = "image/jpeg"
    if artwork_path and artwork_path.exists():
        try:
            artwork_data = artwork_path.read_bytes()
            mime_type = _detect_image_mime(artwork_path)
        except Exception as e:
            logger.warning("Could not read artwork file '%s': %s", artwork_path, e)

    try:
        if ext == ".mp3":
            _tag_mp3(
                file_path,
                title,
                artist,
                album_title,
                track_number,
                artwork_data,
                mime_type,
                year,
            )
        elif ext in (".m4a", ".mp4"):
            _tag_m4a(
                file_path,
                title,
                artist,
                album_title,
                track_number,
                artwork_data,
                year,
            )
        elif ext == ".flac":
            _tag_flac(
                file_path,
                title,
                artist,
                album_title,
                track_number,
                artwork_data,
                mime_type,
                year,
            )
        elif ext == ".opus":
            _tag_vorbis_container(
                OggOpus,
                file_path,
                title,
                artist,
                album_title,
                track_number,
                artwork_data,
                mime_type,
                year,
            )
        elif ext == ".ogg":
            _tag_vorbis_container(
                OggVorbis,
                file_path,
                title,
                artist,
                album_title,
                track_number,
                artwork_data,
                mime_type,
                year,
            )
        elif ext == ".wav":
            _tag_wav(
                file_path,
                title,
                artist,
                album_title,
                track_number,
                artwork_data,
                mime_type,
                year,
            )
        elif ext == ".aac":
            # Raw ADTS .aac lacks native MP4/ID3 atom frames; preserve clean ADTS sync frames.
            logger.debug(
                "Preserving raw ADTS .aac stream '%s' without container metadata header injection.",
                file_path,
            )
        return True
    except Exception as e:
        logger.warning("Failed to tag audio file '%s': %s", file_path, e)
        return False


def _tag_mp3(
    file_path: Path,
    title: str,
    artist: str,
    album: str,
    track_number: int | None,
    artwork_data: bytes | None,
    mime_type: str,
    year: int | str | None = None,
) -> None:
    try:
        tags = ID3(str(file_path))
    except ID3NoHeaderError:
        tags = ID3()

    tags.add(TIT2(encoding=3, text=title))
    tags.add(TPE1(encoding=3, text=artist))
    tags.add(TALB(encoding=3, text=album))

    if track_number is not None:
        tags.add(TRCK(encoding=3, text=str(track_number)))

    if year is not None:
        tags.add(TYER(encoding=3, text=str(year)))
        tags.add(TDRC(encoding=3, text=str(year)))

    if artwork_data:
        tags.add(
            APIC(
                encoding=3,
                mime=mime_type,
                type=3,  # Front cover
                desc="Cover",
                data=artwork_data,
            )
        )

    tags.save(str(file_path), v2_version=3)


def _tag_wav(
    file_path: Path,
    title: str,
    artist: str,
    album: str,
    track_number: int | None,
    artwork_data: bytes | None,
    mime_type: str,
    year: int | str | None = None,
) -> None:
    audio = WAVE(str(file_path))
    if audio.tags is None:
        audio.add_tags()

    audio.tags.add(TIT2(encoding=3, text=title))
    audio.tags.add(TPE1(encoding=3, text=artist))
    audio.tags.add(TALB(encoding=3, text=album))

    if track_number is not None:
        audio.tags.add(TRCK(encoding=3, text=str(track_number)))

    if year is not None:
        audio.tags.add(TYER(encoding=3, text=str(year)))

    if artwork_data:
        audio.tags.add(
            APIC(
                encoding=3,
                mime=mime_type,
                type=3,  # Front cover
                desc="Cover",
                data=artwork_data,
            )
        )

    audio.save()


def _convert_webp_to_jpeg(image_data: bytes) -> bytes | None:
    """Converts WebP image bytes to JPEG bytes in memory for M4A/MP4 compatibility (MED-01)."""
    if not image_data:
        return None
    try:
        import io

        from PIL import Image

        with Image.open(io.BytesIO(image_data)) as img:
            # Handle RGBA/transparency: composite onto clean white background
            if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
                background = Image.new("RGB", img.size, (255, 255, 255))
                rgba_img = img.convert("RGBA")
                background.paste(rgba_img, mask=rgba_img.split()[-1])
                rgb_img = background
            elif img.mode != "RGB":
                rgb_img = img.convert("RGB")
            else:
                rgb_img = img

            out_io = io.BytesIO()
            rgb_img.save(out_io, format="JPEG", quality=90)
            return out_io.getvalue()
    except Exception as e:
        logger.warning("Failed in-memory WebP to JPEG conversion: %s", e)
        return None


def _tag_m4a(
    file_path: Path,
    title: str,
    artist: str,
    album: str,
    track_number: int | None,
    artwork_data: bytes | None,
    year: int | str | None = None,
) -> None:
    audio = MP4(str(file_path))
    audio["\xa9nam"] = [title]
    audio["\xa9ART"] = [artist]
    audio["\xa9alb"] = [album]

    if track_number is not None:
        audio["trkn"] = [(track_number, 0)]

    if year is not None:
        audio["\xa9day"] = [str(year)]

    if artwork_data:
        if artwork_data.startswith(b"\x89PNG"):
            image_format = MP4Cover.FORMAT_PNG
            audio["covr"] = [MP4Cover(artwork_data, imageformat=image_format)]
        elif artwork_data.startswith(b"\xff\xd8\xff") or artwork_data.startswith(b"\xff\xd8"):
            image_format = MP4Cover.FORMAT_JPEG
            audio["covr"] = [MP4Cover(artwork_data, imageformat=image_format)]
        elif (
            artwork_data.startswith(b"RIFF")
            and len(artwork_data) >= 12
            and artwork_data[8:12] == b"WEBP"
        ):
            converted_jpeg = _convert_webp_to_jpeg(artwork_data)
            if converted_jpeg:
                audio["covr"] = [MP4Cover(converted_jpeg, imageformat=MP4Cover.FORMAT_JPEG)]
            else:
                logger.warning(
                    "WebP artwork conversion to JPEG failed for M4A cover tagging on '%s'.",
                    file_path,
                )
        else:
            logger.warning(
                "Unsupported image magic bytes for M4A cover tagging on '%s'.", file_path
            )

    audio.save()


def _tag_flac(
    file_path: Path,
    title: str,
    artist: str,
    album: str,
    track_number: int | None,
    artwork_data: bytes | None,
    mime_type: str,
    year: int | str | None = None,
) -> None:
    audio = FLAC(str(file_path))
    audio["title"] = [title]
    audio["artist"] = [artist]
    audio["album"] = [album]

    if track_number is not None:
        audio["tracknumber"] = [str(track_number)]

    if year is not None:
        audio["date"] = [str(year)]

    if artwork_data:
        picture = Picture()
        picture.type = 3  # Front cover
        picture.mime = mime_type
        picture.desc = "Cover"
        picture.data = artwork_data
        audio.clear_pictures()
        audio.add_picture(picture)

    audio.save()


def _tag_vorbis_container(
    container_cls: type[OggOpus] | type[OggVorbis],
    file_path: Path,
    title: str,
    artist: str,
    album: str,
    track_number: int | None,
    artwork_data: bytes | None,
    mime_type: str,
    year: int | str | None = None,
) -> None:
    audio = container_cls(str(file_path))
    audio["title"] = [title]
    audio["artist"] = [artist]
    audio["album"] = [album]

    if track_number is not None:
        audio["tracknumber"] = [str(track_number)]

    if year is not None:
        audio["date"] = [str(year)]

    if artwork_data:
        pic = Picture()
        pic.type = 3
        pic.mime = mime_type
        pic.desc = "Cover"
        pic.data = artwork_data
        # Ogg Opus and Vorbis both store METADATA_BLOCK_PICTURE base64-encoded
        encoded_pic = base64.b64encode(pic.write()).decode("ascii")
        audio["metadata_block_picture"] = [encoded_pic]

    audio.save()


def _tag_opus(
    file_path: Path,
    title: str,
    artist: str,
    album: str,
    track_number: int | None,
    artwork_data: bytes | None,
    mime_type: str,
    year: int | str | None = None,
) -> None:
    _tag_vorbis_container(
        OggOpus, file_path, title, artist, album, track_number, artwork_data, mime_type, year
    )
