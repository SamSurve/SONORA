# SONORA — System Architecture

**Document Status:** Reflects the **actual codebase** at `E:\MUSIC DOWNLODER` as of 2026-12-07 (`origin/master` at `dcc4f3b` M41–M45 plus completed working-tree Phase B milestones `M21, M22, M23, M25, M26, M29, M30, M31`).
**Legacy Note:** Several internal modules, settings, and `data/auralis.db` retain the earlier project identifier `Auralis` while user-facing endpoints, templates, and containers identify the application as **SONORA** (`v3.0.0` in [app/main.py](app/main.py)).

---

## 1. Current Implementation

### 1.1 High-Level System Architecture

SONORA is a **single-process modular monolithic FastAPI application** backed by SQLite (WAL mode), a `ThreadPoolExecutor` worker pool, `yt-dlp`, `FFmpeg`, `Mutagen`, `Pillow`, and a static HTML/CSS/Vanilla JavaScript single-page frontend.

```mermaid
flowchart TB
    subgraph Client["Client Tier (Browser SPA: app/static/)"]
        UI["index.html + styles.css + app.js"]
        SSEClient["EventSource + 2s Polling Fallback"]
    end

    subgraph Web["Web & Middleware Tier (app/main.py)"]
        FastAPIApp["FastAPI ASGI App (lifespan)"]
        CORS["CORSMiddleware"]
        CorrID["correlation_id_middleware (X-Request-ID)"]
        SecHeaders["security_and_robots_headers_middleware + Session Cookie"]
        StaticFiles["StaticFiles (/static) + Public/Probe Routes"]
    end

    subgraph API["API v1 Router (app/api/v1/endpoints.py)"]
        MetaAPI["POST /api/v1/metadata"]
        JobsAPI["POST/GET /api/v1/jobs, /jobs/{id}, /retry, /cancel"]
        EventsAPI["GET /api/v1/jobs/{id}/events (SSE)"]
        FileAPI["GET /api/v1/downloads/{id}/file"]
        ProfAPI["GET /api/v1/profiles"]
    end

    subgraph Services["Service & Validation Tier"]
        MetaSvc["metadata_service.extract_metadata()"]
        JobMgr["JobManager (ThreadPoolExecutor + RateLimiter + JobContext)"]
        SecGuard["security.py (SSRF CIDR/DNS + extract_client_ip)"]
        SessionSvc["session.py (256-bit HttpOnly cookie)"]
        MetaModel["models/metadata.py (MetadataOverride + Artwork Validation)"]
    end

    subgraph Engine["Media & Lifecycle Engine (app/engine/)"]
        YTDLP["ytdlp_engine.py (yt-dlp wrapper)"]
        FFmpegLoc["ffmpeg_locator.py (Binary Discovery)"]
        Tagger["audio_tagger.py (FFmpeg convert + Mutagen + Pillow WebP->JPG)"]
        Packager["archive_packager.py (ZIP + Incremental Reclaim)"]
        Sanitizer["sanitizer.py (Filename + Windows Reserved + Path Join)"]
        Janitor["janitor.py (JanitorDaemon + safe_rmtree + disk_usage)"]
    end

    subgraph Storage["Persistence & Local Storage (data/)"]
        DB[("SQLite WAL: data/auralis.db (jobs, tracks)")]
        TempDir[("data/temp/{job_id}/")]
        CompDir[("data/completed/{job_id}/")]
    end

    UI -->|"REST JSON"| FastAPIApp
    SSEClient -->|"SSE /events or GET /jobs/{id}"| FastAPIApp
    FastAPIApp --> CORS --> CorrID --> SecHeaders
    SecHeaders --> StaticFiles
    SecHeaders --> API
    MetaAPI --> MetaSvc --> SecGuard
    MetaSvc --> YTDLP
    JobsAPI --> JobMgr
    EventsAPI --> JobMgr
    FileAPI --> CompDir
    JobMgr --> SecGuard
    JobMgr --> MetaModel
    JobMgr --> YTDLP --> FFmpegLoc
    JobMgr --> Tagger
    JobMgr --> Packager
    JobMgr --> Sanitizer
    JobMgr --> DB
    JobMgr --> TempDir
    JobMgr --> CompDir
    Janitor --> DB
    Janitor --> TempDir
    Janitor --> CompDir
```

### 1.2 FastAPI Entrypoint & HTTP Request Lifecycle (`app/main.py`)

