# SONORA — System Architecture

**Document Status:** Reflects the **actual codebase** at `E:\MUSIC DOWNLODER` as of 2026-12-04 (`master` at `1cc02a4`, Batch 1 `c7f537e`, Batch 2 `18c8a47`, Batch 3 packaging updates, plus uncommitted Phase B working-tree additions), explicitly distinguishing **Current Implementation**, **Resolved vs. Remaining Architectural Limitations**, and **Remaining / Unwired Improvements**.  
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
- **Middleware Stack (lines 88–151):**
  - `CORSMiddleware`: Configured from `settings.CORS_ORIGINS` (default `["http://localhost:8000", "http://127.0.0.1:8000", "http://localhost:3000"]`), `allow_methods=["GET", "POST", "OPTIONS"]`, `allow_headers=["*"]`, and `allow_credentials=False` (always forced `False` if `"*"` is present).
  - `correlation_id_middleware`: Validates incoming `X-Request-ID` against `^[a-zA-Z0-9_-]{8,64}$` (rejecting `\r`, `\n`, `\x00`, `\x1b`) or generates `req_<16 hex>` via `secrets.token_hex(8)`, binds a `contextvars.ContextVar`, and attaches `X-Request-ID` to all responses.
  - `security_and_robots_headers_middleware`: Resolves/creates `sonora_session_id` cookie (`HttpOnly`, `SameSite=lax`, `Secure` in `APP_ENV=production` or HTTPS), attaches `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: strict-origin-when-cross-origin`, `Permissions-Policy`, `Cross-Origin-Opener-Policy: same-origin`, and injects `X-Robots-Tag: noindex, nofollow, noarchive` on `/api/` and `/data/` paths.
- **Public, Static, and Observability Endpoints (`app/main.py:158-308`):**
  - `GET /` (serves `app/static/index.html`) and `/static` (`StaticFiles`).
  - `GET /healthz` (fast `{"status": "ok", "app": "SONORA"}`).
  - `GET /readyz` (executes `SELECT 1;`, writes/deletes `.readyz_probe` inside `TEMP_DIR`, checks `not manager.worker_pool._shutdown`, returns `200` or `503`).
  - `GET /robots.txt`, `GET /sitemap.xml`, `GET /privacy`, `GET /terms`, `GET /favicon.ico`.
  - Global `Exception` handler (`lines 310–328`) logs stack traces server-side and returns sanitized `500 INTERNAL_ERROR` JSON with `request_id`.

### 1.3 API v1 Routing (`app/api/v1/endpoints.py`)

Mounted under prefix `/api/v1`:

| Method & Path | Handler | Auth / Limit | Responsibility |
|---|---|---|---|
| `POST /api/v1/metadata` | `inspect_metadata` | No rate limit | Runs `extract_metadata()` in default asyncio threadpool (`run_in_executor`). |
| `POST /api/v1/jobs` | `create_download_job` | Session cookie + `RateLimiter` (`10`/min per IP) | Rejects empty `selected_indices` (`400`), delegates to `job_manager.submit_job()`, returns `201`. |
| `GET /api/v1/jobs` | `list_download_jobs` | Session cookie | Paginated (`page_size` capped `1..100`), filters by `status`, `profile`, `q`, `session_id`; redacts `file_path`. |
| `GET /api/v1/jobs/{job_id}` | `get_job_status` | Session cookie (`404` if mismatch) | Returns formatted job dict plus ordered `tracks` array. |
| `POST /api/v1/jobs/{job_id}/retry` | `retry_job_execution` | Session cookie + `RateLimiter` | Rejects active jobs (`400`); submits a **new** job with prior parameters. |
| `POST /api/v1/jobs/{job_id}/cancel` | `cancel_job_execution` | Session cookie (`404` if mismatch) | Calls `job_manager.cancel_job(job_id)`. |
| `GET /api/v1/jobs/{job_id}/events` | `stream_job_events` | Session cookie pre-flight (`404` if mismatch) | Streams SSE `text/event-stream` (`Cache-Control: no-cache`, `X-Accel-Buffering: no`). |
| `GET /api/v1/downloads/{job_id}/file` | `download_job_file` | Session cookie (`404` if mismatch) | Checks `status == "completed"`, verifies `resolved_file.is_relative_to(COMPLETED_DIR.resolve())`, returns `FileResponse`. |
| `GET /api/v1/profiles` | `list_download_profiles` | Public | Returns `PROFILE_TAXONOMY` metadata (`audiophile`, `standard`, `space_saver`, `raw_video`). |

