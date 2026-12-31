"""Auralis Database Schema DDL & Repository Functions.

Defines the jobs and tracks tables, creates performance indexes, and provides
core CRUD operations for Phase 1 and subsequent phases.
"""

import sqlite3
import uuid
from datetime import UTC, datetime
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse, urlunparse

from app.core.constants import classify_media_type
from app.core.security import escape_like_pattern

ACTIVE_JOB_STATUSES: tuple[str, ...] = (
    "queued",
    "fetching_metadata",
    "downloading",
    "converting",
    "tagging",
)

TERMINAL_JOB_STATUSES: tuple[str, ...] = (
    "completed",
    "failed",
    "cancelled",
    "expired",
)

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    url TEXT NOT NULL,
    title TEXT,
    format TEXT NOT NULL,
    quality TEXT NOT NULL,
    profile TEXT NOT NULL DEFAULT 'standard',
    is_playlist INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'queued',
    progress INTEGER NOT NULL DEFAULT 0,
    speed REAL NOT NULL DEFAULT 0.0,
    eta INTEGER NOT NULL DEFAULT 0,
    file_path TEXT,
    file_size INTEGER,
    downloaded_bytes INTEGER,
    total_bytes INTEGER,
    error_message TEXT,
    session_id TEXT,
    artist TEXT,
    album TEXT,
    duration_seconds INTEGER,
    media_type TEXT,
    reserved_bytes INTEGER NOT NULL DEFAULT 0,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    completed_at TIMESTAMP,
    expires_at TIMESTAMP
);

CREATE TABLE IF NOT EXISTS tracks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id TEXT NOT NULL,
    track_index INTEGER NOT NULL,
    track_title TEXT NOT NULL,
    duration INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'pending',
    error_message TEXT,
    retry_count INTEGER NOT NULL DEFAULT 0,
    source_track_id TEXT,
    track_url TEXT,
    artist TEXT,
    FOREIGN KEY (job_id) REFERENCES jobs(id) ON DELETE CASCADE,
    UNIQUE(job_id, track_index)
);

CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status);
CREATE INDEX IF NOT EXISTS idx_jobs_created_at ON jobs(created_at);
CREATE INDEX IF NOT EXISTS idx_jobs_expires_at ON jobs(expires_at);
CREATE INDEX IF NOT EXISTS idx_tracks_job_id ON tracks(job_id);
CREATE UNIQUE INDEX IF NOT EXISTS idx_tracks_job_track ON tracks(job_id, track_index);

