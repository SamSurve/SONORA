# SONORA — Phase B Master Plan (`M16–M45`)

**Canonical Product Name:** **SONORA** — Self-hosted web media downloader and organizer  
**Phase Scope:** 30 Milestones (`M16–M45`) organized into **6 Sequential Batches of 5**  
**Planning Status:** Batch 06 Execution Verified Locally (`2026-12-07`, `master` `f5350aa` + uncommitted `M41–M45`; awaiting owner approval for commit/push).  
**Mandated Priority Decision:** **M16 Runtime SSRF Protection** through **M45 Release Gate** verified across implemented scope with full transparency on remaining owner-gated/deferred items.

> **Current Reality vs. Spec (`2026-12-07`):**
> - **Implemented & Verified (`f5350aa` + `M41–M45`):** `M16` SSRF hooks (`ytdlp_engine.py`, `security.py`), `M17` offline tests + 0 Ruff, `M18` profile/format resolution, `M19` 7-codec audio/MIME matrix, `M20` source-quality guardrails, `M24` mode toggle (`auto`/`single`/`playlist`), `M27` ZIP limits/sanitization, `M28` duration/filesize limits, `M32` `connectSSE`/cancel integrity, `M33` startup zombie recovery, `M34` route rate limits & `MAX_SSE_PER_SESSION`, `M35` session-scoped `DELETE /jobs/{id}`, `M36` rich Library metadata & `media_type` filters, `M37` per-session storage quotas, `M38` CSP/HSTS/HTTP `Range` `206`/pure DOM rendering, `M39` log secret redaction, `M40` mobile/WCAG AA/keyboard accessibility, `M41` Chrome CDP E2E (`tests/test_browser_e2e.py`), `M42` Docker Compose/image hardening + CI `docker-smoke`, `M43` `idx_jobs_session_created` + `SSEBackpressureBuffer` + chunked streaming (`tests/test_performance_m43.py`), `M44` atomic `reserved_bytes` disk ledger + `CircuitBreaker` (`tests/test_resilience_m44.py`), and `M45` doc/manifest/gate checks.
> - **Remaining Partial / Deferred Scope (Honest Gaps):** `M21` UI `#video-options-panel` wiring; `M22` explicit `-protocol_whitelist` on direct FFmpeg calls in `audio_tagger.convert_audio()` / `job_manager` AAC copy (`ytdlp_engine` already enforces it); `M23` `POST /api/v1/uploads/jobs` (`.venv` `python-multipart 0.0.34` now satisfies `>=0.0.20`); and `M25`/`M26`/`M29`/`M30`/`M31` live per-track progress/retry (`/tracks/{idx}/retry`), queue position scheduling, and multi-job tray.
> - **Check Classification (`verified` / `CI-only` / `unverified`):** Chrome CDP E2E (`M41`), Dockerfile/Compose/`PYTHONUSERBASE` static checks (`M42`), Ruff `S` security rules & `pip check` are **verified** locally; live `docker-smoke` container boot is **CI-only**; `playwright`, `pip-audit`, and `bandit` are **unverified** locally (not installed).

> **Governance Reminders:**  
> - Preserve legacy `Auralis` internal names in code and config (`auralis`, `data/auralis.db`, `auralis-worker`).  
> - Legacy `YTDLP_COOKIES_PATH` remains untouched (`legacy/unapproved`); automatic browser cookie extraction is permanently prohibited.  
> - `python-multipart 0.0.34` is installed in `.venv`, matching `>=0.0.20` (CVE-2024-53981 resolved locally and in build manifests).  
> - Authorized sources only: Direct media URLs, user-owned media, and user-uploaded files.

---

## Batch 01 — Security, Reliability & Audio Core (`M16–M20`)

Detailed execution specification: [BATCH_01.md](BATCH_01.md).

