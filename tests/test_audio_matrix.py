"""TDD Tests for M19 — Complete Audio Codec and Bitrate Matrix.

Verifies end-to-end support across all 7 audio formats (MP3, M4A, AAC, FLAC, WAV, OPUS, OGG),
selectable bitrates (128, 192, 256, 320 kbps, VBR V0, lossless/native), Mutagen tagging,
stream copy remuxing, shared MEDIA_EXTENSIONS, and HTTP MIME delivery headers.
"""

import io
import math
import struct
import subprocess
import wave
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from mutagen.flac import FLAC
from mutagen.id3 import ID3
from mutagen.mp4 import MP4
from mutagen.oggopus import OggOpus
from mutagen.oggvorbis import OggVorbis
from mutagen.wave import WAVE
from PIL import Image
from yt_dlp.postprocessor.ffmpeg import FFmpegExtractAudioPP

from app.core.config import settings
from app.core.constants import (
    AUDIO_TAXONOMY,
    MEDIA_EXTENSIONS,
    AudioFormat,
)
from app.db.database import get_db, get_db_read, get_db_write
from app.db.repository import create_job, get_job, init_db, update_job_status
from app.engine.archive_packager import MEDIA_EXTENSIONS as ARCHIVE_MEDIA_EXTENSIONS
from app.engine.audio_tagger import convert_audio, tag_audio_file
from app.engine.ffmpeg_locator import get_ffmpeg_path
from app.engine.ytdlp_engine import build_ydl_options
from app.main import app
from app.services.job_manager import JobManager

client = TestClient(app)


