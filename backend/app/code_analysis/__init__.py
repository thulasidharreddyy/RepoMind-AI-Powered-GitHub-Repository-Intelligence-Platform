"""
RepoMind Code Analysis Package (Phase 3)
=========================================
Modular AST parsing, language detection, centralized filtering, and SHA-256 hashing.
"""

from app.code_analysis.file_filter import (
    BINARY_EXTENSIONS,
    IGNORED_DIR_NAMES,
    is_binary_extension,
    is_file_ignored,
    is_file_oversized,
    should_parse_file,
)
from app.code_analysis.hasher import compute_file_hash, has_file_changed
from app.code_analysis.language_detector import (
    EXTENSION_TO_LANGUAGE,
    SUPPORTED_LANGUAGES,
    detect_language,
)
from app.code_analysis.parser import ExtractedCodeUnit, ParseResult, parse_source_code

__all__ = [
    "BINARY_EXTENSIONS",
    "IGNORED_DIR_NAMES",
    "EXTENSION_TO_LANGUAGE",
    "SUPPORTED_LANGUAGES",
    "ExtractedCodeUnit",
    "ParseResult",
    "compute_file_hash",
    "detect_language",
    "has_file_changed",
    "is_binary_extension",
    "is_file_ignored",
    "is_file_oversized",
    "parse_source_code",
    "should_parse_file",
]