### `M16` — Runtime SSRF Protection
- **Objective:** Close all runtime SSRF, DNS rebinding, redirect, and FFmpeg subprocess fetch bypasses inside `yt-dlp` execution (`install_ssrf_redirect_protection()` in `app/engine/ytdlp_engine.py` and `app/core/security.py`).
- **Expected Outcome:** `RequestsRH`, `UrllibRH` (fixing broken `UrllibHandler` import), HTTP redirect hops, DNS re-resolution/socket-pinning (preserving TLS SNI), and `FFmpegFD` external HLS/DASH fetches all enforce SONORA's SSRF IP/CIDR rules with zero silent `except ImportError: pass` degradation. Protocol whitelisting alone is treated as insufficient.
- **Dependencies:** Phase A Baseline; `app/core/security.py`, `app/engine/ytdlp_engine.py`.
- **Acceptance Criteria:** Real runtime integration tests prove local/private/metadata IP direct URLs, malicious redirects, dual-homed/rebinding DNS flips, `RequestsRH` requests, and internal-IP HLS/manifest references are blocked at runtime across both `extract_media_info()` and `execute_download()`.

### `M17` — Test Reliability and Ruff Baseline
- **Objective:** Restore a 100% deterministic offline `pytest` suite and zero-error `ruff check` baseline without weakening or deleting any tests.
- **Expected Outcome:** All 13 offline DNS failures (`socket.getaddrinfo` unmocked against external hosts) use deterministic local DNS/network fixtures; both genuine failures (`test_correlation_id_logging.py:201` `temp_dir=None` defect and `test_frontend.py:70` stale `#sites` nav mismatch) are genuinely repaired; all 113 Ruff violations across `app/` and `tests/` (including inspecting `repository.py:290` `S608` and `ytdlp_engine.py:34` `F811`) are cleanly resolved.
- **Dependencies:** `M16`.
- **Acceptance Criteria:** Offline `pytest` reports `293+ passed, 0 failed` cleanly in sandboxed environments; `ruff check app/ tests/` reports `0` errors; any live-network tests are cleanly isolated or mocked without loosening assertions.

### `M18` — Format/Profile Resolution
- **Objective:** Eliminate the conflict where active `DownloadProfile` (`standard` default) silently overrides explicit UI format/quality selections (`opus`, `m4a`, `mp3_256`, `mp3_vbr`).
- **Expected Outcome:** Clear precedence/mode contract between Download Profiles and Custom Format/Quality selection across `index.html`, `app.js`, `JobSubmitRequest`, `JobManager.submit_job()`, and `build_ydl_options()`, ensuring user-selected formats propagate end-to-end into output containers and DB records.
- **Dependencies:** `M17`, `M16`.
- **Acceptance Criteria:** Automated API, engine, and UI contract tests prove every selectable profile and custom format chip produces the exact intended extractor selector, postprocessor parameters, and completed file extension without silent override to `MP3 320k`.

### `M19` — Complete Audio Codec and Bitrate Matrix
- **Objective:** Support the complete approved audio target matrix (`MP3`, `M4A`, `AAC`, `FLAC`, `WAV`, `OPUS`, `OGG`) and selectable bitrates (`128`, `192`, `256`, `320` kbps, `VBR V0`, lossless/native) with genuine stream-copy avoidance, Mutagen metadata/artwork tagging, and accurate HTTP MIME delivery.
- **Expected Outcome:** `AudioFormat` / `AUDIO_TAXONOMY`, `ytdlp_engine.py`, `audio_tagger.py`, `archive_packager.py`, `endpoints.py` (including distinct `.ogg`, `.aac`, `.webm` vs `.opus` MIME handling), and UI controls expose and process all 7 codecs and supported bitrates accurately.
- **Dependencies:** `M18`.
- **Acceptance Criteria:** Integration tests transcode/copy, tag (metadata + artwork where container-supported), and serve valid downloads for `MP3`, `M4A`, `AAC`, `FLAC`, `WAV`, `OPUS`, and `OGG` across supported bitrates, plus native stream copy for matching `OPUS`/`M4A` without forced re-encoding.

