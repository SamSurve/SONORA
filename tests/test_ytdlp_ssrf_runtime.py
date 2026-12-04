"""Runtime SSRF Protection Integration & Regression Tests (M16).

Verifies real installed yt-dlp handlers (RequestsRH, UrllibRH, RedirectHandler,
RequestDirector), urllib3 socket pinning, DNS rebinding TOCTOU protection,
native HLS segment validation, and external FFmpegFD initial-URL guarding
without silently swallowing ImportError/AttributeError.
"""

from __future__ import annotations

import socket
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
import requests
import urllib3
import yt_dlp
from yt_dlp.networking import Request as YtdlpRequest

from app.core.security import (
    InvalidURLException,
    SSRFSecurityException,
    safe_create_connection,
    validate_url,
)
from app.engine.ytdlp_engine import (
    _SafeUrllib3HTTPSConnection,
    build_ydl_options,
    execute_download,
    install_ssrf_redirect_protection,
)
from app.services.metadata_service import extract_metadata


@contextmanager
def _local_http_server(
    handler_cls: type[BaseHTTPRequestHandler],
) -> Iterator[tuple[ThreadingHTTPServer, int]]:
    """Starts an isolated localhost HTTP server for deterministic SSRF runtime tests."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
    server.daemon_threads = True
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server, port
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2.0)


@contextmanager
def _public_host_stub_to_local_port(
    hostname: str, local_port: int, stub_public_ip: str = "93.184.216.34"
) -> Iterator[None]:
    """Routes DNS for `hostname` to `stub_public_ip` and TCP dials to `127.0.0.1:local_port`.

    Leaves `is_ip_blocked`, `validate_url`, `validate_redirect`, and
    `safe_create_connection` CIDR checks 100% real so any connection to
    loopback/private/link-local IPs is still rejected at security boundaries.
    """
    orig_getaddrinfo = socket.getaddrinfo
    orig_sock_connect = socket.socket.connect
    orig_getpeername = socket.socket.getpeername
    orig_sock_close = socket.socket.close
    stubbed_sockets: dict[int, tuple[str, int]] = {}
    stub_lock = threading.Lock()

    def _stub_getaddrinfo(
        host: str, port: Any, family: int = 0, type: int = 0, proto: int = 0, flags: int = 0
    ) -> list[Any]:
        clean = host.strip("[]").rstrip(".") if isinstance(host, str) else host
        if clean == hostname:
            target_port = int(port) if port else local_port
            addr = (stub_public_ip, target_port)
            return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", addr)]
        return orig_getaddrinfo(host, port, family, type, proto, flags)

    def _stub_connect(self_sock: socket.socket, address: Any) -> None:
        if (
            isinstance(address, tuple)
            and len(address) >= 2
            and address[0] == stub_public_ip
            and int(address[1]) == local_port
        ):
            orig_sock_connect(self_sock, ("127.0.0.1", local_port))
            with stub_lock:
                stubbed_sockets[id(self_sock)] = (stub_public_ip, local_port)
            return
        return orig_sock_connect(self_sock, address)

    def _stub_getpeername(self_sock: socket.socket) -> Any:
        actual = orig_getpeername(self_sock)
        with stub_lock:
            mapped = stubbed_sockets.get(id(self_sock))
        if (
            mapped
            and isinstance(actual, tuple)
            and actual[0] == "127.0.0.1"
            and actual[1] == local_port
        ):
            return mapped
        return actual

    def _stub_close(self_sock: socket.socket) -> None:
        with stub_lock:
            stubbed_sockets.pop(id(self_sock), None)
        return orig_sock_close(self_sock)

    with (
        patch("socket.getaddrinfo", side_effect=_stub_getaddrinfo),
        patch.object(socket.socket, "connect", new=_stub_connect),
        patch.object(socket.socket, "getpeername", new=_stub_getpeername),
        patch.object(socket.socket, "close", new=_stub_close),
    ):
        yield


class TestInstalledYtdlpHandlerHooks:
    """Verifies real yt-dlp networking classes are hooked without silent suppression."""

    def test_install_ssrf_protection_hooks_real_installed_handlers(self) -> None:
        """All real yt-dlp request/redirect/socket handlers must be hooked cleanly."""
        import yt_dlp.networking._helper as ytdlp_helper
        import yt_dlp.networking._requests as ytdlp_requests
        import yt_dlp.networking._urllib as ytdlp_urllib
        from yt_dlp.downloader.external import FFmpegFD
        from yt_dlp.networking._requests import (
            RequestsHTTPAdapter,
            RequestsRH,
            RequestsSession,
        )
        from yt_dlp.networking._urllib import RedirectHandler, UrllibRH
        from yt_dlp.networking.common import RequestDirector

        install_ssrf_redirect_protection()

        assert hasattr(RedirectHandler, "_orig_redirect_request")
        assert hasattr(UrllibRH, "_orig_send")
        assert hasattr(RequestsRH, "_orig_send")
        assert hasattr(RequestsSession, "_orig_rebuild_method")
        assert hasattr(RequestsHTTPAdapter, "_orig_init_poolmanager")
        assert hasattr(RequestsHTTPAdapter, "_orig_proxy_manager_for")
        assert hasattr(RequestDirector, "_orig_send")
        assert hasattr(FFmpegFD, "_orig_call_downloader")
        assert ytdlp_helper.create_connection is safe_create_connection
        assert ytdlp_urllib.create_connection is safe_create_connection
        assert ytdlp_requests.create_connection is safe_create_connection

    def test_install_ssrf_protection_fails_closed_when_handler_missing(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Hook installation must fail loudly rather than passing silently on broken hooks."""
        import yt_dlp.networking._requests as ytdlp_requests

        monkeypatch.delattr(ytdlp_requests, "RequestsRH")
        with pytest.raises((ImportError, AttributeError, RuntimeError)):
            install_ssrf_redirect_protection()

    @pytest.mark.parametrize(
        "target_url",
        [
            "http://127.0.0.1:8000/internal",
            "http://localhost:8000/internal",
            "http://localhost./internal",
            "http://169.254.169.254/latest/meta-data/",
            "http://10.0.0.1/secret",
            "http://[::1]:8000/internal",
        ],
    )
    def test_requests_rh_presend_blocks_internal_targets(self, target_url: str) -> None:
        """RequestsRH (default highest-preference yt-dlp handler) blocks internal targets."""
        from yt_dlp.networking._requests import RequestsRH

        install_ssrf_redirect_protection()
        handler = RequestsRH(logger=MagicMock())
        try:
            with pytest.raises(SSRFSecurityException):
                handler.send(YtdlpRequest(target_url))
        finally:
            handler.close()

    def test_hooks_do_not_contaminate_unrelated_requests_or_urllib(self) -> None:
        """Standalone requests/urllib/urllib3 APIs outside yt-dlp remain unmodified."""
        import urllib.request

        install_ssrf_redirect_protection()

        assert not hasattr(urllib.request.HTTPRedirectHandler, "_orig_redirect_request")
        assert urllib3.util.connection.create_connection.__module__.startswith("urllib3")
        assert not hasattr(requests.Session, "_orig_rebuild_method")
        assert not hasattr(requests.adapters.HTTPAdapter, "_orig_init_poolmanager")
        assert not hasattr(requests.adapters.HTTPAdapter, "_orig_proxy_manager_for")

    def test_requests_http_adapter_proxy_manager_pins_safe_pools(self) -> None:
        """RequestsHTTPAdapter.proxy_manager_for must pin safe urllib3 connection pools."""
        from yt_dlp.networking._requests import RequestsHTTPAdapter

        from app.engine.ytdlp_engine import (
            _SafeUrllib3HTTPConnectionPool,
            _SafeUrllib3HTTPSConnectionPool,
        )

        install_ssrf_redirect_protection()
        adapter = RequestsHTTPAdapter()
        try:
            proxy_mgr = adapter.proxy_manager_for("http://proxy.example:8080")
            assert proxy_mgr.pool_classes_by_scheme["http"] is _SafeUrllib3HTTPConnectionPool
            assert proxy_mgr.pool_classes_by_scheme["https"] is _SafeUrllib3HTTPSConnectionPool
        finally:
            adapter.close()

    def test_requests_rh_blocks_ssrf_proxy_target(self) -> None:
        """RequestsRH blocks HTTP proxy connections targeting loopback/metadata IPs."""
        from yt_dlp.networking._requests import RequestsRH

        install_ssrf_redirect_protection()
        handler = RequestsRH(logger=MagicMock(), proxies={"http": "http://127.0.0.1:8080"})
        try:
            public_dns = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 80))]
            with patch("socket.getaddrinfo", return_value=public_dns):
                with pytest.raises(SSRFSecurityException):
                    handler.send(YtdlpRequest("http://public.example/audio.mp3"))
        finally:
            handler.close()

    def test_trailing_dot_internal_fqdns_rejected(self) -> None:
        """Trailing-dot internal hostnames (localhost., app.local.) must be rejected."""
        with pytest.raises(SSRFSecurityException, match="internal/local domain forbidden"):
            validate_url("http://localhost./admin", resolve_dns=False)
        with pytest.raises(SSRFSecurityException, match="internal/local domain forbidden"):
            validate_url("http://metadata.internal./latest", resolve_dns=False)

    def test_safe_create_connection_handles_urllib3_defaults(self) -> None:
        """safe_create_connection accepts socket_options and _GLOBAL_DEFAULT_TIMEOUT."""
        mock_sock = MagicMock()
        with patch(
            "socket.getaddrinfo",
            return_value=[
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))
            ],
        ), patch("socket.socket", return_value=mock_sock):
            mock_sock.getpeername.return_value = ("93.184.216.34", 443)
            sock = safe_create_connection(
                ("example.com", 443),
                timeout=socket._GLOBAL_DEFAULT_TIMEOUT,  # type: ignore[arg-type]
                socket_options=[(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)],
            )
            assert sock is mock_sock
            mock_sock.setsockopt.assert_called_once_with(
                socket.IPPROTO_TCP, socket.TCP_NODELAY, 1
            )
            mock_sock.settimeout.assert_not_called()

    def test_post_connect_peer_ip_check_rejects_blocked_peer(self) -> None:
        """Post-connect getpeername check rejects and closes socket if peer IP is private."""
        mock_sock = MagicMock()
        mock_sock.getpeername.return_value = ("127.0.0.1", 443)
        with patch(
            "socket.getaddrinfo",
            return_value=[
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))
            ],
        ), patch("socket.socket", return_value=mock_sock):
            with pytest.raises(SSRFSecurityException, match="Connected peer IP rejected"):
                safe_create_connection(("example.com", 443))
            mock_sock.close.assert_called_once()

    def test_safe_urllib3_https_connection_preserves_sni_and_blocks_private(self) -> None:
        """Scoped HTTPSConnection connects via safe_create_connection keeping hostname for SNI."""
        conn = _SafeUrllib3HTTPSConnection("public.example", 443)
        assert conn.host == "public.example"

        mock_sock = MagicMock()
        mock_sock.getpeername.return_value = ("93.184.216.34", 443)
        with patch(
            "socket.getaddrinfo",
            return_value=[
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))
            ],
        ), patch("socket.socket", return_value=mock_sock):
            sock = conn._new_conn()
            assert sock is mock_sock
            assert conn.host == "public.example"

        blocked_conn = _SafeUrllib3HTTPSConnection("127.0.0.1", 443)
        with pytest.raises(SSRFSecurityException):
            blocked_conn._new_conn()


