"""
RepoMind Integration Tests – Phase 8 Architecture & Dependency Visualization (PG 16)
====================================================================================
Exercises the end-to-end Phase 8 workflow against isolated `repomind_test` PostgreSQL 16
and real Tree-sitter `CodeIntelligenceService` parsing:
  - Python repository with >= 5 real import relationships (matching Phase 8 gate)
  - Relative, cyclic, external, and unresolved imports
  - Strict repository isolation (Repo B files/edges never leak into Repo A graph)
  - Graceful empty-repository response, path/language filtering, 400/404/409 handling
  - Sanitized Mermaid generation returned alongside graph JSON
"""

import uuid
import pytest
from sqlalchemy import event

from app.core.config import settings
from app.models.repository import Repository, RepositoryFile
from app.services.code_intelligence_service import CodeIntelligenceService
from app.services.concurrency import acquire_repository_lock
from app.services.repository_service import RepositoryService
from app.vector_store.chroma_store import ChromaVectorStore
from tests.integration.conftest import test_engine

pytestmark = pytest.mark.integration


def _make_repo(db_session, *, slug: str, user_id=None) -> Repository:
    uid = uuid.uuid4().hex[:6]
    repo = Repository(
        user_id=user_id,
        owner="phase8-test",
        name=slug,
        full_name=f"phase8-test/{slug}-{uid}",
        url=f"https://github.com/phase8-test/{slug}-{uid}",
        status="ready",
    )
    db_session.add(repo)
    return repo


async def _add_and_parse(db_session, repo: Repository, files_spec: list[tuple[str, str]]) -> None:
    await db_session.flush()
    for path, content in files_spec:
        ext = "." + path.rsplit(".", 1)[-1] if "." in path else ""
        db_session.add(
            RepositoryFile(
                repository_id=repo.id,
                path=path,
                size_bytes=len(content.encode("utf-8")),
                extension=ext,
                is_binary=False,
                is_ignored=False,
                content=content,
            )
        )
    await db_session.commit()
    await CodeIntelligenceService.analyze_repository_locked(repo=repo, db=db_session, force=True)