### `M20` — Audio Quality and Conversion Guardrails
- **Objective:** Enforce acoustic honesty, pre-download source-quality reporting, and strict rejection of unsupported formats or invalid conversions.
- **Expected Outcome:** `POST /api/v1/metadata` inspects and returns real source codec, bitrate/sample info, and container semantics; UI warns clearly before lossy-to-lossy or lossy-to-lossless wrapping (never implying quality upscaling); `ytdlp_engine.py` and `audio_tagger.convert_audio()` raise explicit validation errors (`HTTP 400` in API) instead of silently defaulting to MP3 320k.
- **Dependencies:** `M19`.
- **Acceptance Criteria:** Tests verify source codec/bitrate metadata payload fields, rejection (`400`) of unsupported formats/combinations, zero silent MP3 fallback in `convert_audio()`, and honest acoustic disclosures across UI/API telemetry.

---

## Batch 02 — Video, User Uploads & Playlist Core (`M21–M25`)

### `M21` — Video Containers and Resolution Selection
- **Objective:** Enable explicit user selection of video containers (`MP4`, `MKV`, `WebM`) and real available source resolutions (`360p` through `2160p`).
- **Expected Outcome:** `/api/v1/metadata` inspects and returns deduplicated available heights (`360`, `480`, `720`, `1080`, `1440`, `2160`); UI lets users choose container + resolution capped to available source streams; `ytdlp_engine.py` builds exact resolution-bounded selectors (`height<=N`), and `endpoints.py` delivers accurate video MIME types (`video/mp4`, `video/x-matroska`, `video/webm`).
- **Dependencies:** `M20`, `M16`.
- **Acceptance Criteria:** Metadata, job-submission, engine, and download MIME tests verify container selection (`MP4`/`MKV`/`WebM`), resolution selection (`360p`–`2160p`), and accurate `video/webm` delivery without colliding with `audio/opus`.

### `M22` — FFmpeg Remuxing and Media Safety
- **Objective:** Enforce non-upscaling, aspect-ratio (SAR/DAR) preservation, container-preferential remuxing without unnecessary re-encoding, and strict FFmpeg execution safety across audio and video pipelines.
- **Expected Outcome:** FFmpeg commands apply strict static flags (`-protocol_whitelist file,pipe` / verified local-only inputs, `-nostdin`), avoid video re-encoding when compatible streams can be copied (`-c copy`), preserve SAR/DAR metadata, reject requests exceeding source resolution (anti-upscaling enforcement), and prevent shell/flag injection from metadata/filenames.
- **Dependencies:** `M21`, `M16`.
- **Acceptance Criteria:** Tests inspect FFmpeg argument construction and run real FFmpeg verification confirming no resolution upscaling, SAR/DAR preservation, no unexpected re-encoding on remux paths, and strict argument/protocol hardening.

### `M23` — User-Owned Media Upload and Conversion
- **Objective:** Implement authenticated-session local media file upload (`POST /api/v1/uploads/jobs`) so users can convert, trim-tag, artwork-tag, and organize user-owned audio/video files without an external URL.
- **Expected Outcome:** Multipart upload endpoint enforces configurable `MAX_UPLOAD_BYTES`, extension + magic-byte / `ffprobe` container verification, streaming write directly into isolated `data/temp/{job_id}/`, reuse of conversion/tagging/packaging pipeline, and clean UI upload tab/dropzone. **(Requires owner-approved `.venv` upgrade to `python-multipart>=0.0.20` before implementation.)**
- **Dependencies:** `M20`, `M22`, owner-approved `python-multipart>=0.0.20` upgrade.
- **Acceptance Criteria:** Upload tests validate accepted formats, reject oversized/malicious/non-media payloads (`413`/`400`), prevent filename traversal, preserve session ownership, and convert + tag uploaded media cleanly end-to-end.

