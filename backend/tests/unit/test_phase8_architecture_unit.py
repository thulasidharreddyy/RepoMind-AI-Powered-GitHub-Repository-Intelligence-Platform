"""
RepoMind Unit Tests – Phase 8 Architecture & Dependency Visualization
=====================================================================
Exercises:
  - End-to-end import extraction from real Phase 3 Tree-sitter `parse_source_code`
    across Python, JavaScript, TypeScript, Go, Java, C, and C++.
  - Relative/absolute import resolution, multi-submodule Python imports, root-escape
    blocking, duplicate edge aggregation, unresolved dependencies, and cycles.
  - Bounded graph construction & filtering (`include_external`, `language`, `path_prefix`).
  - Separate sanitized Mermaid diagram generation and oversized bounds.
  - Repository-scoped `DependencyGraphService` & FastAPI route status handling.
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import httpx
import pytest

from app.architecture import (
    build_dependency_graph,
    extract_repository_dependencies,
    generate_mermaid_diagram,
    normalize_repo_relative_path,
)
from app.architecture.import_extractor import ImportUnitSnapshot, RepoFileSnapshot
from app.architecture.mermaid_generator import sanitize_mermaid_label
from app.code_analysis.language_detector import detect_language
from app.code_analysis.parser import parse_source_code
from app.services.concurrency import acquire_repository_lock

pytestmark = pytest.mark.unit


def _parse_files_to_snapshots(sources: dict[str, str]):
    files: list[RepoFileSnapshot] = []
    imports: list[ImportUnitSnapshot] = []
    unit_counts: dict[str, dict[str, int]] = {}

    for path, content in sources.items():
        lang = detect_language(path)
        files.append(
            RepoFileSnapshot(
                path=path,
                language=lang,
                parse_status="parsed" if lang else "skipped",
                size_bytes=len(content.encode("utf-8")),
                content=content if path.endswith("go.mod") else None,
            )
        )
        if not lang:
            continue
        parsed = parse_source_code(content, lang, file_path=path)
        counts: dict[str, int] = {}
        for unit in parsed.units:
            counts[unit.unit_type] = counts.get(unit.unit_type, 0) + 1
            if unit.unit_type == "import":
                imports.append(
                    ImportUnitSnapshot(
                        file_path=path,
                        language=parsed.language,
                        name=unit.name,
                        source_text=unit.source_text,
                        start_line=unit.start_line,
                        end_line=unit.end_line,
                    )
                )
        unit_counts[path] = counts

    return files, imports, unit_counts


def test_normalize_repo_relative_path_rejects_traversal_and_unsafe_paths():
    assert normalize_repo_relative_path("app/main.py") == "app/main.py"
    assert normalize_repo_relative_path("app\\core\\config.py") == "app/core/config.py"
    assert normalize_repo_relative_path("../etc/passwd") is None
    assert normalize_repo_relative_path("app/../../secret.py") is None
    assert normalize_repo_relative_path("/etc/passwd") is None
    assert normalize_repo_relative_path("C:\\Windows\\System32") is None
    assert normalize_repo_relative_path("app/main.py\x00.txt") is None


def test_python_relative_multi_submodule_unresolved_and_root_escape():
    files, imports, unit_counts = _parse_files_to_snapshots(
        {
            "backend/app/__init__.py": "",
            "backend/app/main.py": (
                "import os\n"
                "from . import config, services\n"
                "from .services import auth\n"
                "from .missing import nope\n"
                "from ....outside import secret\n"
            ),
            "backend/app/config.py": "SETTING = True\n",
            "backend/app/services/__init__.py": "from ..config import SETTING\n",
            "backend/app/services/auth.py": (
                "from app.config import SETTING\n"
                "from . import missing_sub\n"
            ),
        }
    )

    graph = build_dependency_graph(
        files=files,
        import_units=imports,
        unit_counts_by_file=unit_counts,
        include_external=True,
    )

    edge_pairs = {(e.source, e.target, e.relationship_type) for e in graph.edges}

    assert ("file:backend/app/main.py", "file:backend/app/config.py", "imports_file") in edge_pairs
    assert (
        "file:backend/app/main.py",
        "file:backend/app/services/__init__.py",
        "imports_file",
    ) in edge_pairs
    assert (
        "file:backend/app/main.py",
        "file:backend/app/services/auth.py",
        "imports_file",
    ) in edge_pairs
    assert (
        "file:backend/app/services/__init__.py",
        "file:backend/app/config.py",
        "imports_file",
    ) in edge_pairs
    assert (
        "file:backend/app/services/auth.py",
        "file:backend/app/config.py",
        "imports_file",
    ) in edge_pairs

    # External stdlib module
    assert ("file:backend/app/main.py", "module:python:os", "imports_module") in edge_pairs

    # Missing relative and root-escaping relative imports must stay unresolved without escaping
    assert (
        "file:backend/app/main.py",
        "unresolved:python:.missing",
        "unresolved_import",
    ) in edge_pairs
    assert (
        "file:backend/app/main.py",
        "unresolved:python:....outside",
        "unresolved_import",
    ) in edge_pairs

    escape_edge = next(
        e
        for e in graph.edges
        if e.source == "file:backend/app/main.py" and e.target == "unresolved:python:....outside"
    )
    assert "relative_import_escapes_repository_root" in escape_edge.metadata["resolution_notes"]
    # Zero host paths leaked
    assert all(n.file_path is None or not n.file_path.startswith("/") for n in graph.nodes)


def test_multilanguage_extraction_js_ts_go_java_c_cpp():
    files, imports, unit_counts = _parse_files_to_snapshots(
        {
            "frontend/src/App.tsx": (
                "import React from 'react';\n"
                "import Button from '@/components/Button';\n"
                "import { helper } from './utils';\n"
                "import missing from '../../../../escape';\n"
            ),
            "frontend/src/components/Button.tsx": "export default function Button() { return null; }\n",
            "frontend/src/utils.ts": "export const helper = () => 1;\n",
            "go.mod": "module example.com/myrepo\n",
            "cmd/server/main.go": (
                'package main\n'
                'import (\n'
                '  "fmt"\n'
                '  "example.com/myrepo/internal/auth"\n'
                ')\n'
                'func main() { fmt.Println(auth.Name()) }\n'
            ),
            "internal/auth/service.go": 'package auth\nfunc Name() string { return "ok" }\n',
            "src/main/java/com/acme/App.java": (
                "package com.acme;\n"
                "import java.util.List;\n"
                "import com.acme.UserService;\n"
                "public class App {}\n"
            ),
            "src/main/java/com/acme/UserService.java": "package com.acme;\npublic class UserService {}\n",
            "csrc/main.cpp": (
                '#include <vector>\n'
                '#include "core.hpp"\n'
                '#include "missing_local.h"\n'
                "using namespace std;\n"
                "int main() { return 0; }\n"
            ),
            "csrc/core.hpp": "#pragma once\nint ok();\n",
        }
    )

    graph = build_dependency_graph(
        files=files,
        import_units=imports,
        unit_counts_by_file=unit_counts,
        include_external=True,
    )
    edges = {(e.source, e.target, e.relationship_type) for e in graph.edges}

    # TypeScript / TSX alias & relative & escaped import
    assert ("file:frontend/src/App.tsx", "file:frontend/src/components/Button.tsx", "imports_file") in edges
    assert ("file:frontend/src/App.tsx", "file:frontend/src/utils.ts", "imports_file") in edges
    assert ("file:frontend/src/App.tsx", "module:typescript:react", "imports_module") in edges
    assert ("file:frontend/src/App.tsx", "unresolved:typescript:../../../../escape", "unresolved_import") in edges

    # Go go.mod prefix + stdlib
    assert ("file:cmd/server/main.go", "file:internal/auth/service.go", "imports_file") in edges
    assert ("file:cmd/server/main.go", "module:go:fmt", "imports_module") in edges

    # Java internal class + JDK
    assert (
        "file:src/main/java/com/acme/App.java",
        "file:src/main/java/com/acme/UserService.java",
        "imports_file",
    ) in edges
    assert (
        "file:src/main/java/com/acme/App.java",
        "module:java:java.util.List",
        "imports_module",
    ) in edges

    # C++ local header, external angle header, missing local header (and `using namespace std` excluded)
    assert ("file:csrc/main.cpp", "file:csrc/core.hpp", "imports_file") in edges
    assert ("file:csrc/main.cpp", "module:cpp:<vector>", "imports_module") in edges
    assert ("file:csrc/main.cpp", "unresolved:cpp:missing_local.h", "unresolved_import") in edges
    assert not any("using namespace" in e.target for e in graph.edges)


def test_java_wildcard_static_wildcard_unresolved_and_dedup():
    files, imports, unit_counts = _parse_files_to_snapshots(
        {
            "src/main/java/com/acme/Alpha.java": "package com.acme;\npublic class Alpha {}\n",
            "src/main/java/com/acme/Beta.java": "package com.acme;\npublic class Beta {}\n",
            "src/main/java/com/acme/Gamma.java": "package com.acme;\npublic class Gamma {}\n",
            "src/main/java/com/acme/Constants.java": (
                "package com.acme;\n"
                "public class Constants { public static final int X = 1; }\n"
            ),
            "src/main/java/com/acme/sub/Nested.java": "package com.acme.sub;\npublic class Nested {}\n",
            "src/main/java/com/client/App.java": (
                "package com.client;\n"
                "import com.acme.*;\n"
                "import static com.acme.Constants.*;\n"
                "import com.acme.Alpha;\n"
                "import com.missing.*;\n"
                "import java.util.*;\n"
                "public class App {}\n"
            ),
        }
    )

    graph = build_dependency_graph(
        files=files,
        import_units=imports,
        unit_counts_by_file=unit_counts,
        include_external=True,
    )

    app_edges = [e for e in graph.edges if e.source == "file:src/main/java/com/client/App.java"]
    targets = {e.target: e for e in app_edges}

    # Package wildcard resolves ALL direct classes in com.acme, NOT com.acme.sub.Nested
    assert "file:src/main/java/com/acme/Alpha.java" in targets
    assert "file:src/main/java/com/acme/Beta.java" in targets
    assert "file:src/main/java/com/acme/Gamma.java" in targets
    assert "file:src/main/java/com/acme/Constants.java" in targets
    assert "file:src/main/java/com/acme/sub/Nested.java" not in targets

    # Overlapping com.acme.* + explicit com.acme.Alpha coalesced into ONE deduplicated edge
    alpha_edge = targets["file:src/main/java/com/acme/Alpha.java"]
    assert alpha_edge.metadata["import_count"] == 2
    assert set(alpha_edge.metadata["specifiers"]) == {"com.acme.*", "com.acme.Alpha"}
    assert alpha_edge.metadata["line_numbers"] == [2, 4]

    # Static wildcard + package wildcard hitting Constants.java also coalesces cleanly
    const_edge = targets["file:src/main/java/com/acme/Constants.java"]
    assert const_edge.metadata["import_count"] == 2
    assert set(const_edge.metadata["specifiers"]) == {"com.acme.*", "com.acme.Constants.*"}

    # Unresolved external/unknown wildcard imports handled gracefully
    assert "module:java:com.missing.*" in targets
    assert targets["module:java:com.missing.*"].relationship_type == "imports_module"
    assert targets["module:java:com.missing.*"].resolved is False
    assert "module:java:java.util.*" in targets


def test_cycle_edge_classification_all_topologies():
    # 1. One simple cycle (a <-> b) + leaf
    f1, i1, u1 = _parse_files_to_snapshots(
        {
            "a.py": "import b\nimport leaf\n",
            "b.py": "import a\n",
            "leaf.py": "VAL = 1\n",
        }
    )
    g1 = build_dependency_graph(files=f1, import_units=i1, unit_counts_by_file=u1, include_external=False)
    assert g1.stats.cycle_groups_count == 1
    assert g1.stats.cyclic_nodes_count == 2
    assert g1.stats.cyclic_edges_count == 2
    g1_edges = {(e.source, e.target): e for e in g1.edges}
    assert g1_edges[("file:a.py", "file:b.py")].metadata["is_cyclic"] is True
    assert g1_edges[("file:b.py", "file:a.py")].metadata["is_cyclic"] is True
    assert g1_edges[("file:a.py", "file:leaf.py")].metadata["is_cyclic"] is False

    # 2. Two independent cycles connected by a one-way bridge (a2 -> b1 MUST NOT be marked cyclic)
    f2, i2, u2 = _parse_files_to_snapshots(
        {
            "a1.py": "import a2\n",
            "a2.py": "import a1\nimport b1\n",
            "b1.py": "import b2\n",
            "b2.py": "import b1\n",
        }
    )
    g2 = build_dependency_graph(files=f2, import_units=i2, unit_counts_by_file=u2, include_external=False)
    assert g2.stats.cycle_groups_count == 2
    assert g2.stats.cyclic_nodes_count == 4
    assert g2.stats.cyclic_edges_count == 4
    g2_nodes = {n.id: n for n in g2.nodes}
    assert all(g2_nodes[f"file:{p}"].metadata["in_cycle"] is True for p in ("a1.py", "a2.py", "b1.py", "b2.py"))
    g2_edges = {(e.source, e.target): e for e in g2.edges}
    assert g2_edges[("file:a1.py", "file:a2.py")].metadata["is_cyclic"] is True
    assert g2_edges[("file:a2.py", "file:a1.py")].metadata["is_cyclic"] is True
    assert g2_edges[("file:b1.py", "file:b2.py")].metadata["is_cyclic"] is True
    assert g2_edges[("file:b2.py", "file:b1.py")].metadata["is_cyclic"] is True
    assert g2_edges[("file:a2.py", "file:b1.py")].metadata["is_cyclic"] is False

    # 3. Self-loop (self_mod -> self_mod) plus normal non-cyclic edge (self_mod -> helper)
    f3, i3, u3 = _parse_files_to_snapshots(
        {
            "self_mod.py": "import self_mod\nimport helper\n",
            "helper.py": "OK = True\n",
        }
    )
    g3 = build_dependency_graph(files=f3, import_units=i3, unit_counts_by_file=u3, include_external=False)
    assert g3.stats.cycle_groups_count == 1
    assert g3.stats.cyclic_nodes_count == 1
    assert g3.stats.cyclic_edges_count == 1
    g3_edges = {(e.source, e.target): e for e in g3.edges}
    assert g3_edges[("file:self_mod.py", "file:self_mod.py")].metadata["is_cyclic"] is True
    assert g3_edges[("file:self_mod.py", "file:helper.py")].metadata["is_cyclic"] is False

    # 4. Directed acyclic graph (DAG)
    f4, i4, u4 = _parse_files_to_snapshots(
        {
            "x.py": "import y\nimport z\n",
            "y.py": "import z\n",
            "z.py": "PASS = True\n",
        }
    )
    g4 = build_dependency_graph(files=f4, import_units=i4, unit_counts_by_file=u4, include_external=False)
    assert g4.stats.cycle_groups_count == 0
    assert g4.stats.cyclic_nodes_count == 0
    assert g4.stats.cyclic_edges_count == 0
    assert all(not n.metadata["in_cycle"] for n in g4.nodes)
    assert all(not e.metadata["is_cyclic"] for e in g4.edges)

    # 5. Multiple edges + chord within one strongly connected component plus exiting edge
    f5, i5, u5 = _parse_files_to_snapshots(
        {
            "p.py": "import q\nimport r\n",
            "q.py": "import r\n",
            "r.py": "import p\nimport tail\n",
            "tail.py": "DONE = True\n",
        }
    )
    g5 = build_dependency_graph(files=f5, import_units=i5, unit_counts_by_file=u5, include_external=False)
    assert g5.stats.cycle_groups_count == 1
    assert g5.stats.cyclic_nodes_count == 3
    assert g5.stats.cyclic_edges_count == 4
    g5_edges = {(e.source, e.target): e for e in g5.edges}
    for pair in (
        ("file:p.py", "file:q.py"),
        ("file:p.py", "file:r.py"),
        ("file:q.py", "file:r.py"),
        ("file:r.py", "file:p.py"),
    ):
        assert g5_edges[pair].metadata["is_cyclic"] is True
    assert g5_edges[("file:r.py", "file:tail.py")].metadata["is_cyclic"] is False


def test_duplicate_dependency_aggregation_and_cyclic_dependencies():
    files, imports, unit_counts = _parse_files_to_snapshots(
        {
            "a.py": (
                "from b import ONE\n"
                "from b import TWO\n"
                "import b\n"
            ),
            "b.py": "from a import SOMETHING\n",
            "solo.py": "import os\n",
        }
    )

    graph = build_dependency_graph(
        files=files,
        import_units=imports,
        unit_counts_by_file=unit_counts,
        include_external=False,
    )

    # Duplicate a -> b imports must collapse into ONE deduplicated edge
    a_to_b = [e for e in graph.edges if e.source == "file:a.py" and e.target == "file:b.py"]
    assert len(a_to_b) == 1
    assert a_to_b[0].metadata["import_count"] == 3
    assert a_to_b[0].metadata["line_numbers"] == [1, 2, 3]
    assert a_to_b[0].metadata["is_cyclic"] is True

    # Cycle stats detected cleanly without recursion overflow
    assert graph.stats.cycle_groups_count == 1
    assert graph.stats.cyclic_nodes_count == 2
    assert graph.stats.cyclic_edges_count == 2
    nodes_by_id = {n.id: n for n in graph.nodes}
    assert nodes_by_id["file:a.py"].metadata["in_cycle"] is True
    assert nodes_by_id["file:b.py"].metadata["in_cycle"] is True
    assert nodes_by_id["file:solo.py"].metadata["in_cycle"] is False
    # include_external=False omitted `os`
    assert not any(n.node_type == "external_module" for n in graph.nodes)


def test_graph_bounds_and_prefix_validation():
    sources = {f"pkg/mod_{i}.py": f"import pkg.mod_{(i + 1) % 25}\n" for i in range(25)}
    files, imports, _ = _parse_files_to_snapshots(sources)

    bounded = build_dependency_graph(
        files=files,
        import_units=imports,
        max_nodes=10,
        max_edges=12,
    )
    assert bounded.stats.total_nodes == 25
    assert bounded.stats.displayed_nodes == 10
    assert bounded.stats.displayed_edges <= 12
    assert bounded.stats.truncated is True
    displayed_ids = {n.id for n in bounded.nodes}
    assert all(e.source in displayed_ids and e.target in displayed_ids for e in bounded.edges)

    with pytest.raises(ValueError):
        build_dependency_graph(files=files, import_units=imports, path_prefix="../secret")


def test_mermaid_generator_isolation_sanitization_and_bounds():
    sanitized = sanitize_mermaid_label('<img src=x onerror="alert(1)">;click')
    assert "<" not in sanitized and ">" not in sanitized and '"' not in sanitized
    assert sanitized == "img src=x onerror= alert 1 click"
    assert sanitize_mermaid_label("end") == "mod end"

    files = [
        RepoFileSnapshot(path='bad/<script>alert("xss")</script>/mod.py', language="python"),
        RepoFileSnapshot(path="safe/target.py", language="python"),
    ]
    imports = [
        ImportUnitSnapshot(
            file_path='bad/<script>alert("xss")</script>/mod.py',
            language="python",
            name="safe.target",
            source_text="from safe import target",
            start_line=1,
            end_line=1,
        )
    ]
    graph = build_dependency_graph(files=files, import_units=imports)
    mmd = generate_mermaid_diagram(graph)
    assert mmd.diagram is not None
    assert mmd.diagram.startswith("flowchart LR\n")
    assert "<script>" not in mmd.diagram
    assert "N0[" in mmd.diagram
    assert "N1[" in mmd.diagram
    assert "N0 --> N1" in mmd.diagram or "N1 --> N0" in mmd.diagram

    # Oversized Mermaid check caps deterministically
    big_sources = {f"m{i}.py": f"import m{(i + 1) % 30}\n" for i in range(30)}
    big_files, big_imps, _ = _parse_files_to_snapshots(big_sources)
    big_graph = build_dependency_graph(files=big_files, import_units=big_imps)
    capped = generate_mermaid_diagram(big_graph, max_nodes=8, max_edges=10, max_chars=250)
    assert capped.diagram is not None
    assert len(capped.diagram) <= 250
    assert capped.truncated is True
    assert capped.warning is not None

    # Empty graph
    empty_graph = build_dependency_graph(files=[], import_units=[])
    empty_mmd = generate_mermaid_diagram(empty_graph)
    assert empty_mmd.diagram is None
    assert empty_mmd.rendered_nodes_count == 0


async def test_dependency_graph_api_and_repo_isolation_and_error_states(monkeypatch):
    from app import main
    from app.database import session as database

    repo_a_id = uuid4()
    missing_id = uuid4()
    locked_id = uuid4()

    repo_a = SimpleNamespace(
        id=repo_a_id,
        full_name="org/repo-a",
        status="ready",
        default_branch="main",
    )

    class _MockResult:
        def __init__(self, rows, *, scalar_row=None):
            self._rows = rows
            self._scalar_row = scalar_row

        def all(self):
            return self._rows

        def one_or_none(self):
            return self._scalar_row

    mock_db = AsyncMock()
    executed_stmts = []

    user_id = uuid4()
    test_user = SimpleNamespace(id=user_id, email="arch-unit@example.com", is_active=True)

    async def _mock_execute(stmt, *args, **kwargs):
        executed_stmts.append(stmt)
        sql_str = str(stmt)
        if "FROM repositories" in sql_str:
            where_params = list(stmt.compile().params.values())
            target_id = where_params[0] if where_params else None
            if target_id == repo_a_id:
                return _MockResult([], scalar_row=(repo_a_id, user_id, "org/repo-a", "ready", "main"))
            if target_id == locked_id:
                return _MockResult([], scalar_row=(locked_id, user_id, "org/deleting", "deleting", "main"))
            return _MockResult([], scalar_row=None)
        if "FROM repository_files" in sql_str:
            return _MockResult(
                [
                    ("app/main.py", "python", "parsed", False, False, 120),
                    ("app/util.py", "python", "parsed", False, False, 60),
                ]
            )
        if "count(" in sql_str.lower():
            return _MockResult([("app/main.py", "import", 1), ("app/util.py", "function", 1)])
        return _MockResult([("app/main.py", "python", "app.util", "from app.util import x", 1, 1)])

    mock_db.execute = AsyncMock(side_effect=_mock_execute)

    async def _override_get_db():
        yield mock_db

    from app.api import deps
    monkeypatch.setitem(main.app.dependency_overrides, database.get_db, _override_get_db)
    monkeypatch.setitem(main.app.dependency_overrides, deps.get_current_user, lambda: test_user)

    try:
        transport = httpx.ASGITransport(app=main.app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            # 1. Valid graph JSON
            ok_resp = await client.get(f"/api/v1/repositories/{repo_a_id}/dependency-graph")
            assert ok_resp.status_code == 200, ok_resp.text
            body = ok_resp.json()
            assert body["repository_id"] == str(repo_a_id)
            assert body["stats"]["internal_edges"] == 1
            assert body["mermaid_diagram"].startswith("flowchart LR")
            # Defect 1 regression: ordinary repo without go.mod must NEVER query RepositoryFile.content
            for stmt in executed_stmts:
                col_keys = [getattr(c, "key", None) for c in getattr(stmt, "selected_columns", [])]
                assert "content" not in col_keys

            # 2. Invalid path prefix escaping repo -> 400
            bad_prefix = await client.get(
                f"/api/v1/repositories/{repo_a_id}/dependency-graph?path_prefix=../etc"
            )
            assert bad_prefix.status_code == 400

            # 3. Missing repository -> 404
            nf_resp = await client.get(f"/api/v1/repositories/{missing_id}/dependency-graph")
            assert nf_resp.status_code == 404

            # 4. Invalid UUID -> 422
            inv_uuid = await client.get("/api/v1/repositories/not-a-uuid/dependency-graph")
            assert inv_uuid.status_code == 422

            # 5. Repository in deleting state -> 409
            del_resp = await client.get(f"/api/v1/repositories/{locked_id}/dependency-graph")
            assert del_resp.status_code == 409

            # 6. Active exclusive repo lock -> 409
            async with acquire_repository_lock(repo_a_id):
                busy_resp = await client.get(f"/api/v1/repositories/{repo_a_id}/dependency-graph")
                assert busy_resp.status_code == 409
    finally:
        main.app.dependency_overrides.clear()


async def test_dependency_graph_selectively_fetches_manifest_content_only():
    from app.services.dependency_graph_service import DependencyGraphService

    repo_id = uuid4()
    repo_obj = SimpleNamespace(
        id=repo_id,
        full_name="org/go-repo",
        status="ready",
        default_branch="main",
    )

    class _MockResult:
        def __init__(self, rows, *, scalar_row=None):
            self._rows = rows
            self._scalar_row = scalar_row

        def all(self):
            return self._rows

        def one_or_none(self):
            return self._scalar_row

    metadata_rows = [
        ("cmd/main.go", "go", "parsed", False, False, 100),
        ("go.mod", None, "skipped", False, False, 30),
        ("internal/pkg/helper.go", "go", "parsed", False, False, 90),
    ]
    manifest_rows = [("go.mod", "module example.com/gomod")]
    counts_rows = [("cmd/main.go", "import", 1)]
    import_rows = [("cmd/main.go", "go", "example.com/gomod/internal/pkg", '"example.com/gomod/internal/pkg"', 3, 3)]

    executed_sql = []

    async def _execute(stmt, *args, **kwargs):
        sql_str = str(stmt)
        executed_sql.append((sql_str, stmt))
        if len(executed_sql) == 1:
            return _MockResult([], scalar_row=(repo_id, None, "org/go-repo", "ready", "main"))
        if len(executed_sql) == 2:
            return _MockResult(metadata_rows)
        if len(executed_sql) == 3:
            return _MockResult(manifest_rows)
        if len(executed_sql) == 4:
            return _MockResult(counts_rows)
        return _MockResult(import_rows)

    db = AsyncMock()
    db.execute = AsyncMock(side_effect=_execute)

    result = await DependencyGraphService.get_repository_dependency_graph(repo_id=repo_id, db=db)

    assert len(executed_sql) == 5
    # Repository lookup must not trigger selectin eager load of Repository.files
    assert "FROM repositories" in executed_sql[0][0]
    # Second query (RepositoryFile metadata) must NEVER select `repository_files.content`
    file_meta_cols = [getattr(c, "key", None) for c in executed_sql[1][1].selected_columns]
    assert "content" not in file_meta_cols

    # Third selective query fetches `content` scoped strictly to `go.mod` path filter
    manifest_cols = [getattr(c, "key", None) for c in executed_sql[2][1].selected_columns]
    assert "content" in manifest_cols
    assert "repository_files.path IN" in executed_sql[2][0]

    # Internal Go resolution via selectively loaded `go.mod` still works
    edges = {(e["source"], e["target"], e["relationship_type"]) for e in result["edges"]}
    assert ("file:cmd/main.go", "file:internal/pkg/helper.go", "imports_file") in edges
