"""Auralis Multi-Layer Security & Deep SSRF Protection Engine.

Implements pre-flight DNS resolution, comprehensive IPv4/IPv6 CIDR blacklisting,
obfuscated IP detection, internal domain blocking, DNS rebinding mitigation,
and redirect re-validation.
"""

import ipaddress
import re
import socket
from typing import Any
from urllib.parse import urljoin, urlparse


class SecurityException(Exception):
    """Base exception for security boundary violations."""


class SSRFSecurityException(SecurityException):
    """Raised when an address or target resolves to a forbidden internal/private network."""


class InvalidURLException(SecurityException):
    """Raised when a URL is malformed, has an unapproved protocol, or contains obfuscated IP."""


# ==============================================================================
# Comprehensive CIDR Blacklists (IPv4 & IPv6)
# ==============================================================================

BLOCKED_IPV4_NETWORKS = [
    ipaddress.ip_network("0.0.0.0/8"),  # Current network (only valid as source address)
    ipaddress.ip_network("10.0.0.0/8"),  # Private network RFC 1918
    ipaddress.ip_network("100.64.0.0/10"),  # Carrier-Grade NAT RFC 6598
    ipaddress.ip_network("127.0.0.0/8"),  # Loopback RFC 1122
    ipaddress.ip_network("169.254.0.0/16"),  # Link-Local (APIPA / Cloud metadata services)
    ipaddress.ip_network("172.16.0.0/12"),  # Private network RFC 1918
    ipaddress.ip_network("192.0.0.0/24"),  # IETF Protocol Assignments
    ipaddress.ip_network("192.0.2.0/24"),  # TEST-NET-1 documentation
    ipaddress.ip_network("192.168.0.0/16"),  # Private network RFC 1918
    ipaddress.ip_network("198.18.0.0/15"),  # Network benchmark testing RFC 2544
    ipaddress.ip_network("198.51.100.0/24"),  # TEST-NET-2 documentation
    ipaddress.ip_network("203.0.113.0/24"),  # TEST-NET-3 documentation
    ipaddress.ip_network("224.0.0.0/4"),  # Multicast RFC 5771
    ipaddress.ip_network("240.0.0.0/4"),  # Reserved for future use RFC 1112
    ipaddress.ip_network("255.255.255.255/32"),  # Limited Broadcast
]

BLOCKED_IPV6_NETWORKS = [
    ipaddress.ip_network("::/128"),  # Unspecified address RFC 4291
    ipaddress.ip_network("::1/128"),  # Loopback RFC 4291
    ipaddress.ip_network("::ffff:0:0/96"),  # IPv4-mapped IPv6 addresses (unwrapped & verified)
    ipaddress.ip_network("64:ff9b::/96"),  # IPv4/IPv6 translation RFC 6052
    ipaddress.ip_network("100::/64"),  # Discard-only prefix RFC 6666
    ipaddress.ip_network("2001:db8::/32"),  # Documentation RFC 3849
    ipaddress.ip_network("fc00::/7"),  # Unique Local Address (ULA / Private) RFC 4193
    ipaddress.ip_network("fe80::/10"),  # Link-Local RFC 4291
    ipaddress.ip_network("fec0::/10"),  # Site-Local (deprecated) RFC 3879
    ipaddress.ip_network("ff00::/8"),  # Multicast RFC 4291
]

FORBIDDEN_HOSTNAMES_REGEX = re.compile(
    r"^(localhost|.*\.localhost|.*\.local|.*\.internal|.*\.lan|.*\.home|.*\.corp)$",
    re.IGNORECASE,
)

# Obfuscated integer formats (DWORD, Hex, Octal)
DWORD_IP_REGEX = re.compile(r"^\d+$")
HEX_IP_REGEX = re.compile(r"^0x[0-9a-fA-F]+$")
OCTAL_OCTET_REGEX = re.compile(r"^0[0-7]+$")


