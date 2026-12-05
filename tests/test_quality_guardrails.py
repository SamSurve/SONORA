"""TDD Tests for M20 — Audio Quality and Conversion Guardrails.

Verifies:
1. Strict rejection (HTTP 400 INVALID_FORMAT / ValueError) across API, JobManager, ytdlp_engine,
   and audio_tagger.convert_audio() with zero silent MP3 320 fallback.
2. Source stream quality extraction (codec, bitrate, sample rate, lossless flag, video heights)
   from yt-dlp metadata dicts with graceful None handling when unavailable.
3. Extract_media_info uses extract_flat='in_playlist' so single URLs retrieve stream metadata
   while playlists remain bounded.
4. Honest conversion classification (direct_copy vs lossy_transcode vs lossless_encapsulation)
   and transparent disclosures when upsampling bitrate or encapsulating lossy audio in FLAC/WAV.
5. UI DOM & controller exposure of all 7 audio codecs, selectable bitrates, source quality pill,
   and conversion disclosure banner.
"""

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from app.core.constants import classify_audio_conversion
from app.engine.audio_tagger import convert_audio
from app.engine.ytdlp_engine import build_ydl_options, extract_media_info
from app.main import app
from app.services.job_manager import job_manager
from app.services.metadata_service import extract_metadata

client = TestClient(app)


class TestStrictFormatAndBitrateRejection:
    """Verifies invalid formats, invalid bitrates, and incompatible pairs fail closed."""

    @pytest.mark.parametrize(
        "bad_payload",
        [
            {"url": "https://www.youtube.com/watch?v=BaW_jenozKc", "format": "unknown_fmt"},
            {"url": "https://www.youtube.com/watch?v=BaW_jenozKc", "format": "wma"},
            {"url": "https://www.youtube.com/watch?v=BaW_jenozKc", "format": ""},
            {
                "url": "https://www.youtube.com/watch?v=BaW_jenozKc",
                "format": "mp3",
                "quality": "999",
            },
            {
                "url": "https://www.youtube.com/watch?v=BaW_jenozKc",
                "format": "mp3_256",
                "quality": "128",
            },
            {
                "url": "https://www.youtube.com/watch?v=BaW_jenozKc",
                "format": "flac",
                "quality": "128",
            },
            {
                "url": "https://www.youtube.com/watch?v=BaW_jenozKc",
                "profile": "audiophile",
                "format": "opus",
            },
            {
                "url": "https://www.youtube.com/watch?v=BaW_jenozKc",
                "profile": "space_saver",
                "format": "flac",
            },
            {
                "url": "https://www.youtube.com/watch?v=BaW_jenozKc",
                "profile": "raw_video",
                "format": "mp3_320",
            },
        ],
    )
    def test_api_rejects_invalid_or_incompatible_format_with_400(
        self,
        monkeypatch: pytest.MonkeyPatch,
        mock_public_dns: None,
        bad_payload: dict[str, object],
    ) -> None:
        monkeypatch.setattr(job_manager._executor, "submit", MagicMock())
        res = client.post("/api/v1/jobs", json=bad_payload)
        assert res.status_code == 400
        detail = res.json()["detail"]
        assert detail["code"] == "INVALID_FORMAT"

    def test_convert_audio_rejects_unknown_format_no_silent_mp3_fallback(
        self, tmp_path: Path
    ) -> None:
        src = tmp_path / "input.wav"
        src.write_bytes(b"RIFF dummy")
        out = tmp_path / "output.bad"

        with pytest.raises(ValueError, match="Unsupported audio format"):
            convert_audio(src, out, target_format="unknown_fmt")

        with pytest.raises(ValueError, match="Unsupported quality/bitrate"):
            convert_audio(src, out, target_format="mp3", quality_kbps="999")

    def test_build_ydl_options_rejects_unknown_format_and_profile(self, tmp_path: Path) -> None:
        with pytest.raises(ValueError, match="Unsupported audio format"):
            build_ydl_options(job_id="bad_fmt", temp_dir=tmp_path, target_format="unknown_fmt")

        with pytest.raises(ValueError, match="Unsupported quality/bitrate"):
            build_ydl_options(
                job_id="bad_q", temp_dir=tmp_path, target_format="opus", quality="999"
            )

        with pytest.raises(ValueError, match="Unsupported download profile"):
            build_ydl_options(job_id="bad_prof", temp_dir=tmp_path, profile="ultra_max")