class TestRuntimeRedirectAndRebindingProtection:
    """End-to-end runtime verification using real YoutubeDL and local HTTP servers."""

    @pytest.mark.parametrize("compat_opts", [[], ["prefer-legacy-http-handler"]])
    def test_runtime_blocks_http_302_redirect_to_localhost(
        self, compat_opts: list[str]
    ) -> None:
        """Both RequestsRH and UrllibRH abort 302 redirects to 127.0.0.1 with 0 target hits."""
        install_ssrf_redirect_protection()
        secret_hits = 0
        redirector_hits = 0

        class SecretHandler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                nonlocal secret_hits
                secret_hits += 1
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"TOP_SECRET")

            def log_message(self, format: str, *args: object) -> None:
                return

        with _local_http_server(SecretHandler) as (_, secret_port):

            class RedirectorHandler(BaseHTTPRequestHandler):
                def do_GET(self) -> None:  # noqa: N802
                    nonlocal redirector_hits
                    redirector_hits += 1
                    self.send_response(302)
                    self.send_header("Location", f"http://127.0.0.1:{secret_port}/secret")
                    self.send_header("Content-Length", "0")
                    self.end_headers()

                def log_message(self, format: str, *args: object) -> None:
                    return

            with _local_http_server(RedirectorHandler) as (_, redir_port):
                ydl_opts: dict[str, Any] = {
                    "quiet": True,
                    "no_warnings": True,
                    "allowed_protocols": ["http", "https"],
                }
                if compat_opts:
                    ydl_opts["compat_opts"] = compat_opts

                with _public_host_stub_to_local_port("public.example", redir_port):
                    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                        with pytest.raises(SSRFSecurityException):
                            ydl.urlopen(f"http://public.example:{redir_port}/track")

        assert secret_hits == 0
        # Confirms RequestDirector stopped on the SSRF violation without falling back to UrllibRH
        assert redirector_hits == 1

    @pytest.mark.parametrize(
        "evil_location",
        [
            "http://10.0.0.1/internal",
            "http://192.168.1.50/router",
            "http://169.254.169.254/latest/meta-data/",
            "http://[::1]:8080/internal",
            "http://localhost:8080/admin",
            "//127.0.0.1:8080/protocol-relative",
            "file:///etc/passwd",
        ],
    )
    def test_runtime_requests_rh_blocks_blocked_redirect_targets(
        self, evil_location: str
    ) -> None:
        """RequestsRH blocks redirects to RFC1918, metadata, loopback, and file schemes."""
        install_ssrf_redirect_protection()

        class EvilRedirectHandler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                self.send_response(302)
                self.send_header("Location", evil_location)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, format: str, *args: object) -> None:
                return

        with _local_http_server(EvilRedirectHandler) as (_, redir_port):
            with _public_host_stub_to_local_port("public.example", redir_port):
                with yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True}) as ydl:
                    with pytest.raises((SSRFSecurityException, InvalidURLException)):
                        ydl.urlopen(f"http://public.example:{redir_port}/audio")

    @pytest.mark.parametrize("compat_opts", [[], ["prefer-legacy-http-handler"]])
    def test_runtime_blocks_dns_rebinding_toctou(self, compat_opts: list[str]) -> None:
        """Simulates TOCTOU DNS flip (preflight public IP -> socket-time 127.0.0.1) in YoutubeDL."""
        install_ssrf_redirect_protection()
        rebound_hits = 0

        class VictimHandler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                nonlocal rebound_hits
                rebound_hits += 1
                self.send_response(200)
                self.end_headers()

            def log_message(self, format: str, *args: object) -> None:
                return

        with _local_http_server(VictimHandler) as (_, victim_port):
            call_count = 0
            orig_getaddrinfo = socket.getaddrinfo

            def _flipping_getaddrinfo(
                host: str, port: Any, family: int = 0, type: int = 0, proto: int = 0, flags: int = 0
            ) -> list[Any]:
                nonlocal call_count
                clean = host.strip("[]").rstrip(".") if isinstance(host, str) else host
                if clean == "rebind.example":
                    call_count += 1
                    target_port = int(port) if port else victim_port
                    ip = "93.184.216.34" if call_count == 1 else "127.0.0.1"
                    return [
                        (
                            socket.AF_INET,
                            socket.SOCK_STREAM,
                            socket.IPPROTO_TCP,
                            "",
                            (ip, target_port),
                        )
                    ]
                return orig_getaddrinfo(host, port, family, type, proto, flags)

            ydl_opts: dict[str, Any] = {"quiet": True, "no_warnings": True}
            if compat_opts:
                ydl_opts["compat_opts"] = compat_opts

            with patch("socket.getaddrinfo", side_effect=_flipping_getaddrinfo):
                with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                    with pytest.raises(SSRFSecurityException, match="DNS rebinding"):
                        ydl.urlopen(f"http://rebind.example:{victim_port}/stream")

        assert call_count >= 2
        assert rebound_hits == 0

    def test_runtime_hls_native_blocks_internal_segment_ssrf(self, tmp_path: Path) -> None:
        """Native HlsFD enabled by build_ydl_options blocks private URIs in .m3u8 manifests."""
        install_ssrf_redirect_protection()
        segment_hits = 0
        manifest_hits = 0

        class SecretSegmentHandler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                nonlocal segment_hits
                segment_hits += 1
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"SECRET_SEGMENT")

            def log_message(self, format: str, *args: object) -> None:
                return

        with _local_http_server(SecretSegmentHandler) as (_, seg_port):

            class ManifestHandler(BaseHTTPRequestHandler):
                def do_GET(self) -> None:  # noqa: N802
                    nonlocal manifest_hits
                    manifest_hits += 1
                    body = (
                        "#EXTM3U\n"
                        "#EXT-X-VERSION:3\n"
                        "#EXT-X-TARGETDURATION:10\n"
                        "#EXTINF:10.0,\n"
                        f"http://127.0.0.1:{seg_port}/internal.ts\n"
                        "#EXT-X-ENDLIST\n"
                    ).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/vnd.apple.mpegurl")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)

                def log_message(self, format: str, *args: object) -> None:
                    return

            with _local_http_server(ManifestHandler) as (_, manifest_port):
                opts = build_ydl_options(
                    job_id="hls_ssrf_test",
                    temp_dir=tmp_path,
                    target_format="mp3_320",
                )
                assert opts.get("hls_prefer_native") is True

                from yt_dlp.downloader.hls import HlsFD

                with _public_host_stub_to_local_port("public.example", manifest_port):
                    with yt_dlp.YoutubeDL(opts) as ydl:
                        fd = HlsFD(ydl, ydl.params)
                        info_dict = {
                            "id": "hls1",
                            "title": "HLS Test",
                            "ext": "mp4",
                            "url": f"http://public.example:{manifest_port}/playlist.m3u8",
                            "protocol": "m3u8_native",
                        }
                        with pytest.raises(SSRFSecurityException):
                            fd.real_download(str(tmp_path / "out.mp4"), info_dict)

        assert manifest_hits == 1
        assert segment_hits == 0

    def test_ffmpeg_fd_rejects_direct_ssrf_url_before_process_spawn(
        self, tmp_path: Path
    ) -> None:
        """FFmpegFD wrapper rejects direct SSRF/non-HTTP URLs before spawning external ffmpeg."""
        from yt_dlp.downloader.external import FFmpegFD

        install_ssrf_redirect_protection()
        with yt_dlp.YoutubeDL({"quiet": True}) as ydl, patch(
            "yt_dlp.downloader.external.Popen"
        ) as mock_popen:
            fd = FFmpegFD(ydl, ydl.params)
            for bad_url in (
                "http://169.254.169.254/latest/meta-data/",
                "http://127.0.0.1:8000/stream.m3u8",
                "rtsp://192.168.1.10/live",
            ):
                with pytest.raises((SSRFSecurityException, InvalidURLException)):
                    fd.real_download(
                        str(tmp_path / "out.mp4"),
                        {
                            "id": "ff1",
                            "title": "FFmpeg Test",
                            "ext": "mp4",
                            "url": bad_url,
                            "protocol": "m3u8",
                        },
                    )
            mock_popen.assert_not_called()

    def test_ffmpeg_fd_blocks_public_remote_http_handoff_before_process_spawn(
        self, tmp_path: Path
    ) -> None:
        """FFmpegFD refuses remote HTTP/HTTPS URLs even for public hosts."""
        from yt_dlp.downloader.external import FFmpegFD

        install_ssrf_redirect_protection()
        public_dns = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]
        with (
            patch("socket.getaddrinfo", return_value=public_dns),
            yt_dlp.YoutubeDL({"quiet": True}) as ydl,
            patch("yt_dlp.downloader.external.Popen") as mock_popen,
        ):
            fd = FFmpegFD(ydl, ydl.params)
            for remote_url in (
                "https://public.example/live/master.m3u8",
                "http://public.example:8080/redirect_or_stream.mp4",
                "//public.example/protocol_relative.mp4",
            ):
                with pytest.raises(SSRFSecurityException):
                    fd.real_download(
                        str(tmp_path / "out.mp4"),
                        {
                            "id": "ff_pub",
                            "title": "Public Remote",
                            "ext": "mp4",
                            "url": remote_url,
                            "protocol": "m3u8",
                        },
                    )
            with pytest.raises((SSRFSecurityException, InvalidURLException)):
                fd.real_download(
                    str(tmp_path / "out.mp4"),
                    {
                        "id": "ff_file",
                        "title": "File URI",
                        "ext": "mp4",
                        "url": "file:///C:/Windows/win.ini",
                        "protocol": "m3u8",
                    },
                )
            mock_popen.assert_not_called()

    def test_ffmpeg_fd_blocks_remote_fragment_urls_before_process_spawn(
        self, tmp_path: Path
    ) -> None:
        """FFmpegFD blocks remote fragment URLs even when top-level input is local."""
        from yt_dlp.downloader.external import FFmpegFD

        install_ssrf_redirect_protection()
        local_src = tmp_path / "local.mp4"
        local_src.write_bytes(b"local")
        with yt_dlp.YoutubeDL({"quiet": True}) as ydl, patch(
            "yt_dlp.downloader.external.Popen"
        ) as mock_popen:
            fd = FFmpegFD(ydl, ydl.params)
            with pytest.raises(SSRFSecurityException):
                fd.real_download(
                    str(tmp_path / "out.mp4"),
                    {
                        "id": "ff_frag",
                        "title": "Fragment SSRF",
                        "ext": "mp4",
                        "url": str(local_src),
                        "fragments": [{"url": "https://public.example/seg1.ts"}],
                    },
                )
            mock_popen.assert_not_called()

    def test_runtime_hls_fallback_to_ffmpeg_fd_is_blocked_with_zero_segment_hits(
        self, tmp_path: Path
    ) -> None:
        """When HlsFD falls back to FFmpegFD (e.g. live HLS), external ffmpeg is blocked."""
        from yt_dlp.downloader.hls import HlsFD

        install_ssrf_redirect_protection()
        segment_hits = 0

        class SecretSegmentHandler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                nonlocal segment_hits
                segment_hits += 1
                self.send_response(200)
                self.end_headers()

            def log_message(self, format: str, *args: object) -> None:
                return

        with _local_http_server(SecretSegmentHandler) as (_, seg_port):

            class LiveManifestHandler(BaseHTTPRequestHandler):
                def do_GET(self) -> None:  # noqa: N802
                    body = (
                        "#EXTM3U\n"
                        "#EXT-X-VERSION:3\n"
                        "#EXTINF:10.0,\n"
                        f"http://127.0.0.1:{seg_port}/live_secret.ts\n"
                    ).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/vnd.apple.mpegurl")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)

                def log_message(self, format: str, *args: object) -> None:
                    return

            with _local_http_server(LiveManifestHandler) as (_, manifest_port):
                opts = build_ydl_options(
                    job_id="hls_live_fallback",
                    temp_dir=tmp_path,
                    target_format="mp3_320",
                )
                with (
                    _public_host_stub_to_local_port("public.example", manifest_port),
                    patch("yt_dlp.downloader.external.Popen") as mock_popen,
                    yt_dlp.YoutubeDL(opts) as ydl,
                ):
                    fd = HlsFD(ydl, ydl.params)
                    info_dict = {
                        "id": "hls_live",
                        "title": "Live HLS",
                        "ext": "mp4",
                        "url": f"http://public.example:{manifest_port}/live.m3u8",
                        "protocol": "m3u8",
                        "is_live": True,
                    }
                    with pytest.raises(SSRFSecurityException):
                        fd.real_download(str(tmp_path / "out.mp4"), info_dict)
                    mock_popen.assert_not_called()

        assert segment_hits == 0

    def test_ffmpeg_fd_allows_local_file_and_pipe_inputs(self, tmp_path: Path) -> None:
        """FFmpegFD continues permitting local filesystem paths and pipe inputs."""
        from yt_dlp.downloader.external import FFmpegFD

        install_ssrf_redirect_protection()
        local_media = tmp_path / "local_input.mp4"
        local_media.write_bytes(b"dummy")

        mock_proc = MagicMock()
        mock_proc.__enter__.return_value = mock_proc
        mock_proc.__exit__.return_value = False
        mock_proc.wait.return_value = 0

        with (
            patch("yt_dlp.downloader.external.Popen", return_value=mock_proc) as mock_popen,
            yt_dlp.YoutubeDL({"quiet": True}) as ydl,
        ):
            fd = FFmpegFD(ydl, ydl.params)
            for safe_input in (str(local_media), "-", "pipe:0"):
                out_path = tmp_path / "out.mp4"
                rc = fd._call_downloader(
                    str(out_path),
                    {
                        "id": "local_ok",
                        "title": "Local OK",
                        "ext": "mp4",
                        "url": safe_input,
                    },
                )
                assert rc == 0
            assert mock_popen.call_count == 3

    def test_safe_native_http_and_hls_downloads_succeed_without_ffmpeg_fd(
        self, tmp_path: Path
    ) -> None:
        """Supported remote HTTP and VOD HLS streams download via native Python FDs."""
        install_ssrf_redirect_protection()
        opts = build_ydl_options(
            job_id="native_safe_dl",
            temp_dir=tmp_path,
            target_format="mp3_320",
        )
        assert opts.get("hls_prefer_native") is True
        assert opts.get("external_downloader") == "native"

        class SafeMediaHandler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                if self.path == "/vod.m3u8":
                    body = (
                        b"#EXTM3U\n"
                        b"#EXT-X-VERSION:3\n"
                        b"#EXT-X-TARGETDURATION:1\n"
                        b"#EXTINF:1.0,\n"
                        b"/seg0.ts\n"
                        b"#EXT-X-ENDLIST\n"
                    )
                    ctype = "application/vnd.apple.mpegurl"
                else:
                    body = b"SAFE_NATIVE_SEGMENT_BYTES"
                    ctype = "application/octet-stream"
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args: object) -> None:
                return

        with _local_http_server(SafeMediaHandler) as (_, port):
            with (
                _public_host_stub_to_local_port("public.example", port),
                patch("yt_dlp.downloader.external.Popen") as mock_popen,
                yt_dlp.YoutubeDL(opts) as ydl,
            ):
                from yt_dlp.downloader.hls import HlsFD
                from yt_dlp.downloader.http import HttpFD

                http_out = tmp_path / "direct.bin"
                http_ok = HttpFD(ydl, ydl.params).real_download(
                    str(http_out),
                    {
                        "id": "d1",
                        "title": "Direct",
                        "ext": "bin",
                        "url": f"http://public.example:{port}/direct.bin",
                    },
                )
                assert http_ok is True
                assert http_out.read_bytes() == b"SAFE_NATIVE_SEGMENT_BYTES"

                hls_out = tmp_path / "vod.mp4"
                hls_ok = HlsFD(ydl, ydl.params).real_download(
                    str(hls_out),
                    {
                        "id": "h1",
                        "title": "VOD HLS",
                        "ext": "mp4",
                        "url": f"http://public.example:{port}/vod.m3u8",
                        "protocol": "m3u8_native",
                    },
                )
                assert hls_ok is True
                assert hls_out.read_bytes() == b"SAFE_NATIVE_SEGMENT_BYTES"
                mock_popen.assert_not_called()

    def test_metadata_service_propagates_redirect_ssrf(self) -> None:
        """extract_metadata propagates SSRFSecurityException raised during HTTP redirects."""
        redirector_hits = 0

        class RedirectorHandler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                nonlocal redirector_hits
                redirector_hits += 1
                self.send_response(302)
                self.send_header("Location", "http://169.254.169.254/latest/meta-data/")
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, format: str, *args: object) -> None:
                return

        with _local_http_server(RedirectorHandler) as (_, redir_port):
            with _public_host_stub_to_local_port("public.example", redir_port):
                with pytest.raises(SSRFSecurityException):
                    extract_metadata(f"http://public.example:{redir_port}/page")

        assert redirector_hits == 1

    def test_execute_download_blocks_redirect_ssrf(self, tmp_path: Path) -> None:
        """execute_download propagates SSRFSecurityException immediately on blocked redirects."""
        redirector_hits = 0

        class RedirectorHandler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                nonlocal redirector_hits
                redirector_hits += 1
                self.send_response(302)
                self.send_header("Location", "http://127.0.0.1:8000/internal.mp3")
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, format: str, *args: object) -> None:
                return

        with _local_http_server(RedirectorHandler) as (_, redir_port):
            with _public_host_stub_to_local_port("public.example", redir_port):
                with pytest.raises(SSRFSecurityException):
                    execute_download(
                        job_id="dl_ssrf_redir",
                        url=f"http://public.example:{redir_port}/track.mp3",
                        temp_dir=tmp_path,
                    )

        assert redirector_hits == 1
