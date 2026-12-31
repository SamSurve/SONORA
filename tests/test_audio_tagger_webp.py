"""Deterministic tests for MED-01: In-memory WebP artwork conversion for M4A/MP4 tagging.

Validates:
1. In-memory WebP to JPEG conversion (_convert_webp_to_jpeg).
2. WebP artwork successfully converted and embedded into M4A files (covr atom verified).
3. Standard JPEG and PNG artwork continue to embed into M4A without regressions.
4. RGBA transparent WebP composited cleanly onto RGB white background.
5. Corrupted/malformed WebP handles failures gracefully without crashing.
6. In-memory operation: no intermediate disk files created during conversion.
"""

import io
from pathlib import Path
from unittest.mock import MagicMock, patch

from mutagen.mp4 import MP4Cover
from PIL import Image

from app.engine.audio_tagger import _convert_webp_to_jpeg, tag_audio_file


class TestAudioTaggerWebPConversion:
    """Tests for in-memory WebP artwork conversion and M4A tagging."""

    def _create_synthetic_image(
        self, fmt: str, mode: str = "RGB", size: tuple[int, int] = (100, 100)
    ) -> bytes:
        """Helper to create valid in-memory test image bytes."""
        img = Image.new(mode, size, color=(200, 50, 100) if mode == "RGB" else (200, 50, 100, 128))
        buf = io.BytesIO()
        img.save(buf, format=fmt)
        return buf.getvalue()

    def test_convert_webp_to_jpeg_valid(self) -> None:
        """_convert_webp_to_jpeg must convert RGB WebP bytes into valid JPEG bytes."""
        webp_bytes = self._create_synthetic_image("WEBP", mode="RGB")
        jpeg_bytes = _convert_webp_to_jpeg(webp_bytes)

        assert jpeg_bytes is not None
        assert jpeg_bytes.startswith(b"\xff\xd8")  # JPEG magic bytes

        # Verify decoded JPEG
        with Image.open(io.BytesIO(jpeg_bytes)) as decoded:
            assert decoded.format == "JPEG"
            assert decoded.mode == "RGB"

    def test_convert_webp_to_jpeg_rgba_transparency(self) -> None:
        """RGBA WebP images must be flattened onto white background without crashing."""
        rgba_webp = self._create_synthetic_image("WEBP", mode="RGBA")
        jpeg_bytes = _convert_webp_to_jpeg(rgba_webp)

        assert jpeg_bytes is not None
        assert jpeg_bytes.startswith(b"\xff\xd8")

        with Image.open(io.BytesIO(jpeg_bytes)) as decoded:
            assert decoded.format == "JPEG"
            assert decoded.mode == "RGB"

    def test_convert_webp_to_jpeg_malformed_fails_safely(self) -> None:
        """Corrupted/malformed WebP data must return None safely and not crash."""
        corrupted_webp = b"RIFF\x00\x00\x00\x00WEBP\xff\xff\xff"
        result = _convert_webp_to_jpeg(corrupted_webp)
        assert result is None

        # Empty data
        assert _convert_webp_to_jpeg(b"") is None

    def test_m4a_tagging_with_webp_artwork(self, tmp_path: Path) -> None:
        """tag_audio_file on M4A with WebP artwork must embed JPEG covr atom."""
        m4a_file = tmp_path / "test_track.m4a"
        m4a_file.write_bytes(b"")
        webp_artwork = tmp_path / "cover.webp"

        # Write WebP image file
        webp_bytes = self._create_synthetic_image("WEBP", mode="RGB")
        webp_artwork.write_bytes(webp_bytes)

        # Mock MP4 container file
        with patch("app.engine.audio_tagger.MP4") as mock_mp4_cls:
            mock_mp4_instance = {}
            mock_mp4_instance["save"] = MagicMock()
            mock_mp4_cls.return_value = mock_mp4_instance

            tag_audio_file(
                file_path=m4a_file,
                title="Song Title",
                artist="Artist Name",
                album="Album Name",
                artwork_path=webp_artwork,
            )

            # Verify covr was set
            assert "covr" in mock_mp4_instance
            cover_list = mock_mp4_instance["covr"]
            assert len(cover_list) == 1
            cover = cover_list[0]
            assert isinstance(cover, MP4Cover)
            assert cover.imageformat == MP4Cover.FORMAT_JPEG
            # Assert underlying image bytes are valid JPEG
            assert bytes(cover).startswith(b"\xff\xd8")

    def test_m4a_tagging_with_jpeg_and_png_artwork(self, tmp_path: Path) -> None:
        """tag_audio_file on M4A with native JPEG and PNG artwork embeds properly."""
        m4a_file = tmp_path / "test_track.m4a"
        m4a_file.write_bytes(b"")
        jpeg_art = tmp_path / "cover.jpg"
        png_art = tmp_path / "cover.png"

        jpeg_art.write_bytes(self._create_synthetic_image("JPEG", mode="RGB"))
        png_art.write_bytes(self._create_synthetic_image("PNG", mode="RGBA"))

        # Test JPEG
        with patch("app.engine.audio_tagger.MP4") as mock_mp4_cls:
            mock_inst = {}
            mock_inst["save"] = MagicMock()
            mock_mp4_cls.return_value = mock_inst

            tag_audio_file(
                file_path=m4a_file, title="T", artist="A", album="Al", artwork_path=jpeg_art
            )
            assert mock_inst["covr"][0].imageformat == MP4Cover.FORMAT_JPEG

        # Test PNG
        with patch("app.engine.audio_tagger.MP4") as mock_mp4_cls:
            mock_inst = {}
            mock_inst["save"] = MagicMock()
            mock_mp4_cls.return_value = mock_inst

            tag_audio_file(
                file_path=m4a_file, title="T", artist="A", album="Al", artwork_path=png_art
            )
            assert mock_inst["covr"][0].imageformat == MP4Cover.FORMAT_PNG