CREATE TABLE IF NOT EXISTS sessions (
    session_id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    expires_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_sessions_expires_at ON sessions(expires_at);

CREATE TABLE IF NOT EXISTS playlists (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    platform TEXT NOT NULL,
    source_playlist_id TEXT NOT NULL,
    canonical_url TEXT NOT NULL,
    title TEXT,
    uploader TEXT,
    thumbnail_url TEXT,
    last_job_id TEXT,
    archive_path TEXT,
    last_synced_at TEXT,
    last_downloaded_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(session_id, platform, source_playlist_id)
);
CREATE INDEX IF NOT EXISTS idx_playlists_session ON playlists(session_id);
CREATE INDEX IF NOT EXISTS idx_playlists_lookup
    ON playlists(session_id, platform, source_playlist_id);

CREATE TABLE IF NOT EXISTS playlist_tracks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    playlist_id TEXT NOT NULL,
    source_track_id TEXT,
    track_key TEXT NOT NULL,
    track_url TEXT,
    track_index INTEGER,
    title TEXT NOT NULL,
    artist TEXT,
    duration_seconds INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'pending',
    file_path TEXT,
    error_message TEXT,
    last_job_id TEXT,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    downloaded_at TEXT,
    is_present_online INTEGER NOT NULL DEFAULT 1,
    FOREIGN KEY (playlist_id) REFERENCES playlists(id) ON DELETE CASCADE,
    UNIQUE(playlist_id, track_key)
);
CREATE INDEX IF NOT EXISTS idx_playlist_tracks_playlist ON playlist_tracks(playlist_id);
CREATE INDEX IF NOT EXISTS idx_playlist_tracks_status ON playlist_tracks(playlist_id, status);
"""


def init_db(conn: sqlite3.Connection) -> None:
    """Idempotently executes table creation, index setup, and column migrations."""
    conn.executescript(SCHEMA_SQL)

    # Check for missing columns on jobs in existing databases and migrate idempotently
    cursor = conn.execute("PRAGMA table_info(jobs);")
    job_columns = {row[1] for row in cursor.fetchall()}
    if "is_playlist" not in job_columns:
        conn.execute("ALTER TABLE jobs ADD COLUMN is_playlist INTEGER NOT NULL DEFAULT 0;")
    if "profile" not in job_columns:
        conn.execute("ALTER TABLE jobs ADD COLUMN profile TEXT NOT NULL DEFAULT 'standard';")
    if "session_id" not in job_columns:
        conn.execute("ALTER TABLE jobs ADD COLUMN session_id TEXT;")
    if "artist" not in job_columns:
        conn.execute("ALTER TABLE jobs ADD COLUMN artist TEXT;")
    if "album" not in job_columns:
        conn.execute("ALTER TABLE jobs ADD COLUMN album TEXT;")
    if "duration_seconds" not in job_columns:
        conn.execute("ALTER TABLE jobs ADD COLUMN duration_seconds INTEGER;")
    if "media_type" not in job_columns:
        conn.execute("ALTER TABLE jobs ADD COLUMN media_type TEXT;")
        conn.execute(
            """
            UPDATE jobs
            SET media_type = CASE
                WHEN is_playlist = 1 OR LOWER(COALESCE(file_path, '')) LIKE '%.zip' THEN 'archive'
                WHEN LOWER(COALESCE(profile, '')) = 'raw_video'
                  OR LOWER(COALESCE(format, '')) IN ('mp4', 'mkv', 'webm')
                  OR LOWER(COALESCE(file_path, '')) LIKE '%.mp4'
                  OR LOWER(COALESCE(file_path, '')) LIKE '%.mkv'
                  OR LOWER(COALESCE(file_path, '')) LIKE '%.webm' THEN 'video'
                ELSE 'audio'
            END
            WHERE media_type IS NULL;
            """
        )
    if "reserved_bytes" not in job_columns:
        conn.execute(
            "ALTER TABLE jobs ADD COLUMN reserved_bytes INTEGER NOT NULL DEFAULT 0;"
        )
    if "downloaded_bytes" not in job_columns:
        conn.execute("ALTER TABLE jobs ADD COLUMN downloaded_bytes INTEGER;")
    if "total_bytes" not in job_columns:
        conn.execute("ALTER TABLE jobs ADD COLUMN total_bytes INTEGER;")

    # Check for missing columns on tracks in existing databases and migrate idempotently
    track_cursor = conn.execute("PRAGMA table_info(tracks);")
    track_columns = {row[1] for row in track_cursor.fetchall()}
    if "error_message" not in track_columns:
        conn.execute("ALTER TABLE tracks ADD COLUMN error_message TEXT;")
    if "retry_count" not in track_columns:
        conn.execute("ALTER TABLE tracks ADD COLUMN retry_count INTEGER NOT NULL DEFAULT 0;")
    if "source_track_id" not in track_columns:
        conn.execute("ALTER TABLE tracks ADD COLUMN source_track_id TEXT;")
    if "track_url" not in track_columns:
        conn.execute("ALTER TABLE tracks ADD COLUMN track_url TEXT;")
    if "artist" not in track_columns:
        conn.execute("ALTER TABLE tracks ADD COLUMN artist TEXT;")

    # Ensure indexes exist on legacy databases
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_tracks_job_track ON tracks(job_id, track_index);"
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_jobs_session_id ON jobs(session_id);")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_jobs_session_created "
        "ON jobs(session_id, created_at);"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_jobs_session_status_created "
        "ON jobs(session_id, status, created_at);"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_jobs_status_expires ON jobs(status, expires_at);"
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_playlists_session ON playlists(session_id);")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_playlists_lookup "
        "ON playlists(session_id, platform, source_playlist_id);"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_playlist_tracks_playlist ON playlist_tracks(playlist_id);"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_playlist_tracks_status "
        "ON playlist_tracks(playlist_id, status);"
    )

    backfill_playlist_history_from_jobs(conn)


def create_job(
    conn: sqlite3.Connection,
    job_id: str,
    url: str,
    target_format: str,
    quality: str,
    is_playlist: bool = False,
    title: str | None = None,
    expires_at: datetime | None = None,
    profile: str = "standard",
    session_id: str | None = None,
    artist: str | None = None,
    album: str | None = None,
    duration_seconds: int | None = None,
    media_type: str | None = None,
    reserved_bytes: int = 0,
) -> dict[str, Any]:
    """Inserts a new job record with session ownership."""
    now = datetime.now(UTC).isoformat()
    expires_str = expires_at.isoformat() if expires_at else None
    playlist_int = 1 if is_playlist else 0
    resolved_artist = artist.strip() or None if isinstance(artist, str) else artist
    resolved_album = album.strip() or None if isinstance(album, str) else album
    resolved_reserved = (
        max(0, int(reserved_bytes))
        if isinstance(reserved_bytes, int) and not isinstance(reserved_bytes, bool)
        else 0
    )
    resolved_media_type = (
        media_type.strip().lower()
        if isinstance(media_type, str) and media_type.strip()
        else classify_media_type(
            target_format=target_format,
            profile=profile,
            is_playlist=is_playlist,
        )
    )

    query = """
    INSERT INTO jobs (
        id, url, title, format, quality, profile, is_playlist,
        status, progress, session_id, artist, album, duration_seconds,
        media_type, reserved_bytes, created_at, expires_at
    )
    VALUES (?, ?, ?, ?, ?, ?, ?, 'queued', 0, ?, ?, ?, ?, ?, ?, ?, ?)
    """
    conn.execute(
        query,
        (
            job_id,
            url,
            title,
            target_format,
            quality,
            profile,
            playlist_int,
            session_id,
            resolved_artist,
            resolved_album,
            duration_seconds,
            resolved_media_type,
            resolved_reserved,
            now,
            expires_str,
        ),
    )
    return get_job(conn, job_id, session_id=session_id)  # type: ignore[return-value]


def get_job(
    conn: sqlite3.Connection,
    job_id: str,
    session_id: str | None = None,
) -> dict[str, Any] | None:
    """Retrieves a single job by its UUID, optionally verified against owner session_id."""
    if session_id is not None:
        if not isinstance(session_id, str) or not session_id.strip():
            return None
        cursor = conn.execute(
            "SELECT * FROM jobs WHERE id = ? AND session_id = ?",
            (job_id, session_id.strip()),
        )
    else:
        cursor = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,))
    row = cursor.fetchone()
    return dict(row) if row else None


def get_session_record(conn: sqlite3.Connection, session_id: str) -> dict[str, Any] | None:
    """Retrieves a persisted anonymous session record if present."""
    if not isinstance(session_id, str) or not session_id.strip():
        return None
    row = conn.execute(
        "SELECT session_id, created_at, last_seen_at, expires_at "
        "FROM sessions WHERE session_id = ?",
        (session_id.strip(),),
    ).fetchone()
    return dict(row) if row else None


def upsert_session_record(
    conn: sqlite3.Connection,
    session_id: str,
    created_at: datetime,
    last_seen_at: datetime,
    expires_at: datetime,
) -> None:
    """Inserts or refreshes a session's last_seen_at timestamp without extending expiry."""
    conn.execute(
        """
        INSERT INTO sessions (session_id, created_at, last_seen_at, expires_at)
        VALUES (?, ?, ?, ?)
        ON CONFLICT(session_id) DO UPDATE SET
            last_seen_at = excluded.last_seen_at
        """,
        (
            session_id,
            created_at.isoformat(),
            last_seen_at.isoformat(),
            expires_at.isoformat(),
        ),
    )


def delete_session_record(conn: sqlite3.Connection, session_id: str) -> bool:
    """Removes an expired or invalidated session record."""
    cursor = conn.execute("DELETE FROM sessions WHERE session_id = ?", (session_id,))
    return (cursor.rowcount or 0) > 0


