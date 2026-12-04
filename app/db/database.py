"""Auralis SQLite Database Connection & WAL Configuration.

Configures high-concurrency Write-Ahead-Logging (WAL), foreign key constraints,
and thread-safe connection handling.
"""

import logging
import secrets
import sqlite3
import threading
import time
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

from app.core.config import settings
from app.db import repository

logger = logging.getLogger(__name__)

# Thread-safe registry of database paths whose schemas have been initialized
_INITIALIZED_DATABASES: set[str] = set()
_init_lock = threading.RLock()


def create_connection(db_path: Path | str | None = None) -> sqlite3.Connection:
    """Creates a configured SQLite connection with WAL mode and foreign keys enabled.

    Auto-initializes table schema and indexes on clean database targets strictly once
    per database path.
    """
    target_path = Path(db_path or settings.DB_PATH)
    target_path.parent.mkdir(parents=True, exist_ok=True)

    conn = sqlite3.connect(
        str(target_path),
        timeout=10.0,
        check_same_thread=False,
        isolation_level=None,  # Autocommit mode; explicit transactions managed in context
    )

    conn.row_factory = sqlite3.Row

    # Performance & Concurrency PRAGMAs
    conn.execute("PRAGMA journal_mode = WAL;")
    conn.execute("PRAGMA synchronous = NORMAL;")
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA busy_timeout = 5000;")

    # Idempotently ensure database schema exists strictly on first access
    canonical_path = str(target_path.resolve())
    if canonical_path not in _INITIALIZED_DATABASES:
        with _init_lock:
            if canonical_path not in _INITIALIZED_DATABASES:
                repository.init_db(conn)
                _INITIALIZED_DATABASES.add(canonical_path)

    return conn


def ensure_db_initialized(db_path: Path | str | None = None) -> None:
    """Explicitly initializes the database schema upfront during application boot."""
    target_path = Path(db_path or settings.DB_PATH)
    target_path.parent.mkdir(parents=True, exist_ok=True)
    canonical_path = str(target_path.resolve())
    with _init_lock:
        if canonical_path not in _INITIALIZED_DATABASES:
            conn = create_connection(target_path)
            conn.close()


def reset_db_initialization_cache() -> None:
    """Clears the initialized database tracking cache (used for test isolation)."""
    with _init_lock:
        _INITIALIZED_DATABASES.clear()


def is_sqlite_busy_error(exc: BaseException) -> bool:
    """Checks if an exception indicates transient SQLite lock contention."""
    if isinstance(exc, sqlite3.OperationalError | sqlite3.DatabaseError):
        err_msg = str(exc).lower()
        if (
            "database is locked" in err_msg
            or "database table is locked" in err_msg
            or "busy" in err_msg
        ):
            if "disk is full" not in err_msg and "space" not in err_msg:
                return True
        code = getattr(exc, "sqlite_errorcode", None)
        name = getattr(exc, "sqlite_errorname", "")
        if code == 5 or name == "SQLITE_BUSY":
            return True
    return False


@contextmanager
def get_db_read(
    db_path: Path | str | None = None,
) -> Generator[sqlite3.Connection, None, None]:
    """Context manager for read-only database operations under autocommit mode.

    Does not acquire write locks or write reservations, allowing non-blocking concurrent reads.
    """
    conn = create_connection(db_path)
    try:
        yield conn
    finally:
        conn.close()


@contextmanager
def get_db_write(
    db_path: Path | str | None = None,
    max_retries: int = 5,
) -> Generator[sqlite3.Connection, None, None]:
    """Context manager for mutation/write operations acquiring write reservations.

    Executes 'BEGIN IMMEDIATE;' with bounded exponential backoff retries for transient
    SQLITE_BUSY contention, preventing lock upgrade deadlocks.
    """
    conn: sqlite3.Connection | None = None
    for attempt in range(1, max_retries + 1):
        try:
            conn = create_connection(db_path)
            conn.execute("BEGIN IMMEDIATE;")
            break
        except Exception as exc:
            if conn:
                try:
                    conn.close()
                except sqlite3.Error as close_err:
                    logger.debug("Ignoring SQLite close error after BEGIN failure: %s", close_err)
                conn = None

            if is_sqlite_busy_error(exc) and attempt < max_retries:
                jitter = 0.005 + (secrets.randbelow(150) / 10000.0)
                backoff = 0.02 * (2 ** (attempt - 1)) + jitter
                time.sleep(backoff)
                continue
            raise

    if conn is None:
        raise sqlite3.OperationalError("database is locked: failed to acquire write transaction")

    try:
        yield conn
        if conn.in_transaction:
            conn.execute("COMMIT;")
    except Exception:
        if conn.in_transaction:
            try:
                conn.execute("ROLLBACK;")
            except sqlite3.Error as rollback_err:
                logger.debug("Ignoring SQLite rollback error: %s", rollback_err)
        raise
    finally:
        conn.close()


# Backward compatibility alias: default get_db context manager executes write transactions
get_db = get_db_write


def get_journal_mode(conn: sqlite3.Connection) -> str:
    """Queries and returns the active SQLite journal mode."""
    cursor = conn.execute("PRAGMA journal_mode;")
    row = cursor.fetchone()
    return str(row[0]).lower() if row else "unknown"
