# SONORA — CHANGELOG
 
All notable changes to the SONORA platform are documented in this file.

## [4.15.0] - 2027-01-01

### Release Hardening, Smart Playlist Sync, UI Polish & Real-Provider Readiness
- **Dependencies & Real-Provider Verification (`requirements.txt`, `pyproject.toml`, `tests/test_real_provider_integration.py`):**
  - Upgraded `yt-dlp` from `2024.9.27` to `2026.12.12`, re-verified all 35 runtime SSRF/DNS-rebinding tests, and added an opt-in controlled real-provider metadata integration test (`SONORA_RUN_REAL_PROVIDER_TESTS=1`, `@pytest.mark.real_provider`).
- **Security & Container Configuration (`app/core/session.py`, `docker-compose.yml`, `Dockerfile`, `docker-entrypoint.sh`, `tests/test_production_readiness.py`):**
  - Added trusted `X-Forwarded-Proto: https` detection in `set_session_cookie()`, configured `SESSION_COOKIE_SECURE=${SESSION_COOKIE_SECURE:-false}` in `docker-compose.yml` for HTTP LAN compatibility without weakening `APP_ENV=production` defaults, and committed hardened `gosu` / `docker-entrypoint.sh` non-root container startup.
- **UI & Asset Polish (`app/static/css/styles.css`, `app/static/index.html`, `app/static/js/app.js`, `app/static/img/fallback-artwork.png`, `tests/test_frontend.py`):**
  - Added `#video-options-panel` `.is-active` toggle styling, excluded `mkv`/`webm` from audio bitrate upsampling notices, added `#library-media-type-filter` + rich metadata display (`artist`, `duration`, `media_type`), replaced blocking `alert()` calls with inline feedback, preserved URL on error retry, rehydrated active jobs on reload, and replaced the 1x1 fallback PNG with a 256x256 raster asset.
- **Antigravity Project Skills (`.agents/skills/`):**
  - Added `sonora-testing`, `sonora-security-audit`, `sonora-playlist-sync`, and `sonora-release-ops` skills with YAML frontmatter and documented `/skill-name` usage in `README.md`.

## [4.14.0-m21-m31] - 2026-12-07

### Remaining Official Phase B Milestones Complete (`M21, M22, M23, M25, M26, M29, M30, M31`)
- **M21 — Video Containers & Resolution Selection (`app/services/job_manager.py`, `app/api/v1/endpoints.py`, `app/static/js/app.js`, `tests/test_video_m21.py`):**
  - Wired `#video-options-panel` (`mp4`, `mkv`, `webm` containers and resolution cap selector populated dynamically from `available_video_heights`), forwarded `video_container`/`video_resolution`/`available_heights` through `POST /api/v1/jobs`, `POST /api/v1/jobs/{id}/retry`, and `resolve_format_and_profile()`, and served `video/mp4`, `video/x-matroska`, and `video/webm` MIME types without colliding with `audio/opus`.
- **M22 — FFmpeg Remuxing & Media Safety (`app/engine/audio_tagger.py`, `app/services/job_manager.py`, `tests/test_ffmpeg_safety_m22.py`):**
  - Added `_validate_local_ffmpeg_input()`, `-nostdin -protocol_whitelist file,pipe` on `convert_audio()`, `probe_media_info_with_ffmpeg()`, `remux_or_convert_video()`, and `JobManager` AAC copy, enforcing `-c copy` when compatible, SAR/DAR preservation, and strict anti-upscaling checks.
- **M23 — User-Owned Media Upload & Conversion (`app/api/v1/endpoints.py`, `app/services/job_manager.py`, `app/static/js/app.js`, `tests/test_uploads_m23.py`):**
  - Added `POST /api/v1/uploads/jobs` streaming `64 KiB` chunks into `data/temp/{job_id}/`, enforcing `MAX_UPLOAD_BYTES` (`413`), magic-byte + FFmpeg probe verification (`400`), session storage quota (`507`), queue limits (`429`), and frontend upload submission.
- **M25 & M26 — Per-Track Progress, Failure Recording & Track Retry (`app/services/job_manager.py`, `app/engine/archive_packager.py`, `app/api/v1/endpoints.py`, `app/static/js/app.js`, `tests/test_per_track_status_m25.py`, `tests/test_track_retry_m26.py`):**
  - Pre-registers selected tracks as `pending`, tracks live `downloading`/`converting`/`tagging`/`completed`/`failed` rows in SQLite & `#dl-tracks-progress`, fixed positional `selected_indices[idx - 1]` track matching, added `POST /api/v1/jobs/{job_id}/tracks/{track_index}/retry`, and implemented `merge_track_into_archive()` + modal retry controls.
- **M29 — Byte, Speed, ETA & Completion Telemetry (`app/engine/ytdlp_engine.py`, `app/db/repository.py`, `app/services/job_manager.py`, `app/api/v1/endpoints.py`, `app/static/index.html`, `app/static/js/app.js`, `tests/test_telemetry_m29.py`):**
  - Added `downloaded_bytes`/`total_bytes` across `ProgressEvent`, SQLite schema/migration, SSE/DB fallback, `#dl-bytes`, Completion Card metadata, and Library table/modal size display (gracefully handling unknown-total streams).
- **M30 — Queue Position & Admission Limits (`app/db/repository.py`, `app/engine/ytdlp_engine.py`, `app/services/job_manager.py`, `app/api/v1/endpoints.py`, `app/static/js/app.js`, `tests/test_queue_limits_m30.py`):**
  - Enforced `MAX_QUEUED_JOBS` global cap and `MAX_ACTIVE_JOBS_PER_SESSION` fairness cap (`HTTP 429 QUEUE_FULL`) with deterministic FIFO `queue_position` reporting across submission, listing, status, SSE events, cancellation, and shutdown.
- **M31 — Multi-Job Download Manager UI (`app/static/index.html`, `app/static/css/styles.css`, `app/static/js/app.js`, `tests/test_multi_job_ui_m31.py`):**
  - Added `#active-jobs-tray` and `#queue-another-btn` backed by an independent per-job `activeJobs` `EventSource`/polling tracker supporting concurrent updates, isolated cancellation, direct download links, clean terminal SSE teardown, and `360x800` responsiveness.

## [4.13.0-m41-m45] - 2026-12-07

