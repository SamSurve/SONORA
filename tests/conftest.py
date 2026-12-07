"""Pytest Configuration and Shared Test Fixtures."""

import sqlite3
from collections.abc import Generator
from pathlib import Path
from typing import Any

import pytest

from app.core.config import settings
from app.db.database import create_connection, reset_db_initialization_cache
from app.db.repository import init_db
from app.services.job_manager import job_manager


@pytest.fixture
def mock_public_dns(monkeypatch: pytest.MonkeyPatch) -> None:
    """Stubs DNS lookups strictly for external public test domains during offline tests."""
    import socket

    orig_getaddrinfo = socket.getaddrinfo
    allowed_test_hosts = {
        "www.youtube.com",
        "youtube.com",
        "music.youtube.com",
        "soundcloud.com",
        "vimeo.com",
        "example.com",
    }

    def _deterministic_getaddrinfo(
        host: str | bytes | None,
        port: Any,
        family: int = 0,
        type: int = 0,
        proto: int = 0,
        flags: int = 0,
    ) -> list[Any]:
        host_str = (
            host.decode("utf-8", errors="ignore") if isinstance(host, bytes) else str(host or "")
        )
        if host_str.lower() in allowed_test_hosts:
            resolved_port = int(port) if port else 443
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", resolved_port))]
        return orig_getaddrinfo(host, port, family, type, proto, flags)

    monkeypatch.setattr(socket, "getaddrinfo", _deterministic_getaddrinfo)


@pytest.fixture(autouse=True)
def isolate_test_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Generator[None, None, None]:
    """Ensures every test runs in an isolated scratchpad with no production DB/storage mutation."""
    test_db = tmp_path / "test_isolated.db"
    test_temp = tmp_path / "temp"
    test_completed = tmp_path / "completed"
    test_temp.mkdir(parents=True, exist_ok=True)
    test_completed.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(settings, "DB_PATH", test_db)
    monkeypatch.setattr(settings, "TEMP_DIR", test_temp)
    monkeypatch.setattr(settings, "COMPLETED_DIR", test_completed)

    # Isolate rate limiter, circuit breaker, and active disk reservations across test runs
    job_manager.rate_limiter.reset()
    job_manager.circuit_breaker.reset()
    with job_manager._quota_lock:
        job_manager._active_estimated_bytes.clear()

    yield

    job_manager.rate_limiter.reset()
    job_manager.circuit_breaker.reset()
    with job_manager._quota_lock:
        job_manager._active_estimated_bytes.clear()
    reset_db_initialization_cache()
    with job_manager._registry_lock:
        active_contexts = list(job_manager._active_jobs.values())
        job_manager._active_jobs.clear()
    for ctx in active_contexts:
        ctx.cancel_event.set()
    job_manager.ensure_worker_pool()


@pytest.fixture
def temp_db_path(tmp_path: Path) -> Path:
    """Provides an isolated temporary database file path."""
    return tmp_path / "test_auralis.db"


@pytest.fixture
def test_db_conn(temp_db_path: Path) -> Generator[sqlite3.Connection, None, None]:
    """Provides an initialized test database connection with WAL mode and schema."""
    conn = create_connection(temp_db_path)
    init_db(conn)
    yield conn
    conn.close()
