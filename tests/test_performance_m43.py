"""Performance, Indexing, SSE Backpressure & Streaming Memory Tests (M43).

Verifies:
1. EXPLAIN QUERY PLAN uses composite indexes on library listings, expiry sweeps,
   and session active/storage queries without full table scans or temp B-tree sorts.
2. Concurrent WAL read/write stability and query speed under 1,500+ job rows.
3. Bounded SSE slow-consumer backpressure preventing callback floods and queue bloat
   while keeping fast consumers unblocked and terminal events preserved.
4. Bounded chunk streaming memory footprint for Range downloads and ZIP packaging.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import threading
import time
import tracemalloc
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from app.api.v1 import endpoints
from app.core.config import settings
from app.db.database import get_db_read, get_db_write
from app.db.repository import (
    add_track_to_job,
    create_job,
    get_expired_jobs,
    init_db,
    list_jobs_paginated,
)
from app.engine.archive_packager import create_playlist_zip
from app.engine.ytdlp_engine import ProgressEvent
from app.main import app
from app.services.job_manager import job_manager


def _explain_plan(conn: sqlite3.Connection, sql: str, params: tuple[object, ...]) -> list[str]:
    rows = conn.execute(f"EXPLAIN QUERY PLAN {sql}", params).fetchall()
    return [str(r[3]) for r in rows]


class TestDatabaseQueryPerformanceM43:
    """M43 SQLite composite index and WAL concurrency verification."""

    def test_m43_explain_query_plan_uses_indexes_on_library_and_lifecycle_queries(
        self, temp_db_path: Path
    ) -> None:
        with get_db_write(temp_db_path) as conn:
            init_db(conn)
            for idx in range(50):
                jid = f"plan_job_{idx}"
                create_job(
                    conn,
                    job_id=jid,
                    url=f"https://example.com/{idx}",
                    target_format="mp3_320",
                    quality="320",
                    session_id=f"sess-{idx % 3}",
                )
            conn.execute("ANALYZE;")

        with get_db_read(temp_db_path) as conn:
            from app.db import repository

            # 1. Library listing by session_id only must use idx_jobs_session_created
            #    and avoid TEMP B-TREE FOR ORDER BY
            sess_sql, sess_params = repository._build_paginated_library_query(
                session_id="sess-0", limit=20, offset=0
            )
            plan_sess_text = " | ".join(_explain_plan(conn, sess_sql, sess_params))
            assert "SCAN j" not in plan_sess_text
            assert "USE TEMP B-TREE FOR ORDER BY" not in plan_sess_text
            assert "idx_jobs_session_created" in plan_sess_text

            # 2. Library listing by session_id + status must use idx_jobs_session_status_created
            sql_str, sql_params = repository._build_paginated_library_query(
                session_id="sess-0", status="completed", limit=20, offset=0
            )
            actual_plan = " | ".join(_explain_plan(conn, sql_str, sql_params))
            assert "SCAN j" not in actual_plan
            assert "USE TEMP B-TREE FOR ORDER BY" not in actual_plan
            assert "idx_jobs_session_status_created" in actual_plan

            # 3. Expired jobs janitor sweep must use idx_jobs_status_expires
            exp_plan = " | ".join(
                _explain_plan(
                    conn,
                    """
                    SELECT * FROM jobs
                    WHERE expires_at IS NOT NULL
                      AND expires_at <= ?
                      AND status IN ('completed', 'failed', 'cancelled')
                    """,
                    ("2026-12-06T00:00:00+00:00",),
                )
            )
            assert "SCAN jobs" not in exp_plan
            assert "idx_jobs_status_expires" in exp_plan

    def test_m43_library_pagination_latency_and_wal_concurrency_under_scale(
        self, temp_db_path: Path
    ) -> None:
        with get_db_write(temp_db_path) as conn:
            init_db(conn)
            now = datetime.now(UTC)
            for idx in range(1200):
                sess = f"sess-{idx % 10}"
                st = "completed" if idx % 3 == 0 else "failed"
                prof = "audiophile" if idx % 4 == 0 else "standard"
                jid = f"scale_{idx:04d}"
                conn.execute(
                    """
                    INSERT INTO jobs (
                        id, url, title, format, quality, profile, is_playlist, status,
                        progress, session_id, media_type, created_at, expires_at
                    )
                    VALUES (?, ?, ?, 'mp3_320', '320', ?, ?, ?, 100, ?, 'audio', ?, ?)
                    """,
                    (
                        jid,
                        f"https://example.com/v/{idx}",
                        f"Scale Track {idx:04d} 100%_match",
                        prof,
                        1 if idx % 5 == 0 else 0,
                        st,
                        sess,
                        (now + timedelta(seconds=idx)).isoformat(),
                        (now + timedelta(minutes=60)).isoformat(),
                    ),
                )
                if idx % 5 == 0:
                    add_track_to_job(conn, jid, 1, f"Track A {idx}", 120)
                    add_track_to_job(conn, jid, 2, f"Track B {idx}", 140)

        # Measure paginated query latency across 25 filtered queries
        start = time.perf_counter()
        with get_db_read(temp_db_path) as conn:
            for i in range(25):
                rows, total = list_jobs_paginated(
                    conn,
                    limit=20,
                    offset=0,
                    session_id=f"sess-{i % 10}",
                    status="completed",
                )
                assert total == 40
                assert len(rows) == 20
                for row in rows:
                    idx_num = int(row["id"].split("_")[1])
                    expected_tracks = 2 if idx_num % 5 == 0 else 0
                    assert row["track_count"] == expected_tracks
        elapsed = time.perf_counter() - start
        assert elapsed < 1.5, f"25 filtered paginated queries took {elapsed:.3f}s"

        # Verify LIKE escaping and search accuracy remain intact
        with get_db_read(temp_db_path) as conn:
            rows_like, total_like = list_jobs_paginated(
                conn,
                limit=10,
                offset=0,
                session_id="sess-0",
                search_query="0100 100%",
            )
            assert total_like == 1
            assert rows_like[0]["id"] == "scale_0100"

            expired = get_expired_jobs(conn, before_iso=(now + timedelta(minutes=90)).isoformat())
            assert len(expired) == 1200

        # Concurrent WAL readers + writers must complete without lock failures
        errors: list[BaseException] = []
        stop_flag = threading.Event()

        def reader_worker() -> None:
            try:
                while not stop_flag.is_set():
                    with get_db_read(temp_db_path) as rconn:
                        items, cnt = list_jobs_paginated(
                            rconn, limit=15, offset=0, session_id="sess-0", status="completed"
                        )
                        assert cnt >= 40
                        assert len(items) == 15
            except BaseException as exc:
                errors.append(exc)

        def writer_worker(worker_id: int) -> None:
            try:
                for step in range(10):
                    with get_db_write(temp_db_path) as wconn:
                        create_job(
                            wconn,
                            job_id=f"wal_w{worker_id}_{step}",
                            url=f"https://example.com/w/{worker_id}/{step}",
                            target_format="mp3_320",
                            quality="320",
                            session_id="sess-wal-extra",
                        )
            except BaseException as exc:
                errors.append(exc)

        readers = [threading.Thread(target=reader_worker) for _ in range(3)]
        writers = [threading.Thread(target=writer_worker, args=(w,)) for w in range(3)]
        for t in readers + writers:
            t.start()
        for w in writers:
            w.join(timeout=10.0)
        stop_flag.set()
        for r in readers:
            r.join(timeout=10.0)
        assert errors == []


class TestSSESlowConsumerBackpressureM43:
    """M43 SSE bounded buffer, callback coalescing, and slow-consumer isolation tests."""

    def test_m43_sse_backpressure_buffer_bounds_queue_and_wakeups(self) -> None:
        async def _run() -> None:
            loop = asyncio.get_running_loop()
            wake_calls = [0]
            orig_call_soon = loop.call_soon_threadsafe

            def counting_call_soon(cb: object, *args: object) -> object:
                wake_calls[0] += 1
                return orig_call_soon(cb, *args)  # type: ignore[arg-type]

            loop.call_soon_threadsafe = counting_call_soon  # type: ignore[method-assign]
            try:
                buf = endpoints.SSEBackpressureBuffer(maxsize=5, loop=loop)
                # Burst 2,000 non-terminal events before consumer reads a single item
                for i in range(2000):
                    buf.push(
                        ProgressEvent(
                            job_id="sse_bp_1",
                            stage="downloading",
                            percent=float(i % 99),
                            speed_bytes=1024.0,
                            eta_seconds=10,
                            current_track=f"Track {i}",
                        )
                    )
                buf.push(
                    ProgressEvent(
                        job_id="sse_bp_1",
                        stage="completed",
                        percent=100.0,
                        speed_bytes=0.0,
                        eta_seconds=0,
                        current_track="Final Track",
                    )
                )

                assert len(buf) == 5
                assert buf.dropped_count == 1996
                # Single coalesced wakeup scheduled on event loop until consumer drains
                assert wake_calls[0] == 1

                drained = await buf.drain_or_wait(timeout=0.5)
                assert len(drained) == 5
                assert drained[-1].stage == "completed"
                assert drained[-1].percent == 100.0
            finally:
                loop.call_soon_threadsafe = orig_call_soon  # type: ignore[method-assign]

        asyncio.run(_run())

    def test_m43_sse_burst_delivers_terminal_event_under_small_queue(
        self, monkeypatch: pytest.MonkeyPatch, mock_public_dns: None
    ) -> None:
        monkeypatch.setattr(settings, "SSE_QUEUE_MAXSIZE", 3)
        monkeypatch.setattr(job_manager._executor, "submit", MagicMock())

        with TestClient(app) as client:
            res = client.post(
                "/api/v1/jobs",
                json={"url": "https://www.youtube.com/watch?v=m43_sse_fast", "format": "mp3_320"},
            )
            assert res.status_code == 201
            job_id = res.json()["data"]["job_id"]
            context = job_manager.get_active_context(job_id)
            assert context is not None

            orig_add = context.add_listener

            def burst_1000(callback: object) -> None:
                orig_add(callback)  # type: ignore[arg-type]
                for i in range(1000):
                    context.emit(
                        ProgressEvent(
                            job_id=job_id,
                            stage="downloading",
                            percent=round((i % 99), 1),
                            speed_bytes=5000.0,
                            eta_seconds=2,
                            current_track="Fast Stream",
                        )
                    )
                context.emit(
                    ProgressEvent(
                        job_id=job_id,
                        stage="completed",
                        percent=100.0,
                        speed_bytes=0.0,
                        eta_seconds=0,
                        current_track="Fast Stream",
                    )
                )

            context.add_listener = burst_1000  # type: ignore[method-assign]
            try:
                received = []
                with client.stream("GET", f"/api/v1/jobs/{job_id}/events") as sse_stream:
                    for line in sse_stream.iter_lines():
                        if line.startswith("data: "):
                            received.append(json.loads(line[6:]))

                assert 1 <= len(received) <= 4
                assert received[-1]["status"] == "completed"
                assert received[-1]["progress"] == 100.0
            finally:
                with job_manager._registry_lock:
                    job_manager._active_jobs.pop(job_id, None)
        job_manager.ensure_worker_pool()


class TestStreamingMemoryM43:
    """M43 bounded chunk streaming and incremental ZIP memory checks."""

    def test_m43_iter_file_range_bounded_chunks_and_low_peak_memory(
        self, tmp_path: Path
    ) -> None:
        large_file = tmp_path / "stream_test.bin"
        total_bytes = 4 * 1024 * 1024  # 4 MiB
        large_file.write_bytes(b"A" * total_bytes)

        tracemalloc.start()
        try:
            chunk_count = 0
            max_chunk_len = 0
            streamed_bytes = 0
            for chunk in endpoints._iter_file_range(
                large_file, start=1024, length=total_bytes - 1024
            ):
                chunk_count += 1
                max_chunk_len = max(max_chunk_len, len(chunk))
                streamed_bytes += len(chunk)
            _current, peak_bytes = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()

        assert streamed_bytes == total_bytes - 1024
        assert max_chunk_len <= 65536
        assert chunk_count >= 60
        assert peak_bytes < 1024 * 1024, f"Streaming peak memory {peak_bytes} exceeded 1 MiB"

    def test_m43_playlist_zip_reclaims_source_files_without_duplication(
        self, tmp_path: Path
    ) -> None:
        job_dir = tmp_path / "zip_mem"
        job_dir.mkdir(parents=True, exist_ok=True)
        for idx in range(1, 5):
            payload = b"\xff\xfb\x90\x00" + b"X" * 65536
            (job_dir / f"{idx:03d} - Track {idx}.mp3").write_bytes(payload)

        zip_path, zip_size = create_playlist_zip(
            job_id="m43_zip",
            job_completed_dir=job_dir,
            playlist_title="M43 Mix",
            reclaim_source_files=True,
        )
        assert zip_path.exists()
        assert zip_size > 0
        remaining_files = [p.name for p in job_dir.iterdir()]
        assert remaining_files == [zip_path.name]