### Batch 06 Completion (M41–M45): Browser E2E, Container Hardening, Scale, Resilience & Release Gate
- **M41 — Headless Chromium Browser E2E (`tests/test_browser_e2e.py`, `app/main.py`, `app/services/job_manager.py`, `app/api/v1/endpoints.py`, `app/static/js/app.js`):**
  - Added self-contained headless Chromium CDP E2E test suite running against live Uvicorn with isolated temp DB/dirs and local mocked media handlers across `1280x800` and `360x800` viewports.
  - Verified zero horizontal overflow, `>=44px` mobile controls, dark/light theme persistence, Escape modal & nav focus restoration, inspect -> edit -> SSE download -> HTTP `200`/`206` Range check -> Library filter/search/details/retry/delete, and playlist XSS safety.
  - Fixed `settings.DATA_DIR` `AttributeError` in `lifespan()` log path (`settings.TEMP_DIR.parent`), added `JobManager.worker_pool` property + `ensure_worker_pool()`, and included `"title"` in live SSE `event_data` with `renderCompletedState()` fallback.
  - Note: Built-in Chrome CDP WebSocket client (`websockets`) is used (`playwright` not installed / **unverified**).
- **M42 — Docker Runtime Hardening (`docker-compose.yml`, `Dockerfile`, `.dockerignore`, `app/engine/ytdlp_engine.py`, `app/main.py`, `.github/workflows/ci.yml`):**
  - Pinned `user: "1000:1000"` in `docker-compose.yml` alongside `read_only: true`, `/tmp` `tmpfs`, `cap_drop: [ALL]`, `no-new-privileges:true`, and CPU/memory/PID limits.
  - Added `ENV PYTHONUSERBASE=/home/sonora/.local`, `chmod -R a+rX /home/sonora/.local`, `ENV HOME=/tmp`, `TMPDIR=/tmp`, `XDG_CACHE_HOME=/tmp/.cache`, `/app/data` mode `0750` in `Dockerfile`, expanded `.dockerignore` (excluding root `ffmpeg.exe`, `SONORA-backup/`, `.github/`, `docs/`, `migration/`, `downloads/`), and set `"cachedir": False` in `ytdlp_engine.py`.
  - Updated `/readyz` to treat shut-down/missing `worker_pool` as unready (`503`) while remaining non-mutating, and added `docker-smoke` job (**CI-only**) in `.github/workflows/ci.yml`.
- **M43 — Database, SSE & Streaming Performance (`app/db/repository.py`, `app/api/v1/endpoints.py`, `tests/test_performance_m43.py`):**
  - Added composite index `idx_jobs_session_created ON jobs(session_id, created_at)` in `init_db()` and replaced `LEFT JOIN`/`GROUP BY` with a correlated subquery in `list_jobs_paginated()`, eliminating `SCAN j` and `USE TEMP B-TREE FOR ORDER BY`.
  - Added bounded `SSEBackpressureBuffer` (`deque(maxlen=...)`, single-flight wakeup) isolating slow SSE consumers without unbounded queue growth, and verified `<=64 KiB` chunk streaming (`_iter_file_range` + `create_playlist_zip`).
- **M44 — Disk Reservation Ledger & Circuit Breaker (`app/core/constants.py`, `app/db/repository.py`, `app/engine/janitor.py`, `app/services/job_manager.py`, `app/api/v1/endpoints.py`, `tests/test_resilience_m44.py`):**
  - Added atomic in-memory + DB `reserved_bytes` ledger (`get_total_reserved_bytes()`, `_enforce_global_disk_reservation_locked()`, `list_active_disk_reservations()`) preventing multi-worker TOCTOU disk overcommit, with automatic rollback on completion, failure, cancellation, and startup reconciliation.
  - Added thread-safe `CircuitBreaker` (`CIRCUIT_BREAKER_THRESHOLD=5`, `CIRCUIT_BREAKER_COOLDOWN_SECONDS=60`, `release_probe()` for non-upstream aborts) emitting `HTTP 503` + `Retry-After` on `/metadata`, `/jobs`, and `/jobs/{id}/retry` on persistent upstream failures while keeping single-job transient retries and client/SSRF validation intact.
- **M45 — Release Gate & Documentation Synchronization:**
  - Upgraded `.venv` `python-multipart` (`0.0.12` -> `0.0.34`, matching `>=0.0.20` for CVE-2024-53981), synchronized root docs, roadmaps, `CHANGELOG.md`, and `migration/parts.json` manifest; ran full `pytest`, `ruff`, security, manifest, and preservation checks; classified `docker-smoke` (**CI-only**) and `playwright`/`pip-audit`/`bandit` (**unverified**).

## [4.12.0-log01] - 2026-09-28

### Nuclear Audit Repair #12: LOG-01 — Request Correlation ID Middleware & Observability Hardening
- **ContextVar Correlation Tracking & Formatting (`app/core/logging.py`):**
  - Implemented async-safe `_request_id_ctx` using Python `contextvars` to manage request correlation lifecycles.
  - Implemented `CorrelationIdFilter` to automatically inject `request_id` (or `"-"`) into all LogRecords.
  - Formatted console logs with structured `[req_id=%(request_id)s]`.
- **Inbound Header Policy & Security Validation (`app/core/logging.py`, `app/main.py`):**
  - Added `correlation_id_middleware` extracting or generating high-entropy request IDs (`req_<16_hex_chars>`).
  - Enforced strict alphanumeric character validation (`^[a-zA-Z0-9_-]{8,64}$`) and rejected log injection characters (CR, LF, null, escape).
  - Attached `X-Request-ID` header to all HTTP responses and unhandled exception responses.
- **Worker Thread Context Propagation (`app/services/job_manager.py`, `app/api/v1/endpoints.py`):**
  - Attached originating `request_id` to `JobContext` during job creation.
  - Bound correlation ID to worker thread logging contexts during task execution.
- **Deterministic Test Suite (`tests/test_correlation_id_logging.py`):**
  - Added 20 unit and integration tests covering header policy, injection rejection, response echoing, context isolation, SSE stability, and sensitive credential protection.

## [4.11.0-ui01] - 2026-09-28

### Nuclear Audit Repair #11: UI-01 — Frontend Search Debounce, AbortController & Request Lifecycle Hardening
- **Reusable Debounce Utility (`app/static/js/app.js`):**
  - Implemented `debounce(func, waitMs = 250)` with `.cancel()` capability.
  - Collapses rapid typing into a single bounded network request after a 250ms settling window.
  - Automatically cancels pending timers when clearing the search input, changing filter chips, refreshing, or paging.
