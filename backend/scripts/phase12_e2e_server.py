"""
RepoMind Phase 12 Real-Stack E2E Backend Harness
=================================================
Boots an isolated Uvicorn + FastAPI instance (`127.0.0.1:8009`) backed STRICTLY by
an explicit `TEST_DATABASE_URL` ending in `_test`, a temporary Chroma directory, a
loopback fake Ollama HTTP server (`/api/tags`, `/api/chat`), and deterministic local
GitHub fixtures for `e2e-org/py-service` and `e2e-org/ts-web`.

NEVER modifies or connects to the `repomind` development database.
"""

from __future__ import annotations

from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import secrets
import socket
import subprocess
import sys
import tempfile
import threading

from cryptography.fernet import Fernet

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

_CITATION_RE = re.compile(r"\[([A-Za-z0-9_./-]+:\d+-\d+)\]")
_AB_CITATION_RE = re.compile(r"\[(A|B):([A-Za-z0-9_./-]+:\d+-\d+)\]")

PY_AUTH_SRC = (
    '"""JWT verification and secret utilities."""\n'
    "import hashlib\n\n"
    "def verify_token(raw_token: str) -> dict:\n"
    '    """Validate token format and return claims."""\n'
    "    if not raw_token or '.' not in raw_token:\n"
    "        raise ValueError('Malformed bearer token')\n"
    "    return {'sub': 'e2e-user', 'role': 'developer'}\n\n"
    "def digest_secret(value: str) -> str:\n"
    "    return hashlib.sha256(value.encode('utf-8')).hexdigest()\n"
)

PY_ROUTES_SRC = (
    '"""API route entrypoint using auth helpers."""\n'
    "from app.auth import verify_token\n"
    "from app.config import E2ESettings\n\n"
    "def handle_request(token: str) -> dict:\n"
    "    cfg = E2ESettings()\n"
    "    claims = verify_token(token)\n"
    "    return {'env': cfg.environment, 'user': claims['sub']}\n"
)

PY_CONFIG_SRC = (
    '"""Runtime settings helper."""\n'
    "class E2ESettings:\n"
    "    def __init__(self, environment: str = 'testing') -> None:\n"
    "        self.environment = environment\n"
)

TS_SESSION_SRC = (
    "export interface SessionHeader {\n"
    "  Authorization: string;\n"
    "}\n\n"
    "export function buildSessionHeader(token: string): SessionHeader {\n"
    "  return { Authorization: `Bearer ${token}` };\n"
    "}\n"
)

TS_CLIENT_SRC = (
    "import { buildSessionHeader } from './session';\n\n"
    "export function fetchProfileHeaders(token: string): Record<string, string> {\n"
    "  return { ...buildSessionHeader(token) };\n"
    "}\n"
)

MOCK_REPOS = {
    "py-service": {
        "language": "Python",
        "description": "E2E Python service fixture",
        "tree": [
            {"path": "app/auth.py", "size": len(PY_AUTH_SRC), "sha": "e2e_py_auth", "type": "blob"},
            {"path": "app/routes.py", "size": len(PY_ROUTES_SRC), "sha": "e2e_py_routes", "type": "blob"},
            {"path": "app/config.py", "size": len(PY_CONFIG_SRC), "sha": "e2e_py_config", "type": "blob"},
            {"path": "README.md", "size": 22, "sha": "e2e_py_readme", "type": "blob"},
        ],
        "blobs": {
            "e2e_py_auth": (PY_AUTH_SRC, False),
            "e2e_py_routes": (PY_ROUTES_SRC, False),
            "e2e_py_config": (PY_CONFIG_SRC, False),
            "e2e_py_readme": ("# E2E Python Service\n", False),
        },
    },
    "ts-web": {
        "language": "TypeScript",
        "description": "E2E TypeScript web fixture",
        "tree": [
            {"path": "src/session.ts", "size": len(TS_SESSION_SRC), "sha": "e2e_ts_sess", "type": "blob"},
            {"path": "src/client.ts", "size": len(TS_CLIENT_SRC), "sha": "e2e_ts_client", "type": "blob"},
            {"path": "README.md", "size": 24, "sha": "e2e_ts_readme", "type": "blob"},
        ],
        "blobs": {
            "e2e_ts_sess": (TS_SESSION_SRC, False),
            "e2e_ts_client": (TS_CLIENT_SRC, False),
            "e2e_ts_readme": ("# E2E TypeScript Web\n", False),
        },
    },
}


