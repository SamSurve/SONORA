# SONORA — Development Roadmap

**Canonical Product Name:** **SONORA** — Self-hosted web media downloader and organizer  
**Repository:** https://github.com/SamSurve/SONORA (`master`)  
**Workspace Path:** `E:\MUSIC DOWNLODER`  
**Status Baseline:** Reconciled Working-Tree Snapshot (`2026-12-04`, `HEAD` = `1cc02a4`) — see [PLAN.md](../../PLAN.md) for active 5-file batches.  
**Normative References:** [PROJECT_MASTER.md](../../PROJECT_MASTER.md), [DEVELOPMENT_RULES.md](../../DEVELOPMENT_RULES.md), [PRODUCT_VISION.md](../../PRODUCT_VISION.md), [ARCHITECTURE.md](../../ARCHITECTURE.md), [TECH_STACK.md](../../TECH_STACK.md), [STATE.md](../../STATE.md).

---

## 1. Project Development Strategy

SONORA uses a **deliberate, single-owner governed, security-first development strategy** structured around three principles:

1. **Preserve the Proven Core Stack:** Retain Python 3.12, FastAPI, `yt-dlp`, FFmpeg, Mutagen, Pillow, SQLite (WAL), HTML/CSS/Vanilla JavaScript, and Docker ([PROJECT_MASTER.md](../../PROJECT_MASTER.md)). No framework replacements or speculative rewrites are permitted without explicit owner approval.
2. **Evidence-First, Test-First Execution:** Every milestone follows the mandatory 12-stage workflow in [DEVELOPMENT_RULES.md](../../DEVELOPMENT_RULES.md) Section 4: read requirements, inspect code, identify dependencies, obtain plan approval, **write tests before implementation (TDD)**, build the smallest complete fix, run focused tests + regressions + Ruff, complete independent review, and publish a structured completion report.
3. **Strict Scope & Policy Guardrails:**
   - **Canonical Naming:** User-facing product and planning documentation use **SONORA**. Per owner directive, legacy internal `Auralis` identifiers in code/config (`pyproject.toml` package name `auralis`, `data/auralis.db`, `auralis-worker`, existing docstrings) are **preserved untouched** unless explicitly approved later.
   - **Authorized Media Sources Only:** Direct media URLs, user-owned media, and user-uploaded files only. Automatic browser cookie extraction, DRM bypasses, paywall bypasses, and unauthorized sources are strictly prohibited.
   - **Legacy Cookie Hook Classification:** Existing `YTDLP_COOKIES_PATH` ([app/core/config.py](../../app/core/config.py), [app/engine/ytdlp_engine.py](../../app/engine/ytdlp_engine.py)) is classified as **legacy/unapproved** — it must not be removed or modified cleanly outside explicit owner instruction.
   - **Tracked Dependency Remediation:** `.venv` currently runs `python-multipart 0.0.12` while [pyproject.toml](../../pyproject.toml) and [requirements.txt](../../requirements.txt) declare `python-multipart>=0.0.20` (CVE-2024-53981 remediation). Upgrades await explicit owner authorization.
   - **Protected Legacy Assets:** `app.py`, `music_fixer.py`, `templates/index.html`, `ffmpeg.exe`, and `test_probe.txt` must never be altered; `SONORA-backup` must never be accessed or modified.
   - **Deferred Integrations:** User accounts, cloud/S3 backup, Navidrome/Jellyfin, Spotify/Deezer, PWA, i18n, ARM64, and Android APK remain strictly out of scope until core downloader stability is verified.

---

## 2. Phase Overview

```mermaid
flowchart LR
    Doc["Docs Baseline (Batches 01-03)"] --> GateA["Phase A Finalization Gate"]
    GateA --> B1["Batch 01: M16-M20 (SSRF, Test/Lint, Audio Core)"]
    B1 --> B2["Batch 02: M21-M25 (Video, Uploads, Playlists)"]
    B2 --> B3["Batch 03: M26-M30 (Retries, ZIP/Limits, Queue)"]
    B3 --> B4["Batch 04: M31-M35 (Multi-Job UI, Recovery, Rate/Delete)"]
    B4 --> B5["Batch 05: M36-M40 (Library, Quotas, Security Headers, Mobile)"]
    B5 --> B6["Batch 06: M41-M45 (Browser E2E, Docker, Perf, Release Gate)"]
```

### 2.1 Phase A — Existing Work & Historical Finalization (`M02–M15`)

