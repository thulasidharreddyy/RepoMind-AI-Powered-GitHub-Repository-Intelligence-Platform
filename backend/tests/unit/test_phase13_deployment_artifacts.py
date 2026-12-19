"""
Phase 13 Deployment & Docker Artifact Verification Tests
========================================================
Validates static security, persistence, healthcheck, single-worker, proxy, and
production environment template invariants without running destructive container
or volume operations.
"""

import os
from pathlib import Path
import secrets
import shutil
import subprocess

from cryptography.fernet import Fernet
from dotenv import dotenv_values
import pytest
import yaml

from app.core.config import Settings

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[3]


def test_compose_loopback_ports_volumes_isolation_and_log_rotation():
    compose = yaml.safe_load((REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    services = compose["services"]

    for svc_name in ("postgres", "backend", "frontend"):
        ports = services[svc_name].get("ports", [])
        assert ports, f"{svc_name} must expose expected host port mapping"
        for mapping in ports:
            assert str(mapping).startswith("127.0.0.1:"), (
                f"{svc_name} must publish on loopback 127.0.0.1 only, got {mapping!r}"
            )

    # Ollama stays strictly internal on private Docker network without host port exposure
    for ollama_svc in ("ollama", "ollama-pull"):
        assert "ports" not in services[ollama_svc]
        assert services[ollama_svc]["profiles"] == ["local-ollama"]
        assert services[ollama_svc]["networks"] == ["data"]

    # Backend least-privilege and persistent volume bindings
    backend = services["backend"]
    assert "no-new-privileges:true" in backend.get("security_opt", [])
    assert backend.get("cap_drop") == ["ALL"]
    backend_env = backend["environment"]
    assert backend_env["CHROMA_PERSIST_DIR"] == "/var/lib/repomind/chroma"
    assert backend_env["EMBEDDING_CACHE_DIR"] == "/var/cache/repomind/models"
    assert backend_env["HF_HOME"] == "/var/cache/repomind/models/hf"

    # Log rotation configured on all services
    for svc_name, svc in services.items():
        log_cfg = svc.get("logging", {})
        assert log_cfg.get("driver") == "json-file", f"Missing json-file logging on {svc_name}"
        assert "max-size" in log_cfg.get("options", {})
        assert "max-file" in log_cfg.get("options", {})

    # Named persistent volumes present
    volumes = compose.get("volumes", {})
    for vol in ("postgres_data", "chroma_data", "embedding_cache", "ollama_data"):
        assert vol in volumes


def test_dockerfiles_entrypoint_nginx_and_dockerignores():
    backend_df = (REPO_ROOT / "backend" / "Dockerfile").read_text(encoding="utf-8")
    assert "FROM python:3.11-slim AS builder" in backend_df
    assert "FROM python:3.11-slim AS runtime" in backend_df
    assert "useradd --uid 10001" in backend_df
    assert "USER repomind" in backend_df
    assert "HEALTHCHECK" in backend_df
    assert "os.environ.get('PORT')" in backend_df
    assert "HF_HOME=/var/cache/repomind/models/hf" in backend_df

    entrypoint = (REPO_ROOT / "backend" / "docker-entrypoint.sh").read_text(encoding="utf-8")
    assert "alembic upgrade head" in entrypoint
    assert "--workers 1" in entrypoint
    assert "exec uvicorn app.main:app" in entrypoint

    frontend_df = (REPO_ROOT / "frontend" / "Dockerfile").read_text(encoding="utf-8")
    assert "FROM node:20-alpine AS builder" in frontend_df
    assert "FROM nginx:alpine AS runtime" in frontend_df
    assert "HEALTHCHECK" in frontend_df

    nginx_conf = (REPO_ROOT / "frontend" / "nginx.conf").read_text(encoding="utf-8")
    assert "server_tokens off;" in nginx_conf
    assert "proxy_buffering off;" in nginx_conf
    assert "proxy_set_header X-Accel-Buffering no;" in nginx_conf
    assert "try_files $uri $uri/ /index.html;" in nginx_conf
    assert nginx_conf.count("X-Content-Type-Options") >= 2

    backend_ignore = set((REPO_ROOT / "backend" / ".dockerignore").read_text(encoding="utf-8").splitlines())
    frontend_ignore = set((REPO_ROOT / "frontend" / ".dockerignore").read_text(encoding="utf-8").splitlines())
    for required in (".env", ".env.*", "*.log"):
        assert required in backend_ignore
        assert required in frontend_ignore
    assert "venv/" in backend_ignore and "tests/" in backend_ignore
    assert "node_modules/" in frontend_ignore and "dist/" in frontend_ignore


def test_production_env_template_validation_and_override():
    prod_env = dotenv_values(REPO_ROOT / "deploy" / ".env.production.example")
    assert prod_env["ENVIRONMENT"] == "production"
    assert prod_env["DEBUG"] == "false"
    assert prod_env["EXPOSE_API_DOCS"] == "false"
    assert prod_env["EXPOSE_DETAILED_HEALTH"] == "false"
    assert prod_env["RATE_LIMIT_ENABLED"] == "true"

    # Unedited placeholders MUST fail Settings validation
    with pytest.raises(Exception):
        Settings(_env_file=None, **{k.lower(): v for k, v in prod_env.items() if v is not None})

    # Substituting real cryptographically strong secrets passes cleanly
    strong_env = {k.lower(): v for k, v in prod_env.items() if v is not None}
    strong_pw = "StrongUniqueProdPass_987654"
    strong_env["secret_key"] = secrets.token_hex(32)
    strong_env["github_token_encryption_key"] = Fernet.generate_key().decode("ascii")
    strong_env["database_url"] = f"postgresql+asyncpg://repomind:{strong_pw}@postgres:5432/repomind"
    strong_env["database_url_sync"] = f"postgresql+psycopg2://repomind:{strong_pw}@postgres:5432/repomind"

    parsed = Settings(_env_file=None, **strong_env)
    assert parsed.is_production is True
    assert parsed.should_expose_api_docs is False
    assert parsed.expose_detailed_health is False


def test_compose_honors_production_and_local_ollama_urls(tmp_path: Path):
    """Compose must pass through production OLLAMA_BASE_URL instead of overwriting it."""
    compose = yaml.safe_load((REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    prod_env = dotenv_values(REPO_ROOT / "deploy" / ".env.production.example")
    local_env = dotenv_values(REPO_ROOT / ".env.example")

    assert prod_env["OLLAMA_BASE_URL"] == "https://ollama.internal.example.com"
    assert "COMPOSE_OLLAMA_BASE_URL" not in prod_env
    assert local_env["OLLAMA_BASE_URL"] == "http://localhost:11434"
    assert local_env["COMPOSE_OLLAMA_BASE_URL"] == "http://ollama:11434"
    assert (
        compose["services"]["backend"]["environment"]["OLLAMA_BASE_URL"]
        == "${COMPOSE_OLLAMA_BASE_URL:-${OLLAMA_BASE_URL:-http://ollama:11434}}"
    )

    if shutil.which("docker") is None:
        pytest.skip("docker CLI is unavailable for compose interpolation check")

    clean_env = {k: v for k, v in os.environ.items() if k not in {"OLLAMA_BASE_URL", "COMPOSE_OLLAMA_BASE_URL"}}

    def _render_compose(env_file: Path, *, profile: str | None = None) -> dict:
        cmd = ["docker", "compose", "--project-directory", str(REPO_ROOT), "--env-file", str(env_file)]
        if profile:
            cmd.extend(["--profile", profile])
        cmd.append("config")
        res = subprocess.run(cmd, cwd=REPO_ROOT, env=clean_env, capture_output=True, text=True, check=False)
        assert res.returncode == 0, res.stderr
        return yaml.safe_load(res.stdout)

    # 1. Production sample preserves remote OLLAMA_BASE_URL rather than falling back to http://ollama:11434
    rendered_prod = _render_compose(REPO_ROOT / "deploy" / ".env.production.example")
    assert rendered_prod["services"]["backend"]["environment"]["OLLAMA_BASE_URL"] == "https://ollama.internal.example.com"

    # 2. Custom production OLLAMA_BASE_URL reaches backend environment untouched
    custom_prod_env = tmp_path / "prod_custom.env"
    custom_prod_env.write_text(
        "POSTGRES_PASSWORD=ProdStrongPass123\nOLLAMA_BASE_URL=https://private-gpu.internal:11434\n",
        encoding="utf-8",
    )
    rendered_custom = _render_compose(custom_prod_env)
    assert rendered_custom["services"]["backend"]["environment"]["OLLAMA_BASE_URL"] == "https://private-gpu.internal:11434"

    # 3. Local .env.example + --profile local-ollama preserves internal http://ollama:11434 and ollama service
    local_example_copy = tmp_path / "local.env"
    local_example_copy.write_text(
        (REPO_ROOT / ".env.example").read_text(encoding="utf-8").replace(
            "POSTGRES_PASSWORD=\n", "POSTGRES_PASSWORD=LocalStrongPass123\n"
        ),
        encoding="utf-8",
    )
    rendered_local = _render_compose(local_example_copy, profile="local-ollama")
    assert rendered_local["services"]["backend"]["environment"]["OLLAMA_BASE_URL"] == "http://ollama:11434"
    assert "ollama" in rendered_local["services"]
    assert "ollama-pull" in rendered_local["services"]

    # 4. Explicit COMPOSE_OLLAMA_BASE_URL compatibility override remains intact
    override_env = tmp_path / "override.env"
    override_env.write_text(
        "POSTGRES_PASSWORD=LocalStrongPass123\n"
        "OLLAMA_BASE_URL=http://localhost:11434\n"
        "COMPOSE_OLLAMA_BASE_URL=http://host.docker.internal:11434\n",
        encoding="utf-8",
    )
    rendered_override = _render_compose(override_env)
    assert rendered_override["services"]["backend"]["environment"]["OLLAMA_BASE_URL"] == "http://host.docker.internal:11434"

    # 5. Empty configuration still defaults to local Compose Ollama service
    minimal_env = tmp_path / "minimal.env"
    minimal_env.write_text("POSTGRES_PASSWORD=LocalStrongPass123\n", encoding="utf-8")
    rendered_minimal = _render_compose(minimal_env, profile="local-ollama")
    assert rendered_minimal["services"]["backend"]["environment"]["OLLAMA_BASE_URL"] == "http://ollama:11434"