def _synthesize_reply(messages: list[dict]) -> str:
    user_msg = str((messages[-1] if messages else {}).get("content") or "")
    sys_msg = "\n".join(str(m.get("content") or "") for m in messages[:-1])

    if "<repo_a_context>" in user_msg or "[A:" in user_msg:
        matches_a = [m for m in _AB_CITATION_RE.findall(user_msg) if m[0] == "A"]
        matches_b = [m for m in _AB_CITATION_RE.findall(user_msg) if m[0] == "B"]
        cite_a = f"[A:{matches_a[0][1]}]" if matches_a else "No Repository A snippet"
        cite_b = f"[B:{matches_b[0][1]}]" if matches_b else "No Repository B snippet"
        return (
            "## Tech Stack\n"
            f"Repository A implements Python JWT validation {cite_a}, whereas Repository B constructs TypeScript Bearer headers {cite_b}.\n\n"
            "## File Structure\n"
            f"Repository A splits routing and auth under `app/` {cite_a}, while Repository B keeps browser session builders in `src/` {cite_b}.\n\n"
            "## Architecture Patterns\n"
            f"Clear separation of authentication verification {cite_a} and client header helpers {cite_b}.\n\n"
            "## Code Conventions\nClean typed function contracts.\n\n"
            "## Key Similarities\nFocused authentication boundaries.\n\n"
            "## Key Differences\nBackend Python verification vs frontend TypeScript transport helpers.\n\n"
            "## Trade-offs\nServer token verification enforces trust while client builders avoid duplication."
        )

    ctx_match = re.search(r"<code_context>(.*?)</code_context>", user_msg, re.DOTALL)
    ctx_body = ctx_match.group(1) if ctx_match else user_msg
    cites = _CITATION_RE.findall(ctx_body)
    preferred = next((c for c in cites if c.startswith("app/auth.py:")), None) or (cites[0] if cites else "")
    cite = f"[{preferred}]" if preferred else ""
    if "Request Router" in sys_msg:
        return json.dumps({"route": "architecture", "reason": "E2E deterministic route"})
    if "Specialist:" in sys_msg or "NEED_FILE:" in sys_msg:
        return (
            "## Architecture Analysis\n"
            f"- [evidence_supported] Routing and token verification collaborate cleanly via auth helper imports at {cite}.\n"
        )
    return (
        f"Token validation verifies format before returning developer claims at {cite}.\n\n"
        f"Sources Cited:\n- {cite}"
    )


