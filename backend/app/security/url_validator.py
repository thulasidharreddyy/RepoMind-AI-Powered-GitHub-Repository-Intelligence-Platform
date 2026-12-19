"""
RepoMind Security – GitHub URL Validator & SSRF Prevention
===========================================================
Implements a centralized defense pipeline to prevent Server-Side Request Forgery (SSRF),
arbitrary URL injection, open-redirect SSRF, path traversal, and unauthorized network probing.

Pipeline Layers:
  1. Scheme whitelist: Only 'https://' permitted.
  2. Host whitelist: Only 'github.com' (and 'www.github.com' normalized) for repo URLs,
     and approved GitHub-owned hosts for 3xx redirects.
  3. Structure validation: Strictly matches '/owner/repo' pattern without traversal or injections.
  4. DNS Resolution: Resolves hostname to IP address(es) via system resolver.
  5. Private IP Blocking: Rejects loopback, RFC1918, link-local, IPv4-mapped IPv6, and reserved IPs.
"""

import ipaddress
import re
import socket
from typing import Optional, Tuple
from urllib.parse import urljoin, urlparse

# Standard GitHub username/org and repository name rules
OWNER_REGEX = re.compile(r"^[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,37}[a-zA-Z0-9])?$")
REPO_REGEX = re.compile(r"^[a-zA-Z0-9_.-]{1,100}$")

# Strict token pattern (alphanumeric and underscores only, 10-255 characters)
# Disallows control chars, spaces, quotes, newlines, @, or shell delimiters
TOKEN_REGEX = re.compile(r"^[a-zA-Z0-9_]{10,255}$")

ALLOWED_REPO_HOSTS = ("github.com", "www.github.com")
ALLOWED_REDIRECT_HOSTS = (
    "github.com",
    "www.github.com",
    "api.github.com",
    "codeload.github.com",
    "raw.githubusercontent.com",
    "objects.githubusercontent.com",
)


class URLValidationError(ValueError):
    """Raised when a repository URL, redirect URL, or token fails security validation."""
    pass


def validate_github_token(token: Optional[str]) -> Optional[str]:
    """
    Validate that a GitHub token conforms to strict alphanumeric format.
    Prevents URL injection, command option injection, or newline splitting.
    """
    if not token or not token.strip():
        return None
    token = token.strip()
    if not TOKEN_REGEX.match(token):
        raise URLValidationError(
            "Invalid GitHub token format. Token must be alphanumeric and between 10 and 255 characters."
        )
    return token


def _is_single_ip_blocked(ip: ipaddress._BaseAddress) -> bool:
    """Evaluate a parsed IPv4 or IPv6 address object against restricted ranges."""
    return (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
        or (isinstance(ip, ipaddress.IPv6Address) and ip.is_site_local)
    )


def is_ip_blocked(ip_str: str) -> bool:
    """
    Check if an IP address belongs to private, loopback, link-local, or reserved networks.
    Explicitly handles IPv6 zone IDs and unwraps IPv4-mapped IPv6 addresses (e.g. ::ffff:127.0.0.1).
    """
    if not ip_str or "%" in ip_str:
        # Zone IDs (e.g. fe80::1%eth0) refer to link-local interfaces -> always block
        return True
    try:
        ip = ipaddress.ip_address(ip_str)
        if _is_single_ip_blocked(ip):
            return True
        if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
            if _is_single_ip_blocked(ip.ipv4_mapped):
                return True
        return False
    except ValueError:
        return True


def resolve_and_verify_host(hostname: str, port: int = 443) -> Tuple[str, ...]:
    """
    Resolve hostname via DNS and guarantee every resolved IP is publicly routable.
    Returns deduplicated canonical IP strings (preserving answer order) for connection pinning.
    """
    try:
        addr_info = socket.getaddrinfo(hostname, port, proto=socket.IPPROTO_TCP)
    except socket.gaierror as e:
        raise URLValidationError(f"DNS resolution failed for '{hostname}': {e}")

    if not addr_info:
        raise URLValidationError(f"Could not resolve host '{hostname}'.")

    verified_ips = []
    seen = set()
    for entry in addr_info:
        sockaddr = entry[4]
        ip_str = sockaddr[0]
        if is_ip_blocked(ip_str):
            raise URLValidationError(
                f"Resolved IP '{ip_str}' for host '{hostname}' is in a restricted network range."
            )
        canonical_ip = ipaddress.ip_address(ip_str).compressed
        if canonical_ip not in seen:
            seen.add(canonical_ip)
            verified_ips.append(canonical_ip)

    return tuple(verified_ips)


