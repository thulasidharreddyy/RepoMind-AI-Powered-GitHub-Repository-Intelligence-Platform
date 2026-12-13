"""
RepoMind Security – Token Encryption at Rest
==============================================
Provides symmetric encryption for sensitive credentials (e.g. GitHub Personal Access Tokens).
Uses Fernet (AES-128 in CBC mode with HMAC SHA-256 for message authentication).

Tokens are NEVER stored in plaintext in the database or logs.
"""

from typing import Optional
from cryptography.fernet import Fernet, InvalidToken
from app.core.config import settings
from app.core.logging import get_logger

logger = get_logger(__name__)


def _get_fernet() -> Fernet:
    """Instantiate Fernet using the configured application encryption key."""
    key = settings.github_token_encryption_key.encode("utf-8")
    return Fernet(key)


def encrypt_token(plain_token: Optional[str]) -> Optional[str]:
    """
    Encrypt a plaintext token for secure storage at rest.
    Returns ciphertext string or None if input is empty.
    """
    if not plain_token or not plain_token.strip():
        return None
    fernet = _get_fernet()
    encrypted_bytes = fernet.encrypt(plain_token.strip().encode("utf-8"))
    return encrypted_bytes.decode("utf-8")


def decrypt_token(encrypted_token: Optional[str]) -> Optional[str]:
    """
    Decrypt an encrypted token retrieved from the database.
    Returns plaintext token string or None if input is empty.
    """
    if not encrypted_token or not encrypted_token.strip():
        return None
    try:
        fernet = _get_fernet()
        decrypted_bytes = fernet.decrypt(encrypted_token.strip().encode("utf-8"))
        return decrypted_bytes.decode("utf-8")
    except InvalidToken:
        logger.error("token_decryption_failed", error="Invalid encryption key or corrupted data")
        return None
    except Exception as e:
        logger.error("token_decryption_error", error=str(e))
        return None


def mask_token(token: Optional[str]) -> Optional[str]:
    """
    Mask a token for safe UI display (e.g., 'ghp_abcd1234...' -> 'ghp_****1234').
    Never exposes the full token string to the client.
    """
    if not token:
        return None
    token = token.strip()
    if len(token) <= 8:
        return "********"
    prefix = token[:4]
    suffix = token[-4:]
    return f"{prefix}****{suffix}"
