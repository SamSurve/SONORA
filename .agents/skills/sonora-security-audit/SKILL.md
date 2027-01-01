---
name: sonora-security-audit
description: >-
  Verify and enforce SONORA's security invariants across SSRF socket pinning,
  session ownership, path confinement, upload limits, FFmpeg safety, and log redaction.
---

# SONORA Security & Hardening Checklist

Use `/sonora-security-audit` when modifying `app/core/security.py`, `app/core/session.py`, `app/core/logging.py`, `app/engine/ytdlp_engine.py`, `app/engine/audio_tagger.py`, `app/engine/archive_packager.py`, or `app/api/v1/endpoints.py`.

## Core Security Invariants

1. **Runtime SSRF & DNS Rebinding (`app/core/security.py`, `app/engine/ytdlp_engine.py`):**
   - All URLs must pass `validate_url(..., resolve_dns=True)` rejecting private, loopback, link-local, CGNAT, ULA, IMDS, and obfuscated IPs.
   - `install_ssrf_redirect_protection()` must fail closed and hook `RequestDirector`, `UrllibRH`, `RequestsRH`, `urllib3` connection creation (`safe_create_connection`), and `FFmpegFD` without leaking global `urllib`/`requests` patches.
2. **Session Isolation (`app/core/session.py`, `app/api/v1/endpoints.py`):**
   - All job, track, SSE, retry, cancel, delete, and download endpoints must scope queries by `session_id` and return `404` on mismatch (zero cross-session disclosure).
   - Never expose credentials, cookies, proxy passwords, or private playlist info in logs (`SecretRedactionFilter`) or API responses (`_sanitize_error_message`).
3. **Path & Archive Confinement (`app/engine/sanitizer.py`, `app/engine/archive_packager.py`):**
   - Enforce `Path.resolve().is_relative_to(...)` on all downloads, uploads, and ZIP entries.
   - Prefix Windows reserved device names (`CON`, `PRN`, `AUX`, `NUL`, `COM1-9`, `LPT1-9`).
   - Enforce `MAX_ARCHIVE_BYTES` and `MAX_ARCHIVE_ENTRIES`.
4. **FFmpeg & Upload Safety (`app/engine/audio_tagger.py`, `app/api/v1/endpoints.py`):**
   - Always invoke FFmpeg with `shell=False`, `-nostdin`, `-protocol_whitelist file,pipe`, and `_validate_local_ffmpeg_input()`.
   - Stream uploads in 64 KiB chunks, check session quota before/during write, and verify magic bytes + FFmpeg probe off the asyncio event loop.
5. **No DRM / Access-Control Bypass:**
   - Never implement DRM circumvention, paywall bypass, or automatic browser cookie extraction.
