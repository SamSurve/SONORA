"""Deterministic Test Matrix for Multi-Hop Proxy Client IP Extraction & Trust Boundaries (SEC-03).

Verifies strict right-to-left trust chain traversal, CIDR network validation, IP normalization,
spoofing mitigation, and rate limiter identity protection behind single-hop and multi-hop proxies.
"""

import pytest
from pydantic import ValidationError
from starlette.requests import Request

from app.core.config import Settings, settings
from app.core.security import (
    extract_client_ip,
    is_trusted_proxy,
    parse_trusted_proxies,
)
from app.services.job_manager import RateLimiter


def _make_request(
    client_ip: str | None,
    headers: dict[str, str] | None = None,
) -> Request:
    """Helper creating a Starlette Request with specified client address and headers."""
    raw_headers = []
    if headers:
        for k, v in headers.items():
            raw_headers.append((k.lower().encode("latin-1"), v.encode("latin-1")))

    scope = {
        "type": "http",
        "client": (client_ip, 12345) if client_ip else None,
        "headers": raw_headers,
    }
    return Request(scope)


class TestProxyClientIPExtraction:
    """Adversarial test matrix covering all trust boundary rules."""

    def test_01_no_forwarded_headers(self) -> None:
        """Direct connection without forwarded headers resolves strictly to peer IP."""
        req = _make_request("203.0.113.10")
        assert extract_client_ip(req, trusted_proxies=["127.0.0.1"]) == "203.0.113.10"

    def test_02_xff_with_single_trusted_proxy(self) -> None:
        """Client behind a single trusted reverse proxy resolves to originating client IP."""
        req = _make_request(
            "10.0.0.1",
            {"x-forwarded-for": "198.51.100.55"},
        )
        assert extract_client_ip(req, trusted_proxies=["10.0.0.0/24"]) == "198.51.100.55"

    def test_03_xff_with_multiple_trusted_proxies(self) -> None:
        """Client -> Trusted Proxy A -> Trusted Proxy B -> Sonora resolves to Client."""
        # Socket peer = 10.0.0.2 (Proxy B), XFF = Client (203.0.113.77), Proxy A (10.0.0.1)
        req = _make_request(
            "10.0.0.2",
            {"x-forwarded-for": "203.0.113.77, 10.0.0.1"},
        )
        assert extract_client_ip(req, trusted_proxies=["10.0.0.1", "10.0.0.2"]) == "203.0.113.77"

    def test_04_untrusted_direct_client_supplying_fake_xff(self) -> None:
        """Direct untrusted client supplying forged X-Forwarded-For is completely ignored."""
        req = _make_request(
            "198.51.100.99",
            {"x-forwarded-for": "8.8.8.8, 1.1.1.1"},
        )
        assert extract_client_ip(req, trusted_proxies=["10.0.0.1"]) == "198.51.100.99"

    def test_05_fake_trusted_proxy_address_inside_forged_xff(self) -> None:
        """Attacker behind trusted proxy sends forged XFF containing a trusted IP."""
        # Attacker (198.51.100.40) sends XFF: '10.0.0.1'.
        # Trusted Proxy (10.0.0.2) appends attacker's real IP: '10.0.0.1, 198.51.100.40'.
        req = _make_request(
            "10.0.0.2",
            {"x-forwarded-for": "10.0.0.1, 198.51.100.40"},
        )
        # Right-to-left traversal: 198.51.100.40 is NOT trusted -> returns attacker's actual IP
        assert extract_client_ip(req, trusted_proxies=["10.0.0.0/24"]) == "198.51.100.40"

    def test_06_mixed_trusted_and_untrusted_chain(self) -> None:
        """Chain containing an untrusted proxy in the middle stops at the first untrusted hop."""
        # Attacker -> Untrusted Proxy (203.0.113.50) -> Trusted Proxy (10.0.0.1) -> Sonora
        # Header: '1.2.3.4, 203.0.113.50'
        req = _make_request(
            "10.0.0.1",
            {"x-forwarded-for": "1.2.3.4, 203.0.113.50"},
        )
        # Since 203.0.113.50 is untrusted, traversal stops and attributes to 203.0.113.50
        assert extract_client_ip(req, trusted_proxies=["10.0.0.1"]) == "203.0.113.50"

    def test_07_multiple_xff_hops_all_trusted(self) -> None:
        """When all hops in the chain are in trusted networks, leftmost address is returned."""
        req = _make_request(
            "10.0.0.3",
            {"x-forwarded-for": "10.0.0.1, 10.0.0.2"},
        )
        assert extract_client_ip(req, trusted_proxies=["10.0.0.0/24"]) == "10.0.0.1"

    def test_08_empty_and_whitespace_xff_components(self) -> None:
        """Handles irregular spacing, trailing commas, and empty segments cleanly."""
        req = _make_request(
            "127.0.0.1",
            {"x-forwarded-for": "  ,  203.0.113.88 , , 127.0.0.1 , "},
        )
        assert extract_client_ip(req, trusted_proxies=["127.0.0.1"]) == "203.0.113.88"

    def test_09_invalid_ip_entries_in_chain(self) -> None:
        """Malformed or non-IP strings in forwarded header abort traversal safely."""
        req = _make_request(
            "127.0.0.1",
            {"x-forwarded-for": "malicious-script<>, 127.0.0.1"},
        )
        # Malformed hop aborts header traversal and falls back to socket peer
        assert extract_client_ip(req, trusted_proxies=["127.0.0.1"]) == "127.0.0.1"

    def test_10_ipv4_addresses_with_ports(self) -> None:
        """Strips port notation from IPv4 addresses if appended by proxies."""
        req = _make_request(
            "127.0.0.1",
            {"x-forwarded-for": "198.51.100.77:443"},
        )
        assert extract_client_ip(req, trusted_proxies=["127.0.0.1"]) == "198.51.100.77"

    def test_11_ipv6_and_bracketed_ipv6_addresses(self) -> None:
        """Handles native IPv6, bracketed IPv6, and IPv6 trusted proxy CIDRs."""
        req = _make_request(
            "::1",
            {"x-forwarded-for": "[2001:db8::1234]:8080, [::1]"},
        )
        assert extract_client_ip(req, trusted_proxies=["::1", "fe80::/10"]) == "2001:db8::1234"

    def test_12_ipv4_mapped_ipv6_normalization(self) -> None:
        """Unwraps ::ffff:127.0.0.1 representation and matches against IPv4 CIDRs."""
        req = _make_request(
            "::ffff:127.0.0.1",
            {"x-forwarded-for": "203.0.113.99"},
        )
        assert extract_client_ip(req, trusted_proxies=["127.0.0.0/8"]) == "203.0.113.99"

    def test_13_x_real_ip_handling_and_spoofing(self) -> None:
        """X-Real-IP is honored only when connecting through trusted proxy and XFF is absent."""
        # 1. Trusted proxy + X-Real-IP -> honored
        req_trusted = _make_request(
            "127.0.0.1",
            {"x-real-ip": "203.0.113.222"},
        )
        assert extract_client_ip(req_trusted, trusted_proxies=["127.0.0.1"]) == "203.0.113.222"

        # 2. Untrusted peer + X-Real-IP -> ignored
        req_untrusted = _make_request(
            "198.51.100.5",
            {"x-real-ip": "8.8.8.8"},
        )
        assert extract_client_ip(req_untrusted, trusted_proxies=["127.0.0.1"]) == "198.51.100.5"

    def test_14_trusted_proxies_empty_by_default(self) -> None:
        """When TRUSTED_PROXIES is empty, all forwarded headers are ignored."""
        req = _make_request(
            "127.0.0.1",
            {"x-forwarded-for": "8.8.8.8", "x-real-ip": "8.8.8.8"},
        )
        assert extract_client_ip(req, trusted_proxies=[]) == "127.0.0.1"

    def test_15_multiple_cidr_networks_configuration(self) -> None:
        """Matches against various IPv4 and IPv6 subnet ranges."""
        trusted = parse_trusted_proxies(["10.0.0.0/8", "172.16.0.0/12", "fd00::/8"])
        assert is_trusted_proxy("10.254.1.1", trusted) is True
        assert is_trusted_proxy("172.20.5.10", trusted) is True
        assert is_trusted_proxy("fd12:3456::1", trusted) is True
        assert is_trusted_proxy("192.168.1.1", trusted) is False
        assert is_trusted_proxy("203.0.113.1", trusted) is False

    def test_16_rate_limiter_cannot_be_bypassed_with_forged_xff(self, monkeypatch) -> None:
        """Verifies that an untrusted client rotating fake XFF cannot bypass rate limits."""
        monkeypatch.setattr(settings, "TRUSTED_PROXIES", [])
        limiter = RateLimiter(max_requests=2, window_seconds=60)

        attacker_real_ip = "198.51.100.70"

        # Request 1 with forged header
        req1 = _make_request(attacker_real_ip, {"x-forwarded-for": "1.1.1.1"})
        ip1 = extract_client_ip(req1)
        assert ip1 == attacker_real_ip
        assert limiter.is_allowed(ip1) is True

        # Request 2 with another forged header
        req2 = _make_request(attacker_real_ip, {"x-forwarded-for": "2.2.2.2"})
        ip2 = extract_client_ip(req2)
        assert ip2 == attacker_real_ip
        assert limiter.is_allowed(ip2) is True

        # Request 3 with yet another forged header — MUST be throttled
        req3 = _make_request(attacker_real_ip, {"x-forwarded-for": "3.3.3.3"})
        ip3 = extract_client_ip(req3)
        assert ip3 == attacker_real_ip
        assert limiter.is_allowed(ip3) is False  # Throttled!

    def test_17_invalid_trusted_proxies_config_raises_value_error(self) -> None:
        """Providing invalid IP / CIDR representations in TRUSTED_PROXIES raises ValueError."""
        with pytest.raises(ValueError, match="Invalid IP address or CIDR"):
            parse_trusted_proxies(["not-an-ip-address", "10.0.0.0/8"])

        with pytest.raises(ValueError, match="Invalid IP address or CIDR"):
            parse_trusted_proxies("127.0.0.1, invalid_cidr/99")

        # Pydantic Settings validation check
        with pytest.raises((ValidationError, ValueError)):
            Settings(TRUSTED_PROXIES=["999.999.999.999"])
