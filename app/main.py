"""SONORA FastAPI Main Application Entrypoint.

Provides the FastAPI ASGI web application serving the modern SONORA single-page app,
mounting REST & SSE API routers, and managing background worker and janitor lifecycles.
"""

import logging
import os
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from app.api.v1.endpoints import get_job_manager
from app.api.v1.endpoints import router as api_v1_router
from app.core.config import settings
from app.core.logging import (
    generate_request_id,
    get_request_id,
    is_valid_request_id,
    reset_request_id,
    set_request_id,
    setup_logging,
)
from app.core.security import is_trusted_proxy, normalize_client_ip
from app.core.session import get_or_create_session_id, set_session_cookie
from app.db.database import ensure_db_initialized
from app.engine.janitor import JanitorDaemon

# Initialize structured logging
setup_logging()
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    """Manages application startup and shutdown lifecycles."""
    logger.info("Initializing SONORA application background services...")

    # Ensure storage directories exist and are writable by runtime user (OPS-01)
    try:
        settings.TEMP_DIR.mkdir(parents=True, exist_ok=True)
        settings.COMPLETED_DIR.mkdir(parents=True, exist_ok=True)
        # Test write access to prevent silent permission crashes
        test_file = settings.TEMP_DIR / ".write_probe"
        test_file.touch()
        test_file.unlink()
    except PermissionError as pe:
        logger.critical(
            "Permission denied while initializing storage directories under '%s'. "
            "Ensure the runtime user (UID 1000) has write access to the mounted volume: %s",
            settings.TEMP_DIR.parent,
            pe,
        )
        raise

    # Initialize database schema upfront before any background worker or request
    ensure_db_initialized(settings.DB_PATH)

    # Initialize JobManager singleton and ensure worker pool is active across restarts
    manager = get_job_manager()
    manager.ensure_worker_pool()
    manager.reconcile_startup_jobs()

    # Start Janitor cleanup background daemon thread
    janitor = JanitorDaemon(interval_seconds=settings.JANITOR_SWEEP_INTERVAL_SECONDS)
    janitor.start()
    app.state.janitor = janitor

    yield

    logger.info("Shutting down SONORA application background services...")
    # Stop background download workers and cancel pending futures
    get_job_manager().shutdown(wait=True)
    # Stop janitor daemon and wait for active cleanup sweep to finish
    janitor.stop()
    janitor.join(timeout=5.0)


app = FastAPI(
    title="SONORA — Modern Music Downloader",
    description="Production-grade, fast, clean, and free music downloading utility.",
    version="3.0.0",
    lifespan=lifespan,
)

# Configure CORS Middleware with explicit configurable origins
cors_origins = (
    settings.CORS_ORIGINS
    if isinstance(settings.CORS_ORIGINS, list)
    else [s.strip() for s in str(settings.CORS_ORIGINS).split(",") if s.strip()]
)
# Per W3C spec: wildcard origin cannot be combined with credentials
safe_credentials = (
    False if "*" in cors_origins else getattr(settings, "CORS_ALLOW_CREDENTIALS", False)
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins,
    allow_credentials=safe_credentials,
    allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
    allow_headers=["*"],
)


@app.middleware("http")
async def correlation_id_middleware(request: Request, call_next: object) -> Response:
    """Extracts/generates correlation ID, binds to context, and sets response header (LOG-01)."""
    raw_header = request.headers.get("x-request-id")
    if raw_header and is_valid_request_id(raw_header):
        request_id = raw_header.strip()
    else:
        request_id = generate_request_id()

    request.state.request_id = request_id
    token = set_request_id(request_id)

    try:
        response: Response = await call_next(request)  # type: ignore[misc]
        response.headers["X-Request-ID"] = request_id
        return response
    finally:
        reset_request_id(token)


CONTENT_SECURITY_POLICY = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
    "font-src 'self' https://fonts.gstatic.com; "
    "img-src 'self' data: https:; "
    "connect-src 'self'; "
    "object-src 'none'; "
    "base-uri 'self'; "
    "form-action 'self'; "
    "frame-ancestors 'none'"
)