- **Application Boot & Shutdown (`lifespan`, lines 37–78):**
  1. Creates `settings.TEMP_DIR` (`data/temp`) and `settings.COMPLETED_DIR` (`data/completed`), then performs a `.write_probe` touch/unlink test to fail fast on volume permission errors (`OPS-01`).
  2. Calls `ensure_db_initialized(settings.DB_PATH)` (`app/db/database.py`) so SQLite schema and migrations complete before requests or workers start.
  3. Instantiates/fetches the `JobManager` singleton (`get_job_manager()`), which runs `reconcile_startup_jobs()`.
  4. Starts `JanitorDaemon` (`interval_seconds=300` default) as a daemon background thread.
  5. On shutdown: calls `get_job_manager().shutdown(wait=True)`, `janitor.stop()`, and `janitor.join(timeout=5.0)`.
- **Middleware Stack (`app/main.py`):**
  - `CORSMiddleware`: Configured from `settings.CORS_ORIGINS` (default `["http://localhost:8000", "http://127.0.0.1:8000", "http://localhost:3000"]`), `allow_methods=["GET", "POST", "DELETE", "OPTIONS"]`, `allow_headers=["*"]`, and `allow_credentials=False` (always forced `False` if `"*"` is present).
  - `correlation_id_middleware`: Validates incoming `X-Request-ID` against `^[a-zA-Z0-9_-]{8,64}$` (rejecting `\r`, `\n`, `\x00`, `\x1b`) or generates `req_<16 hex>` via `secrets.token_hex(8)`, binds a `contextvars.ContextVar`, and attaches `X-Request-ID` to all responses.
  - `security_and_robots_headers_middleware`: Resolves/creates `sonora_session_id` cookie (`HttpOnly`, `SameSite=lax`, `Secure` in `APP_ENV=production` or HTTPS), attaches `Content-Security-Policy`, HTTPS-gated `Strict-Transport-Security`, `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: strict-origin-when-cross-origin`, `Permissions-Policy`, `Cross-Origin-Opener-Policy: same-origin`, and injects `X-Robots-Tag: noindex, nofollow, noarchive` on `/api/` and `/data/` paths.
- **Public, Static, and Observability Endpoints (`app/main.py`):**
  - `GET /` (serves `app/static/index.html`) and `/static` (`StaticFiles`).
  - `GET /healthz` (fast `{"status": "ok", "app": "SONORA"}`).
  - `GET /readyz` (executes `SELECT 1;`, performs non-mutating `os.access` read/write readiness checks on `TEMP_DIR` and `COMPLETED_DIR`, checks `manager.worker_pool` is initialized and not `_shutdown`, returns `200` or `503`).
  - `GET /robots.txt`, `GET /sitemap.xml`, `GET /privacy`, `GET /terms`, `GET /favicon.ico`.
  - Global `Exception` handler logs stack traces server-side and returns sanitized `500 INTERNAL_ERROR` JSON with `request_id`.

### 1.3 API v1 Routing (`app/api/v1/endpoints.py`)

Mounted under prefix `/api/v1`:

| Method & Path | Handler | Auth / Limit | Responsibility |
|---|---|---|---|
| `POST /api/v1/metadata` | `inspect_metadata` | Session + `metadata_rate_limiter` + `CircuitBreaker` | Runs `extract_metadata()` in asyncio threadpool (`503` + `Retry-After` if breaker open). |
| `POST /api/v1/jobs` | `create_download_job` | Session + `RateLimiter` + `CircuitBreaker` + Queue Caps | Rejects empty `selected_indices` (`400`), enforces disk reservation/session quota (`507`) & `MAX_QUEUED_JOBS`/`MAX_ACTIVE_JOBS_PER_SESSION` (`429 QUEUE_FULL`), returns `201` with `queue_position`. |
| `POST /api/v1/uploads/jobs` | `create_upload_conversion_job` | Session + `RateLimiter` + Queue Caps + `CircuitBreaker` | Streams user-owned media in `64 KiB` chunks (`MAX_UPLOAD_BYTES` `413`), verifies magic bytes & FFmpeg stream probe (`400`), enqueues conversion/remux job (`201`). |
| `GET /api/v1/jobs` | `list_download_jobs` | Session cookie | Paginated (`page_size` capped `1..100`), filters by `status`, `profile`, `media_type`, `q`, `session_id`; attaches `queue_position` & byte telemetry, redacts `file_path`. |
| `GET /api/v1/jobs/{job_id}` | `get_job_status` | Session cookie (`404` if mismatch) | Returns formatted job dict (`queue_position`, `downloaded_bytes`, `total_bytes`, track summary counts) plus ordered `tracks` array. |
| `POST /api/v1/jobs/{job_id}/tracks/{track_index}/retry` | `retry_single_track_execution` | Session + `RateLimiter` + `CircuitBreaker` | Retries only the targeted `failed` playlist track and atomically merges it into the existing archive via `merge_track_into_archive()`. |
| `POST /api/v1/jobs/{job_id}/retry` | `retry_job_execution` | Session + `RateLimiter` + `CircuitBreaker` | Rejects active jobs (`400`), enforces `CircuitBreaker` (`503`) & queue limits (`429`), submits a **new** job with prior parameters (including video container/resolution). |
| `POST /api/v1/jobs/{job_id}/cancel` | `cancel_job_execution` | Session cookie (`404` if mismatch) | Calls `job_manager.cancel_job(job_id)`. |
| `DELETE /api/v1/jobs/{job_id}` | `delete_job_entry` | Session cookie (`404`/`409`) | Refuses active/cancelling jobs (`409`), deletes DB job/tracks and reclaims temp + completed files. |
| `DELETE /api/v1/jobs` | `bulk_delete_jobs` | Session cookie | Bulk terminal cleanup (`completed`/`failed`/`cancelled`/`expired`) for calling session. |
| `GET /api/v1/jobs/{job_id}/events` | `stream_job_events` | Session + `sse_rate_limiter` + `MAX_SSE_PER_SESSION` | Streams bounded SSE `text/event-stream` via `SSEBackpressureBuffer`. |
| `GET /api/v1/downloads/{job_id}/file` | `download_job_file` | Session + `download_rate_limiter` | Verifies `status == "completed"` and `COMPLETED_DIR` confinement; supports bounded `206` / `416` HTTP `Range` `<=64 KiB` chunk streaming. |
| `GET /api/v1/profiles` | `list_download_profiles` | Public | Returns `PROFILE_TAXONOMY` metadata (`audiophile`, `standard`, `space_saver`, `raw_video`). |

### 1.4 Service Layer, Engine Layer, and Job Lifecycle

```mermaid
flowchart TD
    Submit["POST /api/v1/jobs -> JobManager.submit_job()"] --> Quota["Check selected_indices <= MAX_PLAYLIST_ITEMS (100)"]
    Quota --> Rate["RateLimiter.is_allowed(client_ip): 10 req / 60s"]
    Rate --> SSRF1["validate_url(url, resolve_dns=True)"]
    SSRF1 --> CB["CircuitBreaker.before_call() (503 if open)"]
    CB --> Disk1["Atomic _quota_lock: _enforce_global_disk_reservation_locked() + session quota"]
    Disk1 --> DBCreate["SQLite create_job(status='queued', session_id, reserved_bytes)"]
    DBCreate --> CustomArt["Save base64 artwork to data/temp/{job_id}/"]
    CustomArt --> Pool["ThreadPoolExecutor.submit(_run_job_with_retries)"]
    Pool --> RetryLoop{"Attempt 1..3"}
    RetryLoop -->|"SSRF / InvalidURL / DiskFull"| Fail["Terminal FAILED + release reserved_bytes + cleanup"]
    RetryLoop -->|"DownloadCancelledException"| Cancel["Terminal CANCELLED + release reserved_bytes + cleanup"]
    RetryLoop -->|"Transient error < 3"| Backoff["cancel_event.wait(base * 2^(attempt-1))"] --> RetryLoop
    RetryLoop -->|"Exhausted retries"| CBFail["CircuitBreaker.record_failure() + Terminal FAILED"]
    RetryLoop -->|"Success"| Pipeline["_execute_job_pipeline()"]
    Pipeline --> DL["ytdlp_engine.execute_download() -> data/temp/{job_id}/"]
    DL --> Tag["Move via safe_path_join() -> data/completed/{job_id}/ + tag_audio_file()"]
    Tag -->|"is_playlist or >1 files"| Zip["create_playlist_zip() (.zip.tmp -> .zip, reclaim_source_files=True)"]
    Tag -->|"Single file"| DoneDB["SQLite status='completed', file_path, file_size, reserved_bytes=0 + record_success()"]
    Zip --> DoneDB
    DoneDB --> CleanTemp["cleanup_job_temp_dir(job_id) + emit completed SSE"]
```