- **Goal:** Finalize pre-Phase-B work, reconcile historical deliverables against the working tree, verify current test and security baselines, and establish a clean Git checkpoint before **M16** begins.
- **Verified Repository Evidence (`2026-12-04`):**
  - Git `master` contains 12 prior commits from `fce58b0` (`chore: establish production architecture foundation`) through `9913a28` (`origin/master`) and `1cc02a4` (`feat(security): harden core constants, sessions, logging, and runtime yt-dlp SSRF protection`), plus the Batch 1 reconciliation commit for `migration/parts.json` and status docs (local unpushed).
  - Historical reports in the repository document Phase 1–6 builds, Sprint 1–2 hardening, and Nuclear Audit Repairs #1–#12 ([STATE.md](../../STATE.md), [CHANGELOG.md](../../CHANGELOG.md), [TASKS.md](../../TASKS.md)).
  - Prior to Batch 1, the uncommitted worktree held **31 modified tracked files** and **44 untracked items** (including `PLAN.md`, `migration/push_part.py`, `migration/parts.json`, `tests/test_core_hardening_batch_a.py`, `M18–M20` code/tests, and Batch 03 + repair docs, while preserving `test_probe.txt` and all legacy files).
- **Explicit Historical Gap (`UNVERIFIED`):**
  - Individual milestone titles, definitions, acceptance boundaries, and commit-to-milestone mappings for **`M02` through `M15`** are **NOT documented** anywhere in the repository (`UNVERIFIED`).
  - Per owner directive, historical `M02–M15` details **must not be reconstructed through guesses**. Any formal mapping of `M02–M15` requires explicit owner-provided records or explicit owner sign-off accepting Phase 1–6 / Nuclear Audit artifacts as the Phase A baseline.

#### Phase A Finalization Gate Checklist (Must Complete Before Full Delivery / Push)

1. Reconcile or formally record `M02–M15` status with the owner (`UNVERIFIED` gap acknowledged or historical mapping supplied).
2. Review, verify, and sequentially commit existing uncommitted working-tree changes under the owner-approved [PLAN.md](../../PLAN.md) batches and `migration/parts.json` manifest (`DEVELOPMENT_RULES.md §10`).
3. Confirm legacy files (`app.py`, `music_fixer.py`, `templates/index.html`, `ffmpeg.exe`, `test_probe.txt`) remain byte-identical (**tested 4/4 passing in `tests/test_preservation.py`**).
4. Preserve legacy `YTDLP_COOKIES_PATH` untouched (`legacy/unapproved` status logged) and retain `python-multipart 0.0.12` vs `>=0.0.20` on the tracked remediation register until upgrade approval.
5. Keep `migration/push_part.py` and `migration/parts.json` synchronized with `1cc02a4` and Batch 1 commits before any `--confirm` push (owner approval mandatory).

### 2.2 Phase B — Product Development (`M16–M45`)

Thirty milestones organized sequentially into **six batches of five** ([PHASE_B.md](PHASE_B.md)):

| Batch | Milestones | Core Focus |
|---|---|---|
| **Batch 01** | `M16`–`M20` | **Mandatory Start:** Runtime SSRF protection (`M16`), offline test reliability & 113-error Ruff baseline cleanup (`M17`), profile/format conflict resolution (`M18`), full 7-codec audio & bitrate matrix (`M19`), and honest quality/error guardrails (`M20`). Detailed plan: [BATCH_01.md](BATCH_01.md). |
| **Batch 02** | `M21`–`M25` | Video containers (`MP4`/`MKV`/`WebM`) & `360p`–`2160p` selection (`M21`), FFmpeg remuxing & safety (`M22`), bounded user-owned file uploads (`M23`), explicit playlist vs. single detection & ordering (`M24`), and live per-track progress/status (`M25`). |
| **Batch 03** | `M26`–`M30` | Playlist partial-failure SQLite tracking & per-track retry (`M26`), ZIP archive limits & entry sanitization (`M27`), duration/filesize/extraction resource caps (`M28`), full byte/speed/ETA/size telemetry (`M29`), and queue position & admission bounds (`M30`). |
| **Batch 04** | `M31`–`M35` | Multi-job download manager UI (`M31`), retry & cancellation integrity (`M32`), startup zombie-track & orphan-staging recovery (`M33`), route-tiered rate limits & SSE caps (`M34`), and safe session-scoped library deletion (`M35`). |
| **Batch 05** | `M36`–`M40` | Rich library metadata (`artist`, `album`, `duration`, `media_type`, size) & filters (`M36`), per-session storage quotas (`M37`), `CSP`/`HSTS`/HTTP `Range`/`206` & zero-`innerHTML` DOM safety (`M38`), log secret/token redaction (`M39`), and `360px`+ responsive accessibility (`M40`). |
| **Batch 06** | `M41`–`M45` | Real headless Chromium Playwright E2E suite (`M41`), Docker Compose runtime hardening (`M42`), SQLite/SSE/streaming performance (`M43`), atomic disk reservation & failure circuit breakers (`M44`), and final docs/SAST/dependency scan/release gate (`M45`). |

