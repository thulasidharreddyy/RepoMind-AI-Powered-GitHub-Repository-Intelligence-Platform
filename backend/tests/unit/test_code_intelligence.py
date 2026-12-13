"""
RepoMind Unit Tests – Phase 3 Code Intelligence Engine
=======================================================
Uses actual Tree-sitter parsing (NO mocked parser output) across real
source fixtures for all 7 approved languages, centralized file filtering,
500 KB boundary verification, SHA-256 hashing, and malformed syntax resilience.
"""

import pytest

from app.code_analysis.file_filter import (
    is_binary_extension,
    is_file_ignored,
    is_file_oversized,
    should_parse_file,
)
from app.code_analysis.hasher import compute_file_hash, has_file_changed
from app.code_analysis.language_detector import SUPPORTED_LANGUAGES, detect_language
from app.code_analysis.parser import parse_source_code

pytestmark = pytest.mark.unit


# ---------------------------------------------------------------------------
# 1. Language Detection Tests
# ---------------------------------------------------------------------------

def test_language_detection_for_all_seven_languages():
    """Verify extension mapping covers all 7 approved languages and ignores unsupported types."""
    assert len(SUPPORTED_LANGUAGES) == 7
    expected = {
        "main.py": "python",
        "gui/app.pyw": "python",
        "index.js": "javascript",
        "components/App.jsx": "javascript",
        "module.mjs": "javascript",
        "server.ts": "typescript",
        "Page.tsx": "typescript",
        "App.java": "java",
        "cmd/server/main.go": "go",
        "src/parser.c": "c",
        "include/parser.h": "c",
        "engine/core.cpp": "cpp",
        "include/core.hpp": "cpp",
        "README.md": None,
        "config.json": None,
        "styles.css": None,
    }
    for path, lang in expected.items():
        assert detect_language(path) == lang


# ---------------------------------------------------------------------------
# 2. File Filtering & 500 KB Boundary Tests
# ---------------------------------------------------------------------------

def test_file_filtering_and_500kb_boundary():
    """Verify directory filtering, binary filtering, and exact 500 KB (512,000 bytes) boundary."""
    # Must skip required directories
    assert is_file_ignored(".git/config") is True
    assert is_file_ignored("node_modules/react/index.js") is True
    assert is_file_ignored("backend/venv/Lib/site.py") is True
    assert is_file_ignored("frontend/dist/assets/index.js") is True
    assert is_file_ignored("build/output.py") is True

    # Must NOT falsely ignore paths that happen to contain 'dist' or 'build' as substrings
    assert is_file_ignored("src/redist/helper.py") is False
    assert is_file_ignored("app/builder/factory.py") is False

    # Task 3 Regression: files named 'build', '.git', 'dist', 'venv' OUTSIDE ignored directories
    # must NOT be excluded merely because their filename matches an ignored directory name
    assert is_file_ignored("build") is False
    assert is_file_ignored("src/build") is False
    assert is_file_ignored("docs/.git") is False
    assert is_file_ignored("scripts/dist") is False
    assert is_file_ignored("app/venv") is False
    # Whereas actual directories named 'build', '.git', etc. MUST remain ignored
    assert is_file_ignored("build/", is_dir=True) is True
    assert is_file_ignored("build", is_dir=True) is True
    assert is_file_ignored("src/build/bundle.js") is True
    assert is_file_ignored("docs/.git/HEAD") is True

    # Binary extensions
    assert is_binary_extension("assets/logo.png") is True
    assert is_binary_extension("bin/app.exe") is True
    assert is_binary_extension("src/main.py") is False

    # Exact 500 KB = 512,000 bytes limit boundary
    limit = 500 * 1024
    assert is_file_oversized(limit, max_size_bytes=limit) is False
    assert is_file_oversized(limit + 1, max_size_bytes=limit) is True

    # Content byte length exceeding 500 KB
    ok_eligible, reason_ok = should_parse_file(
        "src/ok.py", size_bytes=limit, is_binary=False, is_ignored=False, content="x" * 100, max_size_bytes=limit
    )
    assert ok_eligible is True and reason_ok is None

    big_eligible, reason_big = should_parse_file(
        "src/big.py", size_bytes=limit + 1, is_binary=False, is_ignored=False, content="x" * (limit + 1), max_size_bytes=limit
    )
    assert big_eligible is False and reason_big == "exceeds_size_limit"


# ---------------------------------------------------------------------------
# 3. Deterministic File Hashing Tests
# ---------------------------------------------------------------------------