def _write_test_tone_wav(wav_path: Path, duration_sec: float = 0.25) -> None:
    """Generates a real playable mono 44.1kHz PCM WAV test tone."""
    sample_rate = 44100
    n_frames = int(sample_rate * duration_sec)
    freq = 440.0
    with wave.open(str(wav_path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        frames = bytearray()
        for i in range(n_frames):
            sample = int(12000 * math.sin(2.0 * math.pi * freq * i / sample_rate))
            frames.extend(struct.pack("<h", sample))
        wf.writeframes(bytes(frames))


def _write_test_cover_jpg(img_path: Path) -> None:
    img = Image.new("RGB", (64, 64), color=(99, 102, 241))
    buf = io.BytesIO()
    img.save(buf, format="JPEG")
    img_path.write_bytes(buf.getvalue())


class TestAudioTaxonomyAndExtensions:
    """Verifies M19 taxonomy enums and centralized MEDIA_EXTENSIONS."""

    def test_all_seven_audio_codecs_present_in_enum_and_taxonomy(self) -> None:
        expected_formats = [
            AudioFormat.NATIVE_OPUS,
            AudioFormat.NATIVE_M4A,
            AudioFormat.AAC,
            AudioFormat.MP3_320,
            AudioFormat.MP3_256,
            AudioFormat.MP3_192,
            AudioFormat.MP3_128,
            AudioFormat.MP3_VBR,
            AudioFormat.FLAC,
            AudioFormat.WAV,
            AudioFormat.OGG,
        ]
        for fmt in expected_formats:
            assert fmt in AUDIO_TAXONOMY

    def test_shared_media_extensions_consistent(self) -> None:
        assert MEDIA_EXTENSIONS == ARCHIVE_MEDIA_EXTENSIONS
        for ext in (".mp3", ".m4a", ".aac", ".opus", ".ogg", ".flac", ".wav", ".mp4", ".mkv"):
            assert ext in MEDIA_EXTENSIONS


class TestYtdlpCodecAndBitrateOptions:
    """Verifies yt-dlp option assembly for all 7 codecs and selectable bitrates."""

    @pytest.mark.parametrize(
        ("target_format", "quality", "expected_codec", "expected_pp_quality"),
        [
            ("mp3_128", "128", "mp3", "128"),
            ("mp3_192", "192", "mp3", "192"),
            ("mp3_256", "256", "mp3", "256"),
            ("mp3_320", "320", "mp3", "320"),
            ("mp3_vbr", "v0", "mp3", "0"),
            ("mp3", "192", "mp3", "192"),
            ("ogg", "192", "vorbis", "192"),
            ("ogg", "320", "vorbis", "320"),
            ("aac", "256", "aac", "256"),
            ("aac", "128", "aac", "128"),
            ("m4a", "192", "m4a", "192"),
            ("opus", "192", "opus", "192"),
            ("flac", "lossless", "flac", None),
            ("wav", "lossless", "wav", None),
        ],
    )
    def test_build_ydl_options_codec_and_bitrate_matrix(
        self,
        tmp_path: Path,
        target_format: str,
        quality: str,
        expected_codec: str,
        expected_pp_quality: str | None,
    ) -> None:
        opts = build_ydl_options(
            job_id="matrix_job",
            temp_dir=tmp_path,
            target_format=target_format,
            quality=quality,
        )
        extract_pp = [
            pp for pp in opts.get("postprocessors", []) if pp.get("key") == "FFmpegExtractAudio"
        ]
        assert len(extract_pp) == 1
        assert extract_pp[0]["preferredcodec"] == expected_codec
        if expected_pp_quality is None:
            assert "preferredquality" not in extract_pp[0]
        else:
            assert extract_pp[0]["preferredquality"] == expected_pp_quality

    @pytest.mark.parametrize(("target_format", "quality"), [("opus", "best"), ("m4a", "best")])
    def test_native_stream_copy_omits_bitrate_override(
        self, tmp_path: Path, target_format: str, quality: str
    ) -> None:
        """Native M4A/Opus modes omit preferredquality so yt-dlp copies matching streams."""
        opts = build_ydl_options(
            job_id="native_copy",
            temp_dir=tmp_path,
            target_format=target_format,
            quality=quality,
        )
        extract_pp = [
            pp for pp in opts.get("postprocessors", []) if pp.get("key") == "FFmpegExtractAudio"
        ]
        assert len(extract_pp) == 1
        assert "preferredquality" not in extract_pp[0]


class TestRealFfmpegAndMutagenIntegration:
    """Real local ffmpeg.exe + Mutagen conversion and tagging tests across all 7 formats."""

    @pytest.mark.parametrize(
        ("target_format", "quality_kbps", "ext"),
        [
            ("mp3_128", "128", ".mp3"),
            ("mp3_192", "192", ".mp3"),
            ("mp3_256", "256", ".mp3"),
            ("mp3_320", "320", ".mp3"),
            ("mp3_vbr", "v0", ".mp3"),
            ("m4a", "192", ".m4a"),
            ("aac", "192", ".aac"),
            ("flac", None, ".flac"),
            ("wav", None, ".wav"),
            ("opus", "128", ".opus"),
            ("ogg", "192", ".ogg"),
        ],
    )
    def test_real_ffmpeg_conversion_and_mutagen_tagging_all_codecs(
        self,
        tmp_path: Path,
        target_format: str,
        quality_kbps: str | None,
        ext: str,
    ) -> None:
        wav_src = tmp_path / "tone.wav"
        cover_jpg = tmp_path / "cover.jpg"
        _write_test_tone_wav(wav_src)
        _write_test_cover_jpg(cover_jpg)

        out_file = tmp_path / f"converted_{target_format}_{quality_kbps or 'na'}{ext}"
        convert_audio(wav_src, out_file, target_format=target_format, quality_kbps=quality_kbps)

        assert out_file.exists()
        assert out_file.stat().st_size > 0

        # Tag metadata and cover artwork across every format without error
        tagged = tag_audio_file(
            file_path=out_file,
            title="Matrix Signal",
            artist="SONORA Lab",
            album="Batch 01",
            track_number=2,
            artwork_path=cover_jpg,
            year=2026,
        )
        assert tagged is True

        # Verify container integrity and metadata via Mutagen + ADTS frame inspection
        if ext == ".mp3":
            audio = ID3(str(out_file))
            assert str(audio["TIT2"]) == "Matrix Signal"
            assert str(audio["TPE1"]) == "SONORA Lab"
        elif ext == ".m4a":
            audio_m4a = MP4(str(out_file))
            assert audio_m4a["\xa9nam"] == ["Matrix Signal"]
            assert len(audio_m4a["covr"]) == 1
        elif ext == ".flac":
            audio_flac = FLAC(str(out_file))
            assert audio_flac["title"] == ["Matrix Signal"]
            assert len(audio_flac.pictures) == 1
        elif ext == ".opus":
            audio_opus = OggOpus(str(out_file))
            assert audio_opus["title"] == ["Matrix Signal"]
            assert "metadata_block_picture" in audio_opus
        elif ext == ".ogg":
            audio_ogg = OggVorbis(str(out_file))
            assert audio_ogg["title"] == ["Matrix Signal"]
            assert audio_ogg["artist"] == ["SONORA Lab"]
            assert "metadata_block_picture" in audio_ogg
        elif ext == ".wav":
            audio_wav = WAVE(str(out_file))
            assert audio_wav.tags is not None
            assert str(audio_wav.tags["TIT2"]) == "Matrix Signal"
        elif ext == ".aac":
            raw_bytes = out_file.read_bytes()
            # ADTS syncword 0xFFFx preserved cleanly (not corrupted by ID3/MP4 headers)
            assert raw_bytes[0] == 0xFF and (raw_bytes[1] & 0xF0) == 0xF0

        # Confirm FFmpeg decodes the final tagged output cleanly
        ffmpeg_bin = get_ffmpeg_path()
        probe = subprocess.run(  # noqa: S603
            [ffmpeg_bin, "-v", "error", "-i", str(out_file), "-f", "null", "-"],
            capture_output=True,
            text=True,
            shell=False,
            check=False,
        )
        assert probe.returncode == 0, probe.stderr

    def test_real_ytdlp_postprocessor_direct_stream_copy_opus_from_webm(
        self, tmp_path: Path
    ) -> None:
        """FFmpegExtractAudioPP remuxes matching WebM Opus audio into .opus via stream copy."""
        wav_src = tmp_path / "tone.wav"
        webm_src = tmp_path / "source.webm"
        _write_test_tone_wav(wav_src)

        ffmpeg_bin = get_ffmpeg_path()
        encode_res = subprocess.run(  # noqa: S603
            [ffmpeg_bin, "-y", "-nostdin", "-i", str(wav_src), "-c:a", "libopus", str(webm_src)],
            capture_output=True,
            text=True,
            shell=False,
            check=False,
        )
        assert encode_res.returncode == 0, encode_res.stderr

        opts = build_ydl_options(
            job_id="stream_copy_opus",
            temp_dir=tmp_path,
            target_format="opus",
            quality="best",
        )
        extract_pp_cfg = next(
            pp for pp in opts["postprocessors"] if pp["key"] == "FFmpegExtractAudio"
        )
        assert "preferredquality" not in extract_pp_cfg

        pp = FFmpegExtractAudioPP(
            preferredcodec=extract_pp_cfg["preferredcodec"],
            preferredquality=extract_pp_cfg.get("preferredquality"),
        )
        # Provide minimal downloader context with ffmpeg location
        pp._downloader = MagicMock()
        pp._downloader.params = {"ffmpeg_location": str(Path(ffmpeg_bin).parent)}
        _, updated_info = pp.run({"filepath": str(webm_src), "ext": "webm"})

        out_opus = Path(updated_info["filepath"])
        assert out_opus.suffix == ".opus"
        assert out_opus.exists()

    @patch("app.services.job_manager.execute_download")
    def test_job_manager_delivers_valid_aac_adts_artifact(
        self, mock_exec: MagicMock, temp_db_path: Path
    ) -> None:
        """Requesting 'aac' converts extracted M4A into standalone .aac ADTS output."""
        def fake_aac_dl(job_id, url, temp_dir, **kwargs):
            wav_src = temp_dir / "tone.wav"
            m4a_out = temp_dir / "Track AAC.m4a"
            _write_test_tone_wav(wav_src)
            convert_audio(wav_src, m4a_out, target_format="m4a", quality_kbps="192")
            wav_src.unlink()
            return {"title": "Track AAC", "uploader": "SONORA"}

        mock_exec.side_effect = fake_aac_dl

        with patch.object(settings, "DB_PATH", temp_db_path):
            with get_db() as conn:
                init_db(conn)
            mgr = JobManager(max_workers=1)
            try:
                mock_addr = [(2, 1, 6, "", ("93.184.216.34", 443))]
                with patch("socket.getaddrinfo", return_value=mock_addr):
                    job_id = mgr.submit_job(
                        url="https://www.youtube.com/watch?v=BaW_jenozKc",
                        target_format="aac",
                        quality="192",
                    )
                ctx = mgr.get_active_context(job_id)
                if ctx and ctx.future:
                    ctx.future.result(timeout=10)
                with get_db_read() as conn:
                    job = get_job(conn, job_id)
            finally:
                mgr.shutdown(wait=True)

        assert job is not None
        assert job["status"] == "completed"
        assert job["format"] == "aac"
        assert job["quality"] == "192"
        delivered = Path(job["file_path"])
        assert delivered.suffix == ".aac"
        assert delivered.exists()
        raw = delivered.read_bytes()
        assert raw[0] == 0xFF and (raw[1] & 0xF0) == 0xF0


class TestDownloadMimeDeliveryMatrix:
    """Verifies HTTP Content-Type MIME headers for all 7 audio formats and video containers."""

    @pytest.mark.parametrize(
        ("filename", "expected_mime"),
        [
            ("track.mp3", "audio/mpeg"),
            ("track.m4a", "audio/mp4"),
            ("track.aac", "audio/aac"),
            ("track.flac", "audio/flac"),
            ("track.wav", "audio/wav"),
            ("track.opus", "audio/opus"),
            ("track.ogg", "audio/ogg"),
            ("clip.mp4", "video/mp4"),
            ("clip.mkv", "video/x-matroska"),
            ("clip.webm", "video/webm"),
        ],
    )
    def test_download_file_mime_headers(
        self, tmp_path: Path, filename: str, expected_mime: str
    ) -> None:
        local_client = TestClient(app)
        session_res = local_client.get("/")
        assert session_res.status_code == 200
        session_id = local_client.cookies.get(settings.SESSION_COOKIE_NAME)

        completed_dir = settings.COMPLETED_DIR / "mime_test_job"
        completed_dir.mkdir(parents=True, exist_ok=True)
        artifact = completed_dir / filename
        artifact.write_bytes(b"dummy media payload")

        job_id = f"mime_{filename.replace('.', '_')}"
        with get_db_write() as conn:
            create_job(
                conn=conn,
                job_id=job_id,
                url="https://example.com/media",
                target_format=artifact.suffix.lstrip("."),
                quality="best",
                session_id=session_id,
            )
            update_job_status(
                conn,
                job_id=job_id,
                status="completed",
                file_path=str(artifact),
            )

        res = local_client.get(f"/api/v1/downloads/{job_id}/file")
        assert res.status_code == 200
        assert res.headers["content-type"].startswith(expected_mime)
