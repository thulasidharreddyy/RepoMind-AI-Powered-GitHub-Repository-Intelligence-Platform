"""
RepoMind Code Analysis – Language Detection
============================================
Maps source file extensions to the seven approved Tree-sitter languages:
  - Python
  - JavaScript
  - TypeScript
  - Java
  - Go
  - C
  - C++

Unsupported extensions return None and are handled safely without parsing errors.
"""

import os
from typing import Optional, Dict

SUPPORTED_LANGUAGES = frozenset({
    "python",
    "javascript",
    "typescript",
    "java",
    "go",
    "c",
    "cpp",
})

EXTENSION_TO_LANGUAGE: Dict[str, str] = {
    # Python
    ".py": "python",
    ".pyw": "python",
    # JavaScript
    ".js": "javascript",
    ".jsx": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    # TypeScript
    ".ts": "typescript",
    ".tsx": "typescript",
    ".mts": "typescript",
    ".cts": "typescript",
    # Java
    ".java": "java",
    # Go
    ".go": "go",
    # C
    ".c": "c",
    ".h": "c",
    # C++
    ".cpp": "cpp",
    ".cc": "cpp",
    ".cxx": "cpp",
    ".c++": "cpp",
    ".hpp": "cpp",
    ".hh": "cpp",
    ".hxx": "cpp",
    ".h++": "cpp",
}


def detect_language(file_path: str) -> Optional[str]:
    """
    Detect programming language from file extension.
    Returns one of the 7 supported language identifiers, or None if unsupported.
    """
    if not file_path:
        return None
    _, ext = os.path.splitext(file_path.strip().lower())
    return EXTENSION_TO_LANGUAGE.get(ext)


def is_tsx_file(file_path: str) -> bool:
    """Return True if the TypeScript file uses TSX JSX grammar."""
    if not file_path:
        return False
    _, ext = os.path.splitext(file_path.strip().lower())
    return ext == ".tsx"