_resolve_and_verify_host = resolve_and_verify_host


def _validate_url_basics(url: str) -> None:
    """Reject empty, control-character, whitespace-padded, or backslash-smuggled URLs."""
    if not url or not isinstance(url, str):
        raise URLValidationError("URL must be a non-empty string.")
    if "\x00" in url or any(ord(c) < 32 or ord(c) == 127 for c in url):
        raise URLValidationError("URL contains invalid control characters.")
    if "\\" in url:
        raise URLValidationError("Backslashes in URLs are prohibited.")


def validate_github_url(url: str) -> Tuple[str, str, str]:
    """
    Validate a GitHub repository URL and extract (owner, repo, normalized_url).

    Returns:
        Tuple[str, str, str]: (owner, repo_name, canonical_url)

    Raises:
        URLValidationError: If any security or structural validation fails.
    """
    if not url or not isinstance(url, str):
        raise URLValidationError("Repository URL must be a non-empty string.")

    url = url.strip()
    _validate_url_basics(url)

    try:
        parsed = urlparse(url)
    except Exception as e:
        raise URLValidationError(f"Invalid URL format: {e}")

    # Layer 1: Scheme check
    if parsed.scheme.lower() != "https":
        raise URLValidationError(
            f"Invalid scheme '{parsed.scheme}'. Only secure 'https://' URLs are permitted."
        )

    # Layer 2: Host whitelist
    hostname = (parsed.hostname or "").lower()
    if hostname not in ALLOWED_REPO_HOSTS:
        raise URLValidationError(
            f"Invalid host '{hostname}'. Only 'github.com' repositories are supported."
        )

    # Reject explicit non-standard port numbers
    try:
        port = parsed.port
    except ValueError as e:
        raise URLValidationError(f"Invalid port in URL: {e}")
    if port is not None and port != 443:
        raise URLValidationError("Custom port numbers are prohibited.")

    # Reject credentials in URL (e.g., https://user:pass@github.com)
    if parsed.username is not None or parsed.password is not None:
        raise URLValidationError("Credentials in URLs are prohibited.")

    # Reject query strings or URL fragments on repo connection URLs
    if parsed.query or parsed.fragment or parsed.params:
        raise URLValidationError("Query parameters and fragments are prohibited in repository URLs.")

    # Layer 3: URL structure and path normalization
    path = parsed.path.strip("/")
    if not path:
        raise URLValidationError("URL missing repository path (expected 'owner/repo').")

    if ".." in path or "//" in path or any(c.isspace() for c in path):
        raise URLValidationError("Path traversal or whitespace sequences are prohibited.")

    parts = path.split("/")
    if len(parts) < 2:
        raise URLValidationError("URL must follow the format 'https://github.com/owner/repo'.")

    owner = parts[0]
    repo = parts[1]

    if repo.endswith(".git"):
        repo = repo[:-4]

    if not OWNER_REGEX.match(owner):
        raise URLValidationError(f"Invalid GitHub owner/organization name: '{owner}'.")

    if not REPO_REGEX.match(repo) or repo in (".", ".."):
        raise URLValidationError(f"Invalid GitHub repository name: '{repo}'.")

    if len(parts) > 2:
        raise URLValidationError("URL must point to repository root, not a subpath or pull request.")

    # Layer 4 & 5: DNS Resolution & Private IP blocking
    _resolve_and_verify_host(hostname, 443)

    canonical_url = f"https://github.com/{owner}/{repo}"
    return owner, repo, canonical_url


