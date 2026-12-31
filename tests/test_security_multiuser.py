"""Automated Regression & Attack Test Suite for SONORA Multi-User Session Isolation (SEC-01).

Validates anonymous session generation, HttpOnly cookie security, database session ownership,
cross-user data isolation, safe 404 error responses, unauthorized action blocking,
and legacy job protection.
"""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from app.core.config import settings
from app.db.database import get_db
from app.db.repository import (
    add_track_to_job,
    create_job,
    get_job,
    get_tracks_for_job,
    init_db,
    list_jobs_paginated,
)
from app.main import app
from app.services.job_manager import JobContext, job_manager


def test_session_cookie_initialization() -> None:
    """Verifies that any request to the application generates an HttpOnly session cookie."""
    client = TestClient(app)
    response = client.get("/")
    assert response.status_code == 200

    cookie_name = settings.SESSION_COOKIE_NAME
    assert cookie_name in response.cookies
    session_id = response.cookies[cookie_name]
    assert len(session_id) >= 32

    # Verify cookie attributes
    set_cookie_header = response.headers.get("set-cookie", "")
    assert cookie_name in set_cookie_header
    assert "httponly" in set_cookie_header.lower()
    assert "samesite=lax" in set_cookie_header.lower()
    assert "path=/" in set_cookie_header.lower()


def test_session_cookie_reused_across_requests() -> None:
    """Verifies that an existing session cookie is preserved across sequential requests."""
    client = TestClient(app)
    res1 = client.get("/api/v1/profiles")
    assert res1.status_code == 200
    cookie1 = res1.cookies.get(settings.SESSION_COOKIE_NAME)
    assert cookie1 is not None

    # Subsequent request using the same client preserves the session
    res2 = client.get("/api/v1/profiles")
    assert res2.status_code == 200
    # The cookie should either remain identical or be reused without generating a new ID
    client_cookie = client.cookies.get(settings.SESSION_COOKIE_NAME)
    assert client_cookie == cookie1


def test_database_persists_session_ownership(temp_db_path: Path) -> None:
    """Verifies that create_job records the session_id column in SQLite."""
    with patch.object(settings, "DB_PATH", temp_db_path):
        with get_db() as conn:
            init_db(conn)
            job = create_job(
                conn=conn,
                job_id="sess_job_1",
                url="https://example.com/audio",
                target_format="mp3_320",
                quality="320",
                session_id="session_alpha_12345",
            )
            assert job["session_id"] == "session_alpha_12345"

            # Query without session_id returns the record
            fetched_any = get_job(conn, "sess_job_1")
            assert fetched_any is not None

            # Query with matching session_id returns record
            fetched_match = get_job(conn, "sess_job_1", session_id="session_alpha_12345")
            assert fetched_match is not None

            # Query with mismatched session_id returns None
            fetched_mismatch = get_job(conn, "sess_job_1", session_id="session_beta_99999")
            assert fetched_mismatch is None


def test_list_jobs_isolated_by_session(temp_db_path: Path) -> None:
    """Verifies that list_jobs_paginated only returns jobs for the specified session_id."""
    with patch.object(settings, "DB_PATH", temp_db_path):
        with get_db() as conn:
            init_db(conn)
            create_job(
                conn=conn,
                job_id="job_user_a_1",
                url="https://example.com/a1",
                target_format="mp3_320",
                quality="320",
                session_id="session_A",
            )
            create_job(
                conn=conn,
                job_id="job_user_a_2",
                url="https://example.com/a2",
                target_format="mp3_320",
                quality="320",
                session_id="session_A",
            )
            create_job(
                conn=conn,
                job_id="job_user_b_1",
                url="https://example.com/b1",
                target_format="mp3_320",
                quality="320",
                session_id="session_B",
            )

            # Session A queries
            items_a, count_a = list_jobs_paginated(conn, session_id="session_A")
            assert count_a == 2
            assert {j["id"] for j in items_a} == {"job_user_a_1", "job_user_a_2"}

            # Session B queries
            items_b, count_b = list_jobs_paginated(conn, session_id="session_B")
            assert count_b == 1
            assert {j["id"] for j in items_b} == {"job_user_b_1"}

            # Unknown session queries
            items_c, count_c = list_jobs_paginated(conn, session_id="session_C")
            assert count_c == 0
            assert len(items_c) == 0