def update_job_status(
    conn: sqlite3.Connection,
    job_id: str,
    status: str,
    progress: int | None = None,
    speed: float | None = None,
    eta: int | None = None,
    file_path: str | None = None,
    file_size: int | None = None,
    downloaded_bytes: int | None = None,
    total_bytes: int | None = None,
    error_message: str | None = None,
    artist: str | None = None,
    album: str | None = None,
    duration_seconds: int | None = None,
    media_type: str | None = None,
    title: str | None = None,
) -> bool:
    """Updates job progress and status attributes."""
    fields = ["status = ?"]
    params: list[Any] = [status]

    if progress is not None:
        fields.append("progress = ?")
        params.append(progress)
    if speed is not None:
        fields.append("speed = ?")
        params.append(speed)
    if eta is not None:
        fields.append("eta = ?")
        params.append(eta)
    if file_path is not None:
        fields.append("file_path = ?")
        params.append(file_path)
    if file_size is not None:
        fields.append("file_size = ?")
        params.append(file_size)
    if downloaded_bytes is not None:
        fields.append("downloaded_bytes = ?")
        params.append(downloaded_bytes)
    if total_bytes is not None:
        fields.append("total_bytes = ?")
        params.append(total_bytes)
    if error_message is not None:
        fields.append("error_message = ?")
        params.append(error_message)
    if title is not None:
        fields.append("title = ?")
        params.append(title)
    if artist is not None:
        fields.append("artist = ?")
        params.append(artist)
    if album is not None:
        fields.append("album = ?")
        params.append(album)
    if duration_seconds is not None:
        fields.append("duration_seconds = ?")
        params.append(duration_seconds)
    if media_type is not None:
        fields.append("media_type = ?")
        params.append(media_type.strip().lower() if isinstance(media_type, str) else media_type)

    if status == "completed":
        fields.append("completed_at = ?")
        params.append(datetime.now(UTC).isoformat())
    if status in TERMINAL_JOB_STATUSES:
        fields.append("reserved_bytes = 0")

    params.append(job_id)
    query = f"UPDATE jobs SET {', '.join(fields)} WHERE id = ?"  # noqa: S608
    cursor = conn.execute(query, tuple(params))
    return cursor.rowcount > 0


def add_track_to_job(
    conn: sqlite3.Connection,
    job_id: str,
    track_index: int,
    track_title: str,
    duration: int = 0,
    source_track_id: str | None = None,
    track_url: str | None = None,
    artist: str | None = None,
) -> int:
    """Inserts or updates an individual track entry linked to a playlist job (HIGH-05)."""
    clean_sid = (
        source_track_id.strip()
        if isinstance(source_track_id, str) and source_track_id.strip()
        else None
    )
    clean_url = track_url.strip() if isinstance(track_url, str) and track_url.strip() else None
    clean_artist = artist.strip() if isinstance(artist, str) and artist.strip() else None
    query = """
    INSERT INTO tracks (
        job_id, track_index, track_title, duration, status, error_message,
        source_track_id, track_url, artist
    )
    VALUES (?, ?, ?, ?, 'pending', NULL, ?, ?, ?)
    ON CONFLICT(job_id, track_index) DO UPDATE SET
        track_title = excluded.track_title,
        duration = excluded.duration,
        status = 'pending',
        error_message = NULL,
        source_track_id = COALESCE(excluded.source_track_id, tracks.source_track_id),
        track_url = COALESCE(excluded.track_url, tracks.track_url),
        artist = COALESCE(excluded.artist, tracks.artist)
    """
    cursor = conn.execute(
        query,
        (job_id, track_index, track_title, duration, clean_sid, clean_url, clean_artist),
    )
    return cursor.lastrowid or 0


def get_tracks_for_job(
    conn: sqlite3.Connection,
    job_id: str,
    session_id: str | None = None,
) -> list[dict[str, Any]]:
    """Retrieves all tracks for a job ordered by track_index, optionally scoped by session."""
    if session_id is not None:
        if not isinstance(session_id, str) or not session_id.strip():
            return []
        cursor = conn.execute(
            """
            SELECT t.*
            FROM tracks t
            INNER JOIN jobs j ON j.id = t.job_id
            WHERE t.job_id = ? AND j.session_id = ?
            ORDER BY t.track_index ASC
            """,
            (job_id, session_id.strip()),
        )
    else:
        cursor = conn.execute(
            "SELECT * FROM tracks WHERE job_id = ? ORDER BY track_index ASC", (job_id,)
        )
    return [dict(row) for row in cursor.fetchall()]


def update_track_status(
    conn: sqlite3.Connection,
    job_id: str,
    track_index: int,
    status: str,
    error_message: str | None = None,
    retry_count: int | None = None,
) -> bool:
    """Updates the status, optional error_message, and optional retry_count of a track."""
    fields = ["status = ?"]
    params: list[Any] = [status]
    if error_message is not None:
        fields.append("error_message = ?")
        params.append(error_message)
    if retry_count is not None:
        fields.append("retry_count = ?")
        params.append(max(0, int(retry_count)))
    params.extend([job_id, track_index])
    query = f"UPDATE tracks SET {', '.join(fields)} WHERE job_id = ? AND track_index = ?"  # noqa: S608
    cursor = conn.execute(query, tuple(params))
    return cursor.rowcount > 0


def increment_track_retry_count(
    conn: sqlite3.Connection,
    job_id: str,
    track_index: int,
) -> int:
    """Atomically increments a track's retry_count and returns the new value."""
    conn.execute(
        """
        UPDATE tracks
        SET retry_count = COALESCE(retry_count, 0) + 1
        WHERE job_id = ? AND track_index = ?
        """,
        (job_id, track_index),
    )
    row = conn.execute(
        "SELECT retry_count FROM tracks WHERE job_id = ? AND track_index = ?",
        (job_id, track_index),
    ).fetchone()
    return int(row[0]) if row else 0


