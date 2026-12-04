"""Comprehensive Automated Test Suite for SSRF Defense & DNS Rebinding Mitigation (SEC-02).

Validates:
1. Public hostname with public IP -> allowed.
2. Public hostname with private IP -> rejected.
3. TOCTOU DNS rebinding (preflight public, socket connect private) -> rejected.
4. IPv4 loopback variations (127.0.0.1, 127.255.255.254) -> rejected.
5. IPv6 loopback variations (::1, ::ffff:127.0.0.1) -> rejected.
6. RFC1918 private IPv4 (10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16) -> rejected.
7. Link-local addresses (169.254.169.254, fe80::1) -> rejected.
8. Cloud metadata targets (169.254.169.254, fd00:ec2::254) -> rejected.
9. Redirect from public host to private host -> rejected.
10. Multi-IP DNS resolution containing a private address -> rejected.
11. Obfuscated IP representations (DWORD, Octal, Hex) -> rejected.
12. Safe socket connection factory pinning in yt-dlp networking layer.
"""

import socket
from unittest.mock import MagicMock, patch

import pytest

from app.core.security import (
    InvalidURLException,
    SSRFSecurityException,
    is_ip_blocked,
    safe_create_connection,
    validate_redirect,
    validate_url,
)
from app.engine.ytdlp_engine import install_ssrf_redirect_protection


