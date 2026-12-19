"""
RepoMind Comparison – Deterministic Structural & Tech-Stack Metrics (Phase 7)
=============================================================================
Extracts objective metrics from PostgreSQL (`Repository`, `RepositoryFile`, `CodeUnit`)
reusing Phase 3 `CodeIntelligenceService` so repository comparisons report grounded
counts, directory layouts, manifests, and imports without LLM fabrication.
"""

from collections import Counter
import re
from typing import Dict, List, Optional
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.sanitizer import sanitize_agent_metadata
from app.models.code_unit import CodeUnit
from app.models.repository import Repository, RepositoryFile
from app.services.code_intelligence_service import CodeIntelligenceService

_KNOWN_MANIFEST_FILENAMES = frozenset(
    {
        "requirements.txt",
        "requirements-dev.txt",
        "pyproject.toml",
        "setup.py",
        "setup.cfg",
        "pipfile",
        "package.json",
        "package-lock.json",
        "pnpm-lock.yaml",
        "yarn.lock",
        "tsconfig.json",
        "go.mod",
        "go.sum",
        "pom.xml",
        "build.gradle",
        "build.gradle.kts",
        "cargo.toml",
        "gemfile",
        "cmakelists.txt",
        "dockerfile",
        "docker-compose.yml",
        "docker-compose.yaml",
    }
)

_KNOWN_FRAMEWORK_MAP: Dict[str, str] = {
    "fastapi": "FastAPI",
    "flask": "Flask",
    "django": "Django",
    "starlette": "Starlette",
    "tornado": "Tornado",
    "aiohttp": "aiohttp",
    "sqlalchemy": "SQLAlchemy",
    "alembic": "Alembic",
    "pydantic": "Pydantic",
    "celery": "Celery",
    "langchain": "LangChain",
    "langchain_core": "LangChain",
    "langgraph": "LangGraph",
    "chromadb": "ChromaDB",
    "torch": "PyTorch",
    "pytest": "pytest",
    "react": "React",
    "next": "Next.js",
    "vue": "Vue",
    "express": "Express",
    "nestjs": "NestJS",
    "gin": "Gin",
    "echo": "Echo",
    "fiber": "Fiber",
    "springframework": "Spring",
    "springboot": "Spring Boot",
}

_IMPORT_ROOT_RE = re.compile(
    r"(?:from\s+([A-Za-z_][A-Za-z0-9_]*)|"
    r"import\s+(?:[\w{}\s*,]+\s+from\s+['\"]([^'\"]+)['\"]|([A-Za-z_][A-Za-z0-9_]*)))"
)


def _extract_import_package_token(source_text: Optional[str], name: Optional[str]) -> Optional[str]:
    """Extract normalized root package token cleanly from an AST import CodeUnit."""
    raw_name = (name or "").strip()
    if raw_name and not raw_name.startswith((".", "/")):
        head = raw_name.lstrip("@").split("/")[0].split(".")[0].strip().lower()
        if head and len(head) <= 60:
            return head

    raw_src = (source_text or "").strip()
    if not raw_src:
        return None
    m = _IMPORT_ROOT_RE.search(raw_src)
    if not m:
        return None
    token = next((g for g in m.groups() if g), None)
    if not token or token.startswith("."):
        return None
    clean = token.lstrip("@").split("/")[0].split(".")[0].strip().lower()
    return clean if clean and len(clean) <= 60 else None