### `M24` — Playlist Detection and Track Ordering
- **Objective:** Replace hardcoded `is_playlist: false` inspection behavior with explicit user control (`Single Track` vs. `Playlist` mode), accurate playlist detection on mixed URLs (`watch?v=...&list=...`), and deterministic user track ordering.
- **Expected Outcome:** UI prompts or provides an explicit Single-vs-Playlist toggle cleanly before/after `/metadata`, preserves index/sequence numbering (`001 - Title.ext`) matching user order, and passes unambiguous mode + ordered `selected_indices` to `/api/v1/jobs`.
- **Dependencies:** `M18`, `M20`.
- **Acceptance Criteria:** Frontend and API tests cover pure single URLs, pure playlist URLs, and mixed single+playlist URLs verifying explicit mode switching, preserved ordering, and accurate index persistence.

### `M25` — Per-Track Progress and Live Status
- **Objective:** Track and stream structured per-track lifecycle states (`pending`, `downloading`, `converting`, `tagging`, `completed`, `failed`) across worker threads, SQLite `tracks`, SSE events, DB fallback, and UI checklist rows.
- **Expected Outcome:** `JobManager` pre-registers all selected tracks at job submission (single or playlist), updates each track row atomically during download/convert/tag, populates `track_index` and `total_tracks` in SSE DB fallback, and renders live per-track progress indicators in the UI.
- **Dependencies:** `M24`.
- **Acceptance Criteria:** SSE live and fallback tests verify real `track_index` / `total_tracks` parity, SQLite `tracks` state progression per item, and UI live status synchronization during multi-track runs.

---

## Batch 03 — Failure Handling, Limits, Telemetry & Queueing (`M26–M30`)

### `M26` — Playlist Failure Recording and Track Retry
- **Objective:** Eliminate track index/metadata misalignment when individual playlist entries fail under `ignoreerrors=True` and allow retrying only failed tracks without re-downloading completed ones.
- **Expected Outcome:** `JobManager` matches completed temp outputs by canonical track index/metadata rather than `selected_indices[idx - 1]` positional slicing, persists per-track failure reasons (`error_message` on `tracks`), emits complete succeeded/failed counts, and adds `POST /api/v1/jobs/{job_id}/tracks/{track_index}/retry`.
- **Dependencies:** `M25`.
- **Acceptance Criteria:** Simulated partial-failure playlist tests verify surviving tracks get exact titles/overrides/numbers (never shifted), failed tracks stay recorded as `failed`, and individual track retry recovers failed items into the job output cleanly.

### `M27` — Bulk Playlist Operations and ZIP Limits
- **Objective:** Harden playlist selection UX and enforce bounded, traversal-proof ZIP archive packaging (`archive_packager.py`).
- **Expected Outcome:** UI supports bulk checklist filtering/range selection cleanly; `create_playlist_zip()` re-sanitizes ZIP archive entry names (preventing collisions or Zip Slip entries), enforces configurable `MAX_ARCHIVE_BYTES` and `MAX_ARCHIVE_ENTRIES`, and guarantees partial-failure playlist summaries accurately explain included vs. omitted tracks.
- **Dependencies:** `M26`.
- **Acceptance Criteria:** Tests cover entry-name sanitization on crafted track titles, ZIP cap enforcement (`STORAGE_LIMIT_EXCEEDED` / bounded abort + cleanup), incremental source reclaim safety, and collision deduplication.

### `M28` — Duration, File Size and Extraction Limits
- **Objective:** Protect disk, bandwidth, and worker threads from oversized or runaway streams by enforcing configurable `MAX_DURATION_SECONDS`, `MAX_FILESIZE_BYTES`, `MAX_PLAYLIST_ITEMS`, and extraction timeout guards.
- **Expected Outcome:** `Settings` exposes clear bounded limits evaluated both pre-download (metadata duration/filesize checks where reported and `yt-dlp` `max_filesize` / `match_filter` options) and mid-download (byte threshold abort hook), returning sanitized user errors rather than exhausting workers/disk.
- **Dependencies:** `M16`, `M27`.
- **Acceptance Criteria:** Unit and `yt-dlp` option tests verify pre-flight duration rejection, `max_filesize` enforcement, mid-stream oversize abort cleanup, and non-retriable failure classification.