### 1.4 Service Layer, Engine Layer, and Job Lifecycle

```mermaid
flowchart TD
    Submit["POST /api/v1/jobs -> JobManager.submit_job()"] --> Quota["Check selected_indices <= MAX_PLAYLIST_ITEMS (100)"]
    Quota --> Rate["RateLimiter.is_allowed(client_ip): 10 req / 60s"]
    Rate --> SSRF1["validate_url(url, resolve_dns=True)"]
    SSRF1 --> Disk1["check_disk_space() >= 2048 MB"]
    Disk1 --> DBCreate["SQLite create_job(status='queued', session_id)"]
    DBCreate --> CustomArt["Save base64 artwork to data/temp/{job_id}/"]
    CustomArt --> Pool["ThreadPoolExecutor.submit(_run_job_with_retries)"]
    Pool --> RetryLoop{"Attempt 1..3"}
    RetryLoop -->|"SSRF / InvalidURL / DiskFull"| Fail["Terminal FAILED + cleanup temp & completed"]
    RetryLoop -->|"DownloadCancelledException"| Cancel["Terminal CANCELLED + cleanup temp & completed"]
    RetryLoop -->|"Transient error < 3"| Backoff["cancel_event.wait(base * 2^(attempt-1))"] --> RetryLoop
    RetryLoop -->|"Success"| Pipeline["_execute_job_pipeline()"]
    Pipeline --> DL["ytdlp_engine.execute_download() -> data/temp/{job_id}/"]
    DL --> Tag["Move via safe_path_join() -> data/completed/{job_id}/ + tag_audio_file()"]
    Tag -->|"is_playlist or >1 files"| Zip["create_playlist_zip() (.zip.tmp -> .zip, reclaim_source_files=True)"]
    Tag -->|"Single file"| DoneDB["SQLite status='completed', file_path, file_size"]
    Zip --> DoneDB
    DoneDB --> CleanTemp["cleanup_job_temp_dir(job_id) + emit completed SSE"]
```

- **Important Module Responsibilities:**
  - `app/services/job_manager.py` (`1,211` lines): `RateLimiter` (rolling 60s window, `max_tracked_clients=10000`), `JobContext` (listener list + `last_event` replay + `cancel_event`), `JobManager` (`ThreadPoolExecutor(max_workers=4)`, `_active_jobs` registry, `resolve_profile_and_format()`, retry loop, DB progress write coalescing, `is_disk_full_error()` checking `ENOSPC`/`EDQUOT`/`EFBIG`/WinErrors `112,39,665`/`SQLITE_FULL`).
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
  - `jobs`: `id` (PK), `url`, `title`, `format`, `quality`, `profile`, `is_playlist`, `status`, `progress`, `speed`, `eta`, `file_path`, `file_size`, `error_message`, `session_id`, `artist`, `album`, `duration_seconds`, `media_type`, `created_at`, `completed_at`, `expires_at`. Indexes: `idx_jobs_status`, `idx_jobs_created_at`, `idx_jobs_expires_at`, `idx_jobs_session_id`, `idx_jobs_session_status_created`, `idx_jobs_status_expires`.
  - `tracks`: `id` (PK AUTOINCREMENT), `job_id` (FK -> `jobs.id` `ON DELETE CASCADE`), `track_index`, `track_title`, `duration`, `status`, `error_message`, plus `UNIQUE(job_id, track_index)` and `idx_tracks_job_id`, `idx_tracks_job_track`.
- **Read/Write Separation:** `get_db_read()` opens autocommit read connections without write reservation; `get_db_write()` acquires `BEGIN IMMEDIATE;` with up to 5 exponential-backoff retries (`+ random.uniform(0.005, 0.02)`) on `SQLITE_BUSY`.
- **Progress Write Coalescing (`job_manager.py:725-751`):** Volatile SSE telemetry fires immediately on every progress hook, while SQLite `update_job_status()` only persists when `(time_delta >= 1.5s and percent_delta >= 1.0%)` or `percent_delta >= 5.0%` or `percent >= 99.0%`.