- **Important Module Responsibilities:**
  - `app/services/job_manager.py`: `RateLimiter` (rolling 60s window, `max_tracked_clients=10000`), `CircuitBreaker` (threshold `5`, cooldown `60s`, half-open probe release via `release_probe()`), `JobContext` (listener callbacks + `last_event` replay + `cancel_event`), `JobManager` (`ThreadPoolExecutor(max_workers=4)`, `_active_jobs` registry, `_active_estimated_bytes` disk reservation ledger under `_quota_lock`, `resolve_format_and_profile()`, retry loop, DB progress write coalescing, `is_disk_full_error()` checking `ENOSPC`/`EDQUOT`/`EFBIG`/WinErrors `112,39,665`/`SQLITE_FULL`).
  - `app/services/metadata_service.py`: Calls `validate_url(url, resolve_dns=True)`, invokes `extract_media_info()`, and normalizes title, uploader, duration, thumbnail, source audio/video quality telemetry, and track list.
  - `app/engine/ytdlp_engine.py` (`723` lines): Installs runtime SSRF protection (`install_ssrf_redirect_protection()` hooking `RequestDirector.send`, `UrllibRH`, `YtdlpRedirectHandler`, `RequestsRH`, `RequestsSession`, `_SafeUrllib3HTTPConnection`, and `_validate_ffmpeg_fd_input()`) and builds `yt-dlp` options (`allowed_protocols=["http", "https"]`, `socket_timeout=20`, `playlistend=100`, optional `YTDLP_PROXY` / `YTDLP_COOKIES_PATH`).
  - `app/engine/audio_tagger.py`: `convert_audio()` executes FFmpeg via `subprocess.run(cmd, shell=False, timeout=180)` across the 7 supported codecs (`mp3`, `m4a`, `aac`, `flac`, `wav`, `opus`, `ogg`); `tag_audio_file()` embeds tags and artwork via Mutagen with Pillow in-memory `_convert_webp_to_jpeg()`.
  - `app/engine/archive_packager.py` (`194` lines): Collects regular non-hidden files matching `MEDIA_EXTENSIONS`, verifies `relative_to(resolved_base)`, enforces `MAX_ARCHIVE_ENTRIES` and `MAX_ARCHIVE_BYTES` (`ArchiveLimitExceededError`), sanitizes/deduplicates ZIP entry names (`_unique_arcname`), compresses with `ZIP_DEFLATED` (`compresslevel=6`) to `.{clean_title}.zip.tmp`, incrementally reclaims source tracks when `reclaim_source_files=True`, and atomically swaps `.zip.tmp` to `.zip`.
  - `app/engine/ffmpeg_locator.py` (`112` lines): Discovers and verifies FFmpeg (`<bin> -version`, `shell=False`, `timeout=5`) in priority order: custom arg -> `FFMPEG_PATH` -> system `PATH` -> repo root (`./ffmpeg.exe`) -> `vendor/ffmpeg/`.
  - `app/engine/sanitizer.py` (`116` lines): Strips `[<>:"/\\|?*\x00-\x1f]`, collapses whitespace, strips trailing `.`/spaces, prefixes Windows reserved device names (`CON`, `PRN`, `AUX`, `NUL`, `COM1-9`, `LPT1-9`), truncates to `max_length=120`, and validates traversal in `safe_path_join()`.
  - `app/engine/janitor.py` (`244` lines): `run_janitor_cleanup()` intersects SQLite `get_active_job_ids()` with `job_manager.get_running_job_ids()` (`CONC-01`) so active/cancelling workspaces are never deleted while worker handles remain open; deletes expired jobs (`expires_at <= now` in terminal states), orphaned `data/temp` dirs older than 30 min, and orphaned `data/completed` dirs older than `JOB_TTL_MINUTES`, using `safe_rmtree()` with read-only `chmod` and retry backoff.
  - `app/models/metadata.py` (`203` lines): `MetadataOverride` Pydantic validator (`title`/`artist`/`album` <= 500 chars with control-char stripping, `year` 1000..2100, `artwork` base64/data URL <= 15M chars / <= 10 MB binary with JPEG/PNG/WEBP magic-byte check) and `save_artwork_to_isolated_temp()`.

### 1.5 Database Architecture (`app/db/database.py`, `app/db/repository.py`)