def decrement_track_retry_count(
    conn: sqlite3.Connection,
    job_id: str,
    track_index: int,
) -> int:
    """Safely decrements a track's retry_count (floor 0) on cancelled or rolled-back retries."""
    conn.execute(
        """
        UPDATE tracks
        SET retry_count = CASE
            WHEN COALESCE(retry_count, 0) > 0 THEN retry_count - 1
            ELSE 0
        END
        WHERE job_id = ? AND track_index = ?
        """,
        (job_id, track_index),
    )
    row = conn.execute(
        "SELECT retry_count FROM tracks WHERE job_id = ? AND track_index = ?",
        (job_id, track_index),
    ).fetchone()
    return int(row[0]) if row else 0


def get_expired_jobs(
    conn: sqlite3.Connection, before_iso: str | None = None
) -> list[dict[str, Any]]:
    """Retrieves jobs whose expiration timestamp has passed and are in a terminal state."""
    cutoff = before_iso or datetime.now(UTC).isoformat()
    query = """
    SELECT * FROM jobs
    WHERE expires_at IS NOT NULL
      AND expires_at <= ?
      AND status IN ('completed', 'failed', 'cancelled')
    """
    cursor = conn.execute(query, (cutoff,))
    return [dict(row) for row in cursor.fetchall()]


def get_active_job_ids(conn: sqlite3.Connection) -> set[str]:
    """Returns the set of job IDs that are currently queued or actively processing."""
    query = """
    SELECT id FROM jobs
    WHERE status IN ('queued', 'fetching_metadata', 'downloading', 'converting', 'tagging')
    """
    cursor = conn.execute(query)
    return {row[0] for row in cursor.fetchall()}


def get_job_ids_with_unfinished_tracks(conn: sqlite3.Connection) -> set[str]:
    """Returns job IDs that still have child tracks in non-terminal states."""
    cursor = conn.execute(
        """
        SELECT DISTINCT job_id
        FROM tracks
        WHERE status IN ('pending', 'downloading', 'converting', 'tagging')
        """
    )
    return {row[0] for row in cursor.fetchall()}


def fail_unfinished_tracks_for_job(
    conn: sqlite3.Connection,
    job_id: str,
    error_message: str,
) -> int:
    """Marks non-terminal child tracks as failed without altering terminal tracks."""
    cursor = conn.execute(
        """
        UPDATE tracks
        SET status = 'failed',
            error_message = CASE
                WHEN error_message IS NULL OR TRIM(error_message) = '' THEN ?
                ELSE error_message
            END
        WHERE job_id = ?
          AND status IN ('pending', 'downloading', 'converting', 'tagging')
        """,
        (error_message, job_id),
    )
    return cursor.rowcount or 0


