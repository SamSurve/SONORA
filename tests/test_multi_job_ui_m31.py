"""M31 Multi-Job Download Manager UI & Concurrent Lifecycle Tests."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.main import app
from app.services.job_manager import job_manager
from tests.test_browser_e2e import (
    _MINIMAL_MP3_BYTES,
    _CDPBrowserSession,
    _find_chromium_binary,
    _LiveUvicornServer,
)


def test_html_css_js_expose_multi_job_tray_without_innerhtml() -> None:
    """Verifies M31 DOM scaffolding, controls, and strict innerHTML avoidance."""
    client = TestClient(app)
    html = client.get("/").text
    assert 'id="active-jobs-tray"' in html
    assert 'id="active-jobs-list"' in html
    assert 'id="active-jobs-count"' in html
    assert 'id="queue-another-btn"' in html

    js = Path("app/static/js/app.js").read_text(encoding="utf-8")
    assert "innerHTML" not in js
    assert "activeJobs" in js
    assert "startTrackingJob" in js
    assert "stopTrackingJob" in js
    assert "renderActiveJobsTray" in js


def test_live_browser_concurrent_jobs_independent_and_clean_sse_teardown(
    monkeypatch: pytest.MonkeyPatch, mock_public_dns: None
) -> None:
    """Real Chromium CDP E2E test verifying multi-job tracking, cancel, and SSE cleanup."""
    browser_bin = _find_chromium_binary()
    if not browser_bin:
        pytest.fail("Chromium/Chrome/Edge binary required for M31 live browser E2E test.")

    monkeypatch.setattr(settings, "JANITOR_SWEEP_INTERVAL_SECONDS", 3600)
    monkeypatch.setattr(settings, "RATE_LIMIT_PER_MINUTE", 100)
    monkeypatch.setattr(settings, "DOWNLOAD_RATE_LIMIT_PER_MINUTE", 100)
    monkeypatch.setattr(settings, "MAX_SSE_PER_SESSION", 20)
    monkeypatch.setattr(settings, "MAX_ACTIVE_JOBS_PER_SESSION", 10)
    job_manager.rate_limiter.reset()

    alpha_started = threading.Event()
    alpha_release = threading.Event()

    def fake_extract_media_info(url: str, is_playlist: bool = False) -> dict[str, Any]:
        if "alpha" in url:
            return {
                "id": "m31_alpha",
                "_type": "video",
                "title": "M31 Alpha Track",
                "uploader": "Alpha Artist",
                "duration": 180,
                "thumbnail": "",
                "formats": [{"ext": "webm", "acodec": "opus", "abr": 160, "vcodec": "none"}],
            }
        return {
            "id": "m31_beta",
            "_type": "video",
            "title": "M31 Beta Track",
            "uploader": "Beta Artist",
            "duration": 150,
            "thumbnail": "",
            "formats": [{"ext": "webm", "acodec": "opus", "abr": 160, "vcodec": "none"}],
        }

    def fake_execute_download(
        job_id: str,
        url: str,
        temp_dir: Path,
        target_format: Any,
        is_playlist: bool = False,
        selected_indices: list[int] | None = None,
        progress_callback: Any = None,
        cancel_event: threading.Event | None = None,
        profile: Any = None,
        quality: str | None = None,
        video_container: Any = None,
        video_resolution: Any = None,
        available_heights: list[int] | None = None,
    ) -> dict[str, Any]:
        from app.engine.ytdlp_engine import DownloadCancelledException, ProgressEvent

        temp_dir.mkdir(parents=True, exist_ok=True)
        if "alpha" in url:
            if progress_callback:
                progress_callback(
                    ProgressEvent(
                        job_id=job_id,
                        stage="downloading",
                        percent=35.0,
                        speed_bytes=524288.0,
                        eta_seconds=15,
                        current_track="M31 Alpha Track",
                        track_index=1,
                        total_tracks=1,
                        downloaded_bytes=350_000,
                        total_bytes=1_000_000,
                    )
                )
            alpha_started.set()
            # Stay active & cooperative until cancelled or released
            deadline = time.monotonic() + 10.0
            while time.monotonic() < deadline and not alpha_release.is_set():
                if cancel_event and cancel_event.is_set():
                    raise DownloadCancelledException(f"Job '{job_id}' cancelled")
                time.sleep(0.05)
            out_path = temp_dir / "M31 Alpha Track.mp3"
            out_path.write_bytes(_MINIMAL_MP3_BYTES)
            return {
                "title": "M31 Alpha Track",
                "uploader": "Alpha Artist",
                "duration": 180,
                "file_path": out_path,
                "entries": [],
                "is_playlist": False,
            }

        # Beta finishes quickly
        if progress_callback:
            progress_callback(
                ProgressEvent(
                    job_id=job_id,
                    stage="downloading",
                    percent=80.0,
                    speed_bytes=1048576.0,
                    eta_seconds=2,
                    current_track="M31 Beta Track",
                    track_index=1,
                    total_tracks=1,
                    downloaded_bytes=800_000,
                    total_bytes=1_000_000,
                )
            )
        time.sleep(0.05)
        out_path = temp_dir / "M31 Beta Track.mp3"
        out_path.write_bytes(_MINIMAL_MP3_BYTES)
        return {
            "title": "M31 Beta Track",
            "uploader": "Beta Artist",
            "duration": 150,
            "file_path": out_path,
            "entries": [],
            "is_playlist": False,
        }

    def fake_convert_audio(
        input_file: Path, output_file: Path, target_format: Any, quality_kbps: Any = None
    ) -> Path:
        output_file.parent.mkdir(parents=True, exist_ok=True)
        output_file.write_bytes(_MINIMAL_MP3_BYTES)
        return output_file

    monkeypatch.setattr("app.services.metadata_service.extract_media_info", fake_extract_media_info)
    monkeypatch.setattr("app.services.job_manager.execute_download", fake_execute_download)
    monkeypatch.setattr("app.services.job_manager.convert_audio", fake_convert_audio)

    server = _LiveUvicornServer()
    server.start()
    browser = _CDPBrowserSession(browser_bin, server.base_url)
    browser.start()
    try:
        browser.navigate(f"{server.base_url}/")

        # 1. Inspect & submit Alpha
        browser.eval(
            """(() => {
                const inp = document.getElementById('url-input');
                inp.value = 'https://www.youtube.com/watch?v=m31_alpha';
                document.getElementById('submit-btn').click();
            })()"""
        )
        browser.wait_for(
            "(() => document.getElementById('state-ready')?.classList.contains('active'))()",
            timeout=6.0,
        )
        browser.eval("document.getElementById('start-download-btn').click()")
        browser.wait_for(
            "(() => document.getElementById('state-downloading')?.classList.contains('active'))()",
            timeout=6.0,
        )
        assert alpha_started.wait(timeout=5.0)

        # Return to Idle via Queue Another while Alpha keeps running in Active Tray
        browser.eval("document.getElementById('queue-another-btn').click()")
        browser.wait_for(
            "(() => document.getElementById('state-idle')?.classList.contains('active'))()",
            timeout=5.0,
        )

        # 2. Submit Beta while Alpha is actively downloading at 35%
        browser.eval(
            """(() => {
                const inp = document.getElementById('url-input');
                inp.value = 'https://www.youtube.com/watch?v=m31_beta';
                document.getElementById('submit-btn').click();
            })()"""
        )
        browser.wait_for(
            "(() => document.getElementById('state-ready')?.classList.contains('active'))()",
            timeout=6.0,
        )
        browser.eval("document.getElementById('start-download-btn').click()")

        # Wait until tray shows 2 jobs AND Beta reaches completed while Alpha stays downloading
        browser.wait_for(
            """(() => {
                const cards = Array.from(
                    document.querySelectorAll('#active-jobs-list .active-job-card')
                );
                if (cards.length < 2) return false;
                const alpha = cards.find((c) => c.textContent.includes('M31 Alpha Track'));
                const beta = cards.find((c) => c.textContent.includes('M31 Beta Track'));
                if (!alpha || !beta) return false;
                return (
                    beta.getAttribute('data-job-status') === 'completed'
                    && beta.getAttribute('data-sse-active') === 'false'
                    && alpha.getAttribute('data-job-status') !== 'completed'
                );
            })()""",
            timeout=10.0,
        )

        # Verify desktop 1280x800 base tray & card styles apply above 480px
        desktop_tray = browser.eval(
            """(() => {
                const tray = document.getElementById('active-jobs-tray');
                const list = document.getElementById('active-jobs-list');
                const cards = Array.from(list.querySelectorAll('.active-job-card'));
                const trayStyle = getComputedStyle(tray);
                const listStyle = getComputedStyle(list);
                const cardStyle = getComputedStyle(cards[0]);
                return {
                    trayVisible: (
                        trayStyle.display !== 'none'
                        && tray.getBoundingClientRect().height > 0
                    ),
                    trayPad: parseFloat(trayStyle.paddingTop),
                    trayBg: trayStyle.backgroundColor,
                    listDisplay: listStyle.display,
                    gridCols: listStyle.gridTemplateColumns.split(' ').filter(Boolean).length,
                    cardDisplay: cardStyle.display,
                    cardPad: parseFloat(cardStyle.paddingTop),
                    cardTop0: Math.round(cards[0].getBoundingClientRect().top),
                    cardTop1: Math.round(cards[1].getBoundingClientRect().top),
                    overflow: document.documentElement.scrollWidth > window.innerWidth,
                };
            })()"""
        )
        assert desktop_tray["trayVisible"] is True
        assert desktop_tray["trayPad"] >= 16.0
        assert desktop_tray["trayBg"] != "rgba(0, 0, 0, 0)"
        assert desktop_tray["listDisplay"] == "grid"
        assert desktop_tray["gridCols"] >= 2
        assert desktop_tray["cardDisplay"] == "flex"
        assert desktop_tray["cardPad"] >= 12.0
        assert desktop_tray["cardTop0"] == desktop_tray["cardTop1"]
        assert desktop_tray["overflow"] is False

        # Check responsive 360x800 layout with populated Multi-Job Tray
        browser.set_viewport(360, 800)
        mobile_tray = browser.eval(
            """(() => {
                const tray = document.getElementById('active-jobs-tray');
                const list = document.getElementById('active-jobs-list');
                const cards = Array.from(list.querySelectorAll('.active-job-card'));
                const listStyle = getComputedStyle(list);
                return {
                    trayVisible: getComputedStyle(tray).display !== 'none',
                    listDisplay: listStyle.display,
                    gridCols: listStyle.gridTemplateColumns.split(' ').filter(Boolean).length,
                    cardTop0: Math.round(cards[0].getBoundingClientRect().top),
                    cardTop1: Math.round(cards[1].getBoundingClientRect().top),
                    overflow: document.documentElement.scrollWidth > window.innerWidth,
                };
            })()"""
        )
        assert mobile_tray["trayVisible"] is True
        assert mobile_tray["listDisplay"] == "grid"
        assert mobile_tray["gridCols"] == 1
        assert mobile_tray["cardTop1"] > mobile_tray["cardTop0"]
        assert mobile_tray["overflow"] is False
        browser.set_viewport(1280, 800)

        # 3. Cancel Alpha independently from its tray Cancel button -> SSE closed, Beta preserved
        browser.eval(
            """(() => {
                const cards = Array.from(
                    document.querySelectorAll('#active-jobs-list .active-job-card')
                );
                const alpha = cards.find((c) => c.textContent.includes('M31 Alpha Track'));
                alpha.querySelector('.tray-cancel-btn').click();
            })()"""
        )
        browser.wait_for(
            """(() => {
                const cards = Array.from(
                    document.querySelectorAll('#active-jobs-list .active-job-card')
                );
                const alpha = cards.find((c) => c.textContent.includes('M31 Alpha Track'));
                const beta = cards.find((c) => c.textContent.includes('M31 Beta Track'));
                return (
                    alpha?.getAttribute('data-job-status') === 'cancelled'
                    && alpha?.getAttribute('data-sse-active') === 'false'
                    && beta?.getAttribute('data-job-status') === 'completed'
                    && beta?.getAttribute('data-sse-active') === 'false'
                );
            })()""",
            timeout=8.0,
        )

        assert browser.js_exceptions == []
        assert browser.console_errors == []
        assert browser.failed_same_origin_requests == []
    finally:
        alpha_release.set()
        browser.close()
        server.stop()