def _is_https_request(request: Request) -> bool:
    """Returns True when request arrived via HTTPS or a trusted TLS-terminating proxy."""
    if request.url.scheme == "https":
        return True
    peer_host = request.client.host if request.client else None
    normalized_peer = normalize_client_ip(peer_host)
    if normalized_peer and is_trusted_proxy(normalized_peer):
        forwarded_proto = (
            request.headers.get("x-forwarded-proto", "").split(",")[0].strip().lower()
        )
        if forwarded_proto == "https":
            return True
    return False


@app.middleware("http")
async def security_and_robots_headers_middleware(request: Request, call_next: object) -> Response:
    """Injects defense-in-depth security headers, anonymous session cookies, and X-Robots-Tag."""
    session_id, is_new = get_or_create_session_id(request)
    response: Response = await call_next(request)  # type: ignore[misc]

    # Attach session cookie if new or missing from client request cookies
    if is_new or settings.SESSION_COOKIE_NAME not in request.cookies:
        set_session_cookie(response, session_id, request)

    if settings.ENABLE_SECURITY_HEADERS:
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        response.headers["Permissions-Policy"] = (
            "camera=(), microphone=(), geolocation=(), payment=()"
        )
        response.headers["Cross-Origin-Opener-Policy"] = "same-origin"
        response.headers["Content-Security-Policy"] = CONTENT_SECURITY_POLICY
        if settings.HSTS_MAX_AGE_SECONDS > 0 and _is_https_request(request):
            response.headers["Strict-Transport-Security"] = (
                f"max-age={settings.HSTS_MAX_AGE_SECONDS}; includeSubDomains"
            )

    # Strict noindex on private API endpoints, jobs, and file downloads
    path = request.url.path
    if path.startswith("/api/") or path.startswith("/data/"):
        response.headers["X-Robots-Tag"] = "noindex, nofollow, noarchive"

    return response


# Register API v1 Router
app.include_router(api_v1_router)

# Mount Static Assets Directory for SONORA SPA Frontend
static_dir = Path(__file__).parent / "static"
static_dir.mkdir(parents=True, exist_ok=True)
app.mount("/static", StaticFiles(directory=static_dir), name="static")


@app.get("/", response_model=None)
async def read_root() -> Response:
    """Serves the main SONORA Single-Page Web Application."""
    index_path = static_dir / "index.html"
    if index_path.exists():
        return FileResponse(index_path, media_type="text/html")
    return JSONResponse(
        content={
            "product": "SONORA",
            "message": "SONORA Music Downloader API active. Frontend index.html loading...",
        }
    )


@app.get("/healthz", tags=["Observability"])
async def liveness_probe() -> dict[str, str]:
    """Lightweight liveness probe for container orchestrators and load balancers."""
    return {"status": "ok", "app": "SONORA"}


@app.get("/readyz", tags=["Observability"])
async def readiness_probe() -> JSONResponse:
    """Readiness probe verifying database connectivity, storage, and worker health."""
    checks: dict[str, str] = {}
    is_ready = True

    # 1. Database check
    try:
        from app.db.database import get_db_read

        with get_db_read() as conn:
            cursor = conn.execute("SELECT 1;")
            cursor.fetchone()
        checks["database"] = "healthy"
    except Exception as e:
        logger.error("Readiness check database failure: %s", e)
        checks["database"] = "unhealthy"
        is_ready = False

    # 2. Non-mutating storage check (M34 / M42)
    try:
        for storage_dir in (settings.TEMP_DIR, settings.COMPLETED_DIR):
            if not storage_dir.exists() or not storage_dir.is_dir():
                raise OSError(f"Storage directory unavailable: {storage_dir}")
            if not os.access(storage_dir, os.R_OK | os.W_OK | os.X_OK):
                raise PermissionError(f"Storage directory not accessible: {storage_dir}")
        checks["storage"] = "healthy"
    except Exception as e:
        logger.error("Readiness check storage failure: %s", e)
        checks["storage"] = "unhealthy"
        is_ready = False

    # 3. Worker pool check
    try:
        manager = get_job_manager()
        if manager.worker_pool._shutdown:
            checks["worker_pool"] = "shutdown"
            is_ready = False
        else:
            checks["worker_pool"] = "healthy"
    except Exception:
        checks["worker_pool"] = "unknown"
        is_ready = False

    status_code = 200 if is_ready else 503
    return JSONResponse(
        status_code=status_code,
        content={
            "status": "ready" if is_ready else "not_ready",
            "checks": checks,
        },
    )