class TestSourceQualityMetadataReporting:
    """Verifies source codec, bitrate, sample rate, and video heights inspection."""

    def test_extract_media_info_uses_in_playlist_even_for_single_tracks(self) -> None:
        """Single-track inspection avoids extract_flat=True so stream formats are returned."""
        with patch("yt_dlp.YoutubeDL") as mock_ydl_cls:
            mock_ydl = mock_ydl_cls.return_value.__enter__.return_value
            mock_ydl.extract_info.return_value = {"id": "v1", "title": "Track"}

            extract_media_info("https://www.youtube.com/watch?v=BaW_jenozKc", is_playlist=False)
            ydl_opts = mock_ydl_cls.call_args[0][0]
            assert ydl_opts["extract_flat"] == "in_playlist"

    def test_extract_metadata_populates_source_audio_and_video_telemetry(
        self, mock_public_dns: None
    ) -> None:
        raw_info = {
            "id": "track_99",
            "title": "Clean Signal",
            "uploader": "Mastering Lab",
            "duration": 210,
            "thumbnail": "https://example.com/art.jpg",
            "formats": [
                {
                    "format_id": "140",
                    "ext": "m4a",
                    "vcodec": "none",
                    "acodec": "mp4a.40.2",
                    "abr": 128.4,
                    "asr": 44100,
                },
                {
                    "format_id": "251",
                    "ext": "webm",
                    "vcodec": "none",
                    "acodec": "opus",
                    "abr": 160.2,
                    "asr": 48000,
                },
                {
                    "format_id": "137",
                    "ext": "mp4",
                    "vcodec": "avc1.640028",
                    "acodec": "none",
                    "height": 1080,
                },
                {
                    "format_id": "136",
                    "ext": "mp4",
                    "vcodec": "avc1",
                    "acodec": "none",
                    "height": 720,
                },
            ],
        }
        with patch("app.services.metadata_service.extract_media_info", return_value=raw_info):
            result = extract_metadata("https://www.youtube.com/watch?v=BaW_jenozKc")

        assert result["source_audio_codec"] == "opus"
        assert result["source_audio_bitrate_kbps"] == 160.2
        assert result["source_sample_rate"] == 48000
        assert result["is_source_lossless"] is False
        assert result["available_video_heights"] == [720, 1080]
        assert "160" in result["source_quality_note"]

    def test_extract_metadata_handles_missing_format_fields_gracefully(
        self, mock_public_dns: None
    ) -> None:
        raw_info = {
            "id": "minimal_1",
            "title": "Minimal Track",
            "uploader": "Indy",
            "duration": 90,
        }
        with patch("app.services.metadata_service.extract_media_info", return_value=raw_info):
            result = extract_metadata("https://www.youtube.com/watch?v=BaW_jenozKc")

        assert result["source_audio_codec"] is None
        assert result["source_audio_bitrate_kbps"] is None
        assert result["source_sample_rate"] is None
        assert result["is_source_lossless"] is None
        assert result["available_video_heights"] == []
        assert isinstance(result["source_quality_note"], str)

    def test_extract_metadata_handles_float_video_heights_cleanly(
        self, mock_public_dns: None
    ) -> None:
        raw_info = {
            "id": "float_h",
            "title": "Float Height Video",
            "uploader": "Creator",
            "duration": 60,
            "formats": [
                {"vcodec": "avc1", "acodec": "none", "height": 720.0},
                {"vcodec": "none", "acodec": "none", "height": 1080.0},
                {"acodec": "none", "height": 480.0},
                {"vcodec": "vp9", "acodec": "none", "height": True},
            ],
        }
        with patch("app.services.metadata_service.extract_media_info", return_value=raw_info):
            result = extract_metadata("https://www.youtube.com/watch?v=BaW_jenozKc")

        assert result["available_video_heights"] == [480, 720]


class TestAcousticHonestyClassification:
    """Verifies honest classification and warnings for copy, transcode, and encapsulation."""

    def test_direct_copy_classification(self) -> None:
        info = classify_audio_conversion(
            target_format="opus",
            target_quality="best",
            source_codec="opus",
            source_bitrate_kbps=160,
            is_source_lossless=False,
        )
        assert info["classification"] == "direct_copy"
        assert info["will_upsample_bitrate"] is False
        assert info["warning"] is None

    def test_lossy_transcode_upsampling_warning(self) -> None:
        info = classify_audio_conversion(
            target_format="mp3_320",
            target_quality="320",
            source_codec="aac",
            source_bitrate_kbps=128,
            is_source_lossless=False,
        )
        assert info["classification"] == "lossy_transcode"
        assert info["will_upsample_bitrate"] is True
        assert info["warning"] is not None
        assert "exceeds source bitrate" in info["warning"]

    @pytest.mark.parametrize("target", ["flac", "wav"])
    def test_lossy_to_lossless_encapsulation_disclosed_honestly(self, target: str) -> None:
        info = classify_audio_conversion(
            target_format=target,
            target_quality="lossless",
            source_codec="opus",
            source_bitrate_kbps=160,
            is_source_lossless=False,
        )
        assert info["classification"] == "lossless_encapsulation"
        assert info["is_lossy_to_lossless"] is True
        assert info["warning"] is not None
        assert "restore" in info["warning"].lower()


class TestM19AndM20FrontendMarkup:
    """Verifies UI exposes all 7 audio formats, bitrate selector, and source-quality disclosure."""

    def test_ui_exposes_all_seven_codecs_bitrate_select_and_quality_warnings(self) -> None:
        html = client.get("/").text
        js = client.get("/static/js/app.js").text

        for fmt_attr in (
            'data-format="mp3_320"',
            'data-format="m4a"',
            'data-format="aac"',
            'data-format="opus"',
            'data-format="ogg"',
            'data-format="flac"',
            'data-format="wav"',
            'data-format="mp3_256"',
            'data-format="mp3_vbr"',
        ):
            assert fmt_attr in html

        assert 'id="bitrate-select"' in html
        assert 'id="ready-source-quality"' in html
        assert 'id="ready-conversion-warning"' in html
        assert "updateReadyQualityDisclosure" in js
        assert "populateBitrateOptions" in js
        assert "replaceChildren()" in js
        assert "requires lossy re-encoding" in js
        assert "space_saver" in js