class _LoopbackOllamaHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args) -> None:  # noqa: A002
        return

    def do_GET(self) -> None:
        if self.path.startswith("/api/tags"):
            body = json.dumps({"models": [{"name": "qwen2.5:3b"}]}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(404)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length") or "0")
        raw = self.rfile.read(length) if length > 0 else b"{}"
        try:
            payload = json.loads(raw.decode("utf-8"))
        except Exception:
            payload = {}

        if self.path.startswith("/api/chat"):
            messages = payload.get("messages") or []
            answer = _synthesize_reply(messages)
            stream = payload.get("stream", True)
            ts = datetime.now(timezone.utc).isoformat()
            model_name = payload.get("model") or "qwen2.5:3b"
            if not stream:
                resp = {
                    "model": model_name,
                    "created_at": ts,
                    "message": {"role": "assistant", "content": answer},
                    "done": True,
                    "done_reason": "stop",
                    "prompt_eval_count": 160,
                    "eval_count": 42,
                }
                body = json.dumps(resp).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

            mid = max(1, len(answer) // 2)
            chunks = [
                {
                    "model": model_name,
                    "created_at": ts,
                    "message": {"role": "assistant", "content": answer[:mid]},
                    "done": False,
                },
                {
                    "model": model_name,
                    "created_at": ts,
                    "message": {"role": "assistant", "content": answer[mid:]},
                    "done": False,
                },
                {
                    "model": model_name,
                    "created_at": ts,
                    "message": {"role": "assistant", "content": ""},
                    "done": True,
                    "done_reason": "stop",
                    "prompt_eval_count": 160,
                    "eval_count": 42,
                },
            ]
            ndjson = ("\n".join(json.dumps(c) for c in chunks) + "\n").encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/x-ndjson")
            self.send_header("Content-Length", str(len(ndjson)))
            self.end_headers()
            self.wfile.write(ndjson)
            return

        self.send_response(404)
        self.send_header("Content-Length", "0")
        self.end_headers()


def _install_safe_github_shims() -> None:
    from app.github.client import GitHubClient, GitTreeResult

    real_getaddrinfo = socket.getaddrinfo

    def _safe_github_dns(host, port, *args, **kwargs):
        h = (host or "").lower()
        if h in ("github.com", "www.github.com", "api.github.com"):
            return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("140.82.121.4", int(port or 443)))]
        return real_getaddrinfo(host, port, *args, **kwargs)

    socket.getaddrinfo = _safe_github_dns

    async def fake_meta(self, owner: str, repo: str):
        spec = MOCK_REPOS[repo]
        return {
            "name": repo,
            "owner": owner,
            "full_name": f"{owner}/{repo}",
            "description": spec["description"],
            "url": f"https://github.com/{owner}/{repo}",
            "default_branch": "main",
            "is_private": False,
            "language": spec["language"],
            "stars_count": 25,
            "forks_count": 4,
            "open_issues_count": 1,
            "size_kb": 18,
        }

    async def fake_commit(self, owner: str, repo: str, branch: str):
        return {
            "sha": f"e2e_sha_{repo}",
            "message": "E2E seed commit",
            "date": "2026-12-17T00:00:00Z",
        }

    async def fake_tree(self, owner: str, repo: str, commit_sha: str):
        return GitTreeResult(
            files=MOCK_REPOS[repo]["tree"],
            complete=True,
            truncated=False,
            mode="recursive",
        )

    async def fake_blob(self, owner: str, repo: str, file_sha: str):
        for spec in MOCK_REPOS.values():
            if file_sha in spec["blobs"]:
                return spec["blobs"][file_sha]
        raise KeyError(file_sha)

    GitHubClient.get_repository_metadata = fake_meta
    GitHubClient.get_latest_commit = fake_commit
    GitHubClient.get_git_tree = fake_tree
    GitHubClient.get_blob_content = fake_blob


def prepare_isolated_e2e_database(
    *,
    test_db_url: str,
    alembic_url: str,
    orig_dev_db: str,
    orig_dev_sync: str,
    environment: str | None,
    alembic_runner=None,
) -> tuple[str, str]:
    """
    Verify TEST_DATABASE_URL + ALEMBIC_DATABASE_URL parity and live PostgreSQL
    database/user identity BEFORE invoking `alembic upgrade head`.
    """
    from app.core.config import verify_live_test_database_identity

    live_db, live_user = verify_live_test_database_identity(
        test_db_url,
        alembic_url,
        orig_dev_db,
        orig_dev_sync,
        require_connectable_host=True,
        environment=environment,
    )
    runner = alembic_runner or subprocess.run
    runner(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=str(BACKEND_ROOT),
        env=os.environ.copy(),
        check=True,
    )
    return live_db, live_user


