"""Tests for Metadata Extraction Service.

Verifies URL validation, pre-flight SSRF protection, and metadata output normalization.
"""

from unittest.mock import patch

import pytest

from app.core.security import SSRFSecurityException
from app.services.metadata_service import extract_metadata


def test_extract_metadata_ssrf_rejection() -> None:
    """Verifies that extract_metadata rejects internal IP and localhost targets."""
    with pytest.raises(SSRFSecurityException):
        extract_metadata("http://127.0.0.1/watch?v=internal")


def test_extract_metadata_single_track_normalization() -> None:
    """Verifies metadata normalization for a single audio track."""
    mock_info = {
        "id": "single_123",
        "title": "Auralis Track",
        "uploader": "Auralis Sound",
        "duration": 180,
        "thumbnail": "https://example.com/thumb.jpg",
        "entries": None,
    }

    mock_addr = [(2, 1, 6, "", ("142.250.190.46", 443))]
    with (
        patch("socket.getaddrinfo", return_value=mock_addr),
        patch("app.services.metadata_service.extract_media_info", return_value=mock_info),
    ):
        result = extract_metadata("https://music.youtube.com/watch?v=single_123")

    assert result["id"] == "single_123"
    assert result["title"] == "Auralis Track"
    assert result["uploader"] == "Auralis Sound"
    assert result["duration_seconds"] == 180
    assert result["is_playlist"] is False
    assert result["track_count"] == 1
    assert result["tracks"][0]["index"] == 1


def test_extract_media_info_playlistend_cap() -> None:
    """Verifies MED-09: extract_media_info caps flat playlist extraction with playlistend."""
    from app.core.config import settings
    from app.engine.ytdlp_engine import extract_media_info

    with patch("yt_dlp.YoutubeDL") as mock_ydl_cls:
        mock_ydl = mock_ydl_cls.return_value.__enter__.return_value
        mock_ydl.extract_info.return_value = {"id": "pl1", "title": "Test Playlist"}

        extract_media_info("https://music.youtube.com/playlist?list=PL123", is_playlist=True)

        assert mock_ydl_cls.called
        ydl_opts = mock_ydl_cls.call_args[0][0]
        assert ydl_opts.get("playlistend") == settings.MAX_PLAYLIST_ITEMS
        assert ydl_opts.get("extract_flat") == "in_playlist"
        assert ydl_opts.get("noplaylist") is False


def test_playlist_detection_noplaylist_and_explicit_urls() -> None:
    """Verifies explicit playlist URLs vs watch?v=...&list=... noplaylist semantics."""
    from app.engine.ytdlp_engine import extract_media_info, is_explicit_playlist_url

    assert is_explicit_playlist_url("https://music.youtube.com/playlist?list=PL_ABC") is True
    assert is_explicit_playlist_url("https://soundcloud.com/artist/sets/album-1") is True
    assert is_explicit_playlist_url("https://artist.bandcamp.com/album/demo") is True
    assert is_explicit_playlist_url("https://www.youtube.com/watch?v=abc&list=PL_ABC") is False

    with patch("yt_dlp.YoutubeDL") as mock_ydl_cls:
        mock_ydl = mock_ydl_cls.return_value.__enter__.return_value
        mock_ydl.extract_info.return_value = {"id": "abc", "title": "Single Video"}

        extract_media_info("https://www.youtube.com/watch?v=abc&list=PL_ABC", is_playlist=False)
        assert mock_ydl_cls.call_args[0][0]["noplaylist"] is True

        extract_media_info("https://www.youtube.com/playlist?list=PL_ABC", is_playlist=False)
        assert mock_ydl_cls.call_args[0][0]["noplaylist"] is False


def test_extract_metadata_handles_generators_unavailable_entries_and_empty_playlist() -> None:
    """Unavailable entries are excluded with canonical indices; empty playlists yield 0 tracks."""
    def _gen_entries():
        yield {"id": "v1", "title": "Track One", "duration": 120, "playlist_index": 1}
        yield None
        yield {"id": "v3", "title": "[Deleted video]", "playlist_index": 3}
        yield {"id": "v4", "title": "Private Song", "availability": "private", "playlist_index": 4}
        yield {
            "id": "v5",
            "title": "Track Five",
            "duration": 200,
            "playlist_index": 5,
            "thumbnails": [{"url": "https://example.com/t5.jpg"}],
        }

    mock_info = {
        "_type": "playlist",
        "id": "PL_MIXED_1",
        "playlist_title": "Mixed Playlist",
        "playlist_uploader": "Curator",
        "playlist_count": 5,
        "entries": _gen_entries(),
    }

    mock_addr = [(2, 1, 6, "", ("142.250.190.46", 443))]
    with (
        patch("socket.getaddrinfo", return_value=mock_addr),
        patch("app.services.metadata_service.extract_media_info", return_value=mock_info),
    ):
        res = extract_metadata(
            "https://music.youtube.com/playlist?list=PL_MIXED_1", is_playlist=True
        )

    assert res["is_playlist"] is True
    assert res["platform"] == "youtube_music"
    assert res["playlist_id"] == "PL_MIXED_1"
    assert res["title"] == "Mixed Playlist"
    assert res["uploader"] == "Curator"
    assert res["thumbnail_url"] == "https://example.com/t5.jpg"
    assert res["duration_seconds"] == 320
    assert res["track_count"] == 2
    assert res["total_track_count"] == 5
    assert res["unavailable_count"] == 3
    assert [t["index"] for t in res["tracks"]] == [1, 5]
    assert [u["index"] for u in res["unavailable_tracks"]] == [2, 3, 4]

    # Empty playlist must return 0 tracks rather than fabricating a fake single track
    empty_info = {"_type": "playlist", "id": "PL_EMPTY", "title": "Empty PL", "entries": []}
    with (
        patch("socket.getaddrinfo", return_value=mock_addr),
        patch("app.services.metadata_service.extract_media_info", return_value=empty_info),
    ):
        empty_res = extract_metadata(
            "https://www.youtube.com/playlist?list=PL_EMPTY", is_playlist=True
        )
    assert empty_res["is_playlist"] is True
    assert empty_res["track_count"] == 0
    assert empty_res["tracks"] == []