def validate_outbound_url_structure(
    url: str,
    *,
    base_url: Optional[str] = None,
    allowed_hosts: Tuple[str, ...] = ALLOWED_REDIRECT_HOSTS,
    error_context: str = "Outbound",
) -> Tuple[str, str, int]:
    """
    Validate an outbound HTTP target or redirect destination syntactically against
    scheme, host allowlist, embedded credentials, custom ports, and traversal controls
    without performing DNS resolution yet.
    """
    if not url or not isinstance(url, str):
        raise URLValidationError(
            "Redirect Location header is empty or invalid."
            if base_url is not None
            else f"{error_context} URL is empty or invalid."
        )

    cleaned = url.strip()
    _validate_url_basics(cleaned)

    if base_url is not None:
        raw_parsed = urlparse(cleaned)
        if raw_parsed.scheme and raw_parsed.scheme.lower() != "https":
            raise URLValidationError(
                f"SSRF blocked: Redirect uses disallowed scheme '{raw_parsed.scheme}'. HTTPS is required."
            )
        resolved_url = urljoin(base_url, cleaned)
        _validate_url_basics(resolved_url)
    else:
        resolved_url = cleaned

    try:
        parsed = urlparse(resolved_url)
    except Exception as e:
        raise URLValidationError(f"Invalid {error_context.lower()} URL format: {e}")

    if parsed.scheme.lower() != "https":
        if base_url is not None:
            raise URLValidationError(
                f"SSRF blocked: Redirect resolved to non-HTTPS scheme '{parsed.scheme}'."
            )
        raise URLValidationError(
            f"SSRF blocked: Outbound request requires HTTPS scheme (got '{parsed.scheme}')."
        )

    if parsed.username is not None or parsed.password is not None:
        raise URLValidationError(
            "SSRF blocked: Embedded credentials in redirect URL are prohibited."
            if base_url is not None
            else "SSRF blocked: Embedded credentials in outbound URL are prohibited."
        )

    try:
        port = parsed.port
    except ValueError as e:
        raise URLValidationError(f"SSRF blocked: Invalid port in URL: {e}")
    if port is not None and port != 443:
        raise URLValidationError(
            "SSRF blocked: Custom ports in redirect URLs are prohibited."
            if base_url is not None
            else "SSRF blocked: Custom ports in outbound URLs are prohibited."
        )

    hostname = (parsed.hostname or "").lower()
    if not hostname or hostname not in allowed_hosts:
        if base_url is not None:
            raise URLValidationError(
                f"SSRF blocked: Redirect to unauthorized host '{hostname}' prohibited."
            )
        raise URLValidationError(
            f"SSRF blocked: Outbound request to unauthorized host '{hostname}' prohibited."
        )

    return resolved_url, hostname, 443


def validate_outbound_url_and_resolve(
    url: str,
    *,
    base_url: Optional[str] = None,
    allowed_hosts: Tuple[str, ...] = ALLOWED_REDIRECT_HOSTS,
    error_context: str = "Outbound",
) -> Tuple[str, str, int, Tuple[str, ...]]:
    """
    Validate outbound URL structure, resolve DNS once, verify all resolved IPs are public,
    and return `(resolved_url, hostname, port, verified_ips)` for connection pinning.
    """
    resolved_url, hostname, port = validate_outbound_url_structure(
        url,
        base_url=base_url,
        allowed_hosts=allowed_hosts,
        error_context=error_context,
    )
    verified_ips = resolve_and_verify_host(hostname, port)
    return resolved_url, hostname, port, verified_ips


def validate_redirect_url_and_resolve(
    location: str, base_url: str
) -> Tuple[str, str, int, Tuple[str, ...]]:
    """
    Validate an HTTP 3xx redirect destination and return pinned validated IPs.
    """
    return validate_outbound_url_and_resolve(
        location,
        base_url=base_url,
        allowed_hosts=ALLOWED_REDIRECT_HOSTS,
        error_context="Redirect",
    )


def validate_redirect_url(location: str, base_url: str) -> str:
    """
    Validate an HTTP 3xx redirect destination against strict SSRF protections.
    Enforces HTTPS scheme, approved GitHub domains, no embedded credentials or custom ports,
    and verifies all resolved IPs are public (never private, loopback, or metadata).
    """
    resolved_url, _, _, _ = validate_redirect_url_and_resolve(location, base_url=base_url)
    return resolved_url