### 1.6 SSE Delivery & Polling Fallback (`endpoints.py:474-596`, `app.js:782-895`)

- `stream_job_events()` verifies session ownership (`404` on mismatch).
- If an in-memory `JobContext` exists, `on_event()` bridges worker-thread emissions into an `asyncio.Queue` using `loop.call_soon_threadsafe(queue.put_nowait, event)` (and immediately replays `last_event`).
- If `queue.get()` times out after `1.0s` (or no in-memory `JobContext` exists), the generator queries SQLite (`get_job(..., session_id=session_id)`) and emits a normalized JSON event until reaching a terminal status (`completed`, `failed`, `cancelled`, `expired`).
- On the client, `EventSource` `onerror` closes SSE and starts 2s polling (`startPollingFallback`) bounded by `MAX_POLL_FAILURES=5`, `MAX_POLL_404_RETRIES=2`, and `MAX_POLL_ATTEMPTS=180` (6 min).

### 1.7 Frontend Structure (`app/static/`)

- **Assets:** `index.html`, `css/styles.css`, `js/app.js`, `img/favicon.svg`, `img/fallback-artwork.png`.
- **UI State Machine (`app.js:13-21`):** `IDLE` (URL form + Batch 2 `#mode-selection-panel`, `#upload-media-panel`, and `#video-options-panel` markup) -> `INSPECTING` (15s `AbortController` + Cancel Inspection button) -> `READY` (Profile + Format chips, Metadata/Artwork editor, Playlist checklist) -> `DOWNLOADING` (SSE/poll metrics + Cancel) -> `COMPLETED` / `FAILED` / `CANCELLED`.
- **Library Controller (`app.js:1360-1750`):** Paginated (`pageSize=15`) library table calling `GET /api/v1/jobs` with 250ms debounced search, `AbortController` request supersession, `searchGeneration` stale-response guard, details modal (`GET /api/v1/jobs/{id}`), and retry action (`POST /api/v1/jobs/{id}/retry`).

### 1.8 Security Boundaries & Storage Isolation

- **URL & SSRF (`app/core/security.py`):** Rejects non-`http`/`https`, internal hostnames (`localhost`, `.local`, `.internal`, `.lan`, `.home`, `.corp`), obfuscated IP literals (DWORD, hex, octal), and IPv4/IPv6 private/loopback/link-local/CGNAT/ULA/documentation CIDRs (including `::ffff:` IPv4-mapped IPv6).
- **Session Ownership (`app/core/session.py`, `app/db/repository.py`):** Random 256-bit `sonora_session_id` cookie scopes all job listings, detail lookups, SSE streams, retries, cancellations, and file downloads; legacy `NULL` session rows or cross-session IDs return `404`.
- **Storage Confinement:** Each job isolates scratch files under `data/temp/{job_id}/` and outputs under `data/completed/{job_id}/`; `download_job_file()` checks `resolved_file.is_relative_to(settings.COMPLETED_DIR.resolve())`.
- **Proxy IP Extraction (`extract_client_ip`):** Ignores `X-Forwarded-For` / `X-Real-IP` unless the socket peer matches `TRUSTED_PROXIES` (`[]` by default), walking `X-Forwarded-For` right-to-left to the first untrusted hop.

### 1.9 Docker Architecture (`Dockerfile`, `docker-compose.yml`, `docker-entrypoint.sh`)