def test_extract_metadata_pagination_and_fetch_all_large_playlist(monkeypatch) -> None:
    """Supports paginated slices and complete fetch_all discovery beyond MAX_PLAYLIST_ITEMS."""
    from app.core.config import settings

    monkeypatch.setattr(settings, "MAX_PLAYLIST_ITEMS", 2)
    mock_addr = [(2, 1, 6, "", ("142.250.190.46", 443))]

    def fake_extract(url, is_playlist=False, playlist_start=None, playlist_end=None):
        all_entries = [
            {"id": f"id_{i}", "title": f"Song {i}", "duration": 100 + i, "playlist_index": i}
            for i in range(1, 6)
        ]
        start = (playlist_start or 1) - 1
        end = playlist_end or len(all_entries)
        return {
            "_type": "playlist",
            "id": "PL_LARGE",
            "title": "Large PL",
            "playlist_count": 5,
            "entries": all_entries[start:end],
        }

    with (
        patch("socket.getaddrinfo", return_value=mock_addr),
        patch("app.services.metadata_service.extract_media_info", side_effect=fake_extract),
    ):
        page1 = extract_metadata(
            "https://www.youtube.com/playlist?list=PL_LARGE",
            is_playlist=True,
            offset=0,
            limit=2,
        )
        assert [t["index"] for t in page1["tracks"]] == [1, 2]
        assert page1["total_track_count"] == 5
        assert page1["has_more"] is True
        assert page1["next_offset"] == 2

        page2 = extract_metadata(
            "https://www.youtube.com/playlist?list=PL_LARGE",
            is_playlist=True,
            offset=2,
            limit=2,
        )
        assert [t["index"] for t in page2["tracks"]] == [3, 4]
        assert page2["has_more"] is True
        assert page2["next_offset"] == 4

        full = extract_metadata(
            "https://www.youtube.com/playlist?list=PL_LARGE",
            is_playlist=True,
            fetch_all=True,
        )
        assert full["track_count"] == 5
        assert full["has_more"] is False
        assert [t["index"] for t in full["tracks"]] == [1, 2, 3, 4, 5]


def test_api_metadata_endpoint_forwards_pagination_and_discovery(mock_public_dns) -> None:
    """POST /api/v1/metadata returns paginated playlist metadata cleanly."""
    from fastapi.testclient import TestClient

    from app.main import app

    client = TestClient(app)
    mock_payload = {
        "id": "PL_API",
        "playlist_id": "PL_API",
        "platform": "youtube",
        "url": "https://www.youtube.com/playlist?list=PL_API",
        "title": "API Playlist",
        "uploader": "Artist",
        "duration_seconds": 300,
        "thumbnail_url": "",
        "is_playlist": True,
        "track_count": 2,
        "total_track_count": 10,
        "unavailable_count": 0,
        "unavailable_tracks": [],
        "offset": 2,
        "has_more": True,
        "next_offset": 4,
        "tracks": [
            {"index": 3, "id": "t3", "title": "Three", "duration_seconds": 150},
            {"index": 4, "id": "t4", "title": "Four", "duration_seconds": 150},
        ],
    }
    with patch(
        "app.api.v1.endpoints.extract_metadata", return_value=mock_payload
    ) as mock_extract:
        res = client.post(
            "/api/v1/metadata",
            json={
                "url": "https://www.youtube.com/playlist?list=PL_API",
                "is_playlist": True,
                "offset": 2,
                "limit": 2,
            },
        )
    assert res.status_code == 200
    data = res.json()["data"]
    assert data["has_more"] is True
    assert data["next_offset"] == 4
    mock_extract.assert_called_once_with(
        "https://www.youtube.com/playlist?list=PL_API",
        True,
        offset=2,
        limit=2,
        fetch_all=False,
    )