@app.get("/robots.txt", response_class=Response, include_in_schema=False)
async def robots_txt() -> Response:
    """Serves robots.txt with clean search engine crawl instructions and sitemap link."""
    base_url = settings.CANONICAL_BASE_URL.rstrip("/")
    content = (
        "User-agent: *\n"
        "Allow: /\n"
        "Allow: /static/\n"
        "Disallow: /api/\n"
        "Disallow: /data/\n"
        "\n"
        f"Sitemap: {base_url}/sitemap.xml\n"
    )
    return Response(
        content=content,
        media_type="text/plain; charset=utf-8",
        headers={"Cache-Control": "public, max-age=86400"},
    )


@app.get("/sitemap.xml", response_class=Response, include_in_schema=False)
async def sitemap_xml() -> Response:
    """Serves XML sitemap referencing only public canonical endpoints."""
    base_url = settings.CANONICAL_BASE_URL.rstrip("/")
    content = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        "  <url>\n"
        f"    <loc>{base_url}/</loc>\n"
        "    <changefreq>weekly</changefreq>\n"
        "    <priority>1.0</priority>\n"
        "  </url>\n"
        "  <url>\n"
        f"    <loc>{base_url}/privacy</loc>\n"
        "    <changefreq>monthly</changefreq>\n"
        "    <priority>0.5</priority>\n"
        "  </url>\n"
        "  <url>\n"
        f"    <loc>{base_url}/terms</loc>\n"
        "    <changefreq>monthly</changefreq>\n"
        "    <priority>0.5</priority>\n"
        "  </url>\n"
        "</urlset>\n"
    )
    return Response(
        content=content,
        media_type="application/xml; charset=utf-8",
        headers={"Cache-Control": "public, max-age=86400"},
    )


@app.get("/privacy", response_model=None, include_in_schema=False)
async def privacy_policy() -> Response:
    """Serves Privacy Policy document or serves index SPA."""
    index_path = static_dir / "index.html"
    if index_path.exists():
        return FileResponse(index_path, media_type="text/html")
    return JSONResponse(content={"title": "Privacy Policy", "app": "SONORA"})


@app.get("/terms", response_model=None, include_in_schema=False)
async def terms_of_service() -> Response:
    """Serves Terms of Service document or serves index SPA."""
    index_path = static_dir / "index.html"
    if index_path.exists():
        return FileResponse(index_path, media_type="text/html")
    return JSONResponse(content={"title": "Terms of Service", "app": "SONORA"})


@app.get("/favicon.ico", include_in_schema=False)
async def favicon() -> Response:
    """Serves the SONORA browser favicon, preventing 404 logging."""
    favicon_path = static_dir / "img" / "favicon.svg"
    if favicon_path.exists():
        return FileResponse(favicon_path, media_type="image/svg+xml")
    return Response(status_code=204)


@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """Global exception handler ensuring zero unhandled stack trace leakage (LOG-01)."""
    req_id = (
        getattr(request.state, "request_id", None)
        or get_request_id()
        or generate_request_id()
    )
    logger.error(
        "Unhandled Exception on %s [req_id=%s]: %s", request.url.path, req_id, exc, exc_info=True
    )
    return JSONResponse(
        status_code=500,
        headers={"X-Request-ID": req_id},
        content={
            "status": "error",
            "code": "INTERNAL_ERROR",
            "message": "An unexpected server error occurred. Please try again later.",
            "request_id": req_id,
        },
    )