@pytest.mark.asyncio
async def test_phase8_e2e_python_dependency_graph_isolation_and_error_handling(
    client, db_session, test_user, tmp_path
):
    repo_a = _make_repo(db_session, slug="py-arch-a", user_id=test_user.id)
    repo_b = _make_repo(db_session, slug="py-arch-b", user_id=test_user.id)
    repo_empty = _make_repo(db_session, slug="py-empty", user_id=test_user.id)

    await _add_and_parse(
        db_session,
        repo_a,
        [
            ("app/__init__.py", ""),
            (
                "app/main.py",
                (
                    "import logging\n"
                    "from app.core.config import settings\n"
                    "from app.api.routes import router\n"
                    "from .missing_mod import MissingSymbol\n"
                ),
            ),
            ("app/core/__init__.py", ""),
            ("app/core/config.py", "settings = {'env': 'test'}\n"),
            ("app/api/__init__.py", ""),
            (
                "app/api/routes.py",
                (
                    "from ..services.auth import verify_user\n"
                    "from ..services.users import get_user\n"
                ),
            ),
            ("app/services/__init__.py", ""),
            (
                "app/services/auth.py",
                (
                    "from app.core.config import settings\n"
                    "from .users import UserRecord\n"
                ),
            ),
            (
                "app/services/users.py",
                (
                    "from .auth import verify_user\n"
                    "class UserRecord:\n"
                    "    pass\n"
                ),
            ),
        ],
    )

    await _add_and_parse(
        db_session,
        repo_b,
        [
            ("secret_pkg/__init__.py", ""),
            ("secret_pkg/entry.py", "from .helper import do_secret\n"),
            ("secret_pkg/helper.py", "def do_secret(): return 1\n"),
        ],
    )
    await db_session.commit()

    v_store = ChromaVectorStore(
        persist_dir=str(tmp_path / "chroma_phase8"), anonymized_telemetry=False
    )
    executed_sql: list[str] = []

    def _capture_sql(conn, cursor, statement, parameters, context, executemany):
        executed_sql.append(statement)

    try:
        # 1. Repo A full graph (>= 5 internal import relationships + cycles + external + unresolved)
        event.listen(test_engine.sync_engine, "before_cursor_execute", _capture_sql)
        try:
            resp_a = await client.get(f"/api/v1/repositories/{repo_a.id}/dependency-graph")
        finally:
            event.remove(test_engine.sync_engine, "before_cursor_execute", _capture_sql)
        assert resp_a.status_code == 200, resp_a.text
        # Verify real SQL never selects `repository_files.content` for non-manifest repos
        assert any("FROM repository_files" in s for s in executed_sql)
        assert not any("repository_files.content" in s for s in executed_sql)
        body_a = resp_a.json()

        assert body_a["repository_id"] == str(repo_a.id)
        assert body_a["full_name"] == repo_a.full_name
        assert body_a["stats"]["internal_edges"] >= 5
        assert body_a["stats"]["external_edges"] >= 1
        assert body_a["stats"]["unresolved_edges"] >= 1
        assert body_a["stats"]["cycle_groups_count"] == 1
        assert body_a["mermaid_diagram"] is not None
        assert body_a["mermaid_diagram"].startswith("flowchart LR")

        edge_pairs = {(e["source"], e["target"]) for e in body_a["edges"]}
        assert ("file:app/main.py", "file:app/core/config.py") in edge_pairs
        assert ("file:app/main.py", "file:app/api/routes.py") in edge_pairs
        assert ("file:app/api/routes.py", "file:app/services/auth.py") in edge_pairs
        assert ("file:app/api/routes.py", "file:app/services/users.py") in edge_pairs
        assert ("file:app/services/auth.py", "file:app/core/config.py") in edge_pairs
        assert ("file:app/services/auth.py", "file:app/services/users.py") in edge_pairs
        assert ("file:app/services/users.py", "file:app/services/auth.py") in edge_pairs

        # Repo B data must never appear in Repo A's graph
        assert not any("secret_pkg" in n["id"] for n in body_a["nodes"])

        # 2. Filtered graph (exclude external + path_prefix)
        filtered = await client.get(
            f"/api/v1/repositories/{repo_a.id}/dependency-graph"
            "?include_external=false&path_prefix=app/services&language=python"
        )
        assert filtered.status_code == 200
        f_body = filtered.json()
        assert f_body["stats"]["external_edges"] == 0
        assert all(
            e["source"].startswith("file:app/services/") for e in f_body["edges"]
        )

        # 3. Empty repo handled gracefully (200 OK)
        empty_resp = await client.get(f"/api/v1/repositories/{repo_empty.id}/dependency-graph")
        assert empty_resp.status_code == 200
        e_body = empty_resp.json()
        assert e_body["nodes"] == []
        assert e_body["edges"] == []
        assert e_body["mermaid_diagram"] is None
        assert e_body["empty_reason"] is not None

        # 4. Validation & error responses (400 / 404 / 409)
        bad_prefix = await client.get(
            f"/api/v1/repositories/{repo_a.id}/dependency-graph?path_prefix=../../etc"
        )
        assert bad_prefix.status_code == 400

        bad_lang = await client.get(
            f"/api/v1/repositories/{repo_a.id}/dependency-graph?language=rust"
        )
        assert bad_lang.status_code == 400

        not_found = await client.get(f"/api/v1/repositories/{uuid.uuid4()}/dependency-graph")
        assert not_found.status_code == 404

        async with acquire_repository_lock(repo_a.id):
            locked_resp = await client.get(f"/api/v1/repositories/{repo_a.id}/dependency-graph")
            assert locked_resp.status_code == 409
    finally:
        for repo in (repo_a, repo_b, repo_empty):
            row = await db_session.get(Repository, repo.id)
            if row is not None:
                await RepositoryService.disconnect_repository(
                    repo.id, db_session, vector_store=v_store
                )