def test_deterministic_sha256_hashing():
    """Verify hash stability for unchanged files and immediate divergence on changes."""
    h1 = compute_file_hash("def a(): return 1")
    h2 = compute_file_hash("def a(): return 1")
    h3 = compute_file_hash("def a(): return 2")

    assert h1 is not None and len(h1) == 64
    assert h1 == h2
    assert not has_file_changed(h1, h2)
    assert has_file_changed(h1, h3)
    assert compute_file_hash(None) is None
    assert compute_file_hash("") is not None


# ---------------------------------------------------------------------------
# 4. Real Tree-sitter Parsing Across All 7 Languages
# ---------------------------------------------------------------------------

def test_parse_python_fixture_extracts_all_unit_types_with_exact_lines():
    """Parse real Python source code and verify functions, classes, methods, imports, docstrings, and lines."""
    py_source = (
        '"""Module level documentation."""\n'
        "import os\n"
        "from typing import List\n"
        "\n"
        "def add(a: int, b: int) -> int:\n"
        '    """Add two integers."""\n'
        "    return a + b\n"
        "\n"
        "@staticmethod\n"
        "def helper_one():\n"
        "    return 1\n"
        "\n"
        "async def fetch_async(url: str):\n"
        "    return url\n"
        "\n"
        "class Calculator:\n"
        '    """Simple calculator."""\n'
        "    def multiply(self, x: int, y: int) -> int:\n"
        "        return x * y\n"
    )
    res = parse_source_code(py_source, "python", "calc.py")
    assert res.has_errors is False
    assert res.language == "python"

    funcs = [u for u in res.units if u.unit_type == "function"]
    classes = [u for u in res.units if u.unit_type == "class"]
    methods = [u for u in res.units if u.unit_type == "method"]
    imports = [u for u in res.units if u.unit_type == "import"]
    docs = [u for u in res.units if u.unit_type == "docstring"]

    assert [f.name for f in funcs] == ["add", "helper_one", "fetch_async"]
    assert len(funcs) >= 3
    assert funcs[0].start_line == 5 and funcs[0].end_line == 7
    assert "return a + b" in funcs[0].source_text
    assert funcs[0].docstring == "Add two integers."
    # Decorated function starts on decorator line 9
    assert funcs[1].start_line == 9 and funcs[1].end_line == 11
    assert "@staticmethod" in funcs[1].source_text

    assert len(classes) == 1 and classes[0].name == "Calculator"
    assert classes[0].start_line == 16 and classes[0].end_line == 19
    assert len(methods) == 1 and methods[0].name == "multiply"
    assert methods[0].qualified_name == "Calculator.multiply"
    assert methods[0].start_line == 18 and methods[0].end_line == 19

    assert len(imports) == 2
    assert len(docs) >= 3  # module + add + Calculator


def test_parse_javascript_fixture_extracts_functions_classes_methods_imports():
    """Parse real JS fixture extracting >= 3 functions, classes, methods, imports, and JSDoc."""
    js_source = (
        "import { api } from './api';\n"
        "\n"
        "/** Greet user */\n"
        "function greet(name) {\n"
        "  return `Hi ${name}`;\n"
        "}\n"
        "\n"
        "const square = (n) => n * n;\n"
        "\n"
        "export function exportedHelper(v) {\n"
        "  return v + 1;\n"
        "}\n"
        "\n"
        "class UserService {\n"
        "  getUser(id) {\n"
        "    return api(id);\n"
        "  }\n"
        "}\n"
    )
    res = parse_source_code(js_source, "javascript", "service.js")
    assert res.has_errors is False

    funcs = [u for u in res.units if u.unit_type == "function"]
    classes = [u for u in res.units if u.unit_type == "class"]
    methods = [u for u in res.units if u.unit_type == "method"]
    imports = [u for u in res.units if u.unit_type == "import"]
    docs = [u for u in res.units if u.unit_type == "docstring"]

    assert [f.name for f in funcs] == ["greet", "square", "exportedHelper"]
    assert len(funcs) >= 3
    assert funcs[0].start_line == 4 and funcs[0].end_line == 6
    assert funcs[1].start_line == 8 and funcs[1].end_line == 8
    assert "Greet user" in (funcs[0].docstring or "")
    assert len(docs) >= 1

    assert [c.name for c in classes] == ["UserService"]
    assert [m.qualified_name for m in methods] == ["UserService.getUser"]
    assert len(imports) == 1 and imports[0].name == "./api"