### `M29` — Byte, Speed, ETA and Completion Telemetry
- **Objective:** Expose consistent `downloaded_bytes`, `total_bytes`, speed, ETA, and completed `file_size` telemetry across SSE, DB fallback, Job API, and UI views.
- **Expected Outcome:** `ProgressEvent` and DB telemetry propagate accurate numeric `downloaded_bytes` and `total_bytes` (with unknown-total fallback), `app.js` renders human-readable progress sizes + speeds + ETAs during `DOWNLOADING`, and displays exact formatted output file size (`Tracks / Size` column and Completion Card).
- **Dependencies:** `M25`, `M28`.
- **Acceptance Criteria:** Backend SSE/polling tests and frontend tests verify numeric byte progress formatting, completion file-size rendering in both Completion View and Library table/modal, and graceful handling of streams without `Content-Length`.

### `M30` — Queue Position and Admission Limits
- **Objective:** Prevent unbounded queue growth and compute explicit live `queue_position` visibility for waiting jobs.
- **Expected Outcome:** `Settings` & `JobManager` enforce configurable `MAX_QUEUED_JOBS` global cap and `MAX_ACTIVE_JOBS_PER_SESSION` fairness limit (`HTTP 429` / `QUEUE_FULL` when saturated); `JobManager` tracks deterministic FIFO queue order so `GET /api/v1/jobs`, `GET /api/v1/jobs/{job_id}`, SSE `queued` events, and UI report `queue_position`.
- **Dependencies:** `M29`.
- **Acceptance Criteria:** Concurrency tests verify admission rejection past global/session thresholds, accurate `queue_position` decrements as workers start queued items, and zero lockups under worker shutdown/cancellation.

---

## Batch 04 — Download Manager UI, Integrity & Lifecycle (`M31–M35`)

### `M31` — Multi-Job Download Manager UI
- **Objective:** Evolve the frontend beyond single-active-card lock-in so users can submit, monitor, inspect, cancel, and retrieve multiple active/queued jobs simultaneously.
- **Expected Outcome:** `app.js` and `index.html` support an active queue/jobs tray managing independent `EventSource` / polling lifecycles per job while keeping the quick single-downloader workflow intuitive and uncluttered.
- **Dependencies:** `M30`, `M25`.
- **Acceptance Criteria:** Frontend/integration checks verify multiple simultaneous jobs update independently in the UI without overwriting each other's state, SSE listeners clean up cleanly on completion/cancel, and UI remains clutter-free.

### `M32` — Retry and Cancellation Integrity
- **Objective:** Fix broken UI retry (`initSSE()` ReferenceError at `app.js:1431`), inaccurate optimistic `cancelDownload()` error handling, and backend retry/cancel edge races.
- **Expected Outcome:** Library retry invokes valid SSE/manager attachment (`connectSSE()` / multi-job tracker); UI `cancelDownload()` handles API failure vs success truthfully (`409`/`400`/`404`); backend cancellation atomically aborts active `yt-dlp`/FFmpeg work and removes partial artifacts cleanly without `[WinError 32]` collisions.
- **Dependencies:** `M31`.
- **Acceptance Criteria:** Tests cover retry from Library into active SSE streaming, cancellation failure handling in JS, cancellation of queued-vs-active jobs, and repeatable Windows scratch cleanup after abort.

### `M33` — Startup Recovery and Orphan Cleanup
- **Objective:** Make `reconcile_startup_jobs()` and `JanitorDaemon` fully crash-safe so unclean restarts leave zero orphan `tracks` rows, zero dangling staging directories, and predictable retry eligibility.
- **Expected Outcome:** Startup reconciliation transitions zombie `queued`/`fetching_metadata`/`downloading`/`converting`/`tagging` jobs AND their unfinished child `tracks` rows atomically, cleans associated orphaned `data/temp/{job_id}` scratch dirs and `.zip.tmp` files respecting active locks, and reports clean readiness metrics.
- **Dependencies:** `M32`.
- **Acceptance Criteria:** Restart simulation tests verify DB jobs + tracks reconciliation, immediate orphan `.tmp` & `temp/{id}` reclamation, preservation of valid `completed` outputs, and `/readyz` correctness post-recovery.

