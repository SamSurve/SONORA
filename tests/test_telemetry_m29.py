"""TDD Tests for M29 — Byte, Speed, ETA, and Completion Telemetry.

Verifies:
1. ProgressEvent & yt-dlp progress hook propagate numeric downloaded_bytes and total_bytes
   (with None fallback when total stream size is unknown).
2. SQLite jobs table persists downloaded_bytes and total_bytes idempotently across migrations.
3. SSE live events, SSE DB fallback, and GET /api/v1/jobs/{id} expose downloaded_bytes,
   total_bytes, speed, eta, and completion file_size consistently.
4. Frontend HTML/JS renders byte progress (#dl-bytes), formatted completion file_size,
   and Library Tracks / Size column + Details modal File Size.
"""

import json
import sqlite3
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.db.database import get_db_write
from app.db.repository import create_job, init_db, update_job_status
from app.engine.ytdlp_engine import ProgressEvent, build_ydl_options
from app.main import app
from app.services.job_manager import JobManager

client = TestClient(app)


class TestM29BackendTelemetry:
    """Verifies byte telemetry across ytdlp_engine, SQLite, JobManager, and SSE."""

    def test_ytdlp_progress_hook_emits_downloaded_and_total_bytes_with_unknown_fallback(
        self, tmp_path: Path
    ) -> None:
        events: list[ProgressEvent] = []
        opts = build_ydl_options(
            job_id="m29_hook",
            temp_dir=tmp_path,
            progress_callback=events.append,
        )
        hook = opts["progress_hooks"][0]

        # Known total_bytes
        hook(
            {
                "status": "downloading",
                "downloaded_bytes": 524288,
                "total_bytes": 1048576,
                "speed": 262144.0,
                "eta": 2,
                "filename": "song.webm",
                "info_dict": {"title": "Song A"},
            }
        )
        # Unknown total_bytes / unknown estimate
        hook(
            {
                "status": "downloading",
                "downloaded_bytes": 204800,
                "total_bytes": None,
                "total_bytes_estimate": None,
                "speed": 102400.0,
                "eta": None,
                "filename": "stream.webm",
                "info_dict": {"title": "Live Stream"},
            }
        )

        assert len(events) == 2
        assert events[0].downloaded_bytes == 524288
        assert events[0].total_bytes == 1048576
        assert events[0].speed_bytes == 262144.0
        assert events[0].eta_seconds == 2

        assert events[1].downloaded_bytes == 204800
        assert events[1].total_bytes is None

    def test_legacy_db_migrates_byte_telemetry_columns_and_persists(
        self, tmp_path: Path
    ) -> None:
        db_path = tmp_path / "legacy_m29.db"
        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        conn.executescript(
            """
            CREATE TABLE jobs (
                id TEXT PRIMARY KEY,
                url TEXT NOT NULL,
                title TEXT,
                format TEXT NOT NULL,
                quality TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'queued',
                progress INTEGER NOT NULL DEFAULT 0,
                speed REAL NOT NULL DEFAULT 0.0,
                eta INTEGER NOT NULL DEFAULT 0,
                file_path TEXT,
                file_size INTEGER,
                error_message TEXT,
                created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                completed_at TIMESTAMP,
                expires_at TIMESTAMP
            );
            """
        )
        init_db(conn)
        cols = {r[1] for r in conn.execute("PRAGMA table_info(jobs);").fetchall()}
        assert "downloaded_bytes" in cols
        assert "total_bytes" in cols

        create_job(conn, "m29_db_1", "https://example.com/a", "mp3_320", "320")
        update_job_status(
            conn,
            "m29_db_1",
            status="downloading",
            progress=50,
            speed=12345.0,
            eta=4,
            downloaded_bytes=50000,
            total_bytes=100000,
        )
        row = dict(conn.execute("SELECT * FROM jobs WHERE id = 'm29_db_1'").fetchone())
        assert row["downloaded_bytes"] == 50000
        assert row["total_bytes"] == 100000
        conn.close()

    def test_pipeline_and_sse_fallback_expose_bytes_and_completion_file_size(
        self, monkeypatch: pytest.MonkeyPatch, mock_public_dns: None
    ) -> None:
        payload_bytes = b"ID3" + (b"\x00" * 4093)

        def fake_exec(job_id, url, temp_dir, progress_callback=None, **kwargs):
            if progress_callback:
                progress_callback(
                    ProgressEvent(
                        job_id=job_id,
                        stage="downloading",
                        percent=50.0,
                        speed_bytes=2048.0,
                        eta_seconds=1,
                        current_track="Telemetry Song",
                        downloaded_bytes=2048,
                        total_bytes=4096,
                    )
                )
            (temp_dir / "Telemetry Song.mp3").write_bytes(payload_bytes)
            return {"title": "Telemetry Song", "uploader": "Telemetry Artist"}

        monkeypatch.setattr("app.services.job_manager.execute_download", fake_exec)
        monkeypatch.setattr("app.services.job_manager.tag_audio_file", lambda **kw: True)

        client.get("/")
        session_id = client.cookies.get(settings.SESSION_COOKIE_NAME)
        mgr = JobManager(max_workers=1)
        emitted: list[ProgressEvent] = []
        try:
            with patch.object(settings, "APP_ENV", "development"):
                jid = mgr.submit_job(
                    url="https://www.youtube.com/watch?v=m29_tel",
                    session_id=session_id,
                )
            ctx = mgr.get_active_context(jid)
            if ctx:
                ctx.add_listener(emitted.append)
                if ctx.future:
                    ctx.future.result(timeout=10.0)
        finally:
            mgr.shutdown(wait=True)

        assert any(e.stage == "completed" and e.file_size == len(payload_bytes) for e in emitted)

        detail = client.get(f"/api/v1/jobs/{jid}").json()["data"]
        assert detail["file_size"] == len(payload_bytes)
        assert detail["downloaded_bytes"] == len(payload_bytes)
        assert detail["total_bytes"] == len(payload_bytes)

        with client.stream("GET", f"/api/v1/jobs/{jid}/events") as sse_res:
            assert sse_res.status_code == 200
            lines = [line for line in sse_res.iter_lines() if line.startswith("data: ")]
        sse_data = json.loads(lines[0].removeprefix("data: "))
        assert sse_data["file_size"] == len(payload_bytes)
        assert sse_data["downloaded_bytes"] == len(payload_bytes)
        assert sse_data["total_bytes"] == len(payload_bytes)

    def test_sse_db_fallback_handles_unknown_total_bytes(self) -> None:
        client.get("/")
        session_id = client.cookies.get(settings.SESSION_COOKIE_NAME)
        jid = "m29-unknown-total"
        with get_db_write() as conn:
            create_job(
                conn,
                jid,
                "https://example.com/stream",
                "mp3_320",
                "320",
                session_id=session_id,
            )
            update_job_status(
                conn,
                jid,
                status="completed",
                progress=100,
                downloaded_bytes=123456,
                total_bytes=None,
                file_size=123456,
            )
        with client.stream("GET", f"/api/v1/jobs/{jid}/events") as sse_res:
            lines = [line for line in sse_res.iter_lines() if line.startswith("data: ")]
        sse_data = json.loads(lines[0].removeprefix("data: "))
        assert sse_data["downloaded_bytes"] == 123456
        assert sse_data["total_bytes"] is None
        assert sse_data["file_size"] == 123456


class TestM29FrontendTelemetry:
    """Verifies HTML/JS renders byte progress and formatted file_size in views."""

    def test_frontend_renders_bytes_and_file_size(self) -> None:
        html = client.get("/").text
        js = client.get("/static/js/app.js").text

        assert 'id="dl-bytes"' in html
        assert "formatBytes" in js
        assert "dlBytes" in js
        assert "file_size" in js
        assert "downloaded_bytes" in js
        assert "total_bytes" in js
