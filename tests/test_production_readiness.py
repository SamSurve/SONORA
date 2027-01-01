"""Automated Test Suite for SONORA Production Readiness & Public Web SEO.

Verifies liveness/readiness observability probes, robots.txt, dynamic XML sitemaps,
HTTP defense-in-depth security headers, X-Robots-Tag private endpoint isolation,
JSON-LD Schema.org structured data, and legal trust endpoints.
"""

import json
import xml.parsers.expat as expat
from collections.abc import Generator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.main import app
from app.services.job_manager import job_manager

SITEMAP_NS = "http://www.sitemaps.org/schemas/sitemap/0.9"


def _parse_sitemap_urls_safely(xml_text: str, max_bytes: int = 1_000_000) -> list[str]:
    """Parses sitemap XML via stdlib expat while forbidding DTDs, entities, and notations."""
    payload = xml_text.encode("utf-8")
    if len(payload) > max_bytes:
        raise ValueError(f"XML payload exceeds safety limit ({len(payload)} > {max_bytes} bytes).")

    parser = expat.ParserCreate(namespace_separator=" ")
    parser.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)

    def _reject_dtd(*_args: object, **_kwargs: object) -> None:
        raise ValueError("XML DOCTYPE declarations are forbidden.")

    def _reject_entity(*_args: object, **_kwargs: object) -> None:
        raise ValueError("XML entity declarations are forbidden.")

    def _reject_notation(*_args: object, **_kwargs: object) -> None:
        raise ValueError("XML notation declarations are forbidden.")

    def _reject_external_entity(*_args: object, **_kwargs: object) -> int:
        raise ValueError("XML external entity references are forbidden.")

    parser.StartDoctypeDeclHandler = _reject_dtd
    parser.EntityDeclHandler = _reject_entity
    parser.UnparsedEntityDeclHandler = _reject_entity
    parser.NotationDeclHandler = _reject_notation
    parser.ExternalEntityRefHandler = _reject_external_entity

    stack: list[str] = []
    urls: list[str] = []
    current_loc_chunks: list[str] | None = None
    saw_urlset = False

    def _start_element(name: str, _attrs: dict[str, str]) -> None:
        nonlocal current_loc_chunks, saw_urlset
        if not stack:
            if name != f"{SITEMAP_NS} urlset":
                raise ValueError(f"Unexpected sitemap root element: {name}")
            saw_urlset = True
        stack.append(name)
        if stack == [f"{SITEMAP_NS} urlset", f"{SITEMAP_NS} url", f"{SITEMAP_NS} loc"]:
            current_loc_chunks = []

    def _char_data(data: str) -> None:
        if current_loc_chunks is not None:
            current_loc_chunks.append(data)

    def _end_element(_name: str) -> None:
        nonlocal current_loc_chunks
        if current_loc_chunks is not None:
            loc_text = "".join(current_loc_chunks).strip()
            if loc_text:
                urls.append(loc_text)
            current_loc_chunks = None
        stack.pop()

    parser.StartElementHandler = _start_element
    parser.CharacterDataHandler = _char_data
    parser.EndElementHandler = _end_element
    parser.Parse(payload, True)

    if not saw_urlset:
        raise ValueError("Missing sitemap <urlset> root element.")
    return urls


@pytest.fixture
def client() -> Generator[TestClient, None, None]:
    """Provides a FastAPI test client instance."""
    with TestClient(app) as test_client:
        yield test_client
    job_manager.ensure_worker_pool()


def test_healthz_liveness_probe(client: TestClient) -> None:
    """Verifies that /healthz returns 200 OK fast liveness response."""
    res = client.get("/healthz")
    assert res.status_code == 200
    assert res.json() == {"status": "ok", "app": "SONORA"}


def test_readyz_readiness_probe(client: TestClient) -> None:
    """Verifies that /readyz confirms database, storage, and worker health."""
    res = client.get("/readyz")
    assert res.status_code == 200
    data = res.json()
    assert data["status"] == "ready"
    assert data["checks"]["database"] == "healthy"
    assert data["checks"]["storage"] == "healthy"
    assert data["checks"]["worker_pool"] in ("healthy", "unknown")