### `M34` — Route Rate Limiting and SSE Limits
- **Objective:** Close unthrottled endpoint gaps (`POST /metadata`, `GET /events`, `GET /downloads/{id}/file`, `/readyz`), fix `RateLimiter.is_allowed(None)` fail-open behavior, and cap concurrent SSE streams per session (`Appwrite` abuse/realtime quota patterns).
- **Expected Outcome:** Dedicated route-tiered `RateLimiter` policies enforce IP/session limits, emit standard `X-RateLimit-Limit`, `X-RateLimit-Remaining`, and `X-RateLimit-Reset` headers, make `/readyz` non-mutating (`os.access` / read checks instead of disk writes per probe), and enforce `MAX_SSE_PER_SESSION` with explicit rejection (`429`).
- **Dependencies:** `M31`, `M32`.
- **Acceptance Criteria:** Rate-limit and concurrency tests confirm enforcement across `/metadata`, `/jobs`, `/retry`, `/events`, and `/downloads/.../file`, accurate `X-RateLimit-*` headers, non-mutating `/readyz`, and SSE connection-cap enforcement.

### `M35` — Safe Library Deletion
- **Objective:** Provide safe session-scoped deletion (`DELETE /api/v1/jobs/{job_id}` and bulk terminal cleanup) with active-worker protection and physical file removal.
- **Expected Outcome:** Endpoints verify caller `sonora_session_id` (`404` on mismatch), refuse deleting actively running/cancelling jobs (`409 Conflict` checking `DB` + `job_manager.get_running_job_ids()`), delete DB `jobs`/`tracks` rows atomically, reclaim `data/completed/{job_id}` and `data/temp/{job_id}` safely, and update Library UI controls.
- **Dependencies:** `M33`, `M34`.
- **Acceptance Criteria:** Tests verify session isolation (`404` cross-session), `409` active-job guard, verified disk directory removal on deletion, and Library UI refresh without stale entries.

---

## Batch 05 — Rich Library, Quotas, Web Security & Accessibility (`M36–M40`)

### `M36` — Rich Library Metadata and Filters
- **Objective:** Persist and display rich track metadata (`artist`, `album`, `duration_seconds`, `media_type`, `file_size`, safe local artwork preview) in SQLite and add a `media_type` (`Audio`/`Video`/`Archive`) filter to the Library.
- **Expected Outcome:** Backwards-compatible idempotent SQLite migration adds `artist`, `album`, `duration_seconds`, `media_type` columns; `GET /api/v1/jobs` & details modal return structured metadata; Library toolbar adds type filtering and renders tracks/sizes/duration clearly while maintaining exact SQLite `LIKE` wildcard escaping.
- **Dependencies:** `M35`, `M21`, `M29`.
- **Acceptance Criteria:** DB migration tests (fresh + legacy DBs), filter/search wildcard (`%`, `_`) tests, and frontend rendering tests verify rich Library display and accurate `media_type` filtering.

### `M37` — Per-Session Storage Quotas
- **Objective:** Enforce per-session completed/active disk quotas (`MAX_SESSION_STORAGE_BYTES`) alongside the global free-space threshold so a single browser session cannot monopolize storage.
- **Expected Outcome:** `repository.py` / storage accounting computes total bytes held by active + un-expired completed jobs per `session_id`; `JobManager` & upload routes reject new submissions (`HTTP 507` / `STORAGE_LIMIT_EXCEEDED`) when session usage + estimated need exceeds `MAX_SESSION_STORAGE_BYTES`, guiding users to delete expired/old library items (`M35`).
- **Dependencies:** `M35`, `M23`, `M28`.
- **Acceptance Criteria:** Quota enforcement tests confirm session A hitting `MAX_SESSION_STORAGE_BYTES` is blocked cleanly while session B remains unaffected, and deleting items (`M35`) frees quota immediately.