- **Multi-stage Build:** `builder` stage (`python:3.12-slim-bookworm` + `build-essential`) installs `requirements.txt` into `/root/.local`; `runtime` stage (`python:3.12-slim-bookworm`) installs `ffmpeg`, `curl`, `gosu`, `ca-certificates`, creates `sonora` user/group (`UID 1000`, `GID 1000`), and copies `app/`, `README.md`, and `docker-entrypoint.sh`.
- **Privilege Step-Down:** `docker-entrypoint.sh` creates `/app/data/temp` & `/app/data/completed`, and when started as `root` sets `chown -R sonora:sonora /app/data` and `chmod 750 /app/data` before executing `exec gosu sonora "$@"` (`python -m uvicorn app.main:app --host 0.0.0.0 --port 8000`).
- **Compose Service (`docker-compose.yml`):** Exposes port `8000:8000`, mounts named volume `sonora-data:/app/data`, sets `APP_ENV=production`, `MAX_CONCURRENT_WORKERS=4`, `RATE_LIMIT_PER_MINUTE=10`, runs a 30s `/healthz` curl `healthcheck`, and enforces container hardening (`read_only: true`, `cap_drop: [ALL]`, `security_opt: [no-new-privileges:true]`, `pids_limit: 256`, `mem_limit: 2g`, `cpus: "2.0"`, and `tmpfs: ["/tmp:rw,noexec,nosuid,size=512m"]`).

### 1.10 Preserved Legacy Prototype Assets

Preserved unmodified (verified by `tests/test_preservation.py` SHA256 checks): [app.py](app.py) (Flask 53-line prototype), [music_fixer.py](music_fixer.py), [templates/index.html](templates/index.html), [ffmpeg.exe](ffmpeg.exe), and `downloads/`.

---

## 2. Resolved vs. Remaining Architectural Limitations

1. **Runtime `yt-dlp` SSRF Protection (`app/engine/ytdlp_engine.py:49-310`) — RESOLVED (`1cc02a4`):**
   - Replaced the legacy `UrllibHandler` attempt with active `install_ssrf_redirect_protection()` hooks across `RequestDirector.send`, `UrllibRH`, `YtdlpRedirectHandler`, `RequestsRH`, `RequestsSession`, scoped `urllib3` connection pools (`_SafeUrllib3HTTPConnection` calling `safe_create_connection()`), and `_validate_ffmpeg_fd_input()` blocking HTTP/HTTPS/non-local protocols and `.m3u8`/`.mpd` manifest handoffs to `FFmpegFD`.
2. **Missing `-protocol_whitelist` on FFmpeg CLI (`ytdlp_engine.py`, `audio_tagger.py`) — STILL OPEN:**
   - External URL handoff to `FFmpegFD` is blocked by `_validate_ffmpeg_fd_input()`, but FFmpeg subprocess CLI invocations do not yet pass explicit `-protocol_whitelist` flags.
3. **Profile vs. Format Selection & Strict Validation — RESOLVED IN WORKING TREE (Pending Commit Verification):**
   - `job_manager.resolve_profile_and_format()`, `constants.parse_and_validate_audio_target()`, `audio_tagger.convert_audio()`, `metadata_service.extract_metadata()`, and `endpoints.py` MIME delivery now resolve explicit custom codecs (`mp3`, `m4a`, `aac`, `flac`, `wav`, `opus`, `ogg`) without silently overriding them to `standard` MP3 320 kbps and reject invalid format/quality pairs with `HTTP 400` (verified by `tests/test_audio_matrix.py` and `tests/test_quality_guardrails.py`).
4. **Playlist Inspection & Multi-Mode UI Wiring (`app/static/js/app.js`, `job_manager.py`) — PARTIALLY RESOLVED / STILL OPEN:**
   - `app/static/index.html` now exposes `#mode-selection-panel`, `#upload-media-panel`, and `#video-options-panel`, and `tracks.error_message` exists in SQLite (`18c8a47`), while `app/static/js/app.js:586` still sends `is_playlist: false` on `/metadata` and frontend handlers for upload/video/track-retry remain to be wired/verified.
5. **Library Retry JS Bug & `.innerHTML` Rendering (`app/static/js/app.js:1484, 1614, 1653, 1696`) — STILL OPEN:**
   - `retryJob()` still calls `initSSE(newJob.id)` (while `connectSSE` is defined at line `1047`), and `renderLibraryTable()` / `showJobDetailsModal()` still render escaped template fragments via `.innerHTML` rather than pure DOM node construction.
