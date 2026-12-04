"""Auralis Configuration Settings.

Provides environment variable overrides, strict path typing, and configurable
concurrency defaults.
"""

import os
from pathlib import Path

try:
    from pydantic import field_validator
    from pydantic_settings import BaseSettings, SettingsConfigDict

    class Settings(BaseSettings):
        """Application settings with environment variable auto-binding."""

        model_config = SettingsConfigDict(
            env_file=".env",
            env_file_encoding="utf-8",
            extra="ignore",
        )

        # Core Application
        APP_ENV: str = "development"
        DEBUG: bool = False
        HOST: str = "0.0.0.0"
        PORT: int = 8000

        # Concurrency & Worker Limits (Conservative default: 4 workers)
        MAX_CONCURRENT_WORKERS: int = 4

        # Storage & Lifecycles
        TEMP_DIR: Path = Path("data/temp")
        COMPLETED_DIR: Path = Path("data/completed")
        JOB_TTL_MINUTES: int = 60
        DISK_FREE_THRESHOLD_MB: int = 2048
        JANITOR_SWEEP_INTERVAL_SECONDS: int = 300
        SOCKET_TIMEOUT: int = 20
        RETRY_BACKOFF_BASE_SECONDS: float = 1.0

        # Security & Abuse Mitigation
        MAX_PLAYLIST_ITEMS: int = 100
        RATE_LIMIT_PER_MINUTE: int = 10
        METADATA_RATE_LIMIT_PER_MINUTE: int = 30
        DOWNLOAD_RATE_LIMIT_PER_MINUTE: int = 60
        MAX_UPLOAD_BYTES: int = 512 * 1024 * 1024
        MAX_ARCHIVE_BYTES: int = 2 * 1024 * 1024 * 1024
        MAX_ARCHIVE_ENTRIES: int = 100
        MAX_DURATION_SECONDS: int = 7200
        MAX_FILESIZE_BYTES: int = 2 * 1024 * 1024 * 1024
        MAX_QUEUED_JOBS: int = 50
        MAX_ACTIVE_JOBS_PER_SESSION: int = 5
        MAX_SSE_PER_SESSION: int = 8
        SSE_QUEUE_MAXSIZE: int = 100
        MAX_SESSION_STORAGE_BYTES: int = 5 * 1024 * 1024 * 1024
        CIRCUIT_BREAKER_THRESHOLD: int = 5
        CIRCUIT_BREAKER_COOLDOWN_SECONDS: int = 60

        # CORS Policy (Restrictive, explicit origin whitelist)
        CORS_ORIGINS: list[str] = [
            "http://localhost:8000",
            "http://127.0.0.1:8000",
            "http://localhost:3000",
        ]
        CORS_ALLOW_CREDENTIALS: bool = False

        @field_validator("CORS_ORIGINS", mode="before")
        @classmethod
        def parse_cors_origins(cls, v: object) -> list[str]:
            """Parse comma-separated string or list into list of origins."""
            if isinstance(v, str):
                return [orig.strip() for orig in v.split(",") if orig.strip()]
            if isinstance(v, list | tuple):
                return [str(orig).strip() for orig in v if str(orig).strip()]
            return []

        # Reverse Proxy & Client IP Trust (SEC-03)
        TRUSTED_PROXIES: list[str] = []

        @field_validator("TRUSTED_PROXIES", mode="before")
        @classmethod
        def parse_trusted_proxies(cls, v: object) -> list[str]:
            """Parse comma-separated string or list into list of trusted proxy IPs/CIDRs."""
            if not v:
                return []
            if isinstance(v, str):
                raw_list = [ip.strip() for ip in v.split(",") if ip.strip()]
            elif isinstance(v, list | tuple | set):
                raw_list = [str(ip).strip() for ip in v if str(ip).strip()]
            else:
                return []

            import ipaddress

            for item in raw_list:
                clean_item = item.strip("[]")
                try:
                    ipaddress.ip_network(clean_item, strict=False)
                except ValueError as err:
                    raise ValueError(
                        f"Invalid IP address or CIDR range in TRUSTED_PROXIES: '{item}'"
                    ) from err
            return raw_list

        # Database
        DB_PATH: Path = Path("data/auralis.db")

        # Optional explicit FFmpeg executable override
        FFMPEG_PATH: str | None = None

        # Optional Outbound yt-dlp Network & Authentication Configuration (INF-01)
        YTDLP_PROXY: str | None = None
        YTDLP_COOKIES_PATH: Path | None = None

        @field_validator("YTDLP_COOKIES_PATH", mode="before")
        @classmethod
        def parse_cookies_path(cls, v: object) -> Path | None:
            if not v:
                return None
            return Path(str(v).strip())

        # Public Web, SEO, & Security Headers
        CANONICAL_BASE_URL: str = "https://sonora.app"
        ENABLE_SECURITY_HEADERS: bool = True
        HSTS_MAX_AGE_SECONDS: int = 31536000

        # Anonymous Session Management (SEC-01)
        SESSION_COOKIE_NAME: str = "sonora_session_id"
        SESSION_COOKIE_MAX_AGE_SECONDS: int = 30 * 24 * 3600  # 30 days
        SESSION_COOKIE_SAME_SITE: str = "lax"
        SESSION_COOKIE_SECURE: bool | None = None  # None = auto-detect based on APP_ENV

        def ensure_directories(self) -> None:
            """Ensures all necessary local storage directories exist."""
            self.TEMP_DIR.mkdir(parents=True, exist_ok=True)
            self.COMPLETED_DIR.mkdir(parents=True, exist_ok=True)
            self.DB_PATH.parent.mkdir(parents=True, exist_ok=True)