async def collect_repo_comparison_metrics(
    *,
    repo: Repository,
    repository_side: str,
    db: AsyncSession,
) -> Dict[str, object]:
    """
    Collect deterministic structural, tech-stack, file-tree, and convention metrics for one
    repository using Phase 3 PostgreSQL tables cleanly bounded inside one read transaction.
    """
    summary = await CodeIntelligenceService.get_analysis_summary(
        repo_id=repo.id,
        repo=repo,
        db=db,
    )

    file_rows = (
        await db.execute(
            select(RepositoryFile.path)
            .where(
                RepositoryFile.repository_id == repo.id,
                RepositoryFile.is_ignored.is_(False),
            )
            .order_by(RepositoryFile.path.asc())
            .limit(5000)
        )
    ).scalars().all()

    dir_counts: Counter[str] = Counter()
    detected_manifests: List[str] = []
    seen_manifests = set()
    for raw_path in file_rows:
        norm = str(raw_path or "").replace("\\", "/").strip("/")
        if not norm:
            continue
        top = norm.split("/", 1)[0] if "/" in norm else "(root)"
        dir_counts[sanitize_agent_metadata(top, max_len=80, default="(root)")] += 1
        basename = norm.rsplit("/", 1)[-1].lower()
        if basename in _KNOWN_MANIFEST_FILENAMES and norm not in seen_manifests:
            seen_manifests.add(norm)
            if len(detected_manifests) < 20:
                detected_manifests.append(sanitize_agent_metadata(norm, max_len=160, default=basename))

    top_directories = {k: int(v) for k, v in dir_counts.most_common(12)}

    # Docstring coverage across callable/class code units
    doc_total = int(
        (
            await db.execute(
                select(func.count(CodeUnit.id)).where(
                    CodeUnit.repository_id == repo.id,
                    CodeUnit.unit_type.in_(("function", "class", "method")),
                )
            )
        ).scalar()
        or 0
    )
    doc_present = 0
    if doc_total > 0:
        doc_present = int(
            (
                await db.execute(
                    select(func.count(CodeUnit.id)).where(
                        CodeUnit.repository_id == repo.id,
                        CodeUnit.unit_type.in_(("function", "class", "method")),
                        CodeUnit.docstring.isnot(None),
                        func.length(func.trim(CodeUnit.docstring)) > 0,
                    )
                )
            ).scalar()
            or 0
        )
    docstring_coverage_pct = round((doc_present * 100.0 / doc_total), 1) if doc_total > 0 else 0.0

    # Top imported modules/packages from extracted import CodeUnits
    import_rows = (
        await db.execute(
            select(CodeUnit.name, CodeUnit.source_text)
            .where(
                CodeUnit.repository_id == repo.id,
                CodeUnit.unit_type == "import",
            )
            .order_by(CodeUnit.file_path.asc(), CodeUnit.start_line.asc())
            .limit(1500)
        )
    ).all()

    import_counts: Counter[str] = Counter()
    detected_frameworks_set = set()
    for imp_name, imp_src in import_rows:
        pkg = _extract_import_package_token(imp_src, imp_name)
        if not pkg:
            continue
        safe_pkg = sanitize_agent_metadata(pkg, max_len=60, default="")
        if not safe_pkg:
            continue
        import_counts[safe_pkg] += 1
        fw = _KNOWN_FRAMEWORK_MAP.get(safe_pkg)
        if fw:
            detected_frameworks_set.add(fw)

    top_imports = [pkg for pkg, _cnt in import_counts.most_common(15)]
    detected_frameworks = sorted(detected_frameworks_set)

    return {
        "repository_id": str(repo.id),
        "repository_side": repository_side,
        "full_name": sanitize_agent_metadata(repo.full_name, max_len=200, default="repository"),
        "default_branch": sanitize_agent_metadata(repo.default_branch, max_len=100, default="main"),
        "total_files": int(summary.get("total_files", 0)),
        "parsed_files": int(summary.get("parsed_files", 0)),
        "skipped_files": int(summary.get("skipped_files", 0)),
        "error_files": int(summary.get("error_files", 0)),
        "total_code_units": int(summary.get("total_code_units", 0)),
        "languages": {
            sanitize_agent_metadata(k, max_len=40, default="other"): int(v)
            for k, v in (summary.get("languages") or {}).items()
        },
        "unit_types": {
            sanitize_agent_metadata(k, max_len=40, default="unit"): int(v)
            for k, v in (summary.get("unit_types") or {}).items()
        },
        "top_directories": top_directories,
        "docstring_coverage_pct": docstring_coverage_pct,
        "detected_manifests": detected_manifests,
        "top_imports": top_imports,
        "detected_frameworks": detected_frameworks,
    }