@pytest.mark.asyncio
async def test_phase8_pg_manifest_selective_load_java_wildcards_and_cycle_bridge(
    client, db_session, test_user, tmp_path
):
    """
    PostgreSQL 16 regression verification covering:
      - Selective `repository_files.content` fetch only for `go.mod` (not `.go`/`.java`/`.py`)
      - Java package wildcard + static wildcard resolving all matching classes
      - Two independent cyclic SCCs connected by a one-way bridge (`is_cyclic=False` on bridge)
    """
    repo_mix = _make_repo(db_session, slug="phase8-remediation-mix", user_id=test_user.id)
    await _add_and_parse(
        db_session,
        repo_mix,
        [
            ("go.mod", "module example.com/repomix\n"),
            ("cmd/app/main.go", 'package main\nimport "example.com/repomix/pkg/helper"\n'),
            ("pkg/helper/h.go", "package helper\nfunc Ok() {}\n"),
            ("src/main/java/com/acme/A.java", "package com.acme;\npublic class A {}\n"),
            ("src/main/java/com/acme/B.java", "package com.acme;\npublic class B {}\n"),
            ("src/main/java/com/acme/Const.java", "package com.acme;\npublic class Const {}\n"),
            (
                "src/main/java/com/use/Consumer.java",
                (
                    "package com.use;\n"
                    "import com.acme.*;\n"
                    "import static com.acme.Const.*;\n"
                    "public class Consumer {}\n"
                ),
            ),
            ("c1_a.py", "import c1_b\n"),
            ("c1_b.py", "import c1_a\nimport c2_a\n"),
            ("c2_a.py", "import c2_b\n"),
            ("c2_b.py", "import c2_a\n"),
        ],
    )

    v_store = ChromaVectorStore(
        persist_dir=str(tmp_path / "chroma_phase8_mix"), anonymized_telemetry=False
    )
    executed_sql: list[tuple[str, object]] = []

    def _capture(conn, cursor, statement, parameters, context, executemany):
        executed_sql.append((statement, parameters))

    try:
        event.listen(test_engine.sync_engine, "before_cursor_execute", _capture)
        try:
            resp = await client.get(f"/api/v1/repositories/{repo_mix.id}/dependency-graph")
        finally:
            event.remove(test_engine.sync_engine, "before_cursor_execute", _capture)

        assert resp.status_code == 200, resp.text
        body = resp.json()

        # Verify SQL: content is selected ONLY for the `go.mod` IN-list query
        content_queries = [(s, p) for s, p in executed_sql if "repository_files.content" in s]
        assert len(content_queries) == 1
        assert "go.mod" in repr(content_queries[0][1])
        assert not any("main.go" in repr(p) or "Consumer.java" in repr(p) for _, p in content_queries)

        edge_map = {(e["source"], e["target"]): e for e in body["edges"]}

        # Go resolved via go.mod
        assert ("file:cmd/app/main.go", "file:pkg/helper/h.go") in edge_map

        # Java package + static wildcards resolved all three classes cleanly
        for target_java in (
            "file:src/main/java/com/acme/A.java",
            "file:src/main/java/com/acme/B.java",
            "file:src/main/java/com/acme/Const.java",
        ):
            assert ("file:src/main/java/com/use/Consumer.java", target_java) in edge_map

        # Two separate SCCs joined by one-way bridge c1_b.py -> c2_a.py
        assert body["stats"]["cycle_groups_count"] == 2
        assert body["stats"]["cyclic_nodes_count"] == 4
        assert body["stats"]["cyclic_edges_count"] == 4
        assert edge_map[("file:c1_a.py", "file:c1_b.py")]["metadata"]["is_cyclic"] is True
        assert edge_map[("file:c1_b.py", "file:c1_a.py")]["metadata"]["is_cyclic"] is True
        assert edge_map[("file:c2_a.py", "file:c2_b.py")]["metadata"]["is_cyclic"] is True
        assert edge_map[("file:c2_b.py", "file:c2_a.py")]["metadata"]["is_cyclic"] is True
        assert edge_map[("file:c1_b.py", "file:c2_a.py")]["metadata"]["is_cyclic"] is False
    finally:
        row = await db_session.get(Repository, repo_mix.id)
        if row is not None:
            await RepositoryService.disconnect_repository(
                repo_mix.id, db_session, vector_store=v_store
            )