- **Active Request AbortController Lifecycle (`app/static/js/app.js`):**
  - Instantiates `AbortController` for each search request and aborts superseded in-flight requests with reason `'superseded'`.
  - Silently handles `AbortError` / `controller.signal.aborted` without raising false error toasts or disrupting table loading states.
- **Request Generation / Version Token Guard (`app/static/js/app.js`):**
  - Tracks `searchGeneration` counter on `libraryState`, verifying `currentGeneration === libraryState.searchGeneration` before rendering data.
  - Eliminates microtask and network latency races from out-of-order stale responses.
- **Deterministic Test Suite (`tests/test_frontend_search_debounce.py`):**
  - Added unit tests and simulated async typing race tests validating 250ms debounce, cancellation, generation guards, URL encoding, and AbortError suppression.

## [4.10.0-sec03] - 2026-09-28

### Nuclear Audit Repair #10: SEC-03 — Multi-Hop Proxy Client IP Validation & Spoofing Hardening
- **Multi-Hop Right-to-Left Trust Traversal (`app/core/security.py`):**
  - Implemented `extract_client_ip()` with strict right-to-left evaluation of `X-Forwarded-For` chains.
  - Traversal terminates at the first untrusted upstream IP outside the `TRUSTED_PROXIES` perimeter, preventing leftmost header spoofing.
  - Normalizes IP addresses (unwraps IPv4-mapped IPv6, strips port suffixes, validates IPv4/IPv6 literals).
- **CIDR Network Validation & Secure Defaults (`app/core/config.py`, `.env.example`):**
  - Added `parse_trusted_proxies()` and `is_trusted_proxy()` with full CIDR subnet matching (`IPv4Network` / `IPv6Network`).
  - Switched default `TRUSTED_PROXIES` to `[]` (zero trust by default for standalone deployments).
  - Added strict configuration validation raising `ValueError` on malformed IP/CIDR strings.
- **Deterministic Adversarial Test Matrix (`tests/test_security_proxy_ip.py`):**
  - Added 17 deterministic unit and integration tests covering spoofed headers, multi-proxy chains, mixed trust boundaries, malformed IPs, IPv6/IPv4-mapped notations, and rate-limiter identity defense.

## [4.9.0-med01] - 2026-09-28

### Nuclear Audit Repair #9: MED-01 — M4A / MP4 WebP Cover Artwork Compatibility
- **In-Memory WebP to JPEG Conversion (`app/engine/audio_tagger.py`):**
  - Implemented `_convert_webp_to_jpeg()` converting WebP cover artwork directly to high-quality JPEG in-memory.
  - Automatically composites transparent RGBA/LA artwork onto clean white RGB backgrounds.
  - Integrated into `_tag_m4a()` for MP4 `covr` atom embedding without temporary disk files.
- **Dependency & Regression Tests (`requirements.txt`, `pyproject.toml`, `tests/test_audio_tagger_webp.py`):**
  - Added `pillow>=10.4.0`.
  - Added deterministic tests for WebP, PNG, and JPEG cover artwork tagging in M4A media files.

## [4.8.0-inf01] - 2026-09-28

### Nuclear Audit Repair #8: INF-01 — YouTube Deployment Configuration Hardening (Proxy & Cookies Hooks)
- **Operator Egress Proxy & Cookies Settings (`app/core/config.py`):**
  - Added optional `YTDLP_PROXY: str | None = None` and `YTDLP_COOKIES_PATH: Path | None = None` with automatic path parsing.
  - Documented optional variables in `.env.example`.
- **yt-dlp Option Builder Integration (`app/engine/ytdlp_engine.py`):**
  - Propagated `opts["proxy"]` and `opts["cookiefile"]` to `build_ydl_options()` and `extract_media_info()` when configured.
  - Added fast-fail validation raising `FileNotFoundError` if a non-existent cookie file path is configured.
  - Maintained zero credential logging and strictly preserved existing `SEC-02` transport socket pinning and SSRF defenses.
- **Deterministic Configuration Tests (`tests/test_infra_ytdlp_config.py`):**
  - Added unit tests verifying default option cleanliness, proxy propagation, cookie file propagation, and missing-file exception handling.

## [4.7.0-perf01] - 2026-09-28

### Nuclear Audit Repair #7: PERF-01 — Playlist Archive 2x Disk Storage Spike Elimination
- **Incremental Disk Reclaim & Atomic Staging (`app/engine/archive_packager.py`):**
  - Updated `create_playlist_zip()` to write to an atomic staging archive `.{clean_title}.zip.tmp` and progressively unlink each source track file as soon as it is safely compressed into the archive stream.
  - Eliminated the $2.0\times$ storage spike during playlist packaging, reducing peak disk consumption by $\sim 50\%$.
  - Ensured loose unzipped tracks are completely cleaned upon archive finalization.
- **Cooperative Cancellation & Failure Teardown (`app/engine/archive_packager.py`):**
  - Added `cancel_event` checks between track member writes to raise `DownloadCancelledException` and unlink partial staging files.
  - Guaranteed no corrupted or partial archives are ever exposed in `COMPLETED_DIR`.
- **Deterministic Storage Regression Tests (`tests/test_archive_storage.py`):**
  - Added unit and integration tests verifying incremental source file reclaim, multi-format ZIP extraction integrity, cancellation teardown, and disk-full failure handling.

## [4.6.0-db01] - 2026-09-28

### Nuclear Audit Repair #6: DB-01 — SQLite Lock Contention from High-Frequency Progress Updates
- **Transient Lock Bounded Exponential Backoff Retry (`app/db/database.py`):**
  - Implemented `is_sqlite_busy_error()` detecting `SQLITE_BUSY` (code 5) and database/table locked errors.
  - Enhanced `get_db_write(max_retries=5)` with exponential jittered retry backoff during write transaction acquisition.
  - Preserved non-retriable immediate failures on `is_disk_full_error()` (SQLITE_FULL), `IntegrityError`, and syntax errors.
- **Progress Write Coalescing (`app/services/job_manager.py`):**
  - Separated volatile real-time in-memory telemetry (`context.emit(event)`) from durable SQLite progress updates.
  - Coalesced SQLite writes to at most once per 1.5s, on $\ge 5\%$ progress deltas, or milestone completion ($\ge 99\%$), reducing disk write transactions by $99\%$ while keeping status transitions (`TAGGING`, `COMPLETED`, `CANCELLED`, `FAILED`) instantaneous.