---

## 3. Cross-Phase & Cross-Batch Dependencies

- **Phase A -> Batch 01 (`M16`):** Clean repository state and explicit `M02–M15` baseline acknowledgement unblock Batch 01 without risking loss of uncommitted work.
- **M16 First Policy:** Runtime SSRF closure (`M16`) executes first so no subsequent metadata, audio, video, or upload work inherits the active `RequestsRH` / `UrllibHandler` / `FFmpegFD` SSRF bypasses.
- **M17 Clean CI Baseline:** Fixing the 13 offline DNS test failures, 2 genuine code/test defects, and 113 Ruff violations in `M17` establishes a zero-failure, zero-lint automated signal before feature changes in `M18–M45`.
- **Sequential Batch Gating:**
  - `Batch 01` (`M18–M20`) stabilizes audio semantics & engine guardrails before adding video containers (`M21–M22`), uploads (`M23`, which also explicitly depends on `python-multipart>=0.0.20` remediation authorization), and playlists (`M24–M25`).
  - `Batch 02` (`M24–M25`) pre-registers playlist track models needed for per-track retry (`M26`) and ZIP packaging limits (`M27`) in `Batch 03`.
  - `Batch 03` (`M29–M30`) queue admission & telemetry feed the multi-job UI (`M31`) and cancellation/recovery integrity (`M32–M33`) in `Batch 04`.
  - `Batch 04` (`M34–M35`) rate limiting, SSE caps, and deletion guard `Batch 05` (`M36–M40`) library enrichment, quotas, `Range` delivery, redaction, and responsive DOM polish.
  - `Batch 05` completes functional and UI security gates before `Batch 06` (`M41–M45`) validates real browser E2E, hardened containers, scale performance, and release readiness.

---

## 4. Milestone Completion Requirements

Per [DEVELOPMENT_RULES.md](../../DEVELOPMENT_RULES.md), a milestone is **NOT complete** until all of the following are satisfied:

1. **Mandatory Pre-Sprint Reading Completed:** All 9 governance, vision, architecture, stack, state, batch, milestone, and security documents reviewed in the session.
2. **Specification & Plan Approved:** Scope, files to change, and test plan approved by the owner before implementation edits.
3. **TDD Discipline Followed:** Tests covering new behavior, boundary conditions, and failure modes written prior to or alongside minimal implementation without relaxing assertions.
4. **Verification Passed:**
   - Focused tests for the milestone pass 100%.
   - Full `pytest` regression suite passes cleanly (after `M17`, target is zero failures in offline mode).
   - `ruff check` passes cleanly for changed modules (and repo-wide from `M17` onward).
5. **Diff & Protection Integrity Checked:** Complete Git diff reviewed; no edits to unrelated modules or protected legacy files; zero leftover scratch artifacts in source trees.
6. **Sprint Completion Report Delivered:** Includes Milestone ID, Objective, Files changed/created/deleted, Dependencies changed, Tests executed & results, Ruff results, Security review results, Browser verification (where applicable), Git status, Known limitations, and Remaining blockers.
7. **Owner Acceptance:** Explicit owner sign-off recorded before tagging the milestone complete or beginning the next unapproved milestone.

---

## 5. Testing, Security, and Review Gates