6. **Endpoint Throttling, `/readyz` Probe Write & Resource Caps — PARTIALLY RESOLVED:**
   - `app/core/config.py` defines Phase B limits (`METADATA_RATE_LIMIT_PER_MINUTE`, `DOWNLOAD_RATE_LIMIT_PER_MINUTE`, `MAX_UPLOAD_BYTES`, `MAX_ARCHIVE_BYTES`, `MAX_ARCHIVE_ENTRIES`, `MAX_DURATION_SECONDS`, `MAX_FILESIZE_BYTES`, `MAX_QUEUED_JOBS`, `MAX_ACTIVE_JOBS_PER_SESSION`, `MAX_SSE_PER_SESSION`, `MAX_SESSION_STORAGE_BYTES`, `CIRCUIT_BREAKER_*`) and `archive_packager.py` enforces `MAX_ARCHIVE_BYTES` / `MAX_ARCHIVE_ENTRIES` (`18c8a47`). Rate limits on `/metadata`, `/events`, `/downloads/{id}/file`, non-mutating `os.access` checks in `/readyz` (`app/main.py:206-208` still writes/unlinks `.readyz_probe`), queue/session quotas, and circuit-breaker wiring remain open or pending verification.
7. **HTTP Security Headers & Byte-Range Delivery (`app/main.py`, `app/api/v1/endpoints.py`) — PARTIALLY RESOLVED:**
   - `parse_http_range()` helper exists in `app/core/security.py`, while `Content-Security-Policy` / `Strict-Transport-Security` header emission in `app/main.py` (`HSTS_MAX_AGE_SECONDS` unused) and HTTP `206 Range` handling in `download_job_file()` are not yet wired.
8. **Log Secret Scrubbing (`app/core/logging.py`) — RESOLVED IN WORKING TREE (Pending Commit Verification):**
   - `SecretRedactionFilter` and `redact_secrets()` scrub proxy credentials, sensitive query parameters, authorization/cookie headers, and session tokens across log records and tracebacks (verified by `tests/test_core_hardening_batch_a.py`).
9. **Container Hardening (`docker-compose.yml`) — RESOLVED (`18c8a47`):**
   - `services.sonora` now enables `read_only: true`, `cap_drop: [ALL]`, `security_opt: [no-new-privileges:true]`, `pids_limit: 256`, `mem_limit: 2g`, `cpus: "2.0"`, and `tmpfs: ["/tmp:rw,noexec,nosuid,size=512m"]`.
10. **In-Memory Volatile State:** `JobManager._active_jobs`, `JobContext` SSE listeners, and `RateLimiter._history` live in process memory — requiring single-worker Uvicorn deployment (`--workers 1` default) for consistent SSE and rate-limit state.

---

## 3. Remaining & Pending Improvements (Status Summary)

Per [PROJECT_MASTER.md](PROJECT_MASTER.md) Phase B (`M16–M45`) and [PLAN.md](PLAN.md) (`Batches 4–10`):

- **Committed on `master` (`1cc02a4`, `c7f537e`, `18c8a47`):** Runtime `yt-dlp` SSRF / redirect / `FFmpegFD` protection (`M16`), extended SQLite job/track metadata schema & composite indexes, ZIP entry/byte caps (`ArchiveLimitExceededError`), `index.html` multi-mode/upload/video DOM panels, `docker-compose.yml` runtime hardening, and pinned `requirements-dev.txt` CI workflow.
- **Present in Working Tree (Verification & Commit Pending in Batches 4–10):** Core Phase B config bounds, video/track/media enums & anti-upscale validation, `SecretRedactionFilter`, `escape_like_pattern`, `parse_http_range`, `validate_upload_magic_bytes`, 7-codec FFmpeg/Mutagen conversion, source-quality telemetry, and profile/format decoupling (`M18–M20`).
- **Remaining / Unwired Architecture Work:** Explicit FFmpeg CLI `-protocol_whitelist`, `POST /api/v1/uploads/jobs`, `DELETE /api/v1/jobs/{job_id}`, HTTP `Range` (`206`) delivery, queue/session/circuit-breaker enforcement in `job_manager.py`, rate limits on `/metadata`/`/events`/`/downloads/{id}/file`, non-mutating `/readyz` `os.access` probe, strict `CSP` & conditional `HSTS` headers, and `app.js` fixes (`retryJob` `connectSSE`, pure-DOM library rendering, and multi-mode/video/upload JS wiring).