### `M38` — CSP, HSTS, Range Delivery and DOM Safety
- **Objective:** Harden HTTP response security, enable HTTP `Range` (`206 Partial Content`) media streaming/resume downloads, and eliminate remaining `.innerHTML` DOM sinks (`app.js:1219, 1349, 1431`).
- **Expected Outcome:** `app/main.py` emits strict `Content-Security-Policy` (accounting for Google Fonts or self-hosted font policy without inline script eval) and conditional `Strict-Transport-Security` (wiring unused `HSTS_MAX_AGE_SECONDS`); `/api/v1/downloads/{job_id}/file` supports bounded `Range`/`206` & `Accept-Ranges: bytes` (`Appwrite` pattern); `app.js` renders Library table rows and details modal purely with `document.createElement()` / `textContent`.
- **Dependencies:** `M36`.
- **Acceptance Criteria:** Security header tests inspect strict `CSP` & HTTPS-gated `HSTS`; Range tests verify valid `206`, `416` unsatisfiable, and multi-range limits; XSS payload strings in track/job titles render harmlessly as literal text across all UI views.

### `M39` — Secret and Token Log Redaction
- **Objective:** Guarantee proxy credentials, query-string auth tokens, cookies, and session tokens never appear in SONORA logs or error strings (`claude-mem` redaction pattern).
- **Expected Outcome:** `app/core/logging.py` implements `SecretRedactionFilter` scrubbing `YTDLP_PROXY` credentials (`user:pass@`), `Cookie`/`Authorization` headers, `sonora_session_id` tokens, and sensitive query parameters (`token`, `sig`, `key`, `auth`, `signature`, `password`, `cookie`) across log messages and formatted exception strings.
- **Dependencies:** `M34`, `M38`.
- **Acceptance Criteria:** Logging tests assert proxy passwords, URL tokens, session cookie IDs, and cookie file data remain scrubbed across standard info/debug logs, unhandled `500` tracebacks, and API error messages.

### `M40` — Mobile Responsiveness and Accessibility
- **Objective:** Audit and polish the UI for `360px` mobile viewports, desktop ergonomics, keyboard navigation, color contrast, and clean utility aesthetics (`Hallmark` `slop-test` discipline).
- **Expected Outcome:** Zero horizontal overflow across `360px`, `768px`, and `1280px`; >= `44x44px` interactive touch targets; clean focus-visible rings; accessible modals/tabs/toolbars in both light and dark themes; zero decorative bloat or layout overlap.
- **Dependencies:** `M31`, `M36`, `M38`.
- **Acceptance Criteria:** Static CSS/HTML checks plus measured DOM bounding-box / viewport tests confirm `scrollWidth <= innerWidth` at `360px`, `>=44px` control dimensions, full keyboard reachability, and WCAG-aligned focus/ARIA semantics.

---

## Batch 06 — E2E Verification, Container Hardening, Scale & Release (`M41–M45`)

### `M41` — Real Browser E2E Suite
- **Objective:** Build an automated Playwright headless Chromium E2E test suite verifying real JavaScript execution, console/network cleanliness, SSE updates, Library workflows, theme toggling, and responsive viewports (`Motionsites shoot.py` loop pattern adapted to Python Playwright). **(Requires owner approval to add `playwright` as a `dev` dependency.)**
- **Expected Outcome:** Self-contained E2E suite runs against live Uvicorn + mocked local media server, capturing console/page errors, testing `360x800` & `1280x800` layouts, testing inspect -> format/metadata edit -> download -> SSE -> Library filter/retry/delete flows, and preserving zero dependency bloat in runtime `requirements.txt`.
- **Dependencies:** `M40`, `M32`, `M38`, owner approval for `dev` dependency `playwright`.
- **Acceptance Criteria:** Playwright E2E suite passes cleanly on Windows/CI with zero uncaught console errors, zero `5xx` API errors, verified `360px` no-overflow assertions, and deterministic cleanup.

