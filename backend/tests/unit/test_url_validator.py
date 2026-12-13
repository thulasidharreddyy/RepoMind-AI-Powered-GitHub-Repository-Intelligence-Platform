"""
RepoMind Unit Tests – GitHub URL & Redirect SSRF Prevention
============================================================
All tests run completely offline without external DNS or PostgreSQL.
"""

import socket
import pytest

from app.security.url_validator import (
    URLValidationError,
    is_ip_blocked,
    validate_github_url,
    validate_redirect_url,
)

pytestmark = pytest.mark.unit


def test_valid_github_urls():
    """Verify standard valid public GitHub URLs pass validation cleanly."""
    owner, repo, canonical = validate_github_url("https://github.com/tiangolo/fastapi")
    assert owner == "tiangolo"
    assert repo == "fastapi"
    assert canonical == "https://github.com/tiangolo/fastapi"

    owner, repo, canonical = validate_github_url("https://github.com/pallets/flask.git")
    assert owner == "pallets"
    assert repo == "flask"
    assert canonical == "https://github.com/pallets/flask"

    owner, repo, canonical = validate_github_url("https://www.github.com/encode/uvicorn")
    assert owner == "encode"
    assert repo == "uvicorn"
    assert canonical == "https://github.com/encode/uvicorn"


def test_invalid_scheme_rejected():
    """Reject insecure or malicious schemes (http, ftp, file, javascript)."""
    for bad in (
        "http://github.com/tiangolo/fastapi",
        "ftp://github.com/tiangolo/fastapi",
        "file:///etc/passwd",
        "javascript:alert(1)",
    ):
        with pytest.raises(URLValidationError, match="Only secure 'https://' URLs are permitted"):
            validate_github_url(bad)


def test_unsupported_host_rejected():
    """Reject hosts other than github.com."""
    for bad in (
        "https://gitlab.com/owner/repo",
        "https://bitbucket.org/owner/repo",
        "https://evil-site.com/owner/repo",
    ):
        with pytest.raises(URLValidationError, match="Only 'github.com' repositories are supported"):
            validate_github_url(bad)


def test_path_traversal_and_smuggling_rejected():
    """Reject path traversal, query params, fragments, and backslashes."""
    with pytest.raises(URLValidationError, match="Path traversal"):
        validate_github_url("https://github.com/owner/../repo")

    with pytest.raises(URLValidationError, match="Path traversal"):
        validate_github_url("https://github.com/owner//repo")

    with pytest.raises(URLValidationError, match="Backslashes"):
        validate_github_url(r"https://github.com/owner\repo")

    with pytest.raises(URLValidationError, match="Query parameters and fragments"):
        validate_github_url("https://github.com/owner/repo?foo=bar")


def test_custom_port_and_credentials_rejected():
    """Reject custom ports and embedded userinfo credentials."""
    with pytest.raises(URLValidationError, match="Custom port numbers are prohibited"):
        validate_github_url("https://github.com:8443/owner/repo")

    with pytest.raises(URLValidationError, match="Credentials in URLs are prohibited"):
        validate_github_url("https://user:pass@github.com/owner/repo")

    with pytest.raises(URLValidationError, match="Credentials in URLs are prohibited"):
        validate_github_url("https://ghp_token@github.com/owner/repo")


def test_ip_blocking_ipv4_ipv6_and_mapped():
    """Verify private, loopback, link-local, metadata, and IPv4-mapped IPv6 IPs are blocked."""
    blocked = [
        "127.0.0.1",
        "127.123.0.1",
        "10.0.0.1",
        "172.16.0.1",
        "172.31.255.255",
        "192.168.1.1",
        "169.254.169.254",  # Cloud metadata service
        "::1",
        "fe80::1",
        "fe80::1%eth0",     # IPv6 zone ID
        "fc00::1",
        "fd00::1",
        "::ffff:127.0.0.1",         # IPv4-mapped loopback
        "::ffff:169.254.169.254",   # IPv4-mapped cloud metadata
        "not-an-ip",
    ]
    for addr in blocked:
        assert is_ip_blocked(addr) is True, f"Expected {addr} to be blocked"

    assert is_ip_blocked("140.82.121.4") is False
    assert is_ip_blocked("8.8.8.8") is False


def test_dns_rebinding_private_ip_blocked(monkeypatch):
    """Verify DNS resolving github.com to a private IP is rejected by Layer 5."""
    def fake_getaddrinfo(host, port, *args, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("169.254.169.254", 443))]

    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)
    with pytest.raises(URLValidationError, match="restricted network range"):
        validate_github_url("https://github.com/octocat/Hello-World")


def test_redirect_validation_rules(monkeypatch):
    """Verify centralized redirect validation enforces HTTPS, host whitelist, and IP checks."""
    base = "https://api.github.com/repos/owner/repo"

    # Valid GitHub redirect passes
    resolved = validate_redirect_url("https://objects.githubusercontent.com/github-production/blob", base)
    assert resolved.startswith("https://objects.githubusercontent.com/")

    # Non-HTTPS schemes must fail
    for insecure in (
        "http://github.com/owner/repo",
        "http://api.github.com/repos/owner/repo",
        "file:///etc/passwd",
        "ftp://github.com/file",
    ):
        with pytest.raises(URLValidationError, match="HTTPS is required|non-HTTPS"):
            validate_redirect_url(insecure, base)

    # Disallowed hosts must fail
    for evil in (
        "https://evil.com/steal-token",
        "//evil.com/protocol-relative",
        "https://127.0.0.1/admin",
    ):
        with pytest.raises(URLValidationError, match="unauthorized host"):
            validate_redirect_url(evil, base)

    # Embedded credentials & custom ports on redirect must fail
    with pytest.raises(URLValidationError, match="Embedded credentials"):
        validate_redirect_url("https://attacker:secret@github.com/a/b", base)

    with pytest.raises(URLValidationError, match="Custom ports"):
        validate_redirect_url("https://github.com:8443/a/b", base)

    # Redirect resolving to private IP via DNS must fail
    def private_dns(host, port, *args, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("127.0.0.1", 443))]

    monkeypatch.setattr(socket, "getaddrinfo", private_dns)
    with pytest.raises(URLValidationError, match="restricted network range"):
        validate_redirect_url("https://api.github.com/redirected", base)
