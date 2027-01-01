---
name: sonora-release-ops
description: >-
  SONORA Docker hardened build/runtime rules, GitHub Actions CI checks,
  migration manifest validation, and release-readiness verification.
---

# SONORA Release & Operations Workflow

Use `/sonora-release-ops` when updating `Dockerfile`, `docker-compose.yml`, `docker-entrypoint.sh`, `.github/workflows/ci.yml`, `migration/parts.json`, or release documentation.

## 1. Preserved Legacy & Manifest Rules

- Never modify preserved legacy files: `app.py`, `music_fixer.py`, `templates/index.html`, `ffmpeg.exe`, `test_probe.txt`.
- Keep `.gitattributes` pinning CRLF for `app.py`, `music_fixer.py`, `templates/index.html` and LF for `*.sh`.
- If `migration/parts.json` is tracked/validated by `tests/test_push_part.py`, keep it consistent or verify `tests/test_push_part.py` passes.

## 2. Docker & Production Hardening

- Runtime runs as non-root user `sonora` (`UID 1000`, `GID 1000`), single-worker Uvicorn (`--workers 1` required due to in-memory `JobManager` / `RateLimiter` / `SSEBackpressureBuffer` state).
- `docker-compose.yml` uses `read_only: true`, `cap_drop: [ALL]`, `no-new-privileges: true`, `/tmp` tmpfs, and `sonora-data` volume.
- Note on HTTP LAN deployments: if `APP_ENV=production` is set without TLS, set `SESSION_COOKIE_SECURE=false` or derive `secure` from HTTPS detection so browsers retain `sonora_session_id`.

## 3. Git & CI Discipline

- Use Conventional Commits (`feat(...)`, `fix(...)`, `docs(...)`, `chore(...)`, `test(...)`).
- Stage only explicitly reviewed files (never `git add -A`).
- Verify `gh run list` / `gh run watch` passes both `lint-and-test` and `docker-smoke` on `origin/master`.