def is_ip_blocked(ip_addr: str | ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Evaluates whether an IP address falls within any forbidden or private CIDR range."""
    if isinstance(ip_addr, str):
        try:
            ip_addr = ipaddress.ip_address(ip_addr.strip("[]"))
        except ValueError:
            return True

    # Unwrap IPv4-mapped IPv6 addresses (e.g. ::ffff:127.0.0.1)
    if isinstance(ip_addr, ipaddress.IPv6Address) and ip_addr.ipv4_mapped is not None:
        ip_addr = ip_addr.ipv4_mapped

    if isinstance(ip_addr, ipaddress.IPv4Address):
        return any(ip_addr in network for network in BLOCKED_IPV4_NETWORKS)
    elif isinstance(ip_addr, ipaddress.IPv6Address):
        return any(ip_addr in network for network in BLOCKED_IPV6_NETWORKS)
    return True


def _normalize_hostname_literal(hostname: str) -> str:
    """Strips IPv6 brackets and trailing DNS root dots to prevent FQDN bypasses."""
    return hostname.strip().strip("[]").rstrip(".")


def check_obfuscated_ip_literal(hostname: str) -> None:
    """Detects and rejects suspicious or obfuscated IP representations (DWORD, Octal, Hex)."""
    clean_host = _normalize_hostname_literal(hostname)

    # 1. Single integer / DWORD (e.g., 2130706433 for 127.0.0.1)
    if DWORD_IP_REGEX.match(clean_host):
        raise SSRFSecurityException(f"Obfuscated numeric IP literal rejected: {hostname}")

    # 2. Hex notation (e.g., 0x7f000001)
    if HEX_IP_REGEX.match(clean_host):
        raise SSRFSecurityException(f"Obfuscated hexadecimal IP literal rejected: {hostname}")

    # 3. Dotted octets with octal leading zeroes or hex
    parts = clean_host.split(".")
    if len(parts) in (2, 3, 4):
        has_suspicious_part = False
        for part in parts:
            if HEX_IP_REGEX.match(part) or (OCTAL_OCTET_REGEX.match(part) and part != "0"):
                has_suspicious_part = True
                break
        if has_suspicious_part:
            raise SSRFSecurityException(f"Obfuscated octal/hex octet in IP rejected: {hostname}")


def resolve_and_validate_hostname(hostname: str, port: int = 80) -> list[str]:
    """Pre-flight DNS: resolves host to all IPs and validates every IP against CIDRs."""
    clean_host = _normalize_hostname_literal(hostname)
    if not clean_host:
        raise InvalidURLException("URL must include a valid hostname.")

    # Check for direct IP literal first
    try:
        ip_obj = ipaddress.ip_address(clean_host)
        if is_ip_blocked(ip_obj):
            msg = f"Forbidden private/loopback IP literal detected: {clean_host}"
            raise SSRFSecurityException(msg)
        return [str(ip_obj)]
    except ValueError:
        pass  # Not a raw IP literal, proceed to hostname checks and DNS resolution

    # Block internal TLDs and localhost variants
    if FORBIDDEN_HOSTNAMES_REGEX.match(clean_host):
        raise SSRFSecurityException(f"Access to internal/local domain forbidden: {clean_host}")

    # Pre-flight DNS resolution
    try:
        addr_info = socket.getaddrinfo(clean_host, port, proto=socket.IPPROTO_TCP)
    except socket.gaierror as e:
        raise InvalidURLException(f"Unable to resolve hostname '{clean_host}': {e}") from e

    resolved_ips: list[str] = []
    for entry in addr_info:
        sockaddr = entry[4]
        ip_str = sockaddr[0]
        try:
            ip_obj = ipaddress.ip_address(ip_str)
            if is_ip_blocked(ip_obj):
                raise SSRFSecurityException(
                    f"Domain '{clean_host}' resolved to restricted/private IP: {ip_str}"
                )
            resolved_ips.append(str(ip_obj))
        except ValueError as e:
            raise SSRFSecurityException(f"Unparseable resolved IP address '{ip_str}'") from e

    if not resolved_ips:
        raise SSRFSecurityException(f"Domain '{clean_host}' returned no valid IP addresses.")

    return resolved_ips


def validate_url(url: str, resolve_dns: bool = True) -> tuple[bool, str, list[str]]:
    """Comprehensive URL and SSRF validation.

    Args:
        url: The user-supplied URL to validate.
        resolve_dns: If True, performs pre-flight DNS resolution and CIDR check.

    Returns:
        tuple (is_valid, sanitized_url, list_of_resolved_ips)

    Raises:
        InvalidURLException: Malformed URL, unapproved protocol, or suspicious format.
        SSRFSecurityException: Targets loopback, internal networks, or restricted ranges.
    """
    if not url or not isinstance(url, str):
        raise InvalidURLException("URL must be a non-empty string.")

    url_clean = url.strip()

    # Parse URL
    try:
        parsed = urlparse(url_clean)
    except Exception as e:
        raise InvalidURLException(f"Malformed URL structure: {e}") from e

    # 1. Scheme Check
    if parsed.scheme.lower() not in ("http", "https"):
        msg = (
            f"Unsupported protocol scheme '{parsed.scheme}'. "
            "Only http:// and https:// are permitted."
        )
        raise InvalidURLException(msg)

    # 2. Hostname Check
    hostname = parsed.hostname
    if not hostname:
        raise InvalidURLException("URL must include a valid hostname.")

    clean_host = _normalize_hostname_literal(hostname)
    if not clean_host:
        raise InvalidURLException("URL must include a valid hostname.")

    if FORBIDDEN_HOSTNAMES_REGEX.match(clean_host):
        raise SSRFSecurityException(f"Access to internal/local domain forbidden: {clean_host}")

    # 3. Detect Obfuscated IP Literals
    check_obfuscated_ip_literal(hostname)

    # Determine Port
    port = parsed.port or (443 if parsed.scheme.lower() == "https" else 80)

    # 4. Pre-Flight DNS Resolution & CIDR Validation
    resolved_ips: list[str] = []
    if resolve_dns:
        resolved_ips = resolve_and_validate_hostname(hostname, port)

    return True, url_clean, resolved_ips


def validate_redirect(current_url: str, location_header: str) -> tuple[bool, str, list[str]]:
    """Validates an HTTP redirect target against SSRF boundaries before following."""
    if not location_header:
        raise InvalidURLException("Redirect location header is empty.")

    # Resolve relative redirects
    target_url = urljoin(current_url, location_header.strip())
    return validate_url(target_url, resolve_dns=True)


def _safe_socket_connect(
    ip_addr: tuple[int, int, int, str, tuple[Any, ...]],
    timeout: float | None,
    source_address: tuple[str, int] | None,
    socket_options: Any = None,
) -> socket.socket:
    af, socktype, proto, _canonname, sa = ip_addr
    ip_str = str(sa[0])
    if is_ip_blocked(ip_str):
        raise SSRFSecurityException(
            f"Direct socket connection to restricted/private IP rejected: {ip_str}"
        )
    sock = socket.socket(af, socktype, proto)
    try:
        if socket_options:
            for opt in socket_options:
                sock.setsockopt(*opt)
        if timeout is not None and timeout is not socket._GLOBAL_DEFAULT_TIMEOUT:
            sock.settimeout(timeout)
        if source_address:
            sock.bind(source_address)
        sock.connect(sa)
        peer = sock.getpeername()
        if peer:
            peer_ip = str(peer[0]).split("%", 1)[0]
            if is_ip_blocked(peer_ip):
                raise SSRFSecurityException(
                    f"Connected peer IP rejected by post-connect SSRF verification: {peer_ip}"
                )
        return sock
    except Exception:
        sock.close()
        raise


def safe_create_connection(
    address: tuple[str, int],
    timeout: float | None = None,
    source_address: tuple[str, int] | None = None,
    socket_options: Any = None,
    *,
    _create_socket_func=_safe_socket_connect,
) -> socket.socket:
    """SSRF-Hardened connection factory closing the DNS rebinding / TOCTOU gap.

    Performs synchronous DNS resolution immediately prior to socket creation, validates
    all candidate IP addresses against forbidden CIDRs, rejects any destination resolving
    to private/restricted networks, and connects strictly to validated IP addresses.
    """
    host, port = address
    clean_host = _normalize_hostname_literal(host)
    if not clean_host:
        raise InvalidURLException("Connection host must be a non-empty hostname or IP.")

    # 1. Reject forbidden internal TLDs / local hostnames
    if FORBIDDEN_HOSTNAMES_REGEX.match(clean_host):
        raise SSRFSecurityException(f"Access to internal/local domain forbidden: {clean_host}")

    # 2. Reject obfuscated IP representations
    check_obfuscated_ip_literal(host)

    # 3. Direct IP literal check
    try:
        ip_obj = ipaddress.ip_address(clean_host)
        if is_ip_blocked(ip_obj):
            raise SSRFSecurityException(
                f"Direct connection to restricted/private IP rejected: {clean_host}"
            )
        ip_addrs = [
            (
                socket.AF_INET6 if ":" in clean_host else socket.AF_INET,
                socket.SOCK_STREAM,
                socket.IPPROTO_TCP,
                "",
                (clean_host, port),
            )
        ]
    except ValueError:
        # 4. Hostname resolution immediately before connect
        try:
            ip_addrs = socket.getaddrinfo(clean_host, port, 0, socket.SOCK_STREAM)
        except socket.gaierror as e:
            raise InvalidURLException(f"Unable to resolve hostname '{clean_host}': {e}") from e

    if not ip_addrs:
        raise SSRFSecurityException(f"Domain '{clean_host}' returned no valid IP addresses.")

    # 5. Strict CIDR validation on EVERY candidate address
    for addr_entry in ip_addrs:
        sa = addr_entry[4]
        ip_str = str(sa[0])
        try:
            ip_obj = ipaddress.ip_address(ip_str)
            if is_ip_blocked(ip_obj):
                raise SSRFSecurityException(
                    f"Destination '{clean_host}' resolved to restricted/private IP '{ip_str}' "
                    "(DNS rebinding / SSRF attempt blocked)."
                )
        except ValueError as e:
            raise SSRFSecurityException(f"Unparseable resolved IP address '{ip_str}'") from e

    # 6. Apply source address filtering if requested
    if source_address is not None:
        af = socket.AF_INET if ":" not in source_address[0] else socket.AF_INET6
        ip_addrs = [addr for addr in ip_addrs if addr[0] == af]
        if not ip_addrs:
            raise OSError(
                f"No remote IPv{4 if af == socket.AF_INET else 6} addresses available for connect. "
                f"Can't use '{source_address[0]}' as source address"
            )

    # 7. Connect to verified IP addresses
    err = None
    for ip_addr in ip_addrs:
        try:
            if _create_socket_func is _safe_socket_connect and socket_options is not None:
                sock = _safe_socket_connect(ip_addr, timeout, source_address, socket_options)
            else:
                sock = _create_socket_func(ip_addr, timeout, source_address)
            err = None
            return sock
        except OSError as e:
            err = e

    try:
        if err is not None:
            raise err
        raise OSError("Connection failed without exception")
    finally:
        err = None


# ==============================================================================
# Reverse Proxy Trust & Multi-Hop Client IP Resolution (SEC-03)
# ==============================================================================


def parse_trusted_proxies(
    proxies: list[str] | str | None,
) -> list[ipaddress.IPv4Network | ipaddress.IPv6Network]:
    """Parses and validates a list or comma-separated string of IP addresses and CIDR blocks.

    Raises ValueError if any specified IP or CIDR network entry is malformed or invalid.
    """
    if not proxies:
        return []
    if isinstance(proxies, str):
        raw_list = [p.strip() for p in proxies.split(",") if p.strip()]
    elif isinstance(proxies, list | tuple | set):
        raw_list = [str(p).strip() for p in proxies if str(p).strip()]
    else:
        return []

    networks: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = []
    for entry in raw_list:
        clean_entry = entry.strip("[]")
        try:
            net = ipaddress.ip_network(clean_entry, strict=False)
            networks.append(net)
        except ValueError as err:
            raise ValueError(
                f"Invalid IP address or CIDR range in TRUSTED_PROXIES: '{entry}'"
            ) from err
    return networks


def is_trusted_proxy(
    ip_str: str | None,
    trusted_proxies: (
        list[str] | list[ipaddress.IPv4Network | ipaddress.IPv6Network] | None
    ) = None,
) -> bool:
    """Evaluates whether an IP address belongs to any configured trusted proxy network."""
    if not ip_str or not isinstance(ip_str, str):
        return False

    clean_ip = ip_str.strip()
    if clean_ip.startswith("[") and "]" in clean_ip:
        clean_ip = clean_ip[1 : clean_ip.index("]")]
    elif ":" in clean_ip and clean_ip.count(":") == 1:
        clean_ip = clean_ip.split(":")[0].strip()

    try:
        ip_obj = ipaddress.ip_address(clean_ip)
        if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
            ip_obj = ip_obj.ipv4_mapped
    except ValueError:
        return False

    if trusted_proxies is None:
        from app.core.config import settings

        raw_proxies = getattr(settings, "TRUSTED_PROXIES", [])
        trusted_networks = parse_trusted_proxies(raw_proxies)
    elif trusted_proxies and isinstance(
        trusted_proxies[0], ipaddress.IPv4Network | ipaddress.IPv6Network
    ):
        trusted_networks = trusted_proxies  # type: ignore[assignment]
    else:
        trusted_networks = parse_trusted_proxies(trusted_proxies)  # type: ignore[arg-type]

    return any(ip_obj in net for net in trusted_networks)


def normalize_client_ip(ip_str: str | None) -> str | None:
    """Normalizes and validates an IP string, unwrapping IPv4-mapped IPv6 and stripping ports."""
    if not ip_str or not isinstance(ip_str, str):
        return None
    s = ip_str.strip()
    if not s:
        return None
    if s.startswith("[") and "]" in s:
        s = s[1 : s.index("]")]
    elif ":" in s and s.count(":") == 1:
        s = s.split(":")[0].strip()
    try:
        ip_obj = ipaddress.ip_address(s)
        if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
            return str(ip_obj.ipv4_mapped)
        return str(ip_obj)
    except ValueError:
        return None


def extract_client_ip(request: Any, trusted_proxies: list[str] | None = None) -> str:
    """Extracts client IP address respecting trusted reverse proxies (SEC-03).

    Enforces a strict multi-hop right-to-left trust boundary:
    1. If the direct socket peer is NOT in TRUSTED_PROXIES, forwarded headers are
       strictly ignored and the peer IP is returned.
    2. If the socket peer IS trusted:
       - Traverses X-Forwarded-For hops from right to left (most recent proxy backwards).
       - Traversal stops at the first untrusted IP, returning that as the originating client.
       - If all hops are trusted, returns the leftmost valid IP.
       - If X-Forwarded-For is missing or invalid, falls back to X-Real-IP if present and valid.
       - If no valid forwarded IP is found, falls back to the peer IP.
    """
    client_host = None
    if hasattr(request, "client") and request.client:
        client_host = request.client.host
    elif isinstance(request, dict) and "client" in request and request["client"]:
        client_host = request["client"][0]

    normalized_peer = normalize_client_ip(client_host)
    fallback_peer = normalized_peer or (client_host if client_host else "unknown")

    # If peer is missing or not trusted, ignore all forwarded headers
    if not is_trusted_proxy(normalized_peer, trusted_proxies):
        return fallback_peer

    # Peer is trusted: inspect headers
    headers = getattr(request, "headers", None)
    if headers is None and isinstance(request, dict) and "headers" in request:
        # ASGI scope headers support: list of (bytes, bytes)
        raw_headers = request.get("headers", [])
        headers = {
            k.decode("latin-1").lower(): v.decode("latin-1") for k, v in raw_headers
        }

    if headers:
        # 1. Evaluate X-Forwarded-For with right-to-left traversal
        xff_raw = headers.get("x-forwarded-for")
        if xff_raw and isinstance(xff_raw, str):
            raw_hops = [h.strip() for h in xff_raw.split(",") if h.strip()]
            if raw_hops:
                # Walk from right to left (most recent proxy first)
                for hop in reversed(raw_hops):
                    norm_hop = normalize_client_ip(hop)
                    if not norm_hop:
                        # Malformed IP in chain breaks trust
                        break
                    if not is_trusted_proxy(norm_hop, trusted_proxies):
                        # Found the first untrusted upstream client
                        return norm_hop
                # If all hops were trusted, return the leftmost valid hop
                leftmost = normalize_client_ip(raw_hops[0])
                if leftmost:
                    return leftmost

        # 2. Evaluate X-Real-IP if X-Forwarded-For did not resolve to an untrusted client
        x_real_ip_raw = headers.get("x-real-ip")
        if x_real_ip_raw and isinstance(x_real_ip_raw, str):
            norm_real_ip = normalize_client_ip(x_real_ip_raw)
            if norm_real_ip:
                return norm_real_ip

    return fallback_peer


# ==============================================================================
# Upload Magic-Byte Verification, SQL LIKE Escaping & HTTP Range Parsing
# ==============================================================================

UPLOAD_ALLOWED_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".mp3",
        ".m4a",
        ".aac",
        ".flac",
        ".wav",
        ".opus",
        ".ogg",
        ".mp4",
        ".mkv",
        ".webm",
        ".mov",
    }
)

_DISALLOWED_BINARY_PREFIXES: tuple[bytes, ...] = (
    b"<html",
    b"<!doctype",
    b"<script",
    b"<svg",
    b"<?xml",
    b"MZ",
    b"\x7fELF",
    b"#!",
)


def validate_upload_magic_bytes(filename: str, header_bytes: bytes) -> str:
    """Verifies uploaded media extension and leading container magic bytes (M23).

    Returns:
        Normalized lowercase extension (e.g. '.mp3', '.mp4').

    Raises:
        InvalidURLException: If extension is disallowed or magic bytes mismatch.
    """
    from pathlib import Path

    if not filename or not isinstance(filename, str):
        raise InvalidURLException("Uploaded filename cannot be empty.")

    ext = Path(filename).suffix.lower()
    if ext not in UPLOAD_ALLOWED_EXTENSIONS:
        allowed = ", ".join(sorted(UPLOAD_ALLOWED_EXTENSIONS))
        raise InvalidURLException(
            f"Unsupported uploaded media extension '{ext or '(none)'}'. Allowed: {allowed}."
        )

    if len(header_bytes) < 4:
        raise InvalidURLException("Uploaded file is empty or truncated.")

    stripped_lower = header_bytes.lstrip().lower()
    if any(stripped_lower.startswith(prefix.lower()) for prefix in _DISALLOWED_BINARY_PREFIXES):
        raise InvalidURLException("Uploaded payload matches disallowed executable/markup header.")

    valid = False
    if ext == ".mp3":
        valid = header_bytes.startswith(b"ID3") or (
            header_bytes[0] == 0xFF and (header_bytes[1] & 0xE0) == 0xE0
        )
    elif ext in (".m4a", ".mp4", ".mov"):
        valid = len(header_bytes) >= 12 and header_bytes[4:8] == b"ftyp"
    elif ext == ".aac":
        valid = header_bytes.startswith(b"ADIF") or (
            header_bytes[0] == 0xFF and (header_bytes[1] & 0xF6) == 0xF0
        )
    elif ext == ".flac":
        valid = header_bytes.startswith(b"fLaC")
    elif ext == ".wav":
        valid = (
            len(header_bytes) >= 12
            and header_bytes[:4] == b"RIFF"
            and header_bytes[8:12] == b"WAVE"
        )
    elif ext == ".ogg":
        valid = header_bytes.startswith(b"OggS")
    elif ext == ".opus":
        valid = header_bytes.startswith(b"OggS") or header_bytes.startswith(b"\x1a\x45\xdf\xa3")
    elif ext in (".mkv", ".webm"):
        valid = header_bytes.startswith(b"\x1a\x45\xdf\xa3")

    if not valid:
        raise InvalidURLException(
            f"Uploaded file contents do not match declared '{ext}' container signature."
        )
    return ext


def escape_like_pattern(query: str, escape_char: str = "\\") -> str:
    """Escapes SQLite LIKE special wildcards (`%`, `_`, and escape_char) safely (M36)."""
    return (
        query.replace(escape_char, escape_char * 2)
        .replace("%", f"{escape_char}%")
        .replace("_", f"{escape_char}_")
    )


def parse_http_range(range_header: str, file_size: int) -> tuple[int, int]:
    """Parses a single HTTP byte Range header into inclusive `(start, end)` bounds (M38).

    Rejects multi-range headers, invalid syntax, and unsatisfiable ranges with ValueError.
    """
    if file_size <= 0:
        raise ValueError("Cannot satisfy byte range on an empty file.")
    if not range_header or not isinstance(range_header, str):
        raise ValueError("Missing Range header.")

    spec = range_header.strip()
    if not spec.lower().startswith("bytes="):
        raise ValueError("Only 'bytes=' unit is supported in Range header.")

    range_part = spec[6:].strip()
    if not range_part or "," in range_part or "-" not in range_part:
        raise ValueError("Multi-range or malformed Range header is not supported.")

    start_str, end_str = range_part.split("-", 1)
    start_str = start_str.strip()
    end_str = end_str.strip()

    if not start_str and not end_str:
        raise ValueError("Empty byte range bounds.")

    if not start_str:
        if not (end_str.isascii() and end_str.isdigit()):
            raise ValueError("Suffix byte range length must be an ASCII integer.")
        suffix_len = int(end_str)
        if suffix_len <= 0:
            raise ValueError("Suffix byte range length must be positive.")
        start = max(0, file_size - suffix_len)
        end = file_size - 1
    else:
        if not (start_str.isascii() and start_str.isdigit()):
            raise ValueError("Range start must be an ASCII integer.")
        start = int(start_str)
        if start < 0 or start >= file_size:
            raise ValueError("Requested range start exceeds file size.")
        if not end_str:
            end = file_size - 1
        else:
            if not (end_str.isascii() and end_str.isdigit()):
                raise ValueError("Range end must be an ASCII integer.")
            end = min(int(end_str), file_size - 1)
            if end < start:
                raise ValueError("Requested range end precedes start.")

    return start, end
