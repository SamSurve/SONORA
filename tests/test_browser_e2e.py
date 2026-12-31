"""Real Headless Chromium Browser E2E Verification Suite (M41).

Executes real JavaScript in headless Chrome/Edge via Chrome DevTools Protocol (CDP)
against a live Uvicorn ASGI server with isolated storage and deterministic local
media mocking (zero external network calls).

Verifies:
1. Clean page load at 1280x800 and 360x800 with zero uncaught JS exceptions,
   zero CSP violations, zero same-origin failed loads, and zero 5xx API responses.
2. Responsive layout invariants (scrollWidth <= innerWidth) and >= 44px touch targets.
3. Theme toggling persistence across page reload and mobile/modal keyboard accessibility.
4. End-to-end user flow: inspect -> format/metadata edit -> submit -> live SSE
   progress -> completion -> HTTP 200/206 download -> Library search/filter/details/retry/delete.
5. Real DOM XSS payload rendering safety and empty playlist selection guards.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import socket
import subprocess
import tempfile
import threading
import time
from collections.abc import Generator
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
import pytest
import uvicorn
from websockets.sync.client import ClientConnection, connect

from app.core.config import settings
from app.main import app
from app.services.job_manager import job_manager

logger = logging.getLogger(__name__)

# Valid minimal MP3 bytes (ID3v2 header + silent MPEG frame) so Mutagen & Range checks succeed
_MINIMAL_MP3_BYTES = b"ID3\x03\x00\x00\x00\x00\x00\x00" + b"\xff\xfb\x90\x00" + b"\x00" * 413
_OFFLINE_EXTERNAL_FONT_HOSTS = ("fonts.googleapis.com", "fonts.gstatic.com")


def _find_chromium_binary() -> str | None:
    """Locates an installed Chromium/Chrome/Edge binary for headless E2E execution."""
    for env_key in ("SONORA_BROWSER_BIN", "CHROME_BIN", "PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH"):
        raw = os.getenv(env_key)
        if raw and Path(raw).is_file():
            return raw

    candidates = [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    ]
    local_app_data = os.getenv("LOCALAPPDATA")
    if local_app_data:
        candidates.append(
            str(Path(local_app_data) / "Google" / "Chrome" / "Application" / "chrome.exe")
        )

    for candidate in candidates:
        if Path(candidate).is_file():
            return candidate

    for name in ("google-chrome", "chromium", "chromium-browser", "chrome", "msedge"):
        found = shutil.which(name)
        if found:
            return found

    return None


class _CDPBrowserSession:
    """Lightweight synchronous Chrome DevTools Protocol driver over WebSocket."""

    def __init__(self, browser_bin: str, base_url: str) -> None:
        self.browser_bin = browser_bin
        self.base_url = base_url.rstrip("/")
        self.origin = f"{urlparse(self.base_url).scheme}://{urlparse(self.base_url).netloc}"
        self._profile_dir = tempfile.mkdtemp(prefix="sonora_cdp_")
        self._proc: subprocess.Popen[str] | None = None
        self._ws: ClientConnection | None = None
        self._next_id = 0
        self._request_urls: dict[str, str] = {}
        self.console_errors: list[dict[str, Any]] = []
        self.js_exceptions: list[dict[str, Any]] = []
        self.http_errors: list[dict[str, Any]] = []
        self.failed_same_origin_requests: list[dict[str, Any]] = []

    def start(self) -> None:
        cmd = [
            self.browser_bin,
            "--headless=new",
            "--no-sandbox",
            "--disable-gpu",
            "--disable-dev-shm-usage",
            "--disable-extensions",
            "--no-first-run",
            "--no-default-browser-check",
            "--remote-debugging-port=0",
            f"--user-data-dir={self._profile_dir}",
            "--window-size=1280,800",
            "about:blank",
        ]
        self._proc = subprocess.Popen(  # noqa: S603
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            text=True,
            shell=False,
        )

        port_file = Path(self._profile_dir) / "DevToolsActivePort"
        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline:
            if self._proc.poll() is not None:
                raise RuntimeError(
                    f"Headless browser exited prematurely ({self._proc.returncode})"
                )
            if port_file.exists():
                try:
                    raw = (
                        port_file.read_text(encoding="utf-8", errors="ignore")
                        .strip()
                        .splitlines()
                    )
                except OSError:
                    raw = []
                if raw and raw[0].isdigit():
                    debug_port = int(raw[0])
                    break
            time.sleep(0.05)
        else:
            raise TimeoutError("Timed out waiting for Chrome DevToolsActivePort.")

        ws_url: str | None = None
        targets_deadline = time.monotonic() + 10.0
        while time.monotonic() < targets_deadline:
            try:
                resp = httpx.get(f"http://127.0.0.1:{debug_port}/json/list", timeout=2.0)
                if resp.status_code == 200:
                    for target in resp.json():
                        if target.get("type") == "page" and target.get("webSocketDebuggerUrl"):
                            ws_url = str(target["webSocketDebuggerUrl"])
                            break
                    if ws_url:
                        break
            except (httpx.HTTPError, ValueError) as exc:
                logger.debug("Waiting for Chrome DevTools target list: %s", exc)
            time.sleep(0.05)

        if not ws_url:
            raise RuntimeError("Could not locate page target webSocketDebuggerUrl.")

        self._ws = connect(ws_url, max_size=8 * 1024 * 1024)
        self.call("Page.enable")
        self.call("Runtime.enable")
        self.call("Network.enable")
        self.call("DOM.enable")
        # Install CSP violation collector before any page script executes
        self.call(
            "Page.addScriptToEvaluateOnNewDocument",
            {
                "source": (
                    "window.__sonoraCspViolations = [];"
                    "document.addEventListener('securitypolicyviolation', (ev) => {"
                    "  window.__sonoraCspViolations.push({"
                    "    violatedDirective: ev.violatedDirective,"
                    "    blockedURI: ev.blockedURI"
                    "  });"
                    "});"
                )
            },
        )

    def close(self) -> None:
        if self._ws is not None:
            try:
                self._ws.close()
            except Exception as exc:
                logger.debug("Closing CDP websocket: %s", exc)
            self._ws = None
        if self._proc is not None:
            try:
                self._proc.terminate()
                self._proc.wait(timeout=5)
            except Exception as exc:
                logger.debug("Terminating Chrome process: %s", exc)
                try:
                    self._proc.kill()
                except OSError as kill_err:
                    logger.debug("Killing Chrome process: %s", kill_err)
            self._proc = None
        shutil.rmtree(self._profile_dir, ignore_errors=True)

    def _record_event(self, method: str, params: dict[str, Any]) -> None:
        if method == "Network.requestWillBeSent":
            req_id = str(params.get("requestId", ""))
            req_url = str(params.get("request", {}).get("url", ""))
            if req_id:
                self._request_urls[req_id] = req_url
        elif method == "Runtime.consoleAPICalled":
            if params.get("type") == "error":
                args = [
                    a.get("value", a.get("description", ""))
                    for a in params.get("args", [])
                ]
                msg = " ".join(str(x) for x in args)
                # Ignore offline external Google Fonts failure if sandbox blocks internet
                if any(host in msg for host in _OFFLINE_EXTERNAL_FONT_HOSTS):
                    return
                self.console_errors.append({"text": msg, "stack": params.get("stackTrace")})
        elif method == "Runtime.exceptionThrown":
            details = params.get("exceptionDetails", {})
            self.js_exceptions.append(
                {
                    "text": details.get("text"),
                    "exception": details.get("exception", {}).get("description"),
                }
            )
        elif method == "Network.responseReceived":
            resp = params.get("response", {})
            url = str(resp.get("url", ""))
            status_code = int(resp.get("status", 0))
            if status_code >= 500 or (url.startswith(self.origin) and status_code >= 400):
                self.http_errors.append({"url": url, "status": status_code})
        elif method == "Network.loadingFailed":
            req_id = str(params.get("requestId", ""))
            req_url = self._request_urls.get(req_id, "")
            error_text = str(params.get("errorText", ""))
            if (
                req_url.startswith(self.origin)
                and error_text
                and error_text != "net::ERR_ABORTED"
            ):
                self.failed_same_origin_requests.append(
                    {"url": req_url, "errorText": error_text}
                )

    def call(
        self, method: str, params: dict[str, Any] | None = None, timeout: float = 10.0
    ) -> dict[str, Any]:
        assert self._ws is not None
        self._next_id += 1
        cmd_id = self._next_id
        payload = {"id": cmd_id, "method": method, "params": params or {}}
        self._ws.send(json.dumps(payload))

        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            raw = self._ws.recv(timeout=max(0.1, deadline - time.monotonic()))
            msg = json.loads(raw)
            if "id" in msg and msg["id"] == cmd_id:
                if "error" in msg:
                    raise RuntimeError(f"CDP error on {method}: {msg['error']}")
                return msg.get("result", {})
            if "method" in msg:
                self._record_event(msg["method"], msg.get("params", {}))
        raise TimeoutError(f"Timed out waiting for CDP response to {method}")

    def drain_events(self, wait_seconds: float = 0.25) -> None:
        assert self._ws is not None
        deadline = time.monotonic() + wait_seconds
        while time.monotonic() < deadline:
            try:
                raw = self._ws.recv(timeout=0.05)
            except TimeoutError:
                break
            msg = json.loads(raw)
            if "method" in msg:
                self._record_event(msg["method"], msg.get("params", {}))

    def set_viewport(self, width: int, height: int) -> None:
        self.call(
            "Emulation.setDeviceMetricsOverride",
            {
                "width": width,
                "height": height,
                "deviceScaleFactor": 1,
                "mobile": width <= 768,
            },
        )

    def navigate(self, url: str) -> None:
        self.call("Page.navigate", {"url": url})
        self.wait_for(
            "document.readyState === 'complete' && "
            "Boolean(document.getElementById('url-input'))",
            timeout=15.0,
        )
        # Allow startup animation fade-out (prefers-reduced-motion or 1.4s standard)
        self.wait_for(
            "(() => {"
            " const o = document.getElementById('startup-overlay');"
            " return !o || o.style.display === 'none' || o.classList.contains('fade-out');"
            "})()",
            timeout=5.0,
        )
        self.drain_events(0.2)

    def eval(self, expression: str) -> Any:
        result = self.call(
            "Runtime.evaluate",
            {
                "expression": expression,
                "returnByValue": True,
                "awaitPromise": True,
            },
        )
        if "exceptionDetails" in result:
            raise AssertionError(f"JS evaluation error: {result['exceptionDetails']}")
        return result.get("result", {}).get("value")

    def wait_for(self, predicate_js: str, timeout: float = 10.0) -> Any:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.drain_events(0.02)
            val = self.eval(predicate_js)
            if val:
                return val
            time.sleep(0.05)
        raise TimeoutError(f"Timed out waiting for predicate: {predicate_js}")

    def click(self, selector: str) -> None:
        coords = self.eval(
            f"(() => {{"
            f" const el = document.querySelector({json.dumps(selector)});"
            f" if (!el) return null;"
            f" el.scrollIntoView({{behavior: 'instant', block: 'center', inline: 'nearest'}});"
            f" const r = el.getBoundingClientRect();"
            f" return {{"
            f"   x: r.left + r.width / 2,"
            f"   y: r.top + r.height / 2,"
            f"   w: r.width,"
            f"   h: r.height"
            f" }};"
            f"}})()"
        )
        assert coords is not None, f"Element not found for click: {selector}"
        assert coords["w"] > 0 and coords["h"] > 0, (
            f"Element '{selector}' is not visible/clickable: {coords}"
        )
        x = float(coords["x"])
        y = float(coords["y"])
        self.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x, "y": y})
        self.call(
            "Input.dispatchMouseEvent",
            {"type": "mousePressed", "x": x, "y": y, "button": "left", "clickCount": 1},
        )
        self.call(
            "Input.dispatchMouseEvent",
            {"type": "mouseReleased", "x": x, "y": y, "button": "left", "clickCount": 1},
        )

    def select_option(self, selector: str, value: str) -> None:
        ok = self.eval(
            f"(() => {{"
            f" const el = document.querySelector({json.dumps(selector)});"
            f" if (!el) return false;"
            f" el.value = {json.dumps(value)};"
            f" el.dispatchEvent(new Event('change', {{bubbles: true}}));"
            f" return true;"
            f"}})()"
        )
        assert ok, f"Select element not found: {selector}"

    def fill(self, selector: str, value: str) -> None:
        ok = self.eval(
            f"(() => {{"
            f" const el = document.querySelector({json.dumps(selector)});"
            f" if (!el) return false;"
            f" el.focus();"
            f" el.value = {json.dumps(value)};"
            f" el.dispatchEvent(new Event('input', {{bubbles: true}}));"
            f" el.dispatchEvent(new Event('change', {{bubbles: true}}));"
            f" return true;"
            f"}})()"
        )
        assert ok, f"Element not found for fill: {selector}"

    def press_escape(self) -> None:
        for evt_type in ("keyDown", "keyUp"):
            self.call(
                "Input.dispatchKeyEvent",
                {
                    "type": evt_type,
                    "key": "Escape",
                    "code": "Escape",
                    "windowsVirtualKeyCode": 27,
                    "nativeVirtualKeyCode": 27,
                },
            )


class _LiveUvicornServer:
    """Runs FastAPI app in a background thread on an ephemeral localhost port."""

    def __init__(self) -> None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.bind(("127.0.0.1", 0))
        self.port = sock.getsockname()[1]
        sock.close()

        config = uvicorn.Config(
            app,
            host="127.0.0.1",
            port=self.port,
            log_level="warning",
            access_log=False,
        )
        self.server = uvicorn.Server(config)
        self.thread = threading.Thread(target=self.server.run, daemon=True)

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def start(self) -> None:
        self.thread.start()
        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline:
            try:
                res = httpx.get(f"{self.base_url}/healthz", timeout=1.0)
                if res.status_code == 200:
                    return
            except httpx.HTTPError as exc:
                logger.debug("Waiting for live Uvicorn /healthz: %s", exc)
            time.sleep(0.05)
        raise RuntimeError("Live Uvicorn test server failed to boot within 15s.")

    def stop(self) -> None:
        self.server.should_exit = True
        self.thread.join(timeout=10.0)


@pytest.fixture
def live_browser_env(
    monkeypatch: pytest.MonkeyPatch, mock_public_dns: None
) -> Generator[tuple[str, _CDPBrowserSession], None, None]:
    """Starts live Uvicorn + headless Chromium with offline local media mocks."""
    browser_bin = _find_chromium_binary()
    if not browser_bin:
        pytest.fail("No Chromium/Chrome/Edge binary found for M41 real browser E2E suite.")

    monkeypatch.setattr(settings, "JANITOR_SWEEP_INTERVAL_SECONDS", 3600)

    def fake_extract_media_info(url: str, is_playlist: bool = False) -> dict[str, Any]:
        if "playlist" in url or is_playlist:
            return {
                "id": "PLe2e001",
                "_type": "playlist",
                "title": "E2E Playlist <script>alert(1)</script>",
                "uploader": "E2E Playlist Artist",
                "duration": 240,
                "thumbnail": "",
                "entries": [
                    {
                        "id": "t1",
                        "title": '<img src=x onerror="window.__xssTriggered=1"> Track One',
                        "duration": 120,
                        "url": "https://www.youtube.com/watch?v=e2e_t1",
                    },
                    {
                        "id": "t2",
                        "title": "Safe Track Two",
                        "duration": 120,
                        "url": "https://www.youtube.com/watch?v=e2e_t2",
                    },
                ],
                "formats": [
                    {"acodec": "opus", "vcodec": "none", "abr": 160, "asr": 48000},
                ],
            }
        return {
            "id": "vid_e2e_1",
            "title": "E2E Original Track",
            "uploader": "E2E Channel",
            "duration": 185,
            "thumbnail": "",
            "formats": [
                {"acodec": "mp4a.40.2", "vcodec": "none", "abr": 256, "asr": 44100},
            ],
        }

    def fake_execute_download(
        job_id: str,
        url: str,
        temp_dir: Path,
        target_format: Any = "mp3_320",
        is_playlist: bool = False,
        selected_indices: list[int] | None = None,
        progress_callback: Any = None,
        cancel_event: Any = None,
        profile: Any = None,
        quality: str | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        from app.engine.ytdlp_engine import ProgressEvent

        ext = "flac" if str(target_format) == "flac" else "mp3"
        if progress_callback:
            progress_callback(
                ProgressEvent(
                    job_id=job_id,
                    stage="downloading",
                    percent=45.0,
                    speed_bytes=1_500_000.0,
                    eta_seconds=1,
                    current_track="E2E Track",
                    track_index=1 if is_playlist else None,
                    total_tracks=(len(selected_indices or [1]) if is_playlist else None),
                )
            )
        time.sleep(0.05)

        if is_playlist:
            indices = selected_indices or [1, 2]
            for pos, t_idx in enumerate(indices, start=1):
                fname = f"{t_idx:03d} - E2E Track {pos}.{ext}"
                (temp_dir / fname).write_bytes(_MINIMAL_MP3_BYTES)
            return {
                "title": "E2E Playlist <script>alert(1)</script>",
                "uploader": "E2E Playlist Artist",
                "entries": [
                    {"playlist_index": t_idx, "duration": 120} for t_idx in indices
                ],
            }

        (temp_dir / f"E2E Original Track.{ext}").write_bytes(_MINIMAL_MP3_BYTES)
        return {
            "title": "E2E Original Track",
            "uploader": "E2E Channel",
            "duration": 185,
            "release_year": 2024,
        }

    monkeypatch.setattr(
        "app.services.metadata_service.extract_media_info", fake_extract_media_info
    )
    monkeypatch.setattr("app.services.job_manager.execute_download", fake_execute_download)
    # Keep tagging deterministic without needing real FLAC stream headers on dummy MP3 bytes
    monkeypatch.setattr("app.services.job_manager.tag_audio_file", lambda **kw: True)

    server = _LiveUvicornServer()
    server.start()
    browser = _CDPBrowserSession(browser_bin=browser_bin, base_url=server.base_url)
    browser.start()

    try:
        yield server.base_url, browser
    finally:
        browser.close()
        server.stop()
        job_manager.ensure_worker_pool()


class TestRealBrowserE2E:
    """M41 end-to-end tests driving real Chromium against live FastAPI + Uvicorn."""

    def test_m41_responsive_viewports_touch_targets_theme_and_accessibility(
        self, live_browser_env: tuple[str, _CDPBrowserSession]
    ) -> None:
        base_url, browser = live_browser_env

        # 1. Desktop 1280x800 audit
        browser.set_viewport(1280, 800)
        browser.navigate(f"{base_url}/")

        desktop_metrics = browser.eval(
            """(() => {
                const overflow = document.documentElement.scrollWidth > window.innerWidth;
                const selectors = [
                    '#submit-btn', '#url-input', '#theme-toggle',
                    '.profile-chip', '.format-chip', '.nav-link'
                ];
                const boxes = {};
                for (const sel of selectors) {
                    const el = document.querySelector(sel);
                    if (el) {
                        const r = el.getBoundingClientRect();
                        boxes[sel] = { width: Math.round(r.width), height: Math.round(r.height) };
                    }
                }
                return {
                    overflow,
                    scrollWidth: document.documentElement.scrollWidth,
                    innerWidth: window.innerWidth,
                    boxes,
                    cspViolations: window.__sonoraCspViolations || [],
                };
            })()"""
        )
        assert desktop_metrics["overflow"] is False, f"Desktop overflow: {desktop_metrics}"
        assert desktop_metrics["cspViolations"] == []
        for sel, box in desktop_metrics["boxes"].items():
            assert box["height"] >= 44, f"Desktop control {sel} height {box['height']} < 44px"
            assert box["width"] >= 44, f"Desktop control {sel} width {box['width']} < 44px"

        # 2. Theme toggling + localStorage persistence across reload
        browser.click("#theme-toggle")
        assert browser.eval("document.documentElement.getAttribute('data-theme')") == "dark"
        assert browser.eval("localStorage.getItem('sonora-theme')") == "dark"

        browser.navigate(f"{base_url}/")
        assert browser.eval("document.documentElement.getAttribute('data-theme')") == "dark"
        browser.click("#theme-toggle")
        assert browser.eval("document.documentElement.getAttribute('data-theme')") == "light"

        # 3. Keyboard accessible legal modal open + Escape dismissal + focus restoration
        browser.click("#open-privacy-btn")
        browser.wait_for("document.getElementById('privacy-modal').classList.contains('active')")
        assert (
            browser.eval(
                "document.getElementById('privacy-modal').getAttribute('aria-hidden')"
            )
            == "false"
        )
        browser.press_escape()
        browser.wait_for("!document.getElementById('privacy-modal').classList.contains('active')")
        assert (
            browser.eval("document.activeElement && document.activeElement.id")
            == "open-privacy-btn"
        )

        # 4. Mobile 360x800 audit + mobile menu drawer Escape check
        browser.set_viewport(360, 800)
        browser.drain_events(0.2)
        mobile_metrics = browser.eval(
            """(() => {
                const overflow = document.documentElement.scrollWidth > window.innerWidth;
                const selectors = [
                    '#submit-btn', '#url-input', '#theme-toggle',
                    '#mobile-menu-btn', '.profile-chip', '.format-chip'
                ];
                const boxes = {};
                for (const sel of selectors) {
                    const el = document.querySelector(sel);
                    if (el) {
                        const r = el.getBoundingClientRect();
                        boxes[sel] = { width: Math.round(r.width), height: Math.round(r.height) };
                    }
                }
                return {
                    overflow,
                    scrollWidth: document.documentElement.scrollWidth,
                    innerWidth: window.innerWidth,
                    boxes,
                };
            })()"""
        )
        assert mobile_metrics["overflow"] is False, f"360px overflow detected: {mobile_metrics}"
        for sel, box in mobile_metrics["boxes"].items():
            assert box["height"] >= 44, f"Mobile control {sel} height {box['height']} < 44px"
            assert box["width"] >= 44, f"Mobile control {sel} width {box['width']} < 44px"

        browser.click("#mobile-menu-btn")
        assert (
            browser.eval("document.getElementById('site-nav').classList.contains('open')")
            is True
        )
        browser.press_escape()
        assert (
            browser.eval("document.getElementById('site-nav').classList.contains('open')")
            is False
        )
        assert (
            browser.eval("document.activeElement && document.activeElement.id")
            == "mobile-menu-btn"
        )

        assert browser.js_exceptions == []
        assert browser.console_errors == []
        assert browser.http_errors == []
        assert browser.failed_same_origin_requests == []

    def test_m41_full_download_sse_and_library_workflow_in_real_browser(
        self, live_browser_env: tuple[str, _CDPBrowserSession]
    ) -> None:
        base_url, browser = live_browser_env

        browser.set_viewport(1280, 800)
        browser.navigate(f"{base_url}/")

        # 1. Select custom MP3 256k format, fill URL, and click Inspect
        browser.click('.format-chip[data-format="mp3_256"]')
        assert (
            browser.eval(
                "document.querySelector('.format-chip[data-format=\"mp3_256\"]')"
                ".getAttribute('aria-checked')"
            )
            == "true"
        )
        browser.fill("#url-input", "https://www.youtube.com/watch?v=e2e_demo_1")
        browser.click("#submit-btn")

        # 2. Wait for READY state and inspect populated metadata
        browser.wait_for("document.getElementById('state-ready').classList.contains('active')")
        assert browser.eval("document.getElementById('meta-title').value") == "E2E Original Track"
        source_quality = browser.eval(
            "document.getElementById('ready-source-quality').textContent"
        )
        assert "AAC" in (source_quality or "")

        # Edit metadata fields before submitting
        browser.fill("#meta-title", "E2E Edited Song")
        browser.fill("#meta-artist", "E2E Edited Artist")
        browser.fill("#meta-album", "E2E Edited Album")
        browser.fill("#meta-year", "2025")

        # 3. Confirm & Download -> SSE progress -> COMPLETED
        browser.click("#start-download-btn")
        browser.wait_for(
            "document.getElementById('state-completed').classList.contains('active')",
            timeout=15.0,
        )
        assert (
            browser.eval("document.getElementById('completed-title').textContent")
            == "E2E Edited Song"
        )
        dl_href = browser.eval("document.getElementById('file-download-link').getAttribute('href')")
        assert isinstance(dl_href, str) and dl_href.startswith("/api/v1/downloads/")

        # Verify actual HTTP 200 and HTTP 206 Range delivery using browser's session cookie
        cookies_res = browser.call("Network.getCookies", {"urls": [base_url]})
        cookie_jar = {c["name"]: c["value"] for c in cookies_res.get("cookies", [])}
        assert settings.SESSION_COOKIE_NAME in cookie_jar

        dl_full = httpx.get(f"{base_url}{dl_href}", cookies=cookie_jar, timeout=5.0)
        assert dl_full.status_code == 200
        assert dl_full.headers.get("accept-ranges") == "bytes"
        assert len(dl_full.content) == len(_MINIMAL_MP3_BYTES)

        dl_range = httpx.get(
            f"{base_url}{dl_href}",
            cookies=cookie_jar,
            headers={"Range": "bytes=0-15"},
            timeout=5.0,
        )
        assert dl_range.status_code == 206
        assert dl_range.content == _MINIMAL_MP3_BYTES[:16]

        # 4. Refresh Library and verify row, debounced search, filters, Details, Retry, Delete
        browser.click("#library-refresh-btn")
        browser.wait_for(
            "document.querySelectorAll('#library-tbody tr').length >= 1",
            timeout=10.0,
        )
        row_text = browser.eval("document.getElementById('library-tbody').textContent") or ""
        assert "E2E Edited Song" in row_text

        # Search filter (debounced 250ms) and status/profile filters
        browser.select_option("#library-status-filter", "completed")
        browser.select_option("#library-profile-filter", "custom")
        browser.fill("#library-search", "E2E Edited")
        browser.wait_for(
            "(document.getElementById('library-tbody').textContent || '')"
            ".includes('E2E Edited Song')",
            timeout=5.0,
        )

        # Open Details modal and verify safe rendering + Escape close
        browser.click("#library-tbody .view-details-btn")
        browser.wait_for("document.getElementById('job-details-modal').classList.contains('active')")
        browser.wait_for(
            "(document.getElementById('modal-job-title').textContent || '') === 'E2E Edited Song'"
        )
        browser.press_escape()
        browser.wait_for("!document.getElementById('job-details-modal').classList.contains('active')")

        # Retry from Library -> transitions to COMPLETED again
        browser.click("#library-tbody .retry-job-btn")
        browser.wait_for(
            "document.getElementById('state-completed').classList.contains('active')",
            timeout=15.0,
        )

        # Clear search/filters, refresh library -> 2 jobs -> delete one and verify removal
        browser.select_option("#library-status-filter", "")
        browser.select_option("#library-profile-filter", "")
        browser.click("#library-clear-search")
        browser.wait_for(
            "document.querySelectorAll('#library-tbody tr').length === 2", timeout=10.0
        )
        browser.click("#library-tbody .delete-job-btn")
        browser.wait_for(
            "document.querySelectorAll('#library-tbody tr').length === 1", timeout=10.0
        )
        assert "Deleted job" in (
            browser.eval("document.getElementById('library-feedback').textContent") or ""
        )

        assert browser.js_exceptions == []
        assert browser.console_errors == []
        assert browser.http_errors == []
        assert browser.failed_same_origin_requests == []

    def test_m41_playlist_xss_safety_and_empty_selection_guard_in_browser(
        self, live_browser_env: tuple[str, _CDPBrowserSession]
    ) -> None:
        base_url, browser = live_browser_env

        browser.set_viewport(360, 800)
        browser.navigate(f"{base_url}/")

        # Select Playlist mode explicitly, enter playlist URL, inspect
        browser.click('.mode-chip[data-mode="playlist"]')
        browser.fill("#url-input", "https://www.youtube.com/playlist?list=PLe2e001")
        browser.click("#submit-btn")

        browser.wait_for("document.getElementById('state-ready').classList.contains('active')")
        browser.wait_for(
            "document.querySelectorAll('#playlist-items-list .playlist-item-row').length === 2"
        )

        # XSS payload must be inert literal text and never execute
        assert browser.eval("window.__xssTriggered") is None
        first_track_text = browser.eval(
            "document.querySelector('#playlist-items-list .track-name').textContent"
        )
        assert "<img src=x onerror=" in (first_track_text or "")

        # Deselect all -> download button disabled; select again -> enabled
        browser.click("#select-all-btn")
        assert browser.eval("document.getElementById('selected-count').textContent") == "0"
        assert browser.eval("document.getElementById('start-download-btn').disabled") is True

        browser.click("#select-all-btn")
        assert browser.eval("document.getElementById('selected-count').textContent") == "2"
        assert browser.eval("document.getElementById('start-download-btn').disabled") is False

        # Submit playlist download -> ZIP completion -> verify no 360px overflow
        browser.click("#start-download-btn")
        browser.wait_for(
            "document.getElementById('state-completed').classList.contains('active')",
            timeout=15.0,
        )
        assert browser.eval("window.__xssTriggered") is None
        assert (
            browser.eval("document.documentElement.scrollWidth <= window.innerWidth") is True
        )

        # Refresh library on 360px and confirm XSS title remains safe text & zero overflow
        browser.click("#library-refresh-btn")
        browser.wait_for("document.querySelectorAll('#library-tbody tr').length >= 1", timeout=10.0)
        assert browser.eval("window.__xssTriggered") is None
        assert (
            browser.eval("document.getElementById('library-tbody').querySelectorAll('img').length")
            == 0
        )
        assert (
            browser.eval("document.documentElement.scrollWidth <= window.innerWidth") is True
        )

        assert browser.js_exceptions == []
        assert browser.console_errors == []
        assert browser.http_errors == []
        assert browser.failed_same_origin_requests == []

    def test_commit13_smart_playlist_sync_download_new_songs_in_real_browser(
        self,
        live_browser_env: tuple[str, _CDPBrowserSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Commit #13 real-browser E2E: sync download new songs workflow."""
        base_url, browser = live_browser_env
        pl_url = "https://www.youtube.com/playlist?list=PLsyncBrowser13"

        playlist_entries = [
            {
                "id": "b1",
                "title": "Browser Sync Track 1",
                "duration": 120,
                "url": "https://www.youtube.com/watch?v=b1",
            },
            {
                "id": "b2",
                "title": "Browser Sync Track 2",
                "duration": 135,
                "url": "https://www.youtube.com/watch?v=b2",
            },
        ]
        executed_batches: list[list[int]] = []

        def fake_sync_extract(url: str, is_playlist: bool = False, **kwargs: Any) -> dict[str, Any]:
            return {
                "id": "PLsyncBrowser13",
                "_type": "playlist",
                "title": "Browser Sync Playlist",
                "uploader": "Sync Creator",
                "duration": sum(int(e["duration"]) for e in playlist_entries),
                "playlist_count": len(playlist_entries),
                "thumbnail": "",
                "entries": list(playlist_entries),
            }

        def fake_sync_exec(
            job_id: str,
            url: str,
            temp_dir: Path,
            target_format: Any = "mp3_320",
            is_playlist: bool = False,
            selected_indices: list[int] | None = None,
            **kwargs: Any,
        ) -> dict[str, Any]:
            chosen = list(selected_indices or [1, 2])
            executed_batches.append(chosen)
            for idx in chosen:
                (temp_dir / f"{idx:03d} - Sync Track {idx}.mp3").write_bytes(_MINIMAL_MP3_BYTES)
            return {
                "title": "Browser Sync Playlist",
                "uploader": "Sync Creator",
                "entries": [{"playlist_index": idx, "duration": 120} for idx in chosen],
            }

        monkeypatch.setattr("app.services.metadata_service.extract_media_info", fake_sync_extract)
        monkeypatch.setattr("app.services.job_manager.execute_download", fake_sync_exec)

        browser.set_viewport(1280, 800)
        browser.navigate(f"{base_url}/")

        # 1. First visit: brand-new playlist (Sync panel stays hidden) -> download all 2 tracks
        browser.click('.mode-chip[data-mode="playlist"]')
        browser.fill("#url-input", pl_url)
        browser.click("#submit-btn")

        browser.wait_for("document.getElementById('state-ready').classList.contains('active')")
        browser.wait_for(
            "document.querySelectorAll('#playlist-items-list .playlist-item-row').length === 2"
        )
        assert (
            browser.eval("getComputedStyle(document.getElementById('playlist-sync-panel')).display")
            == "none"
        )

        browser.click("#start-download-btn")
        browser.wait_for(
            "document.getElementById('state-completed').classList.contains('active')",
            timeout=15.0,
        )
        assert executed_batches[-1] == [1, 2]

        # 2. Playlist gains 1 new song later -> return and paste the same playlist URL
        playlist_entries.append(
            {
                "id": "b3",
                "title": "Brand New Song Three",
                "duration": 150,
                "url": "https://www.youtube.com/watch?v=b3",
            }
        )
        browser.click("#reset-btn")
        browser.wait_for("document.getElementById('state-idle').classList.contains('active')")
        browser.set_viewport(360, 800)
        browser.click('.mode-chip[data-mode="playlist"]')
        browser.fill("#url-input", pl_url)
        browser.click("#submit-btn")

        browser.wait_for("document.getElementById('state-ready').classList.contains('active')")
        browser.wait_for(
            "getComputedStyle(document.getElementById('playlist-sync-panel')).display !== 'none'"
        )
        assert browser.eval("document.getElementById('sync-downloaded-count').textContent") == "2"
        assert browser.eval("document.getElementById('sync-new-count').textContent") == "1"
        btn_text = (
            browser.eval("document.getElementById('sync-download-new-btn').textContent") or ""
        )
        assert "DOWNLOAD NEW SONGS (1)" in btn_text
        assert browser.eval("document.getElementById('sync-download-new-btn').disabled") is False
        btn_height = browser.eval(
            "Math.round(document.getElementById('sync-download-new-btn').getBoundingClientRect().height)"
        )
        assert int(btn_height) >= 44

        # View Changes opens drawer safely and preserves 360px no-horizontal-overflow invariant
        browser.click("#sync-view-changes-btn")
        browser.wait_for(
            "getComputedStyle(document.getElementById('sync-changes-drawer')).display !== 'none'"
        )
        drawer_text = (
            browser.eval("document.getElementById('sync-changes-drawer').textContent") or ""
        )
        assert "Brand New Song Three" in drawer_text
        assert browser.eval("document.documentElement.scrollWidth <= window.innerWidth") is True

        # 3. Click DOWNLOAD NEW SONGS -> downloads ONLY track 3
        browser.click("#sync-download-new-btn")
        browser.wait_for(
            "document.getElementById('state-completed').classList.contains('active')",
            timeout=15.0,
        )
        assert executed_batches[-1] == [3]

        # 4. Inspect again -> 3 downloaded, 0 new, DOWNLOAD NEW SONGS disabled
        browser.click("#reset-btn")
        browser.wait_for("document.getElementById('state-idle').classList.contains('active')")
        browser.click('.mode-chip[data-mode="playlist"]')
        browser.fill("#url-input", pl_url)
        browser.click("#submit-btn")
        browser.wait_for("document.getElementById('state-ready').classList.contains('active')")
        browser.wait_for(
            "getComputedStyle(document.getElementById('playlist-sync-panel')).display !== 'none'"
        )
        assert browser.eval("document.getElementById('sync-downloaded-count').textContent") == "3"
        assert browser.eval("document.getElementById('sync-new-count').textContent") == "0"
        assert browser.eval("document.getElementById('sync-download-new-btn').disabled") is True

        assert browser.js_exceptions == []
        assert browser.console_errors == []
        assert browser.http_errors == []
        assert browser.failed_same_origin_requests == []