- **Engine & Concurrency Settings:** SQLite via stdlib `sqlite3` with `isolation_level=None` (explicit transactions), `PRAGMA journal_mode = WAL;`, `PRAGMA synchronous = NORMAL;`, `PRAGMA foreign_keys = ON;`, and `PRAGMA busy_timeout = 5000;`.
- **Schema Initialization & Migrations:** `_INITIALIZED_DATABASES` in-memory cache + `threading.RLock` ensures `repository.init_db(conn)` runs once per canonical path; inspects `PRAGMA table_info(jobs)` and `PRAGMA table_info(tracks)` to run idempotent `ALTER TABLE` migrations before creating session-indexed views.
- **Tables & Indexes (`data/auralis.db`):**
  - `jobs`: `id` (PK), `url`, `title`, `format`, `quality`, `profile`, `is_playlist`, `status`, `progress`, `speed`, `eta`, `file_path`, `file_size`, `downloaded_bytes`, `total_bytes`, `error_message`, `session_id`, `artist`, `album`, `duration_seconds`, `media_type`, `reserved_bytes`, `created_at`, `completed_at`, `expires_at`. Indexes: `idx_jobs_status`, `idx_jobs_created_at`, `idx_jobs_expires_at`, `idx_jobs_session_id`, `idx_jobs_session_created`, `idx_jobs_session_status_created`, `idx_jobs_status_expires`.
  - `tracks`: `id` (PK AUTOINCREMENT), `job_id` (FK -> `jobs.id` `ON DELETE CASCADE`), `track_index`, `track_title`, `duration`, `status`, `error_message`, plus `UNIQUE(job_id, track_index)` and `idx_tracks_job_id`, `idx_tracks_job_track`.
- **Read/Write Separation:** `get_db_read()` opens autocommit read connections without write reservation; `get_db_write()` acquires `BEGIN IMMEDIATE;` with up to 5 exponential-backoff retries (`+ random.uniform(0.005, 0.02)`) on `SQLITE_BUSY`. `list_jobs_paginated()` uses compile-time constant filters and a correlated subquery for track count to avoid full-table scans and temp B-tree sorts.
- **Progress Write Coalescing:** Volatile SSE telemetry fires immediately on every progress hook, while SQLite `update_job_status()` only persists when `(time_delta >= 1.5s and percent_delta >= 1.0%)` or `percent_delta >= 5.0%` or `percent >= 99.0%`.

### 1.6 SSE Delivery & Polling Fallback (`app/api/v1/endpoints.py`, `app/static/js/app.js`)

- `stream_job_events()` enforces route rate limiting (`sse_rate_limiter`), active per-session SSE caps (`MAX_SSE_PER_SESSION`), and session ownership (`404` on mismatch).
- When an in-memory `JobContext` exists, `SSEBackpressureBuffer` (`deque(maxlen=...)` with single-flight `loop.call_soon_threadsafe(wake_event.set)`) isolates slow SSE consumers with bounded coalescing while preserving terminal status transitions.
- On timeout (`1.0s`) or absent in-memory `JobContext`, the generator queries SQLite (`get_job(..., session_id=session_id)`) and emits normalized JSON events until reaching a terminal status (`completed`, `failed`, `cancelled`, `expired`).
- On the client, `EventSource` `onerror` closes SSE and starts 2s polling (`startPollingFallback`) bounded by `MAX_POLL_FAILURES=5`, `MAX_POLL_404_RETRIES=2`, and `MAX_POLL_ATTEMPTS=180` (6 min).

### 1.7 Frontend Structure (`app/static/`)

- **Assets:** `index.html`, `css/styles.css`, `js/app.js`, `img/favicon.svg`, `img/fallback-artwork.png`.
- **UI State Machine (`app.js:13-21`):** `IDLE` (URL form + `#mode-selection-panel`, `#upload-media-panel`, and `#video-options-panel`) -> `INSPECTING` (15s `AbortController` + Cancel Inspection button) -> `READY` (Profile + Format/Video chips, Metadata/Artwork editor, Playlist checklist) -> `DOWNLOADING` (SSE/poll metrics + live per-track progress + `Queue Another` + Cancel) -> `COMPLETED` / `FAILED` / `CANCELLED`, plus `#active-jobs-tray` (`activeJobs` `Map`) running independent per-job `EventSource`/polling lifecycles simultaneously.
- **Library Controller (`app.js:1360-1750`):** Paginated (`pageSize=15`) library table calling `GET /api/v1/jobs` with 250ms debounced search, `AbortController` request supersession, `searchGeneration` stale-response guard, details modal (`GET /api/v1/jobs/{id}`), and retry action (`POST /api/v1/jobs/{id}/retry`).