except ImportError:
    # Standard library fallback if pydantic_settings is not yet installed
    class Settings:  # type: ignore[no-redef]
        """Fallback settings implementation using os.environ."""

        def __init__(self) -> None:
            self.APP_ENV: str = os.getenv("APP_ENV", "development")
            self.DEBUG: bool = os.getenv("DEBUG", "false").lower() in ("true", "1")
            self.HOST: str = os.getenv("HOST", "0.0.0.0")
            self.PORT: int = int(os.getenv("PORT", "8000"))

            self.MAX_CONCURRENT_WORKERS: int = int(os.getenv("MAX_CONCURRENT_WORKERS", "4"))

            self.TEMP_DIR: Path = Path(os.getenv("TEMP_DIR", "data/temp"))
            self.COMPLETED_DIR: Path = Path(os.getenv("COMPLETED_DIR", "data/completed"))
            self.JOB_TTL_MINUTES: int = int(os.getenv("JOB_TTL_MINUTES", "60"))
            self.DISK_FREE_THRESHOLD_MB: int = int(os.getenv("DISK_FREE_THRESHOLD_MB", "2048"))
            self.JANITOR_SWEEP_INTERVAL_SECONDS: int = int(
                os.getenv("JANITOR_SWEEP_INTERVAL_SECONDS", "300")
            )
            self.SOCKET_TIMEOUT: int = int(os.getenv("SOCKET_TIMEOUT", "20"))

            self.MAX_PLAYLIST_ITEMS: int = int(os.getenv("MAX_PLAYLIST_ITEMS", "100"))
            self.RATE_LIMIT_PER_MINUTE: int = int(os.getenv("RATE_LIMIT_PER_MINUTE", "10"))
            self.METADATA_RATE_LIMIT_PER_MINUTE: int = int(
                os.getenv("METADATA_RATE_LIMIT_PER_MINUTE", "30")
            )
            self.DOWNLOAD_RATE_LIMIT_PER_MINUTE: int = int(
                os.getenv("DOWNLOAD_RATE_LIMIT_PER_MINUTE", "60")
            )
            self.MAX_UPLOAD_BYTES: int = int(
                os.getenv("MAX_UPLOAD_BYTES", str(512 * 1024 * 1024))
            )
            self.MAX_ARCHIVE_BYTES: int = int(
                os.getenv("MAX_ARCHIVE_BYTES", str(2 * 1024 * 1024 * 1024))
            )
            self.MAX_ARCHIVE_ENTRIES: int = int(os.getenv("MAX_ARCHIVE_ENTRIES", "100"))
            self.MAX_DURATION_SECONDS: int = int(os.getenv("MAX_DURATION_SECONDS", "7200"))
            self.MAX_FILESIZE_BYTES: int = int(
                os.getenv("MAX_FILESIZE_BYTES", str(2 * 1024 * 1024 * 1024))
            )
            self.MAX_QUEUED_JOBS: int = int(os.getenv("MAX_QUEUED_JOBS", "50"))
            self.MAX_ACTIVE_JOBS_PER_SESSION: int = int(
                os.getenv("MAX_ACTIVE_JOBS_PER_SESSION", "5")
            )
            self.MAX_SSE_PER_SESSION: int = int(os.getenv("MAX_SSE_PER_SESSION", "8"))
            self.SSE_QUEUE_MAXSIZE: int = int(os.getenv("SSE_QUEUE_MAXSIZE", "100"))
            self.MAX_SESSION_STORAGE_BYTES: int = int(
                os.getenv("MAX_SESSION_STORAGE_BYTES", str(5 * 1024 * 1024 * 1024))
            )
            self.CIRCUIT_BREAKER_THRESHOLD: int = int(
                os.getenv("CIRCUIT_BREAKER_THRESHOLD", "5")
            )
            self.CIRCUIT_BREAKER_COOLDOWN_SECONDS: int = int(
                os.getenv("CIRCUIT_BREAKER_COOLDOWN_SECONDS", "60")
            )

            raw_cors = os.getenv(
                "CORS_ORIGINS",
                "http://localhost:8000,http://127.0.0.1:8000,http://localhost:3000",
            )
            self.CORS_ORIGINS: list[str] = [
                orig.strip() for orig in raw_cors.split(",") if orig.strip()
            ]
            self.CORS_ALLOW_CREDENTIALS: bool = (
                os.getenv("CORS_ALLOW_CREDENTIALS", "false").lower() in ("true", "1")
            )

            self.DB_PATH: Path = Path(os.getenv("DB_PATH", "data/auralis.db"))
            self.FFMPEG_PATH: str | None = os.getenv("FFMPEG_PATH")

            self.YTDLP_PROXY: str | None = os.getenv("YTDLP_PROXY")
            raw_cookies = os.getenv("YTDLP_COOKIES_PATH")
            self.YTDLP_COOKIES_PATH: Path | None = (
                Path(raw_cookies.strip()) if raw_cookies else None
            )

            self.CANONICAL_BASE_URL: str = os.getenv("CANONICAL_BASE_URL", "https://sonora.app")
            self.ENABLE_SECURITY_HEADERS: bool = (
                os.getenv("ENABLE_SECURITY_HEADERS", "true").lower() in ("true", "1")
            )
            self.HSTS_MAX_AGE_SECONDS: int = int(os.getenv("HSTS_MAX_AGE_SECONDS", "31536000"))

            self.SESSION_COOKIE_NAME: str = os.getenv(
                "SESSION_COOKIE_NAME", "sonora_session_id"
            )
            self.SESSION_COOKIE_MAX_AGE_SECONDS: int = int(
                os.getenv("SESSION_COOKIE_MAX_AGE_SECONDS", str(30 * 24 * 3600))
            )
            self.SESSION_COOKIE_SAME_SITE: str = os.getenv("SESSION_COOKIE_SAME_SITE", "lax")
            raw_secure = os.getenv("SESSION_COOKIE_SECURE")
            self.SESSION_COOKIE_SECURE: bool | None = (
                (raw_secure.lower() in ("true", "1")) if raw_secure is not None else None
            )

            raw_proxies = os.getenv("TRUSTED_PROXIES", "")
            if raw_proxies:
                self.TRUSTED_PROXIES: list[str] = [
                    ip.strip() for ip in raw_proxies.split(",") if ip.strip()
                ]
            else:
                self.TRUSTED_PROXIES = []

        def ensure_directories(self) -> None:
            """Ensures all necessary local storage directories exist."""
            self.TEMP_DIR.mkdir(parents=True, exist_ok=True)
            self.COMPLETED_DIR.mkdir(parents=True, exist_ok=True)
            self.DB_PATH.parent.mkdir(parents=True, exist_ok=True)


settings = Settings()