def list_active_disk_reservations(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Lists active jobs with non-zero disk byte reservations (M44)."""
    cursor = conn.execute(
        """
        SELECT id, reserved_bytes, file_path
        FROM jobs
        WHERE status IN ('queued', 'fetching_metadata', 'downloading', 'converting', 'tagging')
          AND reserved_bytes > 0
        """
    )
    return [dict(row) for row in cursor.fetchall()]


def mark_job_expired(conn: sqlite3.Connection, job_id: str) -> bool:
    """Marks a job as expired after storage cleanup."""
    query = "UPDATE jobs SET status = 'expired', file_path = NULL WHERE id = ?"
    cursor = conn.execute(query, (job_id,))
    return cursor.rowcount > 0


def list_jobs(conn: sqlite3.Connection, limit: int = 50, offset: int = 0) -> list[dict[str, Any]]:
    """Lists jobs ordered by creation timestamp descending."""
    query = "SELECT * FROM jobs ORDER BY created_at DESC LIMIT ? OFFSET ?"
    cursor = conn.execute(query, (limit, offset))
    return [dict(row) for row in cursor.fetchall()]


def _build_paginated_library_where(
    status: str | None = None,
    profile: str | None = None,
    search_query: str | None = None,
    session_id: str | None = None,
    media_type: str | None = None,
) -> tuple[str, tuple[Any, ...]]:
    """Builds compile-time constant parameterized WHERE predicates for index-friendly queries."""
    status_val = status.strip() if status and status.strip() else None
    profile_val = profile.strip() if profile and profile.strip() else None
    media_type_val = media_type.strip().lower() if media_type and media_type.strip() else None
    cleaned_search = search_query.strip() if search_query and search_query.strip() else ""
    query_pattern = f"%{escape_like_pattern(cleaned_search)}%" if cleaned_search else None

    clauses: list[str] = []
    params: list[Any] = []
    if session_id is not None:
        clean_sid = session_id.strip() if isinstance(session_id, str) else ""
        clauses.append("j.session_id = ?")
        params.append(clean_sid)
    if status_val is not None:
        clauses.append("j.status = ?")
        params.append(status_val)
    if profile_val is not None:
        clauses.append("j.profile = ?")
        params.append(profile_val)
    if media_type_val is not None:
        clauses.append("j.media_type = ?")
        params.append(media_type_val)
    if query_pattern is not None:
        clauses.append(
            "("
            "j.title LIKE ? ESCAPE '\\' "
            "OR j.url LIKE ? ESCAPE '\\' "
            "OR j.id LIKE ? ESCAPE '\\' "
            "OR j.artist LIKE ? ESCAPE '\\' "
            "OR j.album LIKE ? ESCAPE '\\'"
            ")"
        )
        params.extend([query_pattern] * 5)

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    return where_sql, tuple(params)


def _build_paginated_library_query(
    limit: int = 20,
    offset: int = 0,
    status: str | None = None,
    profile: str | None = None,
    search_query: str | None = None,
    session_id: str | None = None,
    media_type: str | None = None,
) -> tuple[str, tuple[Any, ...]]:
    """Builds the index-backed paginated jobs query with correlated track count."""
    where_sql, filter_params = _build_paginated_library_where(
        status=status,
        profile=profile,
        search_query=search_query,
        session_id=session_id,
        media_type=media_type,
    )
    _select_prefix = (
        "SELECT "
        "j.id, j.url, j.title, j.format, j.quality, j.profile, j.is_playlist, "
        "j.status, j.progress, j.speed, j.eta, j.downloaded_bytes, j.total_bytes, "
        "j.file_path, j.file_size, "
        "j.error_message, j.artist, j.album, j.duration_seconds, j.media_type, "
        "j.created_at, j.completed_at, j.expires_at, "
        "(SELECT COUNT(*) FROM tracks t WHERE t.job_id = j.id) AS track_count "
        "FROM jobs j"
    )
    # Clauses inside where_sql are strictly compile-time literal column predicates above.
    data_sql = f"{_select_prefix} {where_sql} ORDER BY j.created_at DESC LIMIT ? OFFSET ?"  # noqa: S608
    return data_sql, (*filter_params, limit, offset)


def list_jobs_paginated(
    conn: sqlite3.Connection,
    limit: int = 20,
    offset: int = 0,
    status: str | None = None,
    profile: str | None = None,
    search_query: str | None = None,
    session_id: str | None = None,
    media_type: str | None = None,
) -> tuple[list[dict[str, Any]], int]:
    """Lists jobs with pagination, status/profile/media_type filtering, search, and session."""
    where_sql, filter_params = _build_paginated_library_where(
        status=status,
        profile=profile,
        search_query=search_query,
        session_id=session_id,
        media_type=media_type,
    )
    # Clauses inside where_sql are strictly compile-time literal column predicates above.
    count_sql = f"SELECT COUNT(*) FROM jobs j {where_sql}"  # noqa: S608
    count_cursor = conn.execute(count_sql, filter_params)
    total_count = int(count_cursor.fetchone()[0])

    data_sql, data_params = _build_paginated_library_query(
        limit=limit,
        offset=offset,
        status=status,
        profile=profile,
        search_query=search_query,
        session_id=session_id,
        media_type=media_type,
    )
    cursor = conn.execute(data_sql, data_params)
    rows = [dict(r) for r in cursor.fetchall()]
    return rows, total_count


def list_terminal_jobs_for_session(
    conn: sqlite3.Connection,
    session_id: str,
    status: str | None = None,
) -> list[dict[str, Any]]:
    """Lists terminal-state jobs belonging to a specific session_id."""
    if not session_id:
        return []
    if status is not None:
        if status not in TERMINAL_JOB_STATUSES:
            return []
        cursor = conn.execute(
            "SELECT * FROM jobs WHERE session_id = ? AND status = ? ORDER BY created_at DESC",
            (session_id, status),
        )
    else:
        cursor = conn.execute(
            """
            SELECT * FROM jobs
            WHERE session_id = ?
              AND status IN ('completed', 'failed', 'cancelled', 'expired')
            ORDER BY created_at DESC
            """,
            (session_id,),
        )
    return [dict(row) for row in cursor.fetchall()]


def count_active_jobs_for_session(conn: sqlite3.Connection, session_id: str) -> int:
    """Counts jobs belonging to session_id currently in an active non-terminal state."""
    if not session_id:
        return 0
    cursor = conn.execute(
        """
        SELECT COUNT(*) FROM jobs
        WHERE session_id = ?
          AND status IN ('queued', 'fetching_metadata', 'downloading', 'converting', 'tagging')
        """,
        (session_id,),
    )
    row = cursor.fetchone()
    return int(row[0]) if row else 0


def count_queued_jobs(conn: sqlite3.Connection) -> int:
    """Counts globally queued jobs waiting for worker execution (M30)."""
    cursor = conn.execute("SELECT COUNT(*) FROM jobs WHERE status = 'queued'")
    row = cursor.fetchone()
    return int(row[0]) if row else 0


def get_queued_job_positions(conn: sqlite3.Connection) -> dict[str, int]:
    """Returns 1-based FIFO queue positions for all currently queued jobs ordered by submission."""
    cursor = conn.execute(
        "SELECT id FROM jobs WHERE status = 'queued' ORDER BY created_at ASC, rowid ASC"
    )
    return {str(row[0]): idx for idx, row in enumerate(cursor.fetchall(), start=1)}


def get_job_queue_position(conn: sqlite3.Connection, job_id: str) -> int | None:
    """Returns the 1-based FIFO queue position of job_id if currently queued, else None."""
    return get_queued_job_positions(conn).get(job_id)


def _is_timestamp_expired(expires_at_raw: Any, now_dt: datetime) -> bool:
    """Returns True when an expires_at timestamp is present and <= now_dt."""
    if expires_at_raw is None:
        return False
    if isinstance(expires_at_raw, datetime):
        parsed = expires_at_raw if expires_at_raw.tzinfo else expires_at_raw.replace(tzinfo=UTC)
        return parsed <= now_dt
    if not isinstance(expires_at_raw, str):
        return False
    cleaned = expires_at_raw.strip()
    if not cleaned:
        return False
    if cleaned.endswith("Z"):
        cleaned = f"{cleaned[:-1]}+00:00"
    try:
        parsed = datetime.fromisoformat(cleaned)
    except ValueError:
        return False
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed <= now_dt


def list_session_storage_jobs(
    conn: sqlite3.Connection,
    session_id: str | None,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """Lists active and unexpired completed jobs for per-session storage accounting (M37)."""
    if not isinstance(session_id, str) or not session_id.strip():
        return []

    now_dt = now if now is not None else datetime.now(UTC)
    if now_dt.tzinfo is None:
        now_dt = now_dt.replace(tzinfo=UTC)

    cursor = conn.execute(
        """
        SELECT id, status, file_path, file_size, expires_at
        FROM jobs
        WHERE session_id = ?
          AND status IN (
              'queued', 'fetching_metadata', 'downloading', 'converting', 'tagging', 'completed'
          )
        ORDER BY created_at DESC
        """,
        (session_id.strip(),),
    )

    results: list[dict[str, Any]] = []
    for row in cursor.fetchall():
        record = dict(row)
        if record.get("status") == "completed" and _is_timestamp_expired(
            record.get("expires_at"), now_dt
        ):
            continue
        results.append(record)
    return results


def get_session_db_storage_bytes(
    conn: sqlite3.Connection,
    session_id: str | None,
    now: datetime | None = None,
) -> int:
    """Sums DB-recorded file_size bytes for active and unexpired completed session jobs (M37)."""
    jobs = list_session_storage_jobs(conn, session_id=session_id, now=now)
    total = 0
    for job in jobs:
        raw_size = job.get("file_size")
        if isinstance(raw_size, int) and not isinstance(raw_size, bool) and raw_size > 0:
            total += raw_size
    return total


def delete_job_record(
    conn: sqlite3.Connection,
    job_id: str,
    session_id: str | None = None,
) -> bool:
    """Atomically deletes a non-active job and its child tracks, optionally scoped by session."""
    if session_id is not None:
        cursor = conn.execute(
            "SELECT status FROM jobs WHERE id = ? AND session_id = ?",
            (job_id, session_id),
        )
    else:
        cursor = conn.execute("SELECT status FROM jobs WHERE id = ?", (job_id,))

    row = cursor.fetchone()
    if not row or row["status"] in ACTIVE_JOB_STATUSES:
        return False

    conn.execute("DELETE FROM tracks WHERE job_id = ?", (job_id,))
    if session_id is not None:
        del_cursor = conn.execute(
            """
            DELETE FROM jobs
            WHERE id = ?
              AND session_id = ?
              AND status NOT IN (
                  'queued', 'fetching_metadata', 'downloading', 'converting', 'tagging'
              )
            """,
            (job_id, session_id),
        )
    else:
        del_cursor = conn.execute(
            """
            DELETE FROM jobs
            WHERE id = ?
              AND status NOT IN (
                  'queued', 'fetching_metadata', 'downloading', 'converting', 'tagging'
              )
            """,
            (job_id,),
        )
    return del_cursor.rowcount > 0


def delete_terminal_jobs_by_ids(
    conn: sqlite3.Connection,
    job_ids: list[str],
    session_id: str,
) -> list[str]:
    """Atomically deletes the given non-active job IDs owned by session_id."""
    if not session_id or not job_ids:
        return []
    deleted_ids: list[str] = []
    for job_id in job_ids:
        if delete_job_record(conn, job_id, session_id=session_id):
            deleted_ids.append(job_id)
    return deleted_ids


_TRANSIENT_QUERY_PARAMS = frozenset({"si", "feature", "pp", "list", "index", "start_radio"})


def detect_playlist_source(
    url: str, raw_id: str | None = None
) -> tuple[str, str, str]:
    """Derives canonical (platform, source_playlist_id, canonical_url) for a playlist URL."""
    cleaned_url = (url or "").strip()
    parsed = urlparse(cleaned_url)
    host = (parsed.hostname or "").lower()
    path = (parsed.path or "").strip()
    qs = parse_qs(parsed.query or "")

    if "youtube.com" in host or "youtu.be" in host:
        list_vals = qs.get("list")
        if list_vals and list_vals[0].strip():
            pid = list_vals[0].strip()
            yt_host = "music.youtube.com" if "music." in host else "www.youtube.com"
            canonical = f"https://{yt_host}/playlist?list={pid}"
            return "youtube", pid, canonical
        if "music.youtube.com" in host and path.lower().startswith("/browse/vl"):
            pid = path.split("/")[-1].strip()
            return "youtube", pid, f"https://music.youtube.com/browse/{pid}"
        fallback_id = (raw_id or "").strip() or path.strip("/") or cleaned_url
        return "youtube", fallback_id, cleaned_url

    if "soundcloud.com" in host:
        norm_path = path.rstrip("/").lower()
        pid = (raw_id or "").strip() or norm_path
        canon = urlunparse((parsed.scheme or "https", host, path.rstrip("/"), "", "", ""))
        return "soundcloud", pid, canon

    if "bandcamp.com" in host:
        norm_path = path.rstrip("/").lower()
        pid = (raw_id or "").strip() or f"{host}{norm_path}"
        canon = urlunparse((parsed.scheme or "https", host, path.rstrip("/"), "", "", ""))
        return "bandcamp", pid, canon

    clean_qs = {
        k: v
        for k, v in qs.items()
        if not k.lower().startswith("utm_") and k.lower() not in _TRANSIENT_QUERY_PARAMS
    }
    canon_query = urlencode(sorted((k, v[0]) for k, v in clean_qs.items() if v))
    canonical_url = urlunparse(
        (parsed.scheme or "https", host, path.rstrip("/"), "", canon_query, "")
    )
    pid = (raw_id or "").strip() or canonical_url or cleaned_url
    return "generic", pid, canonical_url or cleaned_url


def _normalize_track_url(track_url: str) -> str:
    parsed = urlparse(track_url.strip())
    host = (parsed.hostname or "").lower()
    qs = parse_qs(parsed.query or "")
    if ("youtube.com" in host or "youtu.be" in host) and qs.get("v"):
        return f"youtube:v={qs['v'][0].strip()}"
    if "youtu.be" in host and parsed.path.strip("/"):
        return f"youtube:v={parsed.path.strip('/')}"
    clean_qs = {
        k: v
        for k, v in qs.items()
        if not k.lower().startswith("utm_") and k.lower() not in _TRANSIENT_QUERY_PARAMS
    }
    canon_query = urlencode(sorted((k, v[0]) for k, v in clean_qs.items() if v))
    return urlunparse(
        (parsed.scheme or "https", host, parsed.path.rstrip("/"), "", canon_query, "")
    )


def build_stable_track_key(
    platform: str,
    source_track_id: str | None = None,
    track_url: str | None = None,
    title: str = "",
    artist: str | None = None,
    duration_seconds: int = 0,
) -> str:
    """Builds a deterministic matching key preferring ID, then URL, then metadata."""
    clean_id = source_track_id.strip() if isinstance(source_track_id, str) else ""
    if clean_id:
        return f"id:{platform}:{clean_id}"
    clean_url = track_url.strip() if isinstance(track_url, str) else ""
    if clean_url:
        return f"url:{_normalize_track_url(clean_url)}"
    norm_title = " ".join((title or "").strip().lower().split())
    norm_artist = " ".join((artist or "").strip().lower().split())
    dur = max(0, int(duration_seconds or 0))
    return f"meta:{norm_title}|{norm_artist}|{dur}"


def get_playlist_history_by_source(
    conn: sqlite3.Connection,
    session_id: str,
    platform: str,
    source_playlist_id: str,
) -> dict[str, Any] | None:
    """Fetches a persistent playlist record by (session_id, platform, source_playlist_id)."""
    if not isinstance(session_id, str) or not session_id.strip():
        return None
    row = conn.execute(
        """
        SELECT * FROM playlists
        WHERE session_id = ? AND platform = ? AND source_playlist_id = ?
        """,
        (session_id.strip(), platform, source_playlist_id),
    ).fetchone()
    return dict(row) if row else None


def get_playlist_history_by_id(
    conn: sqlite3.Connection,
    playlist_id: str,
    session_id: str | None = None,
) -> dict[str, Any] | None:
    """Fetches a persistent playlist record by ID, optionally scoped by session_id."""
    if session_id is not None:
        if not isinstance(session_id, str) or not session_id.strip():
            return None
        row = conn.execute(
            "SELECT * FROM playlists WHERE id = ? AND session_id = ?",
            (playlist_id, session_id.strip()),
        ).fetchone()
    else:
        row = conn.execute("SELECT * FROM playlists WHERE id = ?", (playlist_id,)).fetchone()
    return dict(row) if row else None


def list_playlist_history(
    conn: sqlite3.Connection,
    session_id: str,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[dict[str, Any]], int]:
    """Lists persistent playlists for a session along with track status aggregates."""
    if not isinstance(session_id, str) or not session_id.strip():
        return [], 0
    clean_sid = session_id.strip()
    total = int(
        conn.execute(
            "SELECT COUNT(*) FROM playlists WHERE session_id = ?", (clean_sid,)
        ).fetchone()[0]
    )
    rows = conn.execute(
        """
        SELECT
            p.*,
            COUNT(pt.id) AS total_known_tracks,
            SUM(CASE WHEN pt.status = 'completed' THEN 1 ELSE 0 END) AS downloaded_count,
            SUM(CASE WHEN pt.status = 'failed' THEN 1 ELSE 0 END) AS failed_count,
            SUM(CASE WHEN pt.is_present_online = 1 THEN 1 ELSE 0 END) AS online_count
        FROM playlists p
        LEFT JOIN playlist_tracks pt ON pt.playlist_id = p.id
        WHERE p.session_id = ?
        GROUP BY p.id
        ORDER BY p.updated_at DESC, p.rowid DESC
        LIMIT ? OFFSET ?
        """,
        (clean_sid, limit, offset),
    ).fetchall()
    return [dict(r) for r in rows], total


def get_playlist_track_history(
    conn: sqlite3.Connection,
    playlist_id: str,
    session_id: str | None = None,
) -> list[dict[str, Any]]:
    """Returns persistent track history for a playlist ordered by track_index/id."""
    if session_id is not None:
        if not isinstance(session_id, str) or not session_id.strip():
            return []
        rows = conn.execute(
            """
            SELECT pt.*
            FROM playlist_tracks pt
            INNER JOIN playlists p ON p.id = pt.playlist_id
            WHERE pt.playlist_id = ? AND p.session_id = ?
            ORDER BY COALESCE(pt.track_index, 999999) ASC, pt.id ASC
            """,
            (playlist_id, session_id.strip()),
        ).fetchall()
    else:
        rows = conn.execute(
            """
            SELECT * FROM playlist_tracks
            WHERE playlist_id = ?
            ORDER BY COALESCE(track_index, 999999) ASC, id ASC
            """,
            (playlist_id,),
        ).fetchall()
    return [dict(r) for r in rows]


def upsert_playlist_history(
    conn: sqlite3.Connection,
    *,
    session_id: str,
    platform: str,
    source_playlist_id: str,
    canonical_url: str,
    title: str | None = None,
    uploader: str | None = None,
    thumbnail_url: str | None = None,
    last_job_id: str | None = None,
    archive_path: str | None = None,
    synced_at: str | None = None,
    downloaded_at: str | None = None,
) -> dict[str, Any]:
    """Creates or updates a persistent playlist history row."""
    now_iso = datetime.now(UTC).isoformat()
    existing = get_playlist_history_by_source(conn, session_id, platform, source_playlist_id)
    if existing:
        playlist_id = str(existing["id"])
        conn.execute(
            """
            UPDATE playlists
            SET canonical_url = COALESCE(NULLIF(?, ''), canonical_url),
                title = COALESCE(NULLIF(?, ''), title),
                uploader = COALESCE(NULLIF(?, ''), uploader),
                thumbnail_url = COALESCE(NULLIF(?, ''), thumbnail_url),
                last_job_id = COALESCE(?, last_job_id),
                archive_path = COALESCE(?, archive_path),
                last_synced_at = COALESCE(?, last_synced_at),
                last_downloaded_at = COALESCE(?, last_downloaded_at),
                updated_at = ?
            WHERE id = ?
            """,
            (
                canonical_url,
                title or "",
                uploader or "",
                thumbnail_url or "",
                last_job_id,
                archive_path,
                synced_at,
                downloaded_at,
                now_iso,
                playlist_id,
            ),
        )
    else:
        playlist_id = str(uuid.uuid4())
        conn.execute(
            """
            INSERT INTO playlists (
                id, session_id, platform, source_playlist_id, canonical_url,
                title, uploader, thumbnail_url, last_job_id, archive_path,
                last_synced_at, last_downloaded_at, created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                playlist_id,
                session_id.strip(),
                platform,
                source_playlist_id,
                canonical_url,
                title,
                uploader,
                thumbnail_url,
                last_job_id,
                archive_path,
                synced_at or now_iso,
                downloaded_at,
                now_iso,
                now_iso,
            ),
        )
    return get_playlist_history_by_id(conn, playlist_id)  # type: ignore[return-value]