- **Deterministic Concurrency Regression Tests (`tests/test_concurrency_database.py`):**
  - Added unit and integration tests verifying multi-threaded concurrent writers/readers, busy lock retry recovery, write amplification reduction, and WAL configuration.

## [4.5.0-conc01] - 2026-09-28

### Nuclear Audit Repair #5: CONC-01 — Windows File-Lock Race During Cancellation & Janitor Cleanup
- **In-Memory Worker Registry Synchronization (`app/services/job_manager.py`):**
  - Added `get_running_job_ids()` and `is_job_active()` to `JobManager`.
  - Retained `JobContext` in `JobManager._active_jobs` until worker threads fully exit and finish post-processing.
- **Janitor Workspace Safety Invariant (`app/engine/janitor.py`):**
  - Updated `run_janitor_cleanup()` to query `active_job_ids = db_active_ids | job_manager.get_running_job_ids()`.
  - Enforced strict skip of any workspace currently belonging to an active worker thread, eliminating Janitor $\leftrightarrow$ Worker file-lock collisions on Windows.
- **Windows Safe Recursive Deletion (`app/engine/janitor.py`):**
  - Enhanced `safe_rmtree()` with Windows read-only attribute clearing (`_handle_remove_readonly`) and exponential backoff retry.
- **Deterministic Concurrency Regression Tests (`tests/test_concurrency_cancellation.py`):**
  - Added deterministic unit tests verifying Janitor skipping active cancelling workspaces, post-exit cleanup, Windows read-only deletion, and multi-job isolation.

## [4.4.0-ops01] - 2026-09-28

### Nuclear Audit Repair #4: OPS-01 — Docker Mounted Volume Permission Resolution
- **Step-Down Privileges Entrypoint (`docker-entrypoint.sh`, `Dockerfile`):**
  - Added `gosu` to Debian runtime image and configured `docker-entrypoint.sh` as container entrypoint.
  - Automatically ensures `/app/data/temp` and `/app/data/completed` exist, sets `0750` ownership to `sonora:sonora` (UID 1000), and drops privileges to unprivileged user.
  - Eliminated container startup `PermissionError` crashes when mounting host directories or Docker volumes.
- **Production Compose Volume Architecture (`docker-compose.yml`):**
  - Configured `sonora-data` named Docker volume by default, ensuring automatic permission initialization while preserving host bind-mount compatibility.
- **Application Startup Permission Probe (`app/main.py`):**
  - Added `.write_probe` test in FastAPI `lifespan()`, logging clear actionable diagnostic messages if storage permissions are restricted.
- **Container Configuration Regression Tests (`tests/test_production_readiness.py`):**
  - Added test assertions validating `Dockerfile` unprivileged user/entrypoint configuration, `docker-compose.yml` named volume mapping, and `docker-entrypoint.sh` security invariants.

## [4.3.0-rel01] - 2026-09-28

### Nuclear Audit Repair #3: REL-01 — Disk-Full Retry Suppression & Persistence Protection
- **Storage Exhaustion Error Classifier (`app/services/job_manager.py`):**
  - Implemented `is_disk_full_error()` with recursive causal chain traversal inspecting `errno.ENOSPC`, `errno.EDQUOT`, Windows `ERROR_DISK_FULL` (112), `ERROR_HANDLE_DISK_FULL` (39), SQLite `SQLITE_FULL` (13), and storage limit exceptions.
  - Ensured unambiguous distinction between storage exhaustion and transient errors (`database is locked`, timeouts, network drops).
- **Retry Suppression & Worker Protection (`app/services/job_manager.py`):**
  - Aborted retry loops immediately on attempt 1 when disk exhaustion is detected, eliminating worker thrashing and FFmpeg re-execution.
  - Emitted sanitized user-facing error `"Download failed because there is not enough storage space."` without internal path exposure.
  - Enforced scratchpad cleanup prior to terminal SQLite persistence write, maximizing available disk space for status updates.
- **Reliability & Storage Regression Test Suite (`tests/test_reliability_disk.py`):**
  - Created 12 deterministic unit and integration tests covering error classification, retry suppression on ENOSPC/SQLITE_FULL, transient error retry preservation, and concurrent worker safety.

## [4.2.0-sec02] - 2026-09-28

### Nuclear Audit Repair #2: SEC-02 — SSRF DNS Rebinding & TOCTOU Socket Pinning
- **SSRF Connection Factory & Socket Pinning (`app/core/security.py`):**
  - Implemented `safe_create_connection()` performing immediate pre-connect DNS resolution and validating every candidate IP address against blocked IPv4/IPv6 CIDRs.
  - Implemented `_safe_socket_connect()` establishing connections directly to verified IP addresses, preventing secondary unvalidated OS/socket DNS resolution.
  - Enforced dual-homed rejection: immediately aborted any host resolving to mixed public/private addresses.
- **yt-dlp Networking Integration (`app/engine/ytdlp_engine.py`):**
  - Hooked `yt_dlp.networking._urllib._create_http_connection` and `yt_dlp.networking._helper.create_connection` to use `safe_create_connection` across all HTTP/HTTPS and proxy requests.
  - Maintained zero global urllib monkeypatching; scoped strictly to yt-dlp execution.
- **SSRF & DNS Rebinding Regression Test Suite (`tests/test_security.py`):**
  - Created 15 deterministic unit and integration tests covering public hostnames, private IP detection, TOCTOU DNS rebinding simulation, loopback, mapped IPv6, RFC1918, link-local, cloud metadata (IMDS/AWS), redirects, and dual-homed DNS responses.

## [4.1.0-sec01] - 2026-09-28

### Nuclear Audit Repair #1: SEC-01 — Public Multi-User Privacy Leak
- **Cryptographic Anonymous Session Management (`app/core/session.py`, `app/core/config.py`, `app/main.py`):**
  - Generated 256-bit cryptographically secure session IDs via `secrets.token_urlsafe(32)`.
  - Added session cookie middleware automatically setting `sonora_session_id` (`HttpOnly`, `Path=/`, `SameSite=lax`, dynamic `Secure`).
- **Database Schema Migration & Indexing (`app/db/repository.py`):**
  - Added `session_id TEXT` column to `jobs` table schema and index `idx_jobs_session_id`.
  - Added zero-downtime migration in `init_db()` to alter existing databases cleanly.
  - Excluded legacy unassigned jobs (`session_id IS NULL`) from all public session queries.
