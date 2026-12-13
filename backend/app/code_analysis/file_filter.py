"""
RepoMind Code Analysis – Centralized File Filtering
====================================================
Single source of truth for deciding which repository files are eligible for
source-content retrieval and Phase 3 Tree-sitter parsing.
Used consistently by GitHub REST ingestion, Git clone fallback, and Code Intelligence.
"""

import os
from pathlib import PurePosixPath
from typing import Optional, Tuple

from app.core.config import settings

# Binary or non-source asset extensions skipped before reading content or parsing
BINARY_EXTENSIONS = frozenset({
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".svg", ".bmp", ".tiff",
    ".pdf", ".zip", ".tar", ".gz", ".bz2", ".xz", ".7z", ".rar",
    ".exe", ".dll", ".so", ".dylib", ".bin", ".obj", ".o", ".a", ".lib",
    ".mp3", ".mp4", ".wav", ".avi", ".mov", ".mkv", ".flac",
    ".woff", ".woff2", ".ttf", ".eot", ".otf",
    ".pyc", ".pyd", ".pyo", ".class", ".jar", ".war", ".ear",
    ".sqlite", ".db", ".sqlite3", ".wasm",
})

# Directory names skipped from deep code analysis (segment-exact match, case-insensitive)
IGNORED_DIR_NAMES = frozenset({
    ".git",
    ".github",
    "node_modules",
    "venv",
    ".venv",
    "env",
    "__pycache__",
    "dist",
    "build",
    ".next",
    ".nuxt",
    "target",
    ".idea",
    ".vscode",
    ".pytest_cache",
    ".mypy_cache",
})


def normalize_repo_path(path: str) -> str:
    """Normalize a repository-relative path using forward slashes."""
    return path.replace("\\", "/").lstrip("/")


def is_file_ignored(path: str, is_dir: Optional[bool] = None) -> bool:
    """
    Check if directory segments of a path match IGNORED_DIR_NAMES.

    - When checking a directory path (is_dir=True or trailing '/'), every segment is inspected.
    - When checking a file path (default), ONLY parent directory segments (parts[:-1]) are
      inspected so legitimate regular files named 'build', '.git', or 'dist' outside ignored
      directories are NOT falsely excluded.
    """
    if not path or not path.strip():
        return True

    trailing_slash = path.endswith("/") or path.endswith("\\")
    treat_as_dir = is_dir if is_dir is not None else trailing_slash

    norm = normalize_repo_path(path).rstrip("/")
    if not norm:
        return True

    parts = [p.lower() for p in PurePosixPath(norm).parts if p]
    if not parts:
        return True

    dir_segments = parts if treat_as_dir else parts[:-1]
    return any(segment in IGNORED_DIR_NAMES for segment in dir_segments)


def is_binary_extension(path: str) -> bool:
    """Return True if the file extension classifies it as a binary or media asset."""
    if not path:
        return False
    _, ext = os.path.splitext(path.lower())
    return ext in BINARY_EXTENSIONS


def is_file_oversized(
    size_bytes: int,
    content: Optional[str] = None,
    max_size_bytes: Optional[int] = None,
) -> bool:
    """
    Return True if the file exceeds the configured size ceiling (default 500 KiB = 512,000 bytes).
    Files of size <= max_size_bytes are permitted; size > max_size_bytes are skipped.
    """
    limit = max_size_bytes if max_size_bytes is not None else (settings.max_file_size_kb * 1024)
    if size_bytes > limit:
        return True
    if content is not None and len(content.encode("utf-8", errors="ignore")) > limit:
        return True
    return False


def should_parse_file(
    path: str,
    size_bytes: int,
    is_binary: bool = False,
    is_ignored: Optional[bool] = None,
    content: Optional[str] = None,
    max_size_bytes: Optional[int] = None,
) -> Tuple[bool, Optional[str]]:
    """
    Determine if a file is eligible for parsing before allocating AST structures.

    Returns:
        Tuple[bool, Optional[str]]: (is_eligible, skip_reason_if_ineligible)
    """
    if is_ignored if is_ignored is not None else is_file_ignored(path, is_dir=False):
        return False, "ignored_directory"
    if is_binary or is_binary_extension(path):
        return False, "binary_file"
    if is_file_oversized(size_bytes, content=content, max_size_bytes=max_size_bytes):
        return False, "exceeds_size_limit"
    if content is None:
        return False, "no_content"
    if "\x00" in content:
        return False, "binary_null_byte"
    return True, None