def test_robots_txt_rules_and_sitemap(client: TestClient) -> None:
    """Verifies robots.txt disallows private APIs and includes sitemap link."""
    res = client.get("/robots.txt")
    assert res.status_code == 200
    assert "text/plain" in res.headers["content-type"]
    text = res.text

    assert "User-agent: *" in text
    assert "Allow: /" in text
    assert "Disallow: /api/" in text
    assert "Disallow: /data/" in text
    assert f"Sitemap: {settings.CANONICAL_BASE_URL}/sitemap.xml" in text


def test_sitemap_xml_validity_and_canonical_urls(client: TestClient) -> None:
    """Verifies that sitemap.xml is valid XML containing only canonical public URLs."""
    res = client.get("/sitemap.xml")
    assert res.status_code == 200
    assert "application/xml" in res.headers["content-type"]

    # Parse via hardened stdlib expat parser that rejects DTDs, entities, and notations
    urls = _parse_sitemap_urls_safely(res.text)

    base = settings.CANONICAL_BASE_URL.rstrip("/")
    assert f"{base}/" in urls
    assert f"{base}/privacy" in urls
    assert f"{base}/terms" in urls

    # Ensure zero private API or download URLs are listed
    for url in urls:
        assert "/api/" not in url
        assert "/data/" not in url


def test_sitemap_xml_parser_rejects_doctype_entity_and_oversized_xml() -> None:
    """Verifies XML safety parser blocks XXE/DOCTYPE expansion and invalid roots."""
    billion_laughs_xml = (
        '<?xml version="1.0"?>'
        "<!DOCTYPE lolz [<!ENTITY lol 'lol'>]>"
        f'<urlset xmlns="{SITEMAP_NS}"><url><loc>&lol;</loc></url></urlset>'
    )
    with pytest.raises(ValueError, match="DOCTYPE"):
        _parse_sitemap_urls_safely(billion_laughs_xml)

    wrong_root_xml = '<?xml version="1.0"?><evil><loc>https://sonora.app/</loc></evil>'
    with pytest.raises(ValueError, match="Unexpected sitemap root element"):
        _parse_sitemap_urls_safely(wrong_root_xml)

    with pytest.raises(ValueError, match="safety limit"):
        _parse_sitemap_urls_safely("<x/>", max_bytes=2)


def test_security_headers_present_on_web_responses(client: TestClient) -> None:
    """Verifies HTTP defense-in-depth security headers are injected on web requests."""
    res = client.get("/")
    assert res.status_code == 200

    headers = res.headers
    assert headers.get("X-Content-Type-Options") == "nosniff"
    assert headers.get("X-Frame-Options") == "DENY"
    assert headers.get("Referrer-Policy") == "strict-origin-when-cross-origin"
    assert "camera=()" in headers.get("Permissions-Policy", "")
    assert headers.get("Cross-Origin-Opener-Policy") == "same-origin"


def test_private_api_endpoints_have_noindex_tag(client: TestClient) -> None:
    """Verifies that private API routes have X-Robots-Tag: noindex, nofollow."""
    res = client.get("/api/v1/profiles")
    assert res.status_code == 200
    assert "noindex" in res.headers.get("X-Robots-Tag", "")
    assert "nofollow" in res.headers.get("X-Robots-Tag", "")
    assert "noarchive" in res.headers.get("X-Robots-Tag", "")


def test_public_html_seo_and_json_ld_schema(client: TestClient) -> None:
    """Verifies HTML includes canonical, Open Graph, Twitter cards, and valid JSON-LD."""
    res = client.get("/")
    assert res.status_code == 200
    html = res.text

    # Canonical & Meta
    assert '<link rel="canonical" href="https://sonora.app/">' in html
    assert '<meta property="og:title"' in html
    assert '<meta property="og:description"' in html
    assert '<meta name="twitter:card"' in html

    # Extract JSON-LD script and validate JSON parsing
    start_tag = '<script type="application/ld+json">'
    end_tag = "</script>"
    assert start_tag in html
    start_idx = html.find(start_tag) + len(start_tag)
    end_idx = html.find(end_tag, start_idx)
    json_ld_text = html[start_idx:end_idx].strip()

    structured_data = json.loads(json_ld_text)
    assert structured_data["@context"] == "https://schema.org"
    graph = structured_data["@graph"]
    types = [item["@type"] for item in graph]
    assert "WebSite" in types
    assert "SoftwareApplication" in types


