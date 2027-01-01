"""Controlled Real-Provider Integration Tests (Opt-In).

These tests are strictly separated from offline deterministic CI tests and only
execute when ``SONORA_RUN_REAL_PROVIDER_TESTS=1`` is explicitly set.

They use safe, public, Creative Commons / permitted URLs with metadata-only
extraction (zero private playlists, zero personal credentials, zero DRM bypass).
"""

from __future__ import annotations

import os

import pytest

from app.services.metadata_service import extract_metadata

pytestmark = [
    pytest.mark.real_provider,
    pytest.mark.skipif(
        os.getenv("SONORA_RUN_REAL_PROVIDER_TESTS") != "1",
        reason="Opt-in real-provider test (set SONORA_RUN_REAL_PROVIDER_TESTS=1 to run)",
    ),
]

# Blender Foundation Creative Commons Big Buck Bunny (public, non-private, non-DRM)
_PUBLIC_YOUTUBE_CC_URL = "https://www.youtube.com/watch?v=aqz-KE-bpKQ"


def test_real_provider_youtube_public_metadata_extraction() -> None:
    """Verifies live metadata-only extraction against a public Creative Commons YouTube URL."""
    result = extract_metadata(_PUBLIC_YOUTUBE_CC_URL)

    assert result["is_playlist"] is False
    assert isinstance(result["title"], str) and len(result["title"]) > 0
    assert "big buck bunny" in result["title"].lower()
    assert isinstance(result["duration_seconds"], int) and result["duration_seconds"] > 0
    assert isinstance(result["tracks"], list) and len(result["tracks"]) == 1
    assert isinstance(result["available_video_heights"], list)
    assert len(result["available_video_heights"]) >= 1