def upsert_playlist_track_history(
    conn: sqlite3.Connection,
    *,
    playlist_id: str,
    source_track_id: str | None,
    track_key: str,
    track_url: str | None,
    track_index: int | None,
    title: str,
    artist: str | None,
    duration_seconds: int,
    status: str,
    file_path: str | None = None,
    error_message: str | None = None,
    last_job_id: str | None = None,
    seen_at: str | None = None,
    downloaded_at: str | None = None,
    is_present_online: bool = True,
) -> None:
    """Upserts a track into persistent playlist history without losing completed downloads."""
    now_iso = seen_at or datetime.now(UTC).isoformat()
    clean_sid = (
        source_track_id.strip()
        if isinstance(source_track_id, str) and source_track_id.strip()
        else None
    )
    clean_url = track_url.strip() if isinstance(track_url, str) and track_url.strip() else None
    clean_artist = artist.strip() if isinstance(artist, str) and artist.strip() else None
    present_flag = 1 if is_present_online else 0

    existing = conn.execute(
        "SELECT * FROM playlist_tracks WHERE playlist_id = ? AND track_key = ?",
        (playlist_id, track_key),
    ).fetchone()

    if existing:
        existing_status = existing["status"]
        # Never overwrite an already-completed track back to pending/failed
        final_status = (
            "completed"
            if (existing_status == "completed" and status != "completed")
            else status
        )
        final_error = (
            "" if final_status == "completed" else (error_message or existing["error_message"])
        )
        final_downloaded_at = (
            downloaded_at or existing["downloaded_at"]
            if final_status == "completed"
            else existing["downloaded_at"]
        )
        conn.execute(
            """
            UPDATE playlist_tracks
            SET source_track_id = COALESCE(?, source_track_id),
                track_url = COALESCE(?, track_url),
                track_index = COALESCE(?, track_index),
                title = COALESCE(NULLIF(?, ''), title),
                artist = COALESCE(?, artist),
                duration_seconds = CASE WHEN ? > 0 THEN ? ELSE duration_seconds END,
                status = ?,
                file_path = COALESCE(?, file_path),
                error_message = ?,
                last_job_id = COALESCE(?, last_job_id),
                last_seen_at = ?,
                downloaded_at = ?,
                is_present_online = ?
            WHERE id = ?
            """,
            (
                clean_sid,
                clean_url,
                track_index,
                title,
                clean_artist,
                duration_seconds,
                duration_seconds,
                final_status,
                file_path,
                final_error,
                last_job_id,
                now_iso,
                final_downloaded_at,
                present_flag,
                existing["id"],
            ),
        )
    else:
        conn.execute(
            """
            INSERT INTO playlist_tracks (
                playlist_id, source_track_id, track_key, track_url, track_index,
                title, artist, duration_seconds, status, file_path, error_message,
                last_job_id, first_seen_at, last_seen_at, downloaded_at, is_present_online
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                playlist_id,
                clean_sid,
                track_key,
                clean_url,
                track_index,
                title or f"Track {track_index or 1}",
                clean_artist,
                max(0, int(duration_seconds or 0)),
                status,
                file_path,
                error_message,
                last_job_id,
                now_iso,
                now_iso,
                downloaded_at if status == "completed" else None,
                present_flag,
            ),
        )


def backfill_playlist_history_from_jobs(conn: sqlite3.Connection) -> int:
    """Safely migrates legacy completed playlist jobs into persistent playlists/playlist_tracks."""
    rows = conn.execute(
        """
        SELECT * FROM jobs
        WHERE is_playlist = 1
          AND status = 'completed'
          AND session_id IS NOT NULL
          AND TRIM(session_id) != ''
        ORDER BY created_at ASC
        """
    ).fetchall()
    migrated = 0
    for job in rows:
        sid = str(job["session_id"]).strip()
        platform, source_pid, canonical_url = detect_playlist_source(str(job["url"]))
        existing = get_playlist_history_by_source(conn, sid, platform, source_pid)
        if existing is not None:
            continue
        pl = upsert_playlist_history(
            conn,
            session_id=sid,
            platform=platform,
            source_playlist_id=source_pid,
            canonical_url=canonical_url,
            title=job["title"],
            uploader=job["artist"],
            last_job_id=str(job["id"]),
            archive_path=job["file_path"],
            synced_at=job["completed_at"] or job["created_at"],
            downloaded_at=job["completed_at"] or job["created_at"],
        )
        track_rows = get_tracks_for_job(conn, str(job["id"]))
        for t in track_rows:
            t_key = build_stable_track_key(
                platform,
                source_track_id=t.get("source_track_id"),
                track_url=t.get("track_url"),
                title=str(t.get("track_title") or ""),
                artist=t.get("artist") or job["artist"],
                duration_seconds=int(t.get("duration") or 0),
            )
            t_status = "completed" if t["status"] == "completed" else "failed"
            upsert_playlist_track_history(
                conn,
                playlist_id=pl["id"],
                source_track_id=t.get("source_track_id"),
                track_key=t_key,
                track_url=t.get("track_url"),
                track_index=int(t["track_index"]),
                title=str(t["track_title"]),
                artist=t.get("artist") or job["artist"],
                duration_seconds=int(t.get("duration") or 0),
                status=t_status,
                file_path=job["file_path"] if t_status == "completed" else None,
                error_message=t.get("error_message"),
                last_job_id=str(job["id"]),
                seen_at=job["completed_at"] or job["created_at"],
                downloaded_at=(job["completed_at"] or job["created_at"])
                if t_status == "completed"
                else None,
            )
        migrated += 1
    return migrated


def mark_playlist_sync_presence(
    conn: sqlite3.Connection,
    playlist_id: str,
    present_track_keys: set[str],
    synced_at: str,
) -> None:
    """Updates online presence flags and sync timestamp without deleting local track history."""
    rows = conn.execute(
        "SELECT id, track_key FROM playlist_tracks WHERE playlist_id = ?",
        (playlist_id,),
    ).fetchall()
    for row in rows:
        flag = 1 if row["track_key"] in present_track_keys else 0
        if flag:
            conn.execute(
                "UPDATE playlist_tracks SET is_present_online = 1, last_seen_at = ? WHERE id = ?",
                (synced_at, row["id"]),
            )
        else:
            conn.execute(
                "UPDATE playlist_tracks SET is_present_online = 0 WHERE id = ?",
                (row["id"],),
            )
    conn.execute(
        "UPDATE playlists SET last_synced_at = ?, updated_at = ? WHERE id = ?",
        (synced_at, synced_at, playlist_id),
    )
