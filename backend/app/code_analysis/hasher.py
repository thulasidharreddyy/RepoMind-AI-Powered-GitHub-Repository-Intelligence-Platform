"""
RepoMind Code Analysis – Deterministic File Hashing
====================================================
Generates SHA-256 hashes of file source content to enable incremental parsing
and prevent unnecessary re-parsing of unchanged source files.
"""

import hashlib
from typing import Optional


def compute_file_hash(content: Optional[str]) -> Optional[str]:
    """
    Compute deterministic SHA-256 hex digest from file content.
    Returns None only when content itself is None; empty string returns SHA-256 of empty bytes.
    """
    if content is None:
        return None
    return hashlib.sha256(content.encode("utf-8", errors="replace")).hexdigest()


def has_file_changed(old_hash: Optional[str], new_hash: Optional[str]) -> bool:
    """Return True if the file content hash differs or no prior hash exists."""
    if old_hash is None or new_hash is None:
        return True
    return old_hash != new_hash