- **REST & SSE Endpoint Ownership Enforcement (`app/api/v1/endpoints.py`, `app/services/job_manager.py`):**
  - Associated incoming download jobs with caller's `session_id`.
  - Restricted `GET /api/v1/jobs` library listings strictly to caller's active session.
  - Enforced ownership verification across `GET /api/v1/jobs/{job_id}`, `POST /api/v1/jobs/{job_id}/retry`, `POST /api/v1/jobs/{job_id}/cancel`, `GET /api/v1/jobs/{job_id}/events`, and `GET /api/v1/downloads/{job_id}/file`, returning generic `404 Not Found` on unauthorized access.
- **Adversarial Regression Test Suite (`tests/test_security_multiuser.py`):**
  - Created 6 comprehensive tests validating cookie lifecycle, SQLite persistence, session isolation, legacy job protection, and cross-user attack mitigation.

## [4.0.0-phase6] - 2026-09-28

### Phase 6: Public Web / Google Search / Production Readiness
- **Production Observability & Probes (`app/main.py`):**
  - Added `/healthz` liveness probe endpoint returning lightweight HTTP 200 health confirmation.
  - Added `/readyz` readiness probe endpoint performing real-time health checks on SQLite database connectivity, storage scratchpad write access, and threadpool worker health.
- **Search Engine Optimization & Indexability (`app/main.py`, `app/static/index.html`):**
  - Added `/robots.txt` endpoint dynamically generating crawl rules that explicitly disallow private `/api/` and `/data/` paths while declaring canonical sitemap location.
  - Added `/sitemap.xml` endpoint serving valid XML referencing only public canonical endpoints (`/`, `/privacy`, `/terms`).
  - Added canonical `<link rel="canonical">`, Open Graph, Twitter Cards, and Schema.org JSON-LD `@graph` (`SoftwareApplication`, `WebSite`) structured data.
- **Defense-in-Depth Security Headers (`app/main.py`):**
  - Added HTTP middleware injecting `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: strict-origin-when-cross-origin`, `Permissions-Policy`, and `Cross-Origin-Opener-Policy: same-origin`.
  - Added `X-Robots-Tag: noindex, nofollow, noarchive` on all `/api/*` and `/data/*` responses to ensure zero search engine indexing of private jobs or downloads.
- **Public Informational Sections & Legal Pages (`app/static/index.html`, `app/static/css/styles.css`, `app/static/js/app.js`):**
  - Added public *How It Works* step breakdown, *Download Profiles & Codec Fidelity* showcase, and *Trust & Privacy* statements into initial HTML.
  - Added accessible modal dialogs and dedicated routes (`/privacy`, `/terms`) for Privacy Policy, Terms of Service, and DMCA Copyright Guidance.
- **Containerization & Deployment (`Dockerfile`, `.dockerignore`, `docker-compose.yml`):**
  - Created multi-stage Debian-slim `Dockerfile` with system FFmpeg, non-root user `sonora`, `/healthz` container healthcheck, volume mounts for `/app/data`, and optimized production `uvicorn` entrypoint.
  - Configured production `docker-compose.yml` and `.dockerignore`.
- **Continuous Integration (`.github/workflows/ci.yml`):**
  - Created GitHub Actions CI workflow running Ruff linting and pytest automated testing on Python 3.12.
- **Automated Test Suite (`tests/test_production_readiness.py`):**
  - Created test suite validating liveness/readiness probes, robots.txt, XML sitemaps, security headers, X-Robots-Tag directives, JSON-LD schemas, and legal routes.

## [3.7.0-phase5.feature3] - 2026-09-28

### Phase 5 / Feature 3: Persistent Download Library & History
- **Database Repository Query Aggregation (`app/db/repository.py`):**
  - Added `list_jobs_paginated()` supporting limit/offset pagination, status filtering, profile filtering, parameterized search matching title/url/id, and `COUNT(t.id) AS track_count` aggregation.
- **REST Endpoints & Path Confinement Security (`app/api/v1/endpoints.py`):**
  - Added `GET /api/v1/jobs` delivering paginated job items with pagination metadata (`page`, `page_size`, `total_items`, `total_pages`, `has_next`, `has_prev`).
  - Redacted internal raw filesystem `file_path` from API payloads to prevent internal server path leakage.
  - Implemented `_check_file_availability()` with strict `is_relative_to(settings.COMPLETED_DIR.resolve())` confinement, exposing `file_available: bool` and `download_url: str | None`.
  - Updated `GET /api/v1/jobs/{job_id}` to include sanitized error messages, file availability flags, and ordered playlist tracks.
  - Added `POST /api/v1/jobs/{job_id}/retry` to safely requeue failed, cancelled, or completed download jobs with preserved parameters and track selections, while guarding against retrying in-flight active jobs.
- **Frontend UI & Interactive Experience (`app/static/index.html`, `app/static/css/styles.css`, `app/static/js/app.js`):**
  - Added `#library` section in navigation and main content area.
  - Implemented search input with 300ms debounce and stale response prevention.
  - Implemented status and profile filter dropdowns, manual refresh button, and responsive table list view.
  - Implemented Job Details & Tracklist modal dialog inspecting comprehensive job metadata, error traces, and playlist items.
  - Added dynamic row actions for direct file downloads, Purged indicators for storage-cleaned jobs, and one-click Retry buttons that switch into downloading state.
- **Automated Regression Test Suite (`tests/test_library.py`):**
  - Created test suite verifying repository pagination/filtering/aggregation, API endpoints, file availability checking, retry validation/rate limiting, and frontend template contracts.

## [3.6.0-phase5.feature2] - 2026-09-28

### Phase 5 / Feature 2: Pre-Download Metadata & Artwork Editor
- **Metadata Override Model (`app/models/metadata.py`):**
  - Implemented `MetadataOverride` Pydantic model supporting optional `title`, `artist`, `album`, `year` (1000..2100), and `artwork` (base64/data URL).
  - Implemented ASCII control character stripping preserving international Unicode song titles and artists.
  - Implemented safe base64 decoding with strict 10MB payload size limits and magic-byte validation (JPEG, PNG, WEBP).
  - Implemented `save_artwork_to_isolated_temp()` ensuring uploaded images are confined to job-isolated scratchpads.
- **Audio Tagging Year Support (`app/engine/audio_tagger.py`):**
  - Added release year tag embedding across all supported audio containers: MP3 (`TYER`/`TDRC`), M4A (`©day`), FLAC (`date`), Opus (`date`), and WAV (`TYER`).
