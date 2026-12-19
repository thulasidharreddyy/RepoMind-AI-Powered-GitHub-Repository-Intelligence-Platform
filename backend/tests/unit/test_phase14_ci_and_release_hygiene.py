"""
Phase 14 CI/CD & Release Hygiene Verification Tests
====================================================
Validates GitHub Actions workflow definitions, least-privilege permissions,
no auto-deploy / secret leakage in workflows, lockfile-backed dependency checks,
and secret/environment file tracking hygiene in Git.
"""

from pathlib import Path
import re
import shutil
import subprocess

import pytest
import yaml

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[3]
WORKFLOW_DIR = REPO_ROOT / ".github" / "workflows"


def _load_workflow(filename: str) -> dict:
    path = WORKFLOW_DIR / filename
    assert path.exists(), f"Missing workflow file: {path}"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    # PyYAML parses unquoted YAML `on:` key as boolean True under YAML 1.1
    assert True in data or "on" in data, f"Workflow {filename} missing trigger mapping"
    return data


def test_github_workflows_exist_with_least_privilege_and_no_deploy():
    expected = ("backend-tests.yml", "frontend-build.yml", "docker-build.yml")
    for wf_name in expected:
        wf = _load_workflow(wf_name)
        assert wf.get("permissions") == {"contents": "read"}, (
            f"{wf_name} must enforce least-privilege permissions: {{contents: read}}"
        )
        raw_text = (WORKFLOW_DIR / wf_name).read_text(encoding="utf-8")
        assert "push: true" not in raw_text.lower()
        assert not re.search(r"\$\{\{\s*secrets\.", raw_text), (
            f"{wf_name} should not require external cloud deploy secrets"
        )

    backend_wf = _load_workflow("backend-tests.yml")
    assert set(backend_wf["jobs"].keys()) == {"unit-tests", "integration-tests"}
    backend_raw = (WORKFLOW_DIR / "backend-tests.yml").read_text(encoding="utf-8")
    assert "requirements.txt" in backend_raw
    assert "https://download.pytorch.org/whl/cpu" in backend_raw
    assert "repomind_test_role" in backend_raw
    assert "NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS NOREPLICATION" in backend_raw
    assert "alembic upgrade head" in backend_raw
    assert "alembic check" in backend_raw
    for required_ci_var in ("SECRET_KEY", "GITHUB_TOKEN_ENCRYPTION_KEY", "DATABASE_URL", "DATABASE_URL_SYNC"):
        assert required_ci_var in backend_raw, f"Clean CI checkout requires {required_ci_var}"
    assert "pytest -v -p no:cacheprovider tests/unit" in backend_raw
    assert "pytest -v -p no:cacheprovider tests/integration" in backend_raw

    frontend_wf = _load_workflow("frontend-build.yml")
    frontend_steps = "\n".join(str(s.get("run", "")) for s in frontend_wf["jobs"]["frontend-checks"]["steps"])
    assert "npm ci --no-audit --no-fund" in frontend_steps
    assert "npm test" in frontend_steps
    assert "npm run lint" in frontend_steps
    assert "tsc -b --noEmit" in frontend_steps
    assert "npm run build" in frontend_steps

    docker_wf = _load_workflow("docker-build.yml")
    docker_steps = docker_wf["jobs"]["docker-validate-and-build"]["steps"]
    docker_raw = (WORKFLOW_DIR / "docker-build.yml").read_text(encoding="utf-8")
    assert "deploy/.env.production.example config" in docker_raw
    assert "https://ollama.internal.example.com" in docker_raw
    build_steps = [s for s in docker_steps if str(s.get("uses", "")).startswith("docker/build-push-action")]
    assert len(build_steps) == 2
    for step in build_steps:
        assert step["with"]["push"] is False


def test_git_tracking_and_example_placeholder_hygiene():
    if shutil.which("git") is None or not (REPO_ROOT / ".git").exists():
        pytest.skip("Git metadata unavailable")

    tracked = subprocess.run(
        ["git", "ls-files"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.splitlines()

    prohibited_tracked = []
    for rel in tracked:
        name = Path(rel).name
        if name == ".env" or (name.startswith(".env.") and rel not in {".env.example", "backend/.env.example", "deploy/.env.production.example"}):
            prohibited_tracked.append(rel)
        if name.endswith((".pem", ".key", ".p12", ".pfx")) or name in {".pgpass", ".netrc", "credentials.json", "id_rsa", "id_ed25519"}:
            prohibited_tracked.append(rel)
    assert not prohibited_tracked, f"Sensitive files must never be tracked in Git: {prohibited_tracked}"

    gitignore = (REPO_ROOT / ".gitignore").read_text(encoding="utf-8")
    for pattern in (".env", ".env.*", "!.env.example", "!deploy/.env.production.example"):
        assert pattern in gitignore

    for sample_rel in (".env.example", "backend/.env.example", "deploy/.env.production.example"):
        txt = (REPO_ROOT / sample_rel).read_text(encoding="utf-8")
        assert not re.search(r"(ghp_|github_pat_)[A-Za-z0-9_]{10,}", txt)
        assert "BEGIN PRIVATE KEY" not in txt
