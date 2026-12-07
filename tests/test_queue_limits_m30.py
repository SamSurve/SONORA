"""M30 tests for Queue Position visibility and Global / Per-Session Admission Limits."""

from __future__ import annotations

import io
import json
import threading
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.core.config import settings
from app.core.constants import JobStatus
from app.main import app
from app.services.job_manager import JobManager, QueueFullException, job_manager


class TestM30QueuePositionAndLimits:
    """Backend concurrency, FIFO queue position, and admission limit tests for M30."""

    def test_global_max_queued_jobs_and_queue_positions(self, monkeypatch) -> None:
        monkeypatch.setattr(settings, "MAX_QUEUED_JOBS", 2)
        monkeypatch.setattr(settings, "MAX_ACTIVE_JOBS_PER_SESSION", 20)
        monkeypatch.setattr(settings, "RATE_LIMIT_PER_MINUTE", 100)
        monkeypatch.setattr(settings, "DOWNLOAD_RATE_LIMIT_PER_MINUTE", 100)
        job_manager.rate_limiter.reset()

        worker_gate = threading.Event()
        worker_entered = threading.Event()
        completed_file = Path(settings.COMPLETED_DIR) / "m30_dummy.mp3"
        completed_file.parent.mkdir(parents=True, exist_ok=True)
        completed_file.write_bytes(b"ID3" + b"\x00" * 128)

        original_pipeline = job_manager._execute_job_pipeline

        def blocked_pipeline(**kwargs):
            worker_entered.set()
            worker_gate.wait(timeout=5.0)
            kwargs["context"].cancel_event.set()
            raise RuntimeError("stop after gate")

        mock_addr = [(2, 1, 6, "", ("142.250.190.46", 443))]
        temp_mgr = JobManager(max_workers=1)
        temp_mgr.rate_limiter.reset()
        try:
            with (
                patch("socket.getaddrinfo", return_value=mock_addr),
                patch("app.api.v1.endpoints.get_job_manager", return_value=temp_mgr),
                patch.object(temp_mgr, "_execute_job_pipeline", side_effect=blocked_pipeline),
            ):
                client = TestClient(app)

                # Job 0 enters worker immediately -> leaves queue once started
                r0 = client.post(
                    "/api/v1/jobs",
                    json={"url": "https://www.youtube.com/watch?v=m30_0", "title": "Running 0"},
                )
                assert r0.status_code == 201
                assert worker_entered.wait(timeout=3.0)
                jid0 = r0.json()["data"]["job_id"]

                # Wait briefly until J0 is no longer queued in DB
                for _ in range(40):
                    st = client.get(f"/api/v1/jobs/{jid0}").json()["data"]["status"]
                    if st != JobStatus.QUEUED.value:
                        break
                    threading.Event().wait(0.05)

                # Job 1 & Job 2 fill MAX_QUEUED_JOBS = 2
                r1 = client.post(
                    "/api/v1/jobs",
                    json={"url": "https://www.youtube.com/watch?v=m30_1", "title": "Queued 1"},
                )
                assert r1.status_code == 201
                jid1 = r1.json()["data"]["job_id"]
                assert r1.json()["data"]["queue_position"] == 1

                r2 = client.post(
                    "/api/v1/jobs",
                    json={"url": "https://www.youtube.com/watch?v=m30_2", "title": "Queued 2"},
                )
                assert r2.status_code == 201
                jid2 = r2.json()["data"]["job_id"]
                assert r2.json()["data"]["queue_position"] == 2

                # Job 3 exceeds global MAX_QUEUED_JOBS -> HTTP 429 QUEUE_FULL
                r3 = client.post(
                    "/api/v1/jobs",
                    json={"url": "https://www.youtube.com/watch?v=m30_3", "title": "Rejected 3"},
                )
                assert r3.status_code == 429
                assert r3.json()["detail"]["code"] == "QUEUE_FULL"

                # GET /jobs/{id} & GET /jobs report exact queue_position
                g1 = client.get(f"/api/v1/jobs/{jid1}").json()["data"]
                g2 = client.get(f"/api/v1/jobs/{jid2}").json()["data"]
                assert g1["queue_position"] == 1
                assert g2["queue_position"] == 2

                listed = {
                    item["id"]: item
                    for item in client.get("/api/v1/jobs?page_size=20").json()["data"]["items"]
                }
                assert listed[jid1]["queue_position"] == 1
                assert listed[jid2]["queue_position"] == 2
                assert listed[jid0]["queue_position"] is None
        finally:
            worker_gate.set()
            _ = original_pipeline
            temp_mgr.shutdown(wait=True)

    def test_per_session_active_limit_enforces_429_and_isolates_sessions(self, monkeypatch) -> None:
        monkeypatch.setattr(settings, "MAX_QUEUED_JOBS", 50)
        monkeypatch.setattr(settings, "MAX_ACTIVE_JOBS_PER_SESSION", 2)
        monkeypatch.setattr(settings, "RATE_LIMIT_PER_MINUTE", 100)

        worker_gate = threading.Event()
        worker_entered = threading.Event()
        mock_addr = [(2, 1, 6, "", ("142.250.190.46", 443))]

        def blocked_pipeline(**kwargs):
            worker_entered.set()
            worker_gate.wait(timeout=5.0)
            kwargs["context"].cancel_event.set()
            raise RuntimeError("cancelled on shutdown")

        temp_mgr = JobManager(max_workers=1)
        temp_mgr.rate_limiter.reset()
        try:
            with (
                patch("socket.getaddrinfo", return_value=mock_addr),
                patch("app.api.v1.endpoints.get_job_manager", return_value=temp_mgr),
                patch.object(temp_mgr, "_execute_job_pipeline", side_effect=blocked_pipeline),
            ):
                client_a = TestClient(app)
                client_b = TestClient(app)

                a1 = client_a.post(
                    "/api/v1/jobs", json={"url": "https://www.youtube.com/watch?v=sa1"}
                )
                assert a1.status_code == 201
                assert worker_entered.wait(timeout=3.0)

                a2 = client_a.post(
                    "/api/v1/jobs", json={"url": "https://www.youtube.com/watch?v=sa2"}
                )
                assert a2.status_code == 201

                # Session A has 2 active jobs -> 3rd download/upload fails with 429 QUEUE_FULL
                a3 = client_a.post(
                    "/api/v1/jobs", json={"url": "https://www.youtube.com/watch?v=sa3"}
                )
                assert a3.status_code == 429
                assert a3.json()["detail"]["code"] == "QUEUE_FULL"

                wav_hdr = b"RIFF\x24\x00\x00\x00WAVEfmt " + b"\x00" * 32
                up_resp = client_a.post(
                    "/api/v1/uploads/jobs",
                    files={"file": ("clip.wav", io.BytesIO(wav_hdr), "audio/wav")},
                    data={"format": "mp3"},
                )
                assert up_resp.status_code == 429
                assert up_resp.json()["detail"]["code"] == "QUEUE_FULL"

                # Session B has 0 active jobs -> still admitted cleanly
                b1 = client_b.post(
                    "/api/v1/jobs", json={"url": "https://www.youtube.com/watch?v=sb1"}
                )
                assert b1.status_code == 201
        finally:
            worker_gate.set()
            temp_mgr.shutdown(wait=True)

    def test_queue_position_decrements_on_start_and_cancellation_and_sse(self, monkeypatch) -> None:
        monkeypatch.setattr(settings, "MAX_QUEUED_JOBS", 20)
        monkeypatch.setattr(settings, "MAX_ACTIVE_JOBS_PER_SESSION", 20)
        monkeypatch.setattr(settings, "RATE_LIMIT_PER_MINUTE", 100)

        job0_entered = threading.Event()
        job0_release = threading.Event()
        job1_entered = threading.Event()
        later_release = threading.Event()
        seen_urls: list[str] = []

        def controlled_pipeline(**kwargs):
            url = kwargs["url"]
            seen_urls.append(url)
            if url.endswith("q0"):
                job0_entered.set()
                job0_release.wait(timeout=5.0)
            elif url.endswith("q1"):
                job1_entered.set()
                later_release.wait(timeout=5.0)
            else:
                later_release.wait(timeout=5.0)
            kwargs["context"].cancel_event.set()
            raise RuntimeError("done")

        mock_addr = [(2, 1, 6, "", ("142.250.190.46", 443))]
        temp_mgr = JobManager(max_workers=1)
        temp_mgr.rate_limiter.reset()
        q3_positions: list[int | None] = []
        try:
            with (
                patch("socket.getaddrinfo", return_value=mock_addr),
                patch.object(temp_mgr, "_execute_job_pipeline", side_effect=controlled_pipeline),
            ):
                jid0 = temp_mgr.submit_job(
                    url="https://www.youtube.com/watch?v=q0", session_id="sess-fifo"
                )
                assert job0_entered.wait(timeout=3.0)

                jid1 = temp_mgr.submit_job(
                    url="https://www.youtube.com/watch?v=q1", session_id="sess-fifo"
                )
                jid2 = temp_mgr.submit_job(
                    url="https://www.youtube.com/watch?v=q2", session_id="sess-fifo"
                )
                jid3 = temp_mgr.submit_job(
                    url="https://www.youtube.com/watch?v=q3", session_id="sess-fifo"
                )

                def on_q3(ev):
                    if ev.stage == "queued":
                        q3_positions.append(ev.queue_position)

                temp_mgr.subscribe(jid3, on_q3)

                # Verify initial queue positions & decrement events via live listener
                assert temp_mgr.get_queue_position(jid0) is None
                assert temp_mgr.get_queue_position(jid1) == 1
                assert temp_mgr.get_queue_position(jid2) == 2
                assert temp_mgr.get_queue_position(jid3) == 3

                # Cancel jid2 while queued -> jid3 moves from #3 -> #2 immediately
                assert temp_mgr.cancel_job(jid2) is True
                assert temp_mgr.get_queue_position(jid2) is None
                assert temp_mgr.get_queue_position(jid3) == 2

                # Release jid0 -> worker starts jid1 -> jid1 leaves queue & jid3 moves #2 -> #1
                job0_release.set()
                assert job1_entered.wait(timeout=3.0)
                assert temp_mgr.get_queue_position(jid1) is None
                assert temp_mgr.get_queue_position(jid3) == 1
                assert 2 in q3_positions
                assert 1 in q3_positions
        finally:
            job0_release.set()
            later_release.set()
            temp_mgr.shutdown(wait=True)

    def test_queue_shutdown_with_waiting_jobs_no_lockups(self, monkeypatch) -> None:
        monkeypatch.setattr(settings, "MAX_QUEUED_JOBS", 20)
        monkeypatch.setattr(settings, "MAX_ACTIVE_JOBS_PER_SESSION", 20)
        monkeypatch.setattr(settings, "RATE_LIMIT_PER_MINUTE", 100)

        started = threading.Event()
        release = threading.Event()

        def hold_worker(**kwargs):
            started.set()
            release.wait(timeout=3.0)
            raise RuntimeError("released")

        mock_addr = [(2, 1, 6, "", ("142.250.190.46", 443))]
        temp_mgr = JobManager(max_workers=1)
        temp_mgr.rate_limiter.reset()
        try:
            with (
                patch("socket.getaddrinfo", return_value=mock_addr),
                patch.object(temp_mgr, "_execute_job_pipeline", side_effect=hold_worker),
            ):
                temp_mgr.submit_job(
                    url="https://www.youtube.com/watch?v=lock0", session_id="s-lock"
                )
                assert started.wait(timeout=2.0)
                q1 = temp_mgr.submit_job(
                    url="https://www.youtube.com/watch?v=lock1", session_id="s-lock"
                )
                q2 = temp_mgr.submit_job(
                    url="https://www.youtube.com/watch?v=lock2", session_id="s-lock"
                )
                assert temp_mgr.get_queue_position(q1) == 1
                assert temp_mgr.get_queue_position(q2) == 2
        finally:
            release.set()
            done = threading.Event()

            def _do_shutdown():
                temp_mgr.shutdown(wait=True)
                done.set()

            t = threading.Thread(target=_do_shutdown, daemon=True)
            t.start()
            assert done.wait(timeout=5.0)
            assert temp_mgr.get_queue_position(q1) is None

    def test_sse_stream_queued_event_includes_queue_position(self, monkeypatch) -> None:
        monkeypatch.setattr(settings, "MAX_QUEUED_JOBS", 20)
        monkeypatch.setattr(settings, "MAX_ACTIVE_JOBS_PER_SESSION", 20)
        monkeypatch.setattr(settings, "RATE_LIMIT_PER_MINUTE", 100)

        mock_addr = [(2, 1, 6, "", ("142.250.190.46", 443))]
        temp_mgr = JobManager(max_workers=1)
        temp_mgr.rate_limiter.reset()
        try:
            with (
                patch("socket.getaddrinfo", return_value=mock_addr),
                patch("app.api.v1.endpoints.get_job_manager", return_value=temp_mgr),
                patch.object(temp_mgr._executor, "submit", return_value=None),
            ):
                client = TestClient(app)
                r1 = client.post(
                    "/api/v1/jobs", json={"url": "https://www.youtube.com/watch?v=sse_q1"}
                )
                assert r1.status_code == 201
                jid1 = r1.json()["data"]["job_id"]

                # Mark terminal right after subscribing? Instead emit terminal event in background
                def finish_soon():
                    threading.Event().wait(0.08)
                    ctx = temp_mgr.get_active_context(jid1)
                    if ctx:
                        from app.engine.ytdlp_engine import ProgressEvent

                        ctx.emit(
                            ProgressEvent(
                                job_id=jid1,
                                stage="cancelled",
                                percent=0.0,
                                speed_bytes=0.0,
                                eta_seconds=0,
                                current_track="Cancelled",
                            )
                        )

                t = threading.Thread(target=finish_soon, daemon=True)
                t.start()
                with client.stream("GET", f"/api/v1/jobs/{jid1}/events") as stream:
                    assert stream.status_code == 200
                    lines = [
                        line
                        for line in stream.iter_lines()
                        if line and line.startswith("data: ")
                    ]
                    assert len(lines) >= 1
                    first_ev = json.loads(lines[0][len("data: ") :])
                    assert first_ev["status"] == "queued"
                    assert first_ev["queue_position"] == 1
        finally:
            temp_mgr.shutdown(wait=True)

    def test_frontend_renders_queue_position(self) -> None:
        js_src = Path("app/static/js/app.js").read_text(encoding="utf-8")
        assert "queue_position" in js_src
        assert "in queue" in js_src

    def test_queue_full_exception_symbol_exported(self) -> None:
        assert issubclass(QueueFullException, Exception)