- **Job Pipeline & Tagging Precedence (`app/services/job_manager.py`):**
  - Updated `submit_job()`, `_run_job_with_retries()`, and `_execute_job_pipeline()` to accept `metadata_overrides` and `track_overrides`.
  - Enforced strict metadata precedence: User Override > Scraped yt-dlp Metadata > Default Fallback.
  - Ensured temporary custom artwork is stored in job-scoped temp directory and cleaned up safely upon job completion, failure, or cancellation.
- **API Request Contract (`app/api/v1/endpoints.py`):**
  - Extended `JobSubmitRequest` with optional `metadata_overrides` and `track_overrides` fields while maintaining full backward compatibility with legacy requests.
- **Frontend Review & Editor UI (`app/static/index.html`, `app/static/css/styles.css`, `app/static/js/app.js`):**
  - Replaced immediate auto-download flow with interactive Pre-Download Metadata Review & Editor.
  - Added editable form fields for Track Title, Artist, Album, and Year with Revert to Detected button.
  - Added interactive Album Cover Dropzone with drag & drop support, file picker, live thumbnail preview, and original artwork restoration.
  - Added playlist track switching for individual track metadata review while preserving multi-track selection for batch downloads.
- **Automated Regression Test Suite (`tests/test_metadata_editor.py`):**
  - Added comprehensive test suite covering validation models, image magic bytes, isolated temp storage, tagging precedence, year embedding, API payloads, and frontend DOM semantics.

## [3.5.0-phase5.feature1] - 2026-09-28

### Phase 5 / Feature 1: Download Profiles Implementation
- **Core Profile Taxonomy:** Added `DownloadProfile` enum (`audiophile`, `standard`, `space_saver`, `raw_video`) and `PROFILE_TAXONOMY` metadata mapping specifications in `app/core/constants.py`.
- **Database Schema & Persistence:** Added `profile TEXT NOT NULL DEFAULT 'standard'` column to `jobs` table in `app/db/repository.py:SCHEMA_SQL` and column migration in `init_db(conn)`. Updated `create_job()` to accept and persist `profile`.
- **Engine / yt-dlp Options Assembly:** Updated `build_ydl_options()` and `execute_download()` in `app/engine/ytdlp_engine.py` to support profile-driven options:
  - `AUDIOPHILE`: `format="bestaudio/best"`, `preferredcodec="flac"`
  - `STANDARD`: `format="bestaudio/best"`, `preferredcodec="mp3"`, `preferredquality="320"`
  - `SPACE_SAVER`: `format="bestaudio[ext=m4a]/bestaudio[acodec=aac]/bestaudio/best"`, `preferredcodec="m4a"`, `preferredquality="128"`
  - `RAW_VIDEO`: `format="bestvideo[ext=mp4]+bestaudio[ext=m4a]/bestvideo+bestaudio/best"`, `merge_output_format="mp4"`, no audio extraction
  - Preserved backward compatibility when `profile` is omitted.
- **Video Packaging & Audio Tagging:**
  - Expanded `MEDIA_EXTENSIONS` in `app/engine/archive_packager.py` and scratchpad discovery in `app/services/job_manager.py` to support `.mp4`, `.mkv`, and `.webm`.
  - Added `.mp4` container tagging support in `app/engine/audio_tagger.py:tag_audio_file()`.
- **API Endpoints & Validation:**
  - Added `GET /api/v1/profiles` endpoint delivering full profile taxonomy and metadata.
  - Added `profile` field with `@field_validator` in `JobSubmitRequest` (`app/api/v1/endpoints.py`).
  - Added `video/mp4` and `video/x-matroska` MIME type handling in `download_job_file`.
- **Frontend UI & Accessibility:**
  - Added Download Profile selector chips in `app/static/index.html` with `role="radiogroup"`, `role="radio"`, and dynamic descriptions.
  - Implemented responsive `.profile-grid` and `.profile-chip` styles in `app/static/css/styles.css`.
  - Added profile selection, keyboard arrow navigation, and profile inclusion in `/api/v1/jobs` payload in `app/static/js/app.js`.
- **Automated Tests:**
  - Created `tests/test_profiles.py` with 17 unit and integration tests.
  - Added `test_download_profiles_dom_semantics_and_styles` in `tests/test_frontend.py`.

## [3.4.0-phase4.sprint2.batch3] - 2026-09-28

### Medium-Priority Production Hardening
- **MED-01 (RateLimiter Memory Growth & Pruning):** Added bounded storage (`max_tracked_clients=10000`)
  and automatic periodic pruning of stale timestamps in `RateLimiter` (`app/services/job_manager.py`),
  preventing long-term memory bloat. Added unit tests in `tests/test_quota_enforcement.py`.
- **MED-02 (ID3v2.3 MP3 Windows Explorer Compatibility):** Configured `v2_version=3` when saving MP3
  metadata in `app/engine/audio_tagger.py:_tag_mp3()`, resolving ID3v2.4 parsing incompatibility in
  Windows Explorer and legacy players. Added regression test in `tests/test_audio_tagger.py`.
- **MED-03 (WAV RIFF/ID3 Tagging Support):** Implemented `_tag_wav()` using `mutagen.wave.WAVE` and
  ID3 chunks in `app/engine/audio_tagger.py`, embedding Title, Artist, Album, and Cover Art into WAV
  downloads. Added regression test in `tests/test_audio_tagger.py`.
- **MED-04 (Multi-File Non-Playlist ZIP Packaging):** Updated `_execute_job_pipeline()` in
  `app/services/job_manager.py` to automatically package all generated audio files into a ZIP archive
  whenever `is_playlist or len(final_files) > 1`. Added regression test in `tests/test_job_manager.py`.
- **MED-05 (Browser Favicon & 404 Prevention):** Created modern brand SVG favicon
  `app/static/img/favicon.svg`, linked it in `app/static/index.html`, and added `/favicon.ico` route
  in `app/main.py`. Added regression test in `tests/test_frontend.py`.
- **MED-06 (URL Input Accessibility & Screen Reader Label):** Added `<label for="url-input" class="sr-only">`,
  `aria-label`, and `.sr-only` CSS utility in `index.html` and `styles.css`. Added regression test
  in `tests/test_frontend.py`.
- **MED-07 (Format Chips Radiogroup Semantics & Arrow Navigation):** Added `role="radiogroup"`,
  `role="radio"`, and `aria-checked` to format options in `index.html`. Implemented arrow key navigation
  (`ArrowRight`, `ArrowLeft`, `ArrowDown`, `ArrowUp`) and roving `tabindex` in `app/static/js/app.js`.
  Added regression test in `tests/test_frontend.py`.