def test_legacy_jobs_without_session_not_exposed(temp_db_path: Path) -> None:
    """Verifies that legacy jobs created without session_id are not returned to new sessions."""
    with patch.object(settings, "DB_PATH", temp_db_path):
        with get_db() as conn:
            init_db(conn)
            # Create legacy job without session_id
            create_job(
                conn=conn,
                job_id="legacy_job_1",
                url="https://example.com/legacy",
                target_format="mp3_320",
                quality="320",
                session_id=None,
            )

            # New session query must not return legacy job
            items, count = list_jobs_paginated(conn, session_id="new_session_id")
            assert count == 0
            assert len(items) == 0

            # Direct lookup with new session returns None
            assert get_job(conn, "legacy_job_1", session_id="new_session_id") is None


def test_cross_user_attack_scenario(monkeypatch, tmp_path: Path, mock_public_dns) -> None:
    """Deterministic security test simulating two distinct users (Session A and Session B).

    Verifies that:
    1. User A creates Job A.
    2. User B CANNOT list Job A in history.
    3. User B CANNOT read Job A's details (receives safe 404).
    4. User B CANNOT retry Job A (receives safe 404).
    5. User B CANNOT cancel Job A (receives safe 404).
    6. User B CANNOT access Job A's SSE event stream (receives safe 404).
    7. User B CANNOT download Job A's completed file (receives safe 404).
    8. User A can perform all operations successfully.
    """
    monkeypatch.setattr(job_manager._executor, "submit", MagicMock())

    # Create isolated client for User A
    client_a = TestClient(app)
    res_a = client_a.get("/")
    assert res_a.status_code == 200
    session_a = client_a.cookies.get(settings.SESSION_COOKIE_NAME)

    # Create isolated client for User B
    client_b = TestClient(app)
    res_b = client_b.get("/")
    assert res_b.status_code == 200
    session_b = client_b.cookies.get(settings.SESSION_COOKIE_NAME)

    assert session_a != session_b, "Session IDs must be distinct for different clients"

    # 1. User A submits Job A
    submit_res = client_a.post(
        "/api/v1/jobs",
        json={
            "url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
            "profile": "standard",
            "title": "User A Private Song",
        },
    )
    assert submit_res.status_code == 201
    job_a_id = submit_res.json()["data"]["job_id"]

    # 2. User A verifies Job A is in their history
    history_a = client_a.get("/api/v1/jobs")
    assert history_a.status_code == 200
    items_a = history_a.json()["data"]["items"]
    assert any(j["id"] == job_a_id for j in items_a)

    # 3. User B checks history: Job A MUST NOT appear
    history_b = client_b.get("/api/v1/jobs")
    assert history_b.status_code == 200
    items_b = history_b.json()["data"]["items"]
    assert not any(j["id"] == job_a_id for j in items_b)

    # 4. User B attempts to read Job A: receives 404
    status_b = client_b.get(f"/api/v1/jobs/{job_a_id}")
    assert status_b.status_code == 404
    assert status_b.json()["detail"]["code"] == "JOB_NOT_FOUND"

    # User A can read Job A: receives 200
    status_a = client_a.get(f"/api/v1/jobs/{job_a_id}")
    assert status_a.status_code == 200
    assert status_a.json()["data"]["id"] == job_a_id

    # 5. User B attempts to retry Job A: receives 404
    retry_b = client_b.post(f"/api/v1/jobs/{job_a_id}/retry")
    assert retry_b.status_code == 404
    assert retry_b.json()["detail"]["code"] == "JOB_NOT_FOUND"

    # 6. User B attempts to cancel Job A: receives 404
    cancel_b = client_b.post(f"/api/v1/jobs/{job_a_id}/cancel")
    assert cancel_b.status_code == 404
    assert cancel_b.json()["detail"]["code"] == "JOB_NOT_FOUND"

    # 7. User B attempts to open SSE stream for Job A: receives 404
    sse_b = client_b.get(f"/api/v1/jobs/{job_a_id}/events")
    assert sse_b.status_code == 404

    # 8. Mark Job A completed with a dummy file in completed dir
    completed_file = tmp_path / "completed_test_song.mp3"
    completed_file.write_bytes(b"dummy mp3 audio content")
    with patch.object(settings, "COMPLETED_DIR", tmp_path):
        with get_db() as conn:
            conn.execute(
                "UPDATE jobs SET status = 'completed', file_path = ? WHERE id = ?",
                (str(completed_file), job_a_id),
            )

        # User B attempts to download Job A's file: receives 404
        dl_b = client_b.get(f"/api/v1/downloads/{job_a_id}/file")
        assert dl_b.status_code == 404

        # User A can download their file: receives 200
        dl_a = client_a.get(f"/api/v1/downloads/{job_a_id}/file")
        assert dl_a.status_code == 200
        assert dl_a.content == b"dummy mp3 audio content"


