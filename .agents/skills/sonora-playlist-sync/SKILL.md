---
name: sonora-playlist-sync
description: >-
  Guide for SONORA playlist extraction, persistent download history, Smart
  Playlist Sync, and the Download New Songs workflow without duplicate downloads or data loss.
---

# SONORA Playlist & Smart Playlist Sync

Use `/sonora-playlist-sync` when working on `app/services/metadata_service.py`, `app/services/playlist_sync_service.py`, `app/db/repository.py`, `app/services/job_manager.py`, or playlist UI in `app/static/js/app.js`.

## Core Invariants

1. **Supported Providers:**
   - Only claim provider support verified in the codebase (`yt-dlp` extractors with SSRF validation; never claim support from URL validation alone).
2. **Stable Track Identification (`app/services/playlist_sync_service.py`, `app/db/repository.py`):**
   - Track playlists and songs using `build_stable_track_key(platform, source_track_id, track_url, title, artist, duration_seconds)`.
   - Never treat a renamed track title as a new track when `source_track_id` matches.
   - Distinguish: `new`, `downloaded` (with local artifact check), `failed`, `removed`, and `in_progress`.
3. **Non-Destructive Local File Policy:**
   - Never delete local user files when a track is removed from an online playlist.
4. **Smart Sync & Download New Songs:**
   - `analyze_playlist_sync()` compares live playlist entries against per-session SQLite history.
   - UI must present a clear **DOWNLOAD NEW SONGS** action for eligible new tracks, prevent duplicate submissions, and preserve per-track status and single-track retry (`POST /api/v1/jobs/{job_id}/tracks/{track_index}/retry`).