- **MED-08 (Dynamic Status & Error ARIA Live Regions):** Added `role="status"` and `aria-live="polite"`
  on `#dl-status-text` and `#progress-percent`, `role="progressbar"` on `#progress-bar-track`, and
  `role="alert"` / `aria-live="assertive"` on `#error-message`. Added test in `tests/test_frontend.py`.
- **MED-09 (Uncapped Metadata Extraction Cap):** Added `"playlistend": settings.MAX_PLAYLIST_ITEMS` in
  `extract_media_info()` (`app/engine/ytdlp_engine.py`), guarding against memory exhaustion on large
  playlists. Added test in `tests/test_metadata_service.py`.
- **MED-10 (Dark Mode Depth & Elevation Tokens):** Added `--shadow-sm/md/lg` tokens and
  `color-scheme: dark;` to `[data-theme="dark"]` in `app/static/css/styles.css`. Added regression test
  in `tests/test_frontend.py`.

## [3.3.0-phase4.sprint2.batch2] - 2026-09-27

### High-Priority Security & Edge Case Hardening
- **HIGH-01 (Secondary DNS Rebinding / Pre-Send Validation):** Enhanced `install_ssrf_redirect_protection()` in `app/engine/ytdlp_engine.py` to hook `yt_dlp.networking._urllib.UrllibHandler` (`_send`/`send`) to perform pre-send hostname resolution and CIDR validation via `validate_url(req_url, resolve_dns=True)`. Added regression test in `tests/test_api.py`.
- **HIGH-02 (Windows Reserved Device Names Protection):** Added `WINDOWS_RESERVED_NAMES_REGEX` matching `CON`, `PRN`, `AUX`, `NUL`, `COM1-9`, `LPT1-9` in `app/engine/sanitizer.py`. Safely prefixed matching filenames with an underscore in `sanitize_filename()`, `format_track_filename()`, and `safe_path_join()`, preventing Win32 device name collision crashes. Added comprehensive tests in `tests/test_sanitizer.py`.
- **HIGH-03 (Empty Playlist Selection Prevention):** Fixed logic where deselecting all playlist items downloaded the full playlist. In `app/static/js/app.js`, disabled the download button when 0 items are selected. In `app/api/v1/endpoints.py`, rejected empty `selected_indices` with HTTP 400 `INVALID_URL`. In `app/engine/ytdlp_engine.py`, explicitly configured `opts["playlist_items"] = "0"` when an empty list is passed. Added regression tests in `tests/test_api.py` and `tests/test_frontend.py`.
- **HIGH-04 (Playlist Checklist Layout Constraints):** Implemented `.playlist-checklist-container`, `.checklist-header`, and `.playlist-items-list` with `max-height: 280px; overflow-y: auto;` and styled custom scrollbars in `app/static/css/styles.css`, preventing unbounded vertical growth on large playlists. Added regression test in `tests/test_frontend.py`.
- **HIGH-05 (Tracks Table Uniqueness & Idempotent Upsert):** Added `UNIQUE(job_id, track_index)` constraint and `idx_tracks_job_track` unique index in `app/db/repository.py:SCHEMA_SQL`. Added migration in `init_db(conn)` and upgraded `add_track_to_job()` to use `ON CONFLICT(job_id, track_index) DO UPDATE`, preventing duplicate track records on retry. Added regression test in `tests/test_database.py`.
- **HIGH-06 (Cancellation-Aware Retry Backoff):** Replaced uninterruptible `time.sleep` in `app/services/job_manager.py:_run_job_with_retries()` with `context.cancel_event.wait(timeout=sleep_duration)`, allowing instant cancellation response and rapid worker shutdown during retry backoff. Added configurable `settings.RETRY_BACKOFF_BASE_SECONDS` and regression test in `tests/test_job_manager.py`.
- **HIGH-07 (Reverse Proxy Client IP Trust & Spoofing Defense):** Added `TRUSTED_PROXIES` configuration setting in `app/core/config.py` with comma-separated validator. Implemented `extract_client_ip()` in `app/api/v1/endpoints.py` to safely inspect `X-Forwarded-For` and `X-Real-IP` only when connecting from trusted proxies. Added regression test in `tests/test_api.py`.

## [3.2.0-phase4.sprint2.batch1] - 2026-09-27

### Reliability & Concurrency Hardening
- **CRIT-01 (Database Schema DDL Contention):** Eliminated repeated schema initialization DDL calls (`init_db`) on every database connection acquisition in `app/db/database.py`. Implemented thread-safe `_INITIALIZED_DATABASES` set cache and upfront schema initialization in `app/main.py:lifespan()`. Added regression test `test_schema_init_db_runs_only_once_per_database_path` in `tests/test_database.py`.
- **CRIT-02 (Frontend Bounded SSE Polling Fallback):** Resolved unbounded polling loop in `app/static/js/app.js:startPollingFallback()`. Enforced strict boundaries: `MAX_POLL_404_RETRIES = 2`, `MAX_POLL_FAILURES = 5`, and `MAX_POLL_ATTEMPTS = 180` (6 minutes maximum duration), with guaranteed cleanup in `cancelDownload()`. Added regression test `test_sse_polling_fallback_bounded_retries` in `tests/test_frontend.py`.

## [3.1.0-phase4.sprint1] - 2026-09-23