def test_parse_typescript_and_tsx_fixtures():
    """Parse real TypeScript and TSX source code cleanly."""
    ts_source = (
        "import type { Config } from './types';\n"
        "export function initConfig(c: Config): boolean {\n"
        "  return true;\n"
        "}\n"
        "export class Runner {\n"
        "  execute(task: string): void {}\n"
        "}\n"
    )
    res = parse_source_code(ts_source, "typescript", "runner.ts")
    assert res.has_errors is False
    assert any(u.unit_type == "import" and u.name == "./types" for u in res.units)
    assert any(u.unit_type == "function" and u.name == "initConfig" for u in res.units)
    assert any(u.unit_type == "class" and u.name == "Runner" for u in res.units)
    assert any(u.unit_type == "method" and u.qualified_name == "Runner.execute" for u in res.units)

    tsx_source = "export const Card = ({ title }: { title: string }) => <div>{title}</div>;\n"
    tsx_res = parse_source_code(tsx_source, "typescript", "Card.tsx")
    assert tsx_res.has_errors is False
    assert any(u.unit_type == "function" and u.name == "Card" for u in tsx_res.units)


def test_parse_java_go_c_cpp_fixtures():
    """Parse real Java, Go, C, and C++ source fixtures accurately."""
    java_src = (
        "import java.util.List;\n"
        "/** Main app */\n"
        "public class OrderApp {\n"
        "  public OrderApp() {}\n"
        "  public int compute(int x) { return x * 2; }\n"
        "}\n"
    )
    j_res = parse_source_code(java_src, "java", "OrderApp.java")
    assert j_res.has_errors is False
    assert any(u.unit_type == "import" for u in j_res.units)
    assert any(u.unit_type == "class" and u.name == "OrderApp" for u in j_res.units)
    assert any(u.unit_type == "method" and u.qualified_name == "OrderApp.compute" for u in j_res.units)

    go_src = (
        'package main\n'
        'import (\n'
        '  "fmt"\n'
        '  "net/http"\n'
        ')\n'
        'type Server struct { Port int }\n'
        'func StartServer() {}\n'
        'func (s *Server) Handle() { fmt.Println("ok") }\n'
    )
    g_res = parse_source_code(go_src, "go", "main.go")
    assert g_res.has_errors is False
    assert len([u for u in g_res.units if u.unit_type == "import"]) == 2
    assert any(u.unit_type == "class" and u.name == "Server" for u in g_res.units)
    assert any(u.unit_type == "function" and u.name == "StartServer" for u in g_res.units)
    assert any(u.unit_type == "method" and u.qualified_name == "Server.Handle" for u in g_res.units)

    c_src = (
        "#include <stdio.h>\n"
        "struct Point { int x; int y; };\n"
        "int *alloc_point(int n) { return 0; }\n"
        "int sum_xy(int x, int y) { return x + y; }\n"
    )
    c_res = parse_source_code(c_src, "c", "point.c")
    assert c_res.has_errors is False
    inc = [u for u in c_res.units if u.unit_type == "import"]
    assert len(inc) == 1 and inc[0].start_line == 1 and inc[0].end_line == 1
    assert any(u.unit_type == "class" and u.name == "Point" for u in c_res.units)
    assert sorted(u.name for u in c_res.units if u.unit_type == "function") == ["alloc_point", "sum_xy"]

    cpp_src = (
        "#include <vector>\n"
        "class Engine {\n"
        "public:\n"
        "  void run() {}\n"
        "};\n"
        "void Engine::stop() {}\n"
        "int top_helper(int v) { return v; }\n"
    )
    cpp_res = parse_source_code(cpp_src, "cpp", "engine.cpp")
    assert cpp_res.has_errors is False
    assert any(u.unit_type == "class" and u.name == "Engine" for u in cpp_res.units)
    assert any(u.unit_type == "method" and u.qualified_name == "Engine::run" for u in cpp_res.units)
    assert any(u.unit_type == "method" and u.qualified_name == "Engine::stop" for u in cpp_res.units)
    assert any(u.unit_type == "function" and u.name == "top_helper" for u in cpp_res.units)


def test_empty_malformed_and_utf8_source_resilience():
    """Verify empty files, multibyte UTF-8 offsets, and malformed syntax do not crash parser."""
    empty_res = parse_source_code("   \n  ", "python", "empty.py")
    assert empty_res.units == [] and empty_res.has_errors is False

    utf8_src = "# Comment with emoji 🚀 and café\ndef compute_val():\n    return 42\n"
    utf8_res = parse_source_code(utf8_src, "python", "utf8.py")
    fn = [u for u in utf8_res.units if u.unit_type == "function"][0]
    assert fn.name == "compute_val"
    assert fn.source_text == "def compute_val():\n    return 42"
    assert fn.start_line == 2 and fn.end_line == 3

    malformed_src = "def broken(:\n    pass\n\ndef healthy_func():\n    return 99\n"
    bad_res = parse_source_code(malformed_src, "python", "broken.py")
    assert bad_res.has_errors is True
    assert bad_res.error_summary is not None
    # Healthy part still extracted cleanly without crashing
    assert any(u.name == "healthy_func" for u in bad_res.units)
