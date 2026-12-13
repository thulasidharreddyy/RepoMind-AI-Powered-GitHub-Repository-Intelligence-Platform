"""
RepoMind Root Pytest Configuration
===================================
Kept deliberately lightweight so unit tests NEVER require a live PostgreSQL
server or trigger database engine initialization.
All integration DB fixtures live in tests/integration/conftest.py.
"""

import os
import secrets
import socket

import pytest
from cryptography.fernet import Fernet
from dotenv import dotenv_values


def _configure_test_credentials():
    """Isolate the settings singleton before any test module imports the app."""
    local = dotenv_values(".env")

    def configured(name):
        return os.environ.get(name, local.get(name)) or ""

    # Keep the original targets for validation before masking them in the test process.
    test_url = configured("TEST_DATABASE_URL")
    app_urls = (configured("DATABASE_URL"), configured("DATABASE_URL_SYNC"))

    # Only the integration fixtures connect, using their explicit TEST_DATABASE_URL.
    os.environ.update(
        ENVIRONMENT="testing",
        SECRET_KEY=secrets.token_hex(32),
        GITHUB_TOKEN_ENCRYPTION_KEY=Fernet.generate_key().decode("ascii"),
        GITHUB_CLIENT_SECRET="",
        DATABASE_URL="postgresql+asyncpg://unit@db.invalid/repomind_unit",
        DATABASE_URL_SYNC="postgresql+psycopg2://unit@db.invalid/repomind_unit",
        TEST_DATABASE_URL=test_url,
    )
    if test_url:
        from app.core.config import require_test_database_url

        require_test_database_url(test_url, *app_urls)


_configure_test_credentials()


@pytest.fixture(autouse=True)
def mock_github_dns(monkeypatch, request):
    """
    Prevent automated tests from depending on external Internet DNS resolution
    unless explicitly opted out with '@pytest.mark.real_dns'.
    """
    if request.node.get_closest_marker("real_dns"):
        return

    real_getaddrinfo = socket.getaddrinfo

    def _safe_getaddrinfo(host, port, *args, **kwargs):
        h = (host or "").lower()
        if h in (
            "github.com",
            "www.github.com",
            "api.github.com",
            "codeload.github.com",
            "raw.githubusercontent.com",
            "objects.githubusercontent.com",
        ):
            return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("140.82.121.4", int(port or 443)))]
        return real_getaddrinfo(host, port, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", _safe_getaddrinfo)