### Security & Hardening
- **CRIT-01 (SSE Progress Event Attribute Crash):** Corrected `stream_job_events` attribute mapping in `endpoints.py` to match `ProgressEvent` canonical dataclass fields (`stage`, `speed_bytes`, `current_track`, `track_index`). Added clean termination upon entering terminal states.
- **CRIT-02 (DOM XSS in Playlist Rendering):** Replaced `innerHTML` injection in `renderPlaylistItems()` in `app.js` with safe programmatic DOM node creation and `textContent` assignment, neutralizing script injection vectors from untrusted metadata.
- **CRIT-03 (Application Shutdown Lifecycle):** Updated FastAPI `lifespan` in `main.py` to invoke `get_job_manager().shutdown(wait=True)` and `janitor.join(timeout=5.0)`, preventing abandoned background threads and child processes upon server shutdown.
- **CRIT-04 (Secondary SSRF & Redirect Protection):** Wired `validate_redirect()` into `yt-dlp` redirect handler via `install_ssrf_redirect_protection()`, scoped to execution time to eliminate global monkeypatching of standard library `urllib`.
- **CRIT-05 (CORS Policy Hardening):** Removed unsafe `allow_origins=["*"]` + `allow_credentials=True` combination. Implemented configurable `CORS_ORIGINS` whitelist, safe credentials handling, and comma-separated string parsing in `config.py` and `main.py`.
- **CRIT-06 (Vulnerable Multipart Dependency):** Upgraded `python-multipart` from `0.0.12` to `>=0.0.20` in `requirements.txt` and `pyproject.toml` to remediate CVE-2024-53981 and header DoS risks.
- **CRIT-07 (Metadata Inspection Deadlock):** Added `AbortController` with a 15-second bounded timeout and a user-facing Cancel button (`#cancel-inspecting-btn`) in `app.js` and `index.html`.
- **HIGH-02 (File Delivery Directory Confinement):** Added path resolution confinement validation in `download_job_file` in `endpoints.py`, ensuring requested files strictly reside within `settings.COMPLETED_DIR`.
- **HIGH-06 (Double-Submit Network Race Conditions):** Disabled `#submit-btn` and `#start-download-btn` during active network requests with visual state feedback to prevent redundant job creation.
- **HIGH-07 (CSS Syntax Error):** Fixed unclosed brace on `.feature-icon` in `styles.css` that corrupted `.mobile-menu-btn`.
- **TEST-ISOLATION (Test Database Isolation & Thread Safety):** Added autouse `isolate_test_environment` fixture in `tests/conftest.py` ensuring all tests operate strictly in `tmp_path`, with teardown cancellation of active `JobContext` instances. Mocked threadpool execution in endpoint tests to prevent background worker thread leakage, yt-dlp retry loops, and I/O exceptions on closed log streams.
- **AUDIT-01 (Rate Limit Test Worker Leakage):** Mocked `job_mgr._executor.submit` in `tests/test_quota_enforcement.py` to prevent background threads from reaching real YouTube endpoints during rate limit assertions.
- **AUDIT-02 (Urllib Monkeypatch Contamination):** Removed global `urllib.request` handler monkeypatching; restricted redirect validation to `yt-dlp` execution and documented TOCTOU DNS rebinding boundary.
- **AUDIT-03 (SSE Stream Timing Flakiness):** Replaced static event emission with registration callback hook in `tests/test_api.py`, ensuring 100% deterministic SSE event delivery.
- **AUDIT-04 (SSE Database Fallback Schema Parity):** Aligned keys in database fallback events (`stage`, `current_title`, `current_track`, `total_tracks`, `completed_tracks`, `track_index`) with canonical `ProgressEvent` schema in `endpoints.py`.
- **AUDIT-07 (Comma-Separated CORS Environment Parsing):** Added Pydantic `field_validator` in `config.py` to parse comma-separated `CORS_ORIGINS` environment variables cleanly into `list[str]`.
- **AUDIT-08 (Worker Abandonment on Test Shutdown):** Updated all test fixture shutdowns (`test_job_manager.py`, `test_quota_enforcement.py`) from `wait=False` to `wait=True`.
- **REGRESSION-TESTS:** Added 4 new regression tests in `tests/test_api.py` covering database fallback schema, CORS parsing, urllib isolation, and yt-dlp redirect protection. Maintained 0 Ruff linter errors.

## [3.0.0-phase3.m10] - 2026-09-22

### Added
- **Full SONORA Phase 3 Web Experience:**
  - Swiss-inspired typography, minimal aesthetics, warm off-white background (`#F9F8F6`), and elevated white cards.
  - Startup Animation: 4-cord acoustic harmonic SVG curves, wordmark reveal, subtitle reveal, and full `prefers-reduced-motion` compliance.
  - Complete Landing Page: Sticky header, responsive navigation, mobile drawer menu, feature grid, supported sites, FAQ accordion, and semantic footer.
  - Honest Format & Quality Selection: Transcoded MP3 (320kbps, 256kbps, VBR V0), Direct Stream Copy (M4A AAC, Opus), and FLAC container.
  - Playlist Queue Experience: Track checklist with individual item checkboxes, Select All / Deselect All toggle, live counter, and ZIP delivery.
  - Real-Time Telemetry: Server-Sent Events (`/api/v1/jobs/{id}/events`) with live progress bar %, download speed (MB/s), ETA (s), and polling fallback.
  - State Management: Cooperative cancellation, error sanitization cards (no internal path or raw traceback leakage), and reset flows.
  - Full Mobile & Accessibility Support: 375px/768px/1280px responsive viewports, touch targets ≥ 44px, `:focus-visible` focus rings, and ARIA attributes.
  - Automated Frontend & API Test Suite: 90/90 passing automated pytest unit/integration tests with 0 Ruff linter errors.

## [3.0.0-phase3.m1] - 2026-09-22

### Added
- **FastAPI ASGI Server (`app/main.py`):** Mounted static directory, CORS middleware, API v1 router, and background lifecycles for JobManager and Janitor.
- **REST & SSE Endpoints (`app/api/v1/endpoints.py`):**
  - `POST /api/v1/metadata`: pre-flight SSRF check & tracklist discovery.
  - `POST /api/v1/jobs`: download task dispatch with rate limiting & quota checks.
  - `GET /api/v1/jobs/{id}`: status and telemetry query.
  - `POST /api/v1/jobs/{id}/cancel`: cooperative cancellation token trigger.
  - `GET /api/v1/jobs/{id}/events`: real-time SSE stream.
  - `GET /api/v1/downloads/{id}/file`: safe completed file delivery.
- **SONORA Single-Page App (`app/static/index.html`):** Complete semantic HTML shell with startup overlay, hero, state views, and features.
- **Swiss Design System (`app/static/css/styles.css`):** Light/dark CSS tokens, typography hierarchy, responsive grids, and animation keyframes.
- **State Machine Controller (`app/static/js/app.js`):** Client-side state transitions, SSE listener, theme toggle, and playlist selector.
- **Automated Integration Tests (`tests/test_api.py`):** 7 comprehensive endpoint tests verifying web delivery, SSRF rejection, and lifecycle queries.

### Fixed
- Fixed SQLite WAL concurrency transactions (`get_db_read` vs `get_db_write`).
- Fixed zombie startup recovery and Janitor decoupled deletions.
- Fixed YouTube WebP to JPEG thumbnail conversion before ID3 tagging.
- Fixed native M4A and Opus stream copying without re-encoding loss.
- Fixed composite playlist monotonic progress calculation.
