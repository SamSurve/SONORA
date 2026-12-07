# SONORA — TASK TRACKER

> **Status Sync (`2026-12-07`, Full Official Phase B Completion):** Synchronized against pushed `origin/master` (`dcc4f3b`, M41–M45) plus working-tree completion of all remaining official Phase B milestones (`M21, M22, M23, M25, M26, M29, M30, M31`).

## Remaining Official Phase B Milestones Completed (`M21–M31`)

- [x] **M21 — Video Containers & Resolution Selection:** Wired `#video-options-panel` (`mp4`/`mkv`/`webm`, dynamic `available_video_heights` cap preventing upscaling), API/retry forwarding, `resolve_format_and_profile()`, and `video/mp4`, `video/x-matroska`, `video/webm` MIME delivery (`tests/test_video_m21.py`).
- [x] **M22 — FFmpeg Remuxing & Media Safety:** Added `_validate_local_ffmpeg_input()`, explicit `-protocol_whitelist file,pipe` on `convert_audio()` + `job_manager` AAC copy + `probe_media_info_with_ffmpeg()`, and `remux_or_convert_video()` (`-c copy` preference, SAR/DAR preservation, non-upscaling) (`tests/test_ffmpeg_safety_m22.py`).
- [x] **M23 — User-Owned Media Upload & Conversion:** Added `POST /api/v1/uploads/jobs` (64 KiB streaming, `MAX_UPLOAD_BYTES` `413`, magic-byte & FFmpeg probe `400`, session quota `507`, queue cap `429`), `JobManager.submit_upload_job()`, and frontend upload controls (`tests/test_uploads_m23.py`).
- [x] **M25 — Per-Track Progress & Live Status:** Pre-registers selected tracks as `pending` in `submit_job()`, atomically updates `tracks` rows across download/convert/tag, aligns SSE/DB fallback `track_index` & `total_tracks`, and renders live `#dl-tracks-progress` rows (`tests/test_per_track_status_m25.py`).
- [x] **M26 — Playlist Failure Recording & Track Retry:** Eliminated positional `selected_indices[idx - 1]` drift via canonical track matching, persists per-track `error_message`, exposes `POST /api/v1/jobs/{job_id}/tracks/{track_index}/retry`, merges recovered outputs via `merge_track_into_archive()`, and wires Details modal track retry (`tests/test_track_retry_m26.py`).
- [x] **M29 — Byte, Speed, ETA & Completion Telemetry:** Added `downloaded_bytes`/`total_bytes` across `ProgressEvent`, SQLite schema/migration, SSE/DB fallback, `#dl-bytes`, Completion Card size, Library `Tracks / Size`, and Details modal (`tests/test_telemetry_m29.py`).
- [x] **M30 — Queue Position & Admission Limits:** Enforces `MAX_QUEUED_JOBS` global cap and `MAX_ACTIVE_JOBS_PER_SESSION` fairness cap (`429 QUEUE_FULL`) plus deterministic FIFO `queue_position` across `POST`/`GET`/SSE/cancellation/shutdown and UI (`tests/test_queue_limits_m30.py`).
- [x] **M31 — Multi-Job Download Manager UI:** Added `#active-jobs-tray` and `#queue-another-btn` backed by per-job `activeJobs` `EventSource`/polling streams, independent View/Cancel/Download/Dismiss actions, clean terminal SSE teardown (`data-sse-active="false"`), and `360x800` responsive check (`tests/test_multi_job_ui_m31.py`).

## Batch 06 (`M41–M45`) — Committed & Pushed (`dcc4f3b`)

- [x] **M41 — Real Browser E2E Suite:** Headless Chromium CDP E2E suite (`tests/test_browser_e2e.py`). (`playwright` not installed / unverified; Chrome CDP verified.)
- [x] **M42 — Docker Runtime Hardening:** Hardened `docker-compose.yml`, `Dockerfile`, `.dockerignore`, `ytdlp_engine`, non-mutating `/readyz`, and CI `docker-smoke` job. (Live Docker daemon unavailable on Windows host — `CI-only`.)
- [x] **M43 — DB, SSE & Streaming Performance:** Added `idx_jobs_session_created`, correlated subquery track counting, bounded `SSEBackpressureBuffer`, and chunk-bounded `Range`/ZIP streaming (`tests/test_performance_m43.py`).
- [x] **M44 — Disk Reservation & Circuit Breakers:** Added atomic `reserved_bytes` ledger + `CircuitBreaker` (`tests/test_resilience_m44.py`).
- [x] **M45 — Release Gate & Docs Sync:** Upgraded `.venv` `python-multipart` (`0.0.34`), synchronized release docs & gates.

## Environment & Tool Classification (`verified` / `CI-only` / `unverified`)

- **Verified Locally:** Full offline `pytest` suite (including real FFmpeg conversions/remux & Chrome CDP E2E), `ruff check app/ tests/ migration/`, `pip check`, and `tests/test_preservation.py`.
- **CI-only:** Live Linux `docker-smoke` boot test (`.github/workflows/ci.yml`).
- **Unverified Locally:** `playwright`, `pip-audit`, and `bandit` (not installed in `.venv`).

## Verified Phase & Milestone History