def _bind_loopback_socket(requested_port: int) -> socket.socket:
    """Bind an authoritative loopback listening TCP socket directly (no check-then-release)."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if os.name == "nt" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        elif os.name != "nt":
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", requested_port))
        sock.listen(128)
        sock.setblocking(False)
        return sock
    except OSError:
        sock.close()
        raise


def main_entry() -> None:
    test_db_url = os.environ.get("TEST_DATABASE_URL", "")
    alembic_url = os.environ.get("ALEMBIC_DATABASE_URL", "")
    if not test_db_url or not alembic_url:
        raise RuntimeError("Both TEST_DATABASE_URL and ALEMBIC_DATABASE_URL are required.")

    from dotenv import dotenv_values

    local_env = dotenv_values(str(BACKEND_ROOT.parent / ".env"))
    orig_dev_db = os.environ.get("DATABASE_URL") or local_env.get("DATABASE_URL") or ""
    orig_dev_sync = os.environ.get("DATABASE_URL_SYNC") or local_env.get("DATABASE_URL_SYNC") or ""

    ollama_server = ThreadingHTTPServer(("127.0.0.1", 0), _LoopbackOllamaHandler)
    ollama_port = ollama_server.server_address[1]
    threading.Thread(target=ollama_server.serve_forever, daemon=True).start()

    chroma_dir = os.environ.get("E2E_CHROMA_DIR") or tempfile.mkdtemp(prefix="repomind_p12_chroma_")
    Path(chroma_dir).mkdir(parents=True, exist_ok=True)
    requested_port = int(os.environ.get("E2E_BACKEND_PORT", "0"))
    if requested_port < 0 or requested_port > 65535:
        raise SystemExit(f"Invalid E2E_BACKEND_PORT: {requested_port}")

    try:
        bind_sock = _bind_loopback_socket(requested_port)
    except OSError as exc:
        import errno

        if exc.errno in {errno.EADDRINUSE, getattr(errno, "WSAEADDRINUSE", 10048)}:
            print(
                f"E2E backend bind failed (EADDRINUSE) on 127.0.0.1:{requested_port}: {exc}",
                file=sys.stderr,
                flush=True,
            )
            raise SystemExit(98) from exc
        raise
    actual_port = int(bind_sock.getsockname()[1])

    # Configure environment BEFORE importing app.core.config so the module singleton
    # receives isolated TEST_DATABASE_URL, OLLAMA_BASE_URL, and CHROMA_PERSIST_DIR.
    os.environ.update(
        {
            "ENVIRONMENT": "testing",
            "DEBUG": "false",
            "BACKEND_HOST": "127.0.0.1",
            "BACKEND_PORT": str(actual_port),
            "DATABASE_URL": test_db_url,
            "DATABASE_URL_SYNC": alembic_url,
            "OLLAMA_BASE_URL": f"http://127.0.0.1:{ollama_port}",
            "CHROMA_PERSIST_DIR": chroma_dir,
            "CORS_ORIGINS": os.environ.get("E2E_ORIGIN", "http://127.0.0.1:4179"),
            "SECRET_KEY": os.environ.get("E2E_SECRET_KEY") or secrets.token_hex(32),
            "GITHUB_TOKEN_ENCRYPTION_KEY": os.environ.get("E2E_FERNET_KEY")
            or Fernet.generate_key().decode("ascii"),
            "RATE_LIMIT_ENABLED": "true",
            "RATE_LIMIT_TRUST_PROXY_HEADERS": "false",
        }
    )

    from app.core.config import get_settings

    prepare_isolated_e2e_database(
        test_db_url=test_db_url,
        alembic_url=alembic_url,
        orig_dev_db=orig_dev_db,
        orig_dev_sync=orig_dev_sync,
        environment=os.environ.get("ENVIRONMENT"),
    )

    get_settings.cache_clear()
    _install_safe_github_shims()

    e2e_run_id = os.environ.get("E2E_RUN_ID", "").strip()

    import uvicorn
    from app.main import create_app

    app = create_app(get_settings())
    if e2e_run_id:
        inner_app = app

        async def _run_identity_asgi(scope, receive, send):
            if scope["type"] != "http":
                await inner_app(scope, receive, send)
                return

            async def _send_with_run_id(message):
                if message["type"] == "http.response.start":
                    headers = list(message.get("headers", []))
                    headers.append((b"x-repomind-e2e-run-id", e2e_run_id.encode("ascii")))
                    message = {**message, "headers": headers}
                await send(message)

            await inner_app(scope, receive, _send_with_run_id)

        app = _run_identity_asgi

    port_file = os.environ.get("E2E_BACKEND_PORT_FILE", "").strip()
    if port_file:
        port_path = Path(port_file)
        port_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_port_file = port_path.with_name(f"{port_path.name}.{os.getpid()}.tmp")
        tmp_port_file.write_text(
            json.dumps({"port": actual_port, "runId": e2e_run_id}),
            encoding="utf-8",
        )
        os.replace(tmp_port_file, port_path)

    config = uvicorn.Config(app, host="127.0.0.1", port=actual_port, log_level="warning")
    server = uvicorn.Server(config)
    try:
        server.run(sockets=[bind_sock])
    finally:
        try:
            bind_sock.close()
        except OSError:
            pass
        ollama_server.shutdown()
        ollama_server.server_close()


if __name__ == "__main__":
    main_entry()