### 1.8 Security Boundaries & Storage Isolation

- **URL & SSRF (`app/core/security.py`):** Rejects non-`http`/`https`, internal hostnames (`localhost`, `.local`, `.internal`, `.lan`, `.home`, `.corp`), obfuscated IP literals (DWORD, hex, octal), and IPv4/IPv6 private/loopback/link-local/CGNAT/ULA/documentation CIDRs (including `::ffff:` IPv4-mapped IPv6).
- **Session Ownership (`app/core/session.py`, `app/db/repository.py`):** Random 256-bit `sonora_session_id` cookie scopes all job listings, detail lookups, SSE streams, retries, cancellations, and file downloads; legacy `NULL` session rows or cross-session IDs return `404`.
- **Storage Confinement:** Each job isolates scratch files under `data/temp/{job_id}/` and outputs under `data/completed/{job_id}/`; `download_job_file()` checks `resolved_file.is_relative_to(settings.COMPLETED_DIR.resolve())`.
- **Proxy IP Extraction (`extract_client_ip`):** Ignores `X-Forwarded-For` / `X-Real-IP` unless the socket peer matches `TRUSTED_PROXIES` (`[]` by default), walking `X-Forwarded-For` right-to-left to the first untrusted hop.

### 1.9 Docker Architecture (`Dockerfile`, `docker-compose.yml`, `docker-entrypoint.sh`)

- **Multi-stage Build:** `builder` stage (`python:3.12-slim-bookworm` + `build-essential`) installs `requirements.txt` into `/root/.local`; `runtime` stage (`python:3.12-slim-bookworm`) installs `ffmpeg`, `curl`, `gosu`, `ca-certificates`, creates `sonora` user/group (`UID 1000`, `GID 1000`), sets `PYTHONUSERBASE=/home/sonora/.local`, `HOME=/tmp`, `TMPDIR=/tmp`, `XDG_CACHE_HOME=/tmp/.cache`, sets `/app/data` to `0750`, and copies `app/`, `README.md`, and `docker-entrypoint.sh` (with `.dockerignore` excluding root binaries, backups, and docs).
- **Privilege Step-Down:** `docker-entrypoint.sh` creates `/app/data/temp` & `/app/data/completed`, and when started as `root` sets `chown -R sonora:sonora /app/data` and `chmod 750 /app/data` before executing `exec gosu sonora "$@"` (`python -m uvicorn app.main:app --host 0.0.0.0 --port 8000`).
- **Compose Service (`docker-compose.yml`):** Pins `user: "1000:1000"`, exposes port `8000:8000`, mounts named volume `sonora-data:/app/data`, sets `APP_ENV=production`, `MAX_CONCURRENT_WORKERS=4`, `RATE_LIMIT_PER_MINUTE=10`, runs a 30s `/healthz` curl `healthcheck`, and enforces container hardening (`read_only: true`, `cap_drop: [ALL]`, `security_opt: [no-new-privileges:true]`, `pids_limit: 256`, `mem_limit: 2g`, `cpus: "2.0"`, and `tmpfs: ["/tmp:rw,noexec,nosuid,size=512m"]`).

### 1.10 Preserved Legacy Prototype Assets

Preserved unmodified (verified by `tests/test_preservation.py` SHA256 checks): [app.py](app.py) (Flask 53-line prototype), [music_fixer.py](music_fixer.py), [templates/index.html](templates/index.html), [ffmpeg.exe](ffmpeg.exe), `test_probe.txt`, and `downloads/`.

---

## 2. Resolved vs. Remaining Architectural Limitations

1. **Runtime `yt-dlp` SSRF Protection (`app/engine/ytdlp_engine.py`) — RESOLVED (`M16`):**
   - Active `install_ssrf_redirect_protection()` hooks wrap `RequestDirector.send`, `UrllibRH`, `YtdlpRedirectHandler`, `RequestsRH`, `RequestsSession`, scoped `urllib3` pools (`safe_create_connection()`), and `FFmpegFD` (`_validate_ffmpeg_fd_input()`, `"cachedir": False`).