class TestSSRFAndDnsRebinding:
    """Deterministic security tests for SSRF and DNS rebinding mitigation."""

    def test_public_hostname_allowed(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Verifies public hostname resolving to public IP is permitted."""
        mock_addrinfo = [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))
        ]
        monkeypatch.setattr(socket, "getaddrinfo", lambda *args, **kwargs: mock_addrinfo)

        is_valid, url, ips = validate_url("https://example.com/audio.mp3", resolve_dns=True)
        assert is_valid is True
        assert "93.184.216.34" in ips

    def test_public_hostname_resolving_to_private_ip_rejected(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Verifies domain resolving to private IP is blocked during validation."""
        mock_addrinfo = [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.168.1.50", 443))
        ]
        monkeypatch.setattr(socket, "getaddrinfo", lambda *args, **kwargs: mock_addrinfo)

        with pytest.raises(SSRFSecurityException, match="restricted/private IP"):
            validate_url("https://malicious-domain.com/track", resolve_dns=True)

    def test_dns_rebinding_toctou_socket_connection_rejected(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Simulates TOCTOU DNS rebinding: preflight public IP, socket-time resolution private."""
        # Preflight passes with public IP
        monkeypatch.setattr(
            socket,
            "getaddrinfo",
            lambda host, port, *args, **kwargs: [
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))
            ],
        )
        is_valid, _, _ = validate_url("https://rebind.attacker.com/song", resolve_dns=True)
        assert is_valid is True

        # Now DNS rebinds to 127.0.0.1 at socket connect time
        monkeypatch.setattr(
            socket,
            "getaddrinfo",
            lambda host, port, *args, **kwargs: [
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port))
            ],
        )

        mock_socket_func = MagicMock()
        with pytest.raises(SSRFSecurityException, match="DNS rebinding / SSRF attempt blocked"):
            safe_create_connection(
                ("rebind.attacker.com", 443),
                _create_socket_func=mock_socket_func,
            )
        # Socket connect must NEVER have been called
        mock_socket_func.assert_not_called()

    @pytest.mark.parametrize(
        "ip_str",
        [
            "127.0.0.1",
            "127.0.0.2",
            "127.255.255.254",
            "0.0.0.0",
        ],
    )
    def test_ipv4_loopback_rebinding_rejected(
        self, monkeypatch: pytest.MonkeyPatch, ip_str: str
    ) -> None:
        """Verifies all IPv4 loopback / current network variations are blocked."""
        monkeypatch.setattr(
            socket,
            "getaddrinfo",
            lambda host, port, *args, **kwargs: [
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip_str, port))
            ],
        )
        mock_socket_func = MagicMock()
        with pytest.raises(SSRFSecurityException):
            safe_create_connection(
                ("loopback.example.com", 80),
                _create_socket_func=mock_socket_func,
            )
        mock_socket_func.assert_not_called()

    @pytest.mark.parametrize(
        "ip_str",
        [
            "::1",
            "::ffff:127.0.0.1",
            "::ffff:192.168.1.1",
            "::",
        ],
    )
    def test_ipv6_loopback_and_mapped_rebinding_rejected(
        self, monkeypatch: pytest.MonkeyPatch, ip_str: str
    ) -> None:
        """Verifies IPv6 loopback and IPv4-mapped IPv6 restricted addresses are blocked."""
        monkeypatch.setattr(
            socket,
            "getaddrinfo",
            lambda host, port, *args, **kwargs: [
                (socket.AF_INET6, socket.SOCK_STREAM, 6, "", (ip_str, port))
            ],
        )
        mock_socket_func = MagicMock()
        with pytest.raises(SSRFSecurityException):
            safe_create_connection(
                ("ipv6-loopback.example.com", 80),
                _create_socket_func=mock_socket_func,
            )
        mock_socket_func.assert_not_called()

    @pytest.mark.parametrize(
        "ip_str",
        [
            "10.0.0.1",
            "10.254.0.1",
            "172.16.0.1",
            "172.31.255.254",
            "192.168.0.1",
            "192.168.254.254",
        ],
    )
    def test_rfc1918_private_rebinding_rejected(
        self, monkeypatch: pytest.MonkeyPatch, ip_str: str
    ) -> None:
        """Verifies RFC 1918 private IPv4 networks are blocked at socket creation."""
        monkeypatch.setattr(
            socket,
            "getaddrinfo",
            lambda host, port, *args, **kwargs: [
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip_str, port))
            ],
        )
        mock_socket_func = MagicMock()
        with pytest.raises(SSRFSecurityException):
            safe_create_connection(
                ("private.example.com", 80),
                _create_socket_func=mock_socket_func,
            )
        mock_socket_func.assert_not_called()

    @pytest.mark.parametrize(
        "ip_str",
        [
            "169.254.1.1",
            "169.254.169.254",
            "fe80::1",
            "fe80::dead:beef",
        ],
    )
    def test_link_local_rebinding_rejected(
        self, monkeypatch: pytest.MonkeyPatch, ip_str: str
    ) -> None:
        """Verifies link-local IPv4 and IPv6 addresses are blocked."""
        af = socket.AF_INET6 if ":" in ip_str else socket.AF_INET
        monkeypatch.setattr(
            socket,
            "getaddrinfo",
            lambda host, port, *args, **kwargs: [
                (af, socket.SOCK_STREAM, 6, "", (ip_str, port))
            ],
        )
        mock_socket_func = MagicMock()
        with pytest.raises(SSRFSecurityException):
            safe_create_connection(
                ("linklocal.example.com", 80),
                _create_socket_func=mock_socket_func,
            )
        mock_socket_func.assert_not_called()

    @pytest.mark.parametrize(
        "ip_str",
        [
            "169.254.169.254",
            "fd00:ec2::254",
            "fc00::1",
        ],
    )
    def test_cloud_metadata_and_ula_rejected(
        self, monkeypatch: pytest.MonkeyPatch, ip_str: str
    ) -> None:
        """Verifies cloud metadata and IPv6 ULA (RFC 4193) endpoints are rejected."""
        af = socket.AF_INET6 if ":" in ip_str else socket.AF_INET
        monkeypatch.setattr(
            socket,
            "getaddrinfo",
            lambda host, port, *args, **kwargs: [
                (af, socket.SOCK_STREAM, 6, "", (ip_str, port))
            ],
        )
        mock_socket_func = MagicMock()
        with pytest.raises(SSRFSecurityException):
            safe_create_connection(
                ("metadata.attacker.com", 80),
                _create_socket_func=mock_socket_func,
            )
        mock_socket_func.assert_not_called()

    def test_redirect_from_public_to_private_rejected(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Verifies redirect following validates new location against SSRF boundaries."""
        # Initial URL is public
        current_url = "https://public.example.com/track"
        # Redirect location points to internal IP
        location_header = "http://127.0.0.1:8000/internal-stream"

        with pytest.raises(SSRFSecurityException):
            validate_redirect(current_url, location_header)

    def test_redirect_relative_to_private_rejected(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Verifies relative redirect resolving to private endpoint is rejected."""
        monkeypatch.setattr(
            socket,
            "getaddrinfo",
            lambda host, port, *args, **kwargs: [
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.5", port))
            ],
        )
        current_url = "https://internal-service.local/track"
        with pytest.raises(SSRFSecurityException):
            validate_redirect(current_url, "/secret-data")

    def test_multiple_ip_resolution_with_one_private_rejected(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Verifies dual-homed DNS response containing any private IP is rejected."""
        mock_addrinfo = [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443)),
        ]
        monkeypatch.setattr(socket, "getaddrinfo", lambda *args, **kwargs: mock_addrinfo)

        mock_socket_func = MagicMock()
        with pytest.raises(SSRFSecurityException, match="DNS rebinding / SSRF attempt blocked"):
            safe_create_connection(
                ("dual-homed.example.com", 443),
                _create_socket_func=mock_socket_func,
            )
        mock_socket_func.assert_not_called()

    def test_direct_ip_literal_validation(self) -> None:
        """Verifies direct IP literals are checked without DNS resolution."""
        assert is_ip_blocked("127.0.0.1") is True
        assert is_ip_blocked("10.1.2.3") is True
        assert is_ip_blocked("169.254.169.254") is True
        assert is_ip_blocked("::1") is True
        assert is_ip_blocked("fe80::1") is True
        assert is_ip_blocked("8.8.8.8") is False
        assert is_ip_blocked("1.1.1.1") is False

    @pytest.mark.parametrize(
        "bad_host",
        [
            "2130706433",  # DWORD for 127.0.0.1
            "0x7f000001",  # Hex for 127.0.0.1
            "0177.0.0.1",  # Octal octet
            "localhost",
            "service.local",
            "corp.internal",
            "router.lan",
        ],
    )
    def test_obfuscated_and_internal_hostnames_rejected(self, bad_host: str) -> None:
        """Verifies obfuscated IP notations and internal TLDs are rejected."""
        with pytest.raises((SSRFSecurityException, InvalidURLException)):
            validate_url(f"http://{bad_host}/media", resolve_dns=False)

    def test_safe_create_connection_success_with_public_ip(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Verifies safe_create_connection connects successfully to public destination."""
        mock_addrinfo = [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))
        ]
        monkeypatch.setattr(socket, "getaddrinfo", lambda *args, **kwargs: mock_addrinfo)

        mock_sock = MagicMock()
        mock_socket_func = MagicMock(return_value=mock_sock)

        sock = safe_create_connection(
            ("example.com", 443),
            timeout=10.0,
            _create_socket_func=mock_socket_func,
        )
        assert sock == mock_sock
        mock_socket_func.assert_called_once()
        called_ip_addr = mock_socket_func.call_args[0][0]
        assert called_ip_addr[4][0] == "93.184.216.34"

    def test_ytdlp_networking_hook_integration(self) -> None:
        """Verifies install_ssrf_redirect_protection wires safe_create_connection into yt-dlp."""
        install_ssrf_redirect_protection()

        import yt_dlp.networking._helper as ytdlp_helper
        import yt_dlp.networking._urllib as ytdlp_urllib

        assert ytdlp_helper.create_connection == safe_create_connection
        assert ytdlp_urllib.create_connection == safe_create_connection


class TestProtocolAndFormatValidation:
    """Tests for URL scheme and structure sanitization."""

    def test_empty_or_non_string_urls(self) -> None:
        with pytest.raises(InvalidURLException):
            validate_url("", resolve_dns=False)
        with pytest.raises(InvalidURLException):
            validate_url(None, resolve_dns=False)  # type: ignore[arg-type]

    def test_unsupported_protocols(self) -> None:
        unsupported = [
            "file:///etc/passwd",
            "file:///C:/Windows/System32/drivers/etc/hosts",
            "gopher://127.0.0.1:70/_",
            "ftp://files.example.com/music.mp3",
            "data:text/plain;base64,SGVsbG8=",
            "dict://127.0.0.1:2628/",
            "ldap://127.0.0.1:389/",
        ]
        for url in unsupported:
            with pytest.raises(InvalidURLException, match="Unsupported protocol scheme"):
                validate_url(url, resolve_dns=False)

    def test_missing_hostname(self) -> None:
        with pytest.raises(InvalidURLException, match="valid hostname"):
            validate_url("http://", resolve_dns=False)


class TestIPLiteralAndObfuscationRejection:
    """Tests detecting direct IP literals, DWORD, Octal, and Hex obfuscation."""

    def test_ipv4_loopback_literals(self) -> None:
        loopbacks = [
            "http://127.0.0.1",
            "http://127.0.0.2:8000",
            "http://127.255.255.254/secret",
        ]
        for url in loopbacks:
            with pytest.raises(SSRFSecurityException, match="Forbidden private/loopback"):
                validate_url(url, resolve_dns=True)

    def test_ipv4_private_rfc1918_literals(self) -> None:
        privates = [
            "http://10.0.0.1/",
            "http://10.254.254.1/data",
            "http://172.16.0.1/",
            "http://172.31.255.255/",
            "http://192.168.0.1/",
            "http://192.168.1.254:3000",
        ]
        for url in privates:
            with pytest.raises(SSRFSecurityException, match="Forbidden private/loopback"):
                validate_url(url, resolve_dns=True)

    def test_ipv4_link_local_cloud_metadata(self) -> None:
        link_locals = [
            "http://169.254.169.254/latest/meta-data/",
            "http://169.254.0.1/",
        ]
        for url in link_locals:
            with pytest.raises(SSRFSecurityException, match="Forbidden private/loopback"):
                validate_url(url, resolve_dns=True)

    def test_carrier_grade_nat_literals(self) -> None:
        cgnats = [
            "http://100.64.0.1/",
            "http://100.127.255.254/",
        ]
        for url in cgnats:
            with pytest.raises(SSRFSecurityException, match="Forbidden private/loopback"):
                validate_url(url, resolve_dns=True)

    def test_ipv6_loopback_and_private(self) -> None:
        ipv6_blocked = [
            "http://[::1]/",
            "http://[0:0:0:0:0:0:0:1]/",
            "http://[fc00::1]/",
            "http://[fe80::1]/",
            "http://[fec0::1]/",
            "http://[::ffff:127.0.0.1]/",
        ]
        for url in ipv6_blocked:
            with pytest.raises(SSRFSecurityException, match="Forbidden private/loopback"):
                validate_url(url, resolve_dns=True)

    def test_dword_ip_obfuscation(self) -> None:
        # 2130706433 is integer decimal for 127.0.0.1
        with pytest.raises(SSRFSecurityException, match="Obfuscated numeric IP literal"):
            validate_url("http://2130706433/", resolve_dns=False)

    def test_hex_ip_obfuscation(self) -> None:
        # 0x7f000001 is hex for 127.0.0.1
        with pytest.raises(SSRFSecurityException, match="Obfuscated hexadecimal IP literal"):
            validate_url("http://0x7f000001/", resolve_dns=False)

    def test_octal_ip_obfuscation(self) -> None:
        # 0177.0.0.1 has octal 0177 for 127
        with pytest.raises(SSRFSecurityException, match="Obfuscated octal/hex octet"):
            validate_url("http://0177.0.0.1/", resolve_dns=False)


class TestInternalHostnames:
    """Tests rejecting internal domain suffixes and localhost variants."""

    def test_localhost_variants(self) -> None:
        hosts = [
            "http://localhost/",
            "http://localhost:5000/download",
            "http://sub.localhost/",
            "http://app.local/",
            "http://metadata.internal/",
            "http://printer.lan/",
            "http://nas.home/",
            "http://intranet.corp/",
        ]
        for url in hosts:
            with pytest.raises(SSRFSecurityException, match="internal/local domain forbidden"):
                validate_url(url, resolve_dns=False)


class TestDNSPreFlightAndRebinding:
    """Tests pre-flight DNS resolution and TOCTOU rebinding protection."""

    def test_domain_resolving_to_private_ip(self) -> None:
        # Simulate a domain that resolves to 10.0.0.5 or 127.0.0.1
        mock_addrinfo = [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 80)),
        ]
        with patch("socket.getaddrinfo", return_value=mock_addrinfo):
            with pytest.raises(SSRFSecurityException, match="resolved to restricted/private IP"):
                validate_url("http://evil-rebinding-domain.com/track", resolve_dns=True)

    def test_domain_resolving_to_mixed_ips_one_private(self) -> None:
        # If any IP in the DNS A/AAAA records is private, abort
        mock_addrinfo = [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 80)),  # benign
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.168.1.50", 80)),  # private trap
        ]
        with patch("socket.getaddrinfo", return_value=mock_addrinfo):
            with pytest.raises(SSRFSecurityException, match="resolved to restricted/private IP"):
                validate_url("http://dual-homed-trap.com/track", resolve_dns=True)

    def test_valid_public_domain(self) -> None:
        # Mocking benign DNS response for public IP
        mock_addrinfo = [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("142.250.190.46", 443)),
        ]
        with patch("socket.getaddrinfo", return_value=mock_addrinfo):
            valid, url, ips = validate_url(
                "https://music.youtube.com/watch?v=abc", resolve_dns=True
            )
            assert valid is True
            assert "142.250.190.46" in ips


class TestRedirectValidation:
    """Tests redirect verification against SSRF targets."""

    def test_benign_redirect(self) -> None:
        mock_addrinfo = [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("142.250.190.46", 443)),
        ]
        with patch("socket.getaddrinfo", return_value=mock_addrinfo):
            valid, target, _ = validate_redirect(
                current_url="https://youtube.com/watch?v=123",
                location_header="https://music.youtube.com/watch?v=123",
            )
            assert valid is True
            assert target == "https://music.youtube.com/watch?v=123"

    def test_redirect_to_internal_ip_aborts(self) -> None:
        with pytest.raises(SSRFSecurityException):
            validate_redirect(
                current_url="https://legitimate-service.com/track",
                location_header="http://169.254.169.254/latest/meta-data/",
            )

    def test_redirect_to_localhost_aborts(self) -> None:
        with pytest.raises(SSRFSecurityException):
            validate_redirect(
                current_url="https://legitimate-service.com/track",
                location_header="http://localhost:8080/admin",
            )