### `M42` — Docker Runtime Hardening
- **Objective:** Harden production container execution (`Dockerfile`, `docker-compose.yml`, `docker-entrypoint.sh`) with least-privilege Linux controls and explicit resource limits.
- **Expected Outcome:** `docker-compose.yml` configures `read_only: true` root filesystem with dedicated writable `/tmp` `tmpfs` and `/app/data` volume, `cap_drop: [ALL]`, `security_opt: [no-new-privileges:true]`, memory/CPU/PID limits, pinned/clean image checks, and non-mutating `/readyz` / `/healthz` compatibility.
- **Dependencies:** `M34`, `M39`.
- **Acceptance Criteria:** Production readiness tests validate hardened Compose & Dockerfile directives (`read_only`, `cap_drop`, `no-new-privileges`, `pids_limit`/resource limits); container build/boot smoke verification confirms `/app/data` writes and `/healthz`/`/readyz` pass cleanly under restricted capabilities (or notes CI Linux runner verification).

### `M43` — Database, SSE and Streaming Performance
- **Objective:** Optimize SQLite query performance, SSE slow-consumer isolation, and file-streaming memory footprint (`appwrite` realtime backpressure + `claude-mem` SQLite FTS5/index concepts).
- **Expected Outcome:** Composite indexes (e.g., `(session_id, status, created_at)` and `(status, expires_at)`), safe SQLite `LIKE` search / optional FTS5 index evaluation, bounded per-listener `asyncio.Queue` with drop/coalesce policy for slow SSE clients so one stalled tab never leaks memory, and streaming chunk efficiency for downloads & ZIP packaging.
- **Dependencies:** `M36`, `M34`, `M38`.
- **Acceptance Criteria:** Benchmark/load tests verify slow-consumer SSE bounding without OOM/unbounded queue growth, `EXPLAIN QUERY PLAN` index usage on filtered library listings, and stable concurrent request throughput under WAL load.

### `M44` — Disk Reservation and Error Circuit Breakers
- **Objective:** Prevent TOCTOU multi-worker disk overcommit on simultaneous jobs and add failure circuit breakers for repeated upstream/FFmpeg exhaustion.
- **Expected Outcome:** Atomic in-memory + DB active byte reservation ledger prevents 4 concurrent workers from passing `check_disk_space()` simultaneously before filling storage; bounded cooldown/circuit breaker guards against tight retry storms on persistent upstream failures while keeping transient single-job retries intact.
- **Dependencies:** `M37`, `M28`, `M43`.
- **Acceptance Criteria:** Multi-worker concurrency tests simulate concurrent jobs reserving near-threshold disk space and confirm deterministic reservation admission + rollback on completion/failure/cancellation plus clean circuit-breaker trip/reset tests.

### `M45` — Documentation, Security Scanning and Release Gate
- **Objective:** Synchronize all SONORA documentation, execute dependency/SAST audits (`pip-audit`, `bandit` upon owner dev-tool approval), fix any CI pinning drift, and verify every v1.0/release gate.
- **Expected Outcome:** `.github/workflows/ci.yml` pins dev tools consistently with `requirements-dev.txt` / `pyproject.toml`; `python-multipart` remediation verified; full `pytest` (including Playwright E2E) + `ruff` + `pip-audit` + `bandit` + EGM-style drift audit pass with zero unresolved `[P0]`/`[P1]` issues; root/module documentation matches actual code 1:1.
- **Dependencies:** `M41`, `M42`, `M43`, `M44`, owner approval for `pip-audit`/`bandit` dev tooling.
- **Acceptance Criteria:** All release gates pass cleanly with fresh post-edit verification runs, complete drift report shows zero doc-vs-code mismatches, legacy preservation tests pass 100%, and final release readiness report receives explicit owner approval.