- [x] **Phase A & Nuclear Audit Repairs (`SEC-01`–`LOG-01`) + Batch A Core Hardening:** Committed across `9913a28`..`f5350aa` (`master`); `M02–M15` label granularity remains `UNVERIFIED` per `ROADMAP.md` §2.1.
- [x] **Phase B Complete (`M16–M45`):** `M16–M20, M24, M27, M28, M32–M45` committed (`f5350aa`, `dcc4f3b`); `M21, M22, M23, M25, M26, M29, M30, M31` implemented & verified in working tree.
- [x] **Preserved Legacy Files (`app.py`, `music_fixer.py`, `templates/index.html`, `ffmpeg.exe`, `test_probe.txt`):** Byte-identical (`tests/test_preservation.py`).

---

## Phase 4: Post-Release Hardening & Enterprise Production

### Sprint 1: Critical Security + Crash + Core Reliability Hardening (Historical Commit `0238f5a`)
- [x] **CRIT-01 — SSE Event Mapping / Realtime Crash:** Map canonical `ProgressEvent` dataclass attributes (`stage`, `speed_bytes`, `current_track`, `track_index`) in `stream_job_events` in `endpoints.py`. Break cleanly on terminal states.
- [x] **CRIT-02 — DOM XSS in Playlist Rendering:** Replace unsafe `innerHTML` in `renderPlaylistItems()` in `app.js` with `document.createElement()` and `textContent` text assignment.
- [x] **CRIT-03 — Application Shutdown Lifecycle:** Update `lifespan` in `main.py` to call `get_job_manager().shutdown(wait=True)` and `janitor.join(timeout=5.0)`.
- [x] **CRIT-04 — Secondary SSRF / Redirect Protection:** Install `install_ssrf_redirect_protection()` in `ytdlp_engine.py` hooking `validate_redirect()` into `yt-dlp` handlers, scoped to execution, leaving standard `urllib` unpatched.
- [x] **CRIT-05 — Insecure CORS Policy:** Add configurable `CORS_ORIGINS` whitelist, safe credentials policy, and comma-separated string parsing in `config.py` and `main.py`.
- [x] **CRIT-06 — Vulnerable Multipart Dependency:** Upgrade `python-multipart>=0.0.20` in `requirements.txt` and `pyproject.toml` to resolve CVE-2024-53981.
- [x] **CRIT-07 — Metadata Inspection Deadlock:** Add `AbortController` (15-second bounded timeout) and `#cancel-inspecting-btn` in `app.js` and `index.html`.
- [x] **HIGH-02 — File Delivery Confinement:** Enforce `resolved_file.is_relative_to(settings.COMPLETED_DIR.resolve())` in `download_job_file` in `endpoints.py`.
- [x] **HIGH-06 — Double-Submit Race:** Add disabled state guards to `#submit-btn` and `#start-download-btn` during network activity.
- [x] **HIGH-07 — CSS Syntax Error:** Fix unclosed brace on `.feature-icon` and remove duplicate CSS stub before `.mobile-menu-btn` in `styles.css`.
- [x] **TEST-ISOLATION — Test Database Isolation:** Add autouse `isolate_test_environment` fixture in `tests/conftest.py` ensuring zero mutation of production databases.
- [x] **AUDIT-01 — Quota Worker Leakage:** Mock `_executor.submit` in rate limiting tests to prevent real background downloads to YouTube Music.
- [x] **AUDIT-02 — urllib Contamination:** Remove process-global `urllib.request` monkeypatch; restrict redirect checks to `yt-dlp` execution.
- [x] **AUDIT-03 — Flaky SSE Timing:** Hook `add_listener` in tests to ensure deterministic ProgressEvent dispatch upon client registration.
- [x] **AUDIT-04 — DB Fallback Parity:** Include canonical `ProgressEvent` keys in `TimeoutError` database fallback in `endpoints.py`.
- [x] **AUDIT-07 — CORS String Parsing:** Add Pydantic `field_validator` in `config.py` for comma-separated `CORS_ORIGINS`.
- [x] **AUDIT-08 — Test Worker Abandonment:** Replace `shutdown(wait=False)` with `shutdown(wait=True)` across test fixtures.
- [x] **REGRESSION-TESTS — Automated Regression Coverage:** Add tests in `test_api.py`, `test_frontend.py`, and `test_quota_enforcement.py` verifying all Sprint 1 fixes.

---

## Phase 3: Frontend + Product Build (COMPLETED & VERIFIED)
- [x] Milestone 1: Frontend Foundation & Design System (Commit `0ad05104b5c7ce5776f040871b743cb2ea39b5f9`)
- [x] Milestone 2: SONORA Startup Animation
- [x] Milestone 3: Complete Landing Page
- [x] Milestone 4: Metadata Inspection + Downloader Interaction
- [x] Milestone 5: Real Download Integration + Live Progress
- [x] Milestone 6: Playlist + Queue Experience
- [x] Milestone 7: Completion, Failure & Cancellation Flows
- [x] Milestone 8: Responsive Mobile + Desktop Polish
- [x] Milestone 9: Accessibility + Performance + Browser QA
- [x] Milestone 10: Final Production Verification + Release Docs (Commit `5ebfc9c`)
