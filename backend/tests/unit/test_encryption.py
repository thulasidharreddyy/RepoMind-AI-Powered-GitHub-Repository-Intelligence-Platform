"""
RepoMind Unit Tests – Token Encryption & Masking
=================================================
"""

import pytest
from app.security.encryption import encrypt_token, decrypt_token, mask_token

pytestmark = pytest.mark.unit


def test_token_encryption_and_decryption_roundtrip():
    """Verify sensitive token can be encrypted and faithfully decrypted."""
    raw = "ghp_secure_github_pat_1234567890abcdef"
    encrypted = encrypt_token(raw)

    assert encrypted is not None
    assert encrypted != raw
    assert isinstance(encrypted, str)

    decrypted = decrypt_token(encrypted)
    assert decrypted == raw


def test_empty_token_encryption():
    """Verify empty or None tokens return None cleanly."""
    assert encrypt_token(None) is None
    assert encrypt_token("") is None
    assert encrypt_token("   ") is None

    assert decrypt_token(None) is None
    assert decrypt_token("") is None


def test_mask_token():
    """Verify token masking for safe UI display."""
    assert mask_token(None) is None
    assert mask_token("") is None
    assert mask_token("short") == "********"
    assert mask_token("ghp_12345678") == "ghp_****5678"
    assert mask_token("ghp_abcdefghijklmnop") == "ghp_****mnop"
