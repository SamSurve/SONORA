---
name: sonora-testing
description: >-
  Run and verify SONORA's offline pytest suite, headless Chrome CDP browser E2E
  tests, Ruff linter, preservation checks, and controlled real-provider checks.
---

# SONORA Testing & Verification Workflow

Use `/sonora-testing` when running tests, adding regression coverage, or verifying changes before committing.

## 1. Test Environment Rules

- Always use the project virtualenv (`.venv\Scripts\python.exe` on Windows, `python` in Linux CI).
- Never mutate `data/auralis.db` in tests: `tests/conftest.py` provides `isolate_test_environment` (autouse) to isolate `DB_PATH`, `TEMP_DIR`, and `COMPLETED_DIR`.
- Never weaken assertions or skip failing tests to force a green run.
- Never claim mocked provider tests prove real-world YouTube/SoundCloud compatibility.

## 2. Standard Verification Commands

1. **Linter (must pass with 0 errors):**
   ```powershell
   .venv\Scripts\ruff.exe check app/ tests/ migration/
   ```
   *(Do not run `ruff check .` on root legacy files `app.py` / `music_fixer.py`, which are preserved untouched.)*

2. **Offline Unit, API, DB, Engine & Security Suite:**
   ```powershell
   .venv\Scripts\python.exe -m pytest -q --ignore=tests/test_browser_e2e.py --ignore=tests/test_multi_job_ui_m31.py --tb=short
   ```

3. **Real Browser CDP E2E Suite (`test_browser_e2e.py`, `test_multi_job_ui_m31.py`):**
   - On Windows, headless Chrome CDP requires running outside the terminal sandbox so Chromium can spawn and bind its local DevTools WebSocket.
   ```powershell
   .venv\Scripts\python.exe -m pytest tests/test_browser_e2e.py tests/test_multi_job_ui_m31.py -v --tb=short
   ```

4. **Legacy Preservation & Dependency Checks:**
   ```powershell
   .venv\Scripts\python.exe -m pytest tests/test_preservation.py -v
   .venv\Scripts\pip.exe check
   ```

5. **Controlled Real-Provider Integration Test:**
   - Keep real-provider tests strictly separated from offline deterministic CI tests (e.g., gated by an explicit opt-in marker/env var).
   - Use only safe, public, permitted test URLs and metadata-only checks where possible; never depend on private user playlists or personal credentials.