def test_legal_routes_accessible(client: TestClient) -> None:
    """Verifies that /privacy and /terms endpoints resolve cleanly."""
    res_privacy = client.get("/privacy")
    assert res_privacy.status_code == 200

    res_terms = client.get("/terms")
    assert res_terms.status_code == 200


def test_dockerfile_security_and_non_root_configuration() -> None:
    """Verifies Dockerfile configures gosu, entrypoint, non-root user, and safe permissions."""
    dockerfile_path = Path("Dockerfile")
    assert dockerfile_path.exists()
    content = dockerfile_path.read_text(encoding="utf-8")

    assert "gosu" in content
    assert "useradd -r -u 1000 -g sonora" in content
    assert 'ENTRYPOINT ["docker-entrypoint.sh"]' in content
    assert "chmod 750 /app/data" in content
    assert "ENV HOME=/tmp" in content
    assert "ENV TMPDIR=/tmp" in content
    assert "ENV XDG_CACHE_HOME=/tmp/.cache" in content
    assert "chmod 777" not in content
    assert "privileged" not in content

    from_lines = [
        line.strip() for line in content.splitlines() if line.strip().upper().startswith("FROM ")
    ]
    assert len(from_lines) >= 2
    for from_line in from_lines:
        assert ":latest" not in from_line.lower()
        assert "python:3.12-slim-bookworm" in from_line


def test_docker_compose_volume_and_security_configuration() -> None:
    """Verifies docker-compose.yml enforces M42 least-privilege and resource hardening."""
    import yaml

    compose_path = Path("docker-compose.yml")
    assert compose_path.exists()
    content = compose_path.read_text(encoding="utf-8")
    parsed = yaml.safe_load(content)

    assert "sonora-data" in parsed.get("volumes", {})
    svc = parsed["services"]["sonora"]
    assert svc.get("read_only") is True
    assert svc.get("cap_drop") == ["ALL"]
    assert "no-new-privileges:true" in (svc.get("security_opt") or [])
    assert svc.get("user") == "1000:1000"
    assert int(svc.get("pids_limit", 0)) > 0
    assert svc.get("mem_limit")
    assert svc.get("cpus")
    assert any(
        str(t).startswith("/tmp:") and "noexec" in str(t)  # noqa: S108
        for t in svc.get("tmpfs", [])
    )
    assert "sonora-data:/app/data" in (svc.get("volumes") or [])
    assert "privileged" not in svc

    hc_test = " ".join(str(x) for x in svc.get("healthcheck", {}).get("test", []))
    assert "/healthz" in hc_test


def test_docker_entrypoint_script_semantics() -> None:
    """Verifies docker-entrypoint.sh configures data permissions and drops privileges."""
    entrypoint_path = Path("docker-entrypoint.sh")
    assert entrypoint_path.exists()
    content = entrypoint_path.read_text(encoding="utf-8")

    assert "chown -R sonora:sonora /app/data" in content
    assert "chmod 750 /app/data" in content
    assert "exec gosu sonora" in content
    assert "777" not in content


def test_dockerignore_excludes_local_windows_binaries_and_backups() -> None:
    """Verifies .dockerignore keeps build context minimal and excludes Windows binaries."""
    dockerignore = Path(".dockerignore")
    assert dockerignore.exists()
    lines = {line.strip() for line in dockerignore.read_text(encoding="utf-8").splitlines()}
    assert "ffmpeg.exe" in lines
    assert "SONORA-backup/" in lines or "SONORA-backup" in lines