2. **FFmpeg Protocol Whitelisting & Remux Safety (`audio_tagger.py`, `job_manager.py`) — RESOLVED (`M22`):**
   - `ytdlp_engine.py`, `audio_tagger.convert_audio()`, `audio_tagger.probe_media_info_with_ffmpeg()`, `audio_tagger.remux_or_convert_video()`, and `job_manager.py` AAC copy all validate local input paths via `_validate_local_ffmpeg_input()` and pass `-nostdin -protocol_whitelist file,pipe` directly to FFmpeg, preserving SAR/DAR and rejecting resolution upscaling.
3. **Profile, Format, Video Container & Upload Conversion — RESOLVED (`M18–M21`, `M23`):**
   - `job_manager.resolve_format_and_profile()`, `parse_and_validate_audio_target()`, `parse_and_validate_video_target()`, `audio_tagger`, `submit_upload_job()`, and `endpoints.py` support all 7 audio codecs, video containers (`mp4`, `mkv`, `webm` with `360p`–`2160p` height capping), and `POST /api/v1/uploads/jobs` without silent fallback.
4. **Playlist Inspection, Per-Track Retry, Telemetry, Queue Limits & Multi-Job UI — RESOLVED (`M24–M26`, `M29–M31`):**
   - Explicit `auto`/`single`/`playlist` mode toggle (`M24`), live per-track SQLite/SSE progress (`M25`), canonical index matching + `POST /api/v1/jobs/{job_id}/tracks/{track_index}/retry` + `merge_track_into_archive()` (`M26`), byte/speed/ETA/file-size telemetry (`M29`), FIFO `queue_position` & `429 QUEUE_FULL` (`M30`), and `#active-jobs-tray` concurrent job manager (`M31`) are wired and verified.
5. **Library Retry JS, Session Deletion, & Pure-DOM XSS Hardening — RESOLVED (`M32`, `M35`, `M38`, `M40`):**
   - `retryJob()` calls `connectSSE()`, `cancelDownload()` handles errors truthfully, `DELETE /api/v1/jobs/{id}` enforces session isolation and `409` active guards, and all dynamic UI views render purely via `document.createElement()` + `textContent`. Verified across `360x800` & `1280x800` in headless Chrome CDP (`M31`, `M41`).
6. **Endpoint Throttling, Non-Mutating `/readyz`, Per-Session Quotas & Scale (`M34`, `M37`, `M43`, `M44`) — RESOLVED:**
   - Dedicated route rate limiters emit `X-RateLimit-*` headers; `/readyz` performs non-mutating `os.access` + `worker_pool` inspection; per-session storage quota (`MAX_SESSION_STORAGE_BYTES`), composite SQLite indexing (`idx_jobs_session_created`) + correlated track subquery, bounded `SSEBackpressureBuffer` coalescing, chunked streaming, atomic `reserved_bytes` disk reservation ledger, and upstream `CircuitBreaker` (`503` + `Retry-After`) are active.
7. **HTTP Security Headers & Byte-Range Delivery (`M38`) — RESOLVED:**
   - `app/main.py` injects strict `Content-Security-Policy` and HTTPS-gated `Strict-Transport-Security`; `download_job_file()` supports bounded `206 Partial Content` / `416` HTTP `Range` delivery via `<=64 KiB` `_iter_file_range()` streaming.
8. **Log Secret Scrubbing (`M39`) — RESOLVED:**
   - `SecretRedactionFilter` and `redact_secrets()` scrub proxy credentials, sensitive query parameters, authorization/cookie headers, and session tokens across logs and error strings.
9. **In-Memory Volatile State:** `JobManager._active_jobs`, `_queued_order`, `SSEBackpressureBuffer` listeners, `CircuitBreaker`, and `RateLimiter._history` live in process memory — requiring single-worker Uvicorn deployment (`--workers 1` default) for consistent state.

---

## 3. Verification & Environment Classification (`2026-12-07`)

- **Delivered & Verified Locally (`M16–M45` Complete):** All 30 Phase B milestones (`M16–M45`) are implemented and verified with offline `pytest` (including real `ffmpeg.exe` transcode/remux and headless Chromium CDP E2E tests), `ruff check`, `pip check`, and `tests/test_preservation.py`.
- **External Tool Classification:** Live Linux `docker-smoke` is `CI-only` (`.github/workflows/ci.yml`); `playwright`, `pip-audit`, and `bandit` are `unverified` locally (not installed in `.venv`).