| Gate | Requirement | Timing | Blocking Criteria |
|---|---|---|---|
| **Test Gate** | `pytest` unit + integration suite; explicit distinction between mocked vs. real runtime integration tests (`M16`, `M41`); browser DOM/viewport verification (`M40`, `M41`). | Every milestone + batch close | Any failing, skipped-without-waiver, or weakened assertion blocks completion. |
| **Lint & Static Gate** | `ruff check app/ tests/` (`target-version = "py312"`, `line-length = 100`, rules `E, W, F, I, B, UP, S`). | Every milestone (repo-clean from `M17`+) | Unresolved lint/bandit-style Ruff errors (`S`, `B`, `F`, etc.) block merge/commit. |
| **Security Gate** | Verify SSRF/redirect/DNS rebinding, FFmpeg execution safety, session isolation, path traversal, ZIP/upload caps, CSP/HSTS/DOM safety, secret-free logs, and dependency CVE tracking (`python-multipart 0.0.12` vs `>=0.0.20`). | Every milestone touching network, files, API, DB, logs, or UI | Any unmitigated `[P0]`/`[P1]` security gap or protocol-whitelist-only shortcut blocks completion. |
| **Independent Review Gate** | Fresh zero-context reviewer evaluation (`google/elephant-goldfish-model` pattern + `gstack` `/review` & `/cso` rubrics) auditing requirements, security, concurrency, error paths, regression risk, test quality, and unintended edits. | Every significant milestone and every Batch (5-milestone boundary) | Unresolved `[P0]` Critical or `[P1]` High findings (`[LGTM]` denied until remediated). |

---

## 6. Commit and Push Policy

Per [DEVELOPMENT_RULES.md](../../DEVELOPMENT_RULES.md) Section 10:

- **Milestone Cadence:** Strictly **one Git commit per completed milestone** after tests, Ruff, review, and owner acceptance pass.
- **Batch Push Cadence:** **Five commits per Phase B batch** (`M16–M20`, `M21–M25`, etc.), followed by **one Git push** only after all 5 milestones in the batch pass every required gate.
- **Push Tooling Constraint:** Once approved and verified, pushes must use only `migration/push_part.py` (now present alongside `migration/parts.json` and `tests/test_push_part.py`; pushing remains disabled without explicit `--confirm` and owner approval).
- **Forbidden Git Operations:**
  - Never run `git add -A` or `git commit -a`.
  - Never push a partially completed or failing batch.
  - Never run destructive commands (`git reset --hard`, `git clean`, unapproved `stash`/`checkout`/history rewrites).
  - Never touch `SONORA-backup`.

---

## 7. Current Project Status (`2026-12-04`)

| Workstream | Current State | Verification Status & Notes |
|---|---|---|
| **Core Governance & Docs** | Reconciled in Batch 1 (`PLAN.md`) | `ROADMAP.md`, `PHASE_B.md`, `STATE.md`, `TASKS.md`, and `migration/parts.json` updated to distinguish committed vs. uncommitted/unverified work; `PLAN.md` tracks remaining batches. |
| **Phase A (`M02–M15`) & Pre-`1cc02a4` Worktree** | Partially Committed / Unreconciled | Formal `M02–M15` mapping remains **UNVERIFIED**; `1cc02a4` committed Part 1 security/SSRF modules, while Nuclear Repair/Phase 4–6 diffs remain in worktree (`UNVERIFIED`). |
| **Git Push Tooling (`migration/push_part.py`)** | **Present (Uncommitted)** | `migration/push_part.py` and `tests/test_push_part.py` exist in worktree (`migration/parts.json` reconciled in Batch 1); push remains gated on owner approval. |
| **Test Baseline (`pytest`)** | **Session-checked:** Preservation `4/4` + `push_part` checks; **Full Suite UNVERIFIED** | Historical `2026-12-01` baseline was `278 passed, 15 failed` (293 collected). `mock_public_dns` and new tests (`M16–M20`, Batch A) now exist on disk (`UNVERIFIED` until `PLAN.md` Batches 7–10 run). |
| **Lint Baseline (`ruff`)** | **Session-checked:** `migration/push_part.py` + `tests/test_push_part.py` clean; **Repo-wide UNVERIFIED** | Historical `2026-12-01` baseline had `113` errors across `app/` & `tests/`; `janitor.py` `S110` and `ytdlp_engine.py` `F811` appear addressed in opened lines, full repo check pending. |
| **Security & Dependency Alerts** | Partially Committed (`1cc02a4`) / Open | `M16` `yt-dlp` SSRF hooks committed in `1cc02a4` (runtime pass **UNVERIFIED**, `app/core/security.py` has post-commit edits); `python-multipart 0.0.12` vs `>=0.0.20` and `YTDLP_COOKIES_PATH` (`legacy/unapproved`) remain open. |
| **Phase B (`M16–M45`)** | `M16` Committed (`1cc02a4`, Unverified); `M17–M20` & Batch A Uncommitted (`UNVERIFIED`); `M21–M45` Gaps Open | Code presence on disk is **not** completion; full verification and remaining `M21–M45` work proceed strictly by owner-approved batches in [PLAN.md](../../PLAN.md). |
