# SONORA — TASK TRACKER

> **Status Sync (`2026-12-07`, M45 Release Gate):** Synchronized against local `master` (`f5350aa`, M40) plus uncommitted `M41–M45` implementation and verification work.

## Batch 06 (`M41–M45`) — Release Gate Worktree Status

- [x] **M41 — Real Browser E2E Suite:** Headless Chromium CDP E2E suite (`tests/test_browser_e2e.py`) running against live Uvicorn + mocked local media handlers (`1280x800` & `360x800`), covering layout/touch targets, theme persistence, Escape focus restore, inspect -> edit -> SSE download -> HTTP `200`/`206`, Library CRUD, and XSS protection. (`playwright` package omitted pending owner `.venv` approval.)
- [x] **M42 — Docker Runtime Hardening:** Pinned `user: "1000:1000"` in `docker-compose.yml` with `read_only: true`, `/tmp` `tmpfs`, `cap_drop: [ALL]`, `no-new-privileges:true`, CPU/mem/PID limits; updated `Dockerfile` (`HOME=/tmp`, `TMPDIR=/tmp`, `XDG_CACHE_HOME=/tmp/.cache`, `chmod 750 /app/data`), `.dockerignore`, `ytdlp_engine` (`cachedir: False`), non-mutating `/readyz`, and CI `docker-smoke` job. (Local Docker daemon unavailable on Windows host.)
- [x] **M43 — DB, SSE & Streaming Performance:** Added `idx_jobs_session_created`, correlated subquery track counting (`EXPLAIN QUERY PLAN` scan elimination), bounded `SSEBackpressureBuffer` coalescing, and chunk-bounded `Range`/ZIP streaming verification (`tests/test_performance_m43.py`).
- [x] **M44 — Disk Reservation & Circuit Breakers:** Added atomic in-memory + DB `reserved_bytes` ledger preventing multi-worker TOCTOU disk overcommit, plus `CircuitBreaker` (`CIRCUIT_BREAKER_THRESHOLD=5`, `CIRCUIT_BREAKER_COOLDOWN_SECONDS=60`) returning `503` + `Retry-After` on `/metadata`, `/jobs`, and `/jobs/{id}/retry` (`tests/test_resilience_m44.py`).
- [x] **M45 — Release Gate & Docs Sync:** Upgraded `.venv` `python-multipart` (`0.0.12` -> `0.0.34`, matching `>=0.0.20`), fixed `Dockerfile` `PYTHONUSERBASE` + `CircuitBreaker.release_probe()` `[P0]` review findings, synchronized docs and `migration/parts.json`, and passed Ruff + full `pytest` + preservation audits.

## Honest Tracked Gaps & Check Classification (`verified` / `CI-only` / `unverified`)

- [ ] **Check Classification:** Live Docker boot (`docker-smoke`) is **CI-only** (Dockerfile/Compose/entrypoint static checks are **verified** locally); `playwright`, `pip-audit`, and `bandit` are **unverified** locally (Chrome CDP E2E, Ruff `S` security rules, and `pip check` are **verified**).
- [ ] **Remaining Unwired Phase B Features (`M21`–`M31` partial scope):**
  - `M21`: End-to-end UI/API wiring for `#video-options-panel` (`video_container`/`video_resolution`).
  - `M22`: Explicit `-protocol_whitelist` on direct FFmpeg CLI calls in `audio_tagger.convert_audio()` and `job_manager` AAC copy (`ytdlp_engine` postprocessor args already enforce it).
  - `M23`: `POST /api/v1/uploads/jobs` & frontend upload handler (`python-multipart 0.0.34` now installed; endpoint implementation deferred).
  - `M25`/`M26`/`M29`/`M30`/`M31`: Per-track live status updates, `/tracks/{idx}/retry`, `queue_position` / `MAX_QUEUED_JOBS` / `MAX_ACTIVE_JOBS_PER_SESSION` scheduler wiring, and multi-job active queue tray.

## Verified Phase & Milestone History

- [x] **Phase A & Nuclear Audit Repairs (`SEC-01`–`LOG-01`) + Batch A Core Hardening:** Committed across `9913a28`..`f5350aa` (`master`).
- [x] **Phase B (`M16–M20`, `M24`, `M27`, `M28`, `M32–M40`):** Implemented and verified locally at `f5350aa` (M40 commit).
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