def test_readyz_is_non_mutating_and_reports_worker_shutdown(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verifies M42 /readyz does not mutate storage dirs and returns 503 on worker shutdown."""
    before_temp = set(settings.TEMP_DIR.iterdir()) if settings.TEMP_DIR.exists() else set()
    res = client.get("/readyz")
    assert res.status_code == 200
    data = res.json()
    assert data["checks"]["worker_pool"] == "healthy"
    after_temp = set(settings.TEMP_DIR.iterdir()) if settings.TEMP_DIR.exists() else set()
    assert before_temp == after_temp

    from app.api.v1.endpoints import get_job_manager

    manager = get_job_manager()

    class _ShutdownPool:
        _shutdown = True

        @staticmethod
        def shutdown(wait: bool = True, cancel_futures: bool = True) -> None:
            return None

    monkeypatch.setattr(manager, "_executor", _ShutdownPool())
    res_down = client.get("/readyz")
    assert res_down.status_code == 503
    assert res_down.json()["status"] == "not_ready"
    assert res_down.json()["checks"]["worker_pool"] == "shutdown"


def test_m42_dockerfile_preserves_pythonuserbase_under_tmp_home() -> None:
    """Verifies Dockerfile sets PYTHONUSERBASE so HOME=/tmp does not break package imports."""
    root = Path(__file__).resolve().parent.parent
    dockerfile = (root / "Dockerfile").read_text(encoding="utf-8")
    assert "ENV HOME=/tmp" in dockerfile
    assert "ENV PYTHONUSERBASE=/home/sonora/.local" in dockerfile
    assert "chmod -R a+rX /home/sonora/.local" in dockerfile


def test_m45_release_gate_code_and_docs_consistency() -> None:
    """Verifies M45 release gate invariants across app code and documentation."""
    root = Path(__file__).resolve().parent.parent
    for py_file in (root / "app").rglob("*.py"):
        assert "DATA_DIR" not in py_file.read_text(encoding="utf-8"), str(py_file)

    for required_file in (
        "tests/test_browser_e2e.py",
        "tests/test_performance_m43.py",
        "tests/test_resilience_m44.py",
        "tests/test_preservation.py",
        "migration/parts.json",
    ):
        assert (root / required_file).exists(), required_file


def test_compose_cookie_secure_and_session_flag_behavior() -> None:
    """Verifies Compose LAN cookie safety and set_session_cookie TLS detection."""
    from types import SimpleNamespace
    from unittest.mock import patch

    from fastapi import Response

    from app.core.config import settings
    from app.core.session import set_session_cookie

    compose_text = Path("docker-compose.yml").read_text(encoding="utf-8")
    assert "SESSION_COOKIE_SECURE=${SESSION_COOKIE_SECURE:-false}" in compose_text

    resp_prod = Response()
    with (
        patch.object(settings, "SESSION_COOKIE_SECURE", None),
        patch.object(settings, "APP_ENV", "production"),
    ):
        set_session_cookie(resp_prod, "a" * 40)
    assert "Secure" in resp_prod.headers.get("set-cookie", "")

    resp_dev_http = Response()
    fake_http_req = SimpleNamespace(
        url=SimpleNamespace(scheme="http"),
        client=SimpleNamespace(host="10.0.0.5"),
        headers={"x-forwarded-proto": "https"},
    )
    with (
        patch.object(settings, "SESSION_COOKIE_SECURE", None),
        patch.object(settings, "APP_ENV", "development"),
        patch.object(settings, "TRUSTED_PROXIES", ["127.0.0.1"]),
    ):
        set_session_cookie(resp_dev_http, "b" * 40, request=fake_http_req)  # type: ignore[arg-type]
    assert "Secure" not in resp_dev_http.headers.get("set-cookie", "")

    resp_dev_trusted_https = Response()
    fake_trusted_req = SimpleNamespace(
        url=SimpleNamespace(scheme="http"),
        client=SimpleNamespace(host="127.0.0.1"),
        headers={"x-forwarded-proto": "https"},
    )
    with (
        patch.object(settings, "SESSION_COOKIE_SECURE", None),
        patch.object(settings, "APP_ENV", "development"),
        patch.object(settings, "TRUSTED_PROXIES", ["127.0.0.1"]),
    ):
        set_session_cookie(resp_dev_trusted_https, "c" * 40, request=fake_trusted_req)  # type: ignore[arg-type]
    assert "Secure" in resp_dev_trusted_https.headers.get("set-cookie", "")


def test_fallback_artwork_png_is_valid_raster() -> None:
    """Verifies fallback-artwork.png is a real, non-trivial PNG raster asset."""
    from PIL import Image

    img_path = Path("app/static/img/fallback-artwork.png")
    assert img_path.exists()
    with Image.open(img_path) as img:
        assert img.format == "PNG"
        assert img.width >= 128
        assert img.height >= 128