def test_cross_session_track_retry_while_active_returns_404_not_400(
    monkeypatch, mock_public_dns
) -> None:
    """User B must get 404 (never 400/409 disclosure) when probing active User A track retry."""
    monkeypatch.setattr(job_manager._executor, "submit", MagicMock())
    client_a = TestClient(app)
    client_b = TestClient(app)
    assert client_a.get("/").status_code == 200
    assert client_b.get("/").status_code == 200
    session_a = client_a.cookies.get(settings.SESSION_COOKIE_NAME)

    job_id = "active_cross_session_track_retry"
    with get_db() as conn:
        create_job(
            conn,
            job_id,
            "https://www.youtube.com/playlist?list=PL_SEC_ACTIVE",
            "mp3_320",
            "320",
            is_playlist=True,
            session_id=session_a,
        )
        add_track_to_job(conn, job_id, 1, "Track 1")

    ctx = JobContext(job_id)
    with job_manager._registry_lock:
        job_manager._active_jobs[job_id] = ctx
    try:
        res_b = client_b.post(f"/api/v1/jobs/{job_id}/tracks/1/retry")
        assert res_b.status_code == 404
        assert res_b.json()["detail"]["code"] == "JOB_NOT_FOUND"
    finally:
        with job_manager._registry_lock:
            job_manager._active_jobs.pop(job_id, None)


def test_cancel_job_enforces_session_ownership_at_service_layer(
    monkeypatch, mock_public_dns
) -> None:
    """Service-layer cancel_job rejects wrong/blank session_id without setting cancel_event."""
    monkeypatch.setattr(job_manager._executor, "submit", MagicMock())
    client_a = TestClient(app)
    assert client_a.get("/").status_code == 200
    session_a = client_a.cookies.get(settings.SESSION_COOKIE_NAME)

    submit = client_a.post(
        "/api/v1/jobs",
        json={"url": "https://www.youtube.com/watch?v=svc_cancel_1", "profile": "standard"},
    )
    assert submit.status_code == 201
    job_id = submit.json()["data"]["job_id"]
    ctx = job_manager.get_active_context(job_id)
    assert ctx is not None

    assert job_manager.cancel_job(job_id, session_id="wrong-session-id") is False
    assert job_manager.cancel_job(job_id, session_id="") is False
    assert ctx.cancel_event.is_set() is False

    assert job_manager.cancel_job(job_id, session_id=session_a) is True
    assert ctx.cancel_event.is_set() is True

    with job_manager._registry_lock:
        job_manager._active_jobs.pop(job_id, None)


