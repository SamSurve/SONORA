# 🎧 SONORA

### Your Music. Your Library. Your Control.

SONORA is a self-hosted music downloader and personal media library built with **Python and FastAPI**. Download, organize, customize, and manage your music — all in one place.

### ✨ Features
- 🎵 **Flexible Formats** — FLAC, MP3, M4A & MP4 profiles
- 🖼️ **Rich Metadata** — Edit track details and album artwork
- 📚 **Personal Library** — Persistent history and organized downloads
- ⚡ **Live Progress** — Background jobs with real-time updates
- 📦 **Playlist Packaging** — Bundle tracks into ZIP archives
- 🔐 **Security First** — Session isolation and safer request handling
- 🐳 **Deployment Ready** — Docker support and automated tests

### 🛠️ Built With
`Python` · `FastAPI` · `yt-dlp` · `FFmpeg` · `Mutagen` · `SQLite` · `JavaScript` · `Docker`

### 🚀 Status
**Production Release Ready** — Playlist discovery, Smart Playlist Sync (**DOWNLOAD NEW SONGS**), hardened `yt-dlp`/`FFmpeg` engine, session isolation, runtime SSRF socket pinning, responsive desktop/mobile UI, non-root Docker runtime, and GitHub Actions CI (`lint-and-test` + `docker-smoke`) are implemented and verified.

### 🧪 Local Verification
```powershell
.\.venv\Scripts\ruff.exe check app/ tests/ migration/
.\.venv\Scripts\python.exe -m pytest -q
# Opt-in controlled real-provider metadata check (safe public Creative Commons URL):
$env:SONORA_RUN_REAL_PROVIDER_TESTS="1"; .\.venv\Scripts\python.exe -m pytest tests/test_real_provider_integration.py -v
```

### 🐳 Deployment & Backup/Recovery
- **Docker Compose:** `docker compose up -d --build` (runs as UID `1000` with `read_only: true`, `cap_drop: [ALL]`, `--workers 1`, and persistent `sonora-data:/app/data`).
- **HTTPS vs. HTTP LAN:** `docker-compose.yml` defaults `SESSION_COOKIE_SECURE=${SESSION_COOKIE_SECURE:-false}` so plain-HTTP LAN deployments retain session cookies; set `SESSION_COOKIE_SECURE=true` in `.env` when serving behind an HTTPS reverse proxy.
- **Backup & Recovery:** Back up the `sonora-data` volume (`/app/data/auralis.db` and `/app/data/completed`) while stopped or via SQLite `.backup`; restore to `/app/data` owned by UID `1000` (`0750`).

### 🧩 Antigravity Agent Skills
Project-specific skills live in `.agents/skills/`:
- `/sonora-testing` — Offline pytest, Chrome CDP E2E, Ruff, preservation, and opt-in real-provider checks
- `/sonora-security-audit` — SSRF socket pinning, session ownership, path confinement, FFmpeg & log safety
- `/sonora-playlist-sync` — Playlist extraction, stable track IDs, and Smart Playlist Sync (**DOWNLOAD NEW SONGS**)
- `/sonora-release-ops` — Hardened Docker, CI verification, and release-readiness gates

### ⚖️ Disclaimer
Use SONORA only for media you own or are legally permitted to download. Respect copyright laws and platform terms.

---

<p align="center">Made with ❤️ and a focus on reliable engineering.</p>