def test_expired_session_is_rotated_and_loses_job_and_download_access(
    monkeypatch, tmp_path: Path, mock_public_dns
) -> None:
    """Expired sessions are rotated server-side and cannot access prior jobs or downloads."""
    monkeypatch.setattr(job_manager._executor, "submit", MagicMock())
    client = TestClient(app)
    assert client.get("/").status_code == 200
    old_session = client.cookies.get(settings.SESSION_COOKIE_NAME)
    assert old_session

    completed_dir = settings.COMPLETED_DIR / "exp_sess_job"
    completed_dir.mkdir(parents=True, exist_ok=True)
    completed_file = completed_dir / "song.mp3"
    completed_file.write_bytes(b"private-audio-payload")

    job_id = "exp_sess_job"
    with get_db() as conn:
        create_job(
            conn,
            job_id,
            "https://www.youtube.com/watch?v=exp_sess_1",
            "mp3_320",
            "320",
            session_id=old_session,
        )
        conn.execute(
            "UPDATE jobs SET status = 'completed', file_path = ? WHERE id = ?",
            (str(completed_file), job_id),
        )
        add_track_to_job(conn, job_id, 1, "Private Song")

    # Owner can access while session is valid
    assert client.get(f"/api/v1/jobs/{job_id}").status_code == 200
    assert client.get(f"/api/v1/downloads/{job_id}/file").status_code == 200

    # Expire the session in SQLite
    past_iso = (datetime.now(UTC) - timedelta(minutes=5)).isoformat()
    with get_db() as conn:
        conn.execute(
            "UPDATE sessions SET expires_at = ? WHERE session_id = ?",
            (past_iso, old_session),
        )

    # Replaying expired cookie triggers rotation and denies access to old session's resources
    res_status = client.get(f"/api/v1/jobs/{job_id}")
    assert res_status.status_code == 404
    new_session = res_status.cookies.get(settings.SESSION_COOKIE_NAME)
    assert new_session and new_session != old_session

    assert client.get("/api/v1/jobs").json()["data"]["items"] == []
    assert client.get(f"/api/v1/downloads/{job_id}/file").status_code == 404
    assert client.post(f"/api/v1/jobs/{job_id}/cancel").status_code == 404
    assert client.post(f"/api/v1/jobs/{job_id}/retry").status_code == 404
    assert client.delete(f"/api/v1/jobs/{job_id}").status_code == 404


def test_expired_job_download_blocked_and_forged_cookie_rejected(
    tmp_path: Path,
) -> None:
    """Expired job files cannot be downloaded and malformed cookies cannot access owned jobs."""
    owner_client = TestClient(app)
    assert owner_client.get("/").status_code == 200
    owner_session = owner_client.cookies.get(settings.SESSION_COOKIE_NAME)

    job_id = "expired_ttl_dl_job"
    completed_dir = settings.COMPLETED_DIR / job_id
    completed_dir.mkdir(parents=True, exist_ok=True)
    completed_file = completed_dir / "expired.mp3"
    completed_file.write_bytes(b"expired-bytes")

    past_exp = (datetime.now(UTC) - timedelta(minutes=2)).isoformat()
    with get_db() as conn:
        create_job(
            conn,
            job_id,
            "https://example.com/expired",
            "mp3_320",
            "320",
            session_id=owner_session,
        )
        conn.execute(
            "UPDATE jobs SET status = 'completed', file_path = ?, expires_at = ? WHERE id = ?",
            (str(completed_file), past_exp, job_id),
        )
        assert get_tracks_for_job(conn, job_id, session_id="") == []
        assert get_tracks_for_job(conn, job_id, session_id="forged-session") == []

    # Expired TTL blocks download even before janitor sweep
    dl_res = owner_client.get(f"/api/v1/downloads/{job_id}/file")
    assert dl_res.status_code == 404

    # Forged / short cookie is ignored & rotated, never accessing owner's job
    attacker = TestClient(app)
    attacker.cookies.set(settings.SESSION_COOKIE_NAME, "short_forged")
    assert attacker.get(f"/api/v1/jobs/{job_id}").status_code == 404
    assert attacker.get(f"/api/v1/downloads/{job_id}/file").status_code == 404
