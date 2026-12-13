"""
RepoMind Unit Tests – Security & Git Credential Handling Audit
===============================================================
Covers:
  - Strict GitHub token validation against injection payloads
  - HTTPX _validate_redirect SSRF protection (schemes, hosts, creds, IPs)
  - Secure Git clone credential passing (no token in clone URL, argv, logs, or exceptions)
  - Temporary credential file creation and cleanup
"""

import os
import secrets
import shutil
import socket
from pathlib import Path
from cryptography.fernet import Fernet
import httpx
import pytest
import git

from app.core.config import Settings, require_test_database_url
from app.github.client import GitHubClient, GitHubSSRFError
from app.github.git_service import (
    GitCloneError,
    GitService,
    _remove_readonly,
    _sanitize_text,
)
from app.github.safe_checkout import iter_safe_checkout_entries
from app.security.url_validator import URLValidationError, validate_github_token

pytestmark = pytest.mark.unit


def test_validate_github_token_valid():
    """Verify standard GitHub token formats pass validation."""
    assert validate_github_token(None) is None
    assert validate_github_token("") is None
    assert validate_github_token("   ") is None

    pat = "ghp_1234567890abcdefghijklmnopqrstuvwxyz"
    assert validate_github_token(pat) == pat

    fg_pat = "github_pat_11ABCD1234_abcdefghijklmnopqrstuvwxyz0123456789"
    assert validate_github_token(fg_pat) == fg_pat


def test_validate_github_token_injections_rejected():
    """Verify injection payloads and control characters in tokens are rejected."""
    for bad in (
        "ghp_12345; rm -rf /",
        "ghp_12345`whoami`",
        "ghp_12345$(id)",
        "ghp_12345\r\nHost: evil.com",
        "user:pass@evil.com",
        "token_with spaces",
        "short",
    ):
        with pytest.raises(URLValidationError, match="Invalid GitHub token format"):
            validate_github_token(bad)


@pytest.mark.asyncio
async def test_httpx_redirect_blocks_non_https_and_unauthorized_hosts(monkeypatch):
    """Verify HTTPX response event hook enforces HTTPS and host/IP checks on 3xx redirects."""
    # Non-HTTPS redirect to github.com
    resp_http = httpx.Response(
        status_code=302,
        headers={"Location": "http://api.github.com/insecure"},
        request=httpx.Request("GET", "https://api.github.com/repos/test/test"),
    )
    with pytest.raises(GitHubSSRFError, match="HTTPS is required"):
        await GitHubClient._validate_redirect(resp_http)

    # Disallowed host
    resp_evil = httpx.Response(
        status_code=302,
        headers={"Location": "https://evil.internal.example.com/exploit"},
        request=httpx.Request("GET", "https://api.github.com/repos/test/test"),
    )
    with pytest.raises(GitHubSSRFError, match="unauthorized host"):
        await GitHubClient._validate_redirect(resp_evil)

    # Private IP redirect (direct IP + DNS rebinding)
    resp_ip = httpx.Response(
        status_code=301,
        headers={"Location": "https://127.0.0.1/internal-admin"},
        request=httpx.Request("GET", "https://api.github.com/repos/test/test"),
    )
    with pytest.raises(GitHubSSRFError, match="unauthorized host"):
        await GitHubClient._validate_redirect(resp_ip)

    def private_dns(host, port, *args, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("10.0.0.5", 443))]

    monkeypatch.setattr(socket, "getaddrinfo", private_dns)
    resp_dns = httpx.Response(
        status_code=302,
        headers={"Location": "https://api.github.com/repos/other/repo"},
        request=httpx.Request("GET", "https://api.github.com/repos/test/test"),
    )
    with pytest.raises(GitHubSSRFError, match="restricted network range"):
        await GitHubClient._validate_redirect(resp_dns)


def test_git_clean_clone_url_never_contains_credentials():
    """Verify clone URL strictly uses clean HTTPS without embedded credentials."""
    clean = GitService.get_clean_clone_url("https://github.com/owner/repo")
    assert clean == "https://github.com/owner/repo.git"

    with pytest.raises(GitCloneError):
        GitService.get_clean_clone_url("http://github.com/owner/repo")

    with pytest.raises(GitCloneError):
        GitService.get_clean_clone_url("https://token@github.com/owner/repo")


def test_git_ephemeral_auth_config_and_cleanup():
    """Verify ephemeral GIT_CONFIG_GLOBAL contains scoped auth and wipes cleanly on cleanup."""
    secret = "ghp_super_secret_test_token_123456"
    env, auth_dir, b64_secret = GitService._create_ephemeral_git_env(token=secret)

    assert auth_dir is not None
    assert os.path.isdir(auth_dir)
    cfg_path = env["GIT_CONFIG_GLOBAL"]
    assert os.path.isfile(cfg_path)
    assert env["GIT_TERMINAL_PROMPT"] == "0"
    assert env["GCM_INTERACTIVE"] == "never"

    with open(cfg_path, "r", encoding="utf-8") as f:
        cfg_content = f.read()
    assert 'https://github.com/' in cfg_content
    assert f"Authorization: Basic {b64_secret}" in cfg_content
    assert secret not in cfg_content  # Base64-encoded inside temp file

    GitService._cleanup_ephemeral_auth(auth_dir)
    assert not os.path.exists(cfg_path)
    assert not os.path.exists(auth_dir)


def test_git_clone_redacts_secrets_in_cli_args_and_exceptions(monkeypatch):
    """
    Verify clone_from receives a credential-free HTTPS URL, locked-down git options,
    and redacts any credential strings from raised exceptions and cleanup.
    """
    secret = "ghp_very_secret_pat_token_987654321"
    captured_calls = {}

    def fake_clone_from(url, to_path, **kwargs):
        captured_calls["url"] = url
        captured_calls["multi_options"] = kwargs.get("multi_options", [])
        captured_calls["env"] = kwargs.get("env", {})
        # Simulate git raising an error echoing an auth header and raw token
        raise git.GitCommandError(
            ["git", "clone"],
            128,
            stderr=f"fatal: Authentication failed with Authorization: Basic xyz and {secret}".encode(),
        )

    monkeypatch.setattr(git.Repo, "clone_from", fake_clone_from)

    with pytest.raises(GitCloneError) as exc_info:
        list(
            GitService.clone_and_iter_batches(
                canonical_url="https://github.com/private-org/secret-repo",
                owner="private-org",
                repo_name="secret-repo",
                token=secret,
            )
        )

    # Clone URL and CLI options must NOT contain the secret token
    assert secret not in captured_calls["url"]
    assert captured_calls["url"] == "https://github.com/private-org/secret-repo.git"
    opts_joined = " ".join(captured_calls["multi_options"])
    assert secret not in opts_joined
    assert "core.hooksPath=/dev/null" in opts_joined
    assert "protocol.allow=never" in opts_joined
    assert "protocol.https.allow=always" in opts_joined
    assert "submodule.recurse=false" in opts_joined
    assert "http.followRedirects=false" in opts_joined

    # Temp auth dir must already be wiped after failure
    cfg_path = captured_calls["env"].get("GIT_CONFIG_GLOBAL")
    assert cfg_path and not os.path.exists(cfg_path)

    # Exception message must NEVER contain the raw token
    err_str = str(exc_info.value)
    assert secret not in err_str
    assert "Authorization:" not in err_str

    # Direct sanitizer check
    sanitized = _sanitize_text(f"error {secret} and b64_val", raw_token=secret, encoded_header="b64_val")
    assert secret not in sanitized
    assert "b64_val" not in sanitized


def test_settings_default_backend_host_is_loopback():
    """Verify Settings defaults backend_host strictly to 127.0.0.1 and keeps env configurability."""
    valid_fernet = Fernet.generate_key().decode("utf-8")
    s_default = Settings(
        _env_file=None,
        secret_key="x" * 64,
        github_token_encryption_key=valid_fernet,
        database_url="postgresql+asyncpg://u:p@localhost:5432/repomind",
        database_url_sync="postgresql+psycopg2://u:p@localhost:5432/repomind",
    )
    assert s_default.backend_host == "127.0.0.1"

    # Explicit environment override remains configurable
    s_custom = Settings(
        _env_file=None,
        backend_host="127.0.0.2",
        secret_key="x" * 64,
        github_token_encryption_key=valid_fernet,
        database_url="postgresql+asyncpg://u:p@localhost:5432/repomind",
        database_url_sync="postgresql+psycopg2://u:p@localhost:5432/repomind",
    )
    assert s_custom.backend_host == "127.0.0.2"

    # Verify .env.example files specify 127.0.0.1 and do not leave 0.0.0.0 active
    repo_root = Path(__file__).resolve().parents[3]
    for rel in (".env.example", "backend/.env.example"):
        text = (repo_root / rel).read_text(encoding="utf-8")
        assert "BACKEND_HOST=127.0.0.1" in text
        assert "BACKEND_HOST=0.0.0.0" not in text
        assert "NOT authentication" in text


def test_test_database_requires_a_separate_target_and_credentials():
    app_password = secrets.token_hex(20)
    test_password = secrets.token_hex(20)
    app = f"postgresql+asyncpg://app:{app_password}@db.invalid/app"
    test = f"postgresql+asyncpg://tester:{test_password}@db.invalid/app_test"
    assert require_test_database_url(test, app) == test
    for invalid in ("", app, test.replace("tester:", "app:"), test.replace(test_password, app_password)):
        with pytest.raises(ValueError):
            require_test_database_url(invalid, app)
    with pytest.raises(ValueError):
        require_test_database_url(test, app + "_test")


@pytest.mark.parametrize("field", ["database_url", "database_url_sync"])
def test_production_rejects_placeholder_database_passwords(field):
    # Use fresh test values, including for the successful production-mode check.
    password = secrets.token_hex(24)
    urls = {
        "database_url": f"postgresql+asyncpg://unit:{password}@db.invalid/repomind_test",
        "database_url_sync": f"postgresql+psycopg2://unit:{password}@db.invalid/repomind_test",
    }
    inputs = dict(
        _env_file=None,
        environment="production",
        secret_key=secrets.token_hex(32),
        github_token_encryption_key=Fernet.generate_key().decode("ascii"),
    )
    assert Settings(**inputs, **urls).is_production
    for placeholder in ("CHANGE_ME", "fixture-dev-password", "fixture%5Fdev%5Fpassword"):
        invalid = {**urls, field: urls[field].replace(password, placeholder)}
        with pytest.raises(ValueError, match="default development database credentials"):
            Settings(**inputs, **invalid)


def test_git_fallback_rejects_symlinks_junctions_and_outside_paths(tmp_path):
    """
    Task 2 Unmocked OS-Level Filesystem Security Regression Suite:
      1. Static external directory symlink / real NTFS Directory Junction -> rejected.
      2. Static external hardlink (`os.link`) -> rejected by handle link-count check.
      3. Static file symlink (when OS privilege allows) + direct external kernel handle
         validation via `GetFinalPathNameByHandleW` -> rejected before reading bytes.
      4. Live TOCTOU replacement race between directory listing and handle opening:
         a) replacing a normal directory on disk with an NTFS junction / dir symlink;
         b) replacing a normal file on disk with an external hardlink / reparse junction.
      5. Valid regular files inside checkout -> cleanly read, filtered, and handles closed
         so `shutil.rmtree` removes checkout without Win32 handle locks.
    """
    outside_dir = tmp_path / "outside_host_secrets"
    outside_dir.mkdir()
    outside_secret_file = outside_dir / "host_secret.txt"
    outside_secret_file.write_text("TOP_SECRET_CREDENTIAL_DO_NOT_READ", encoding="utf-8", newline="\n")
    outside_dir_nested = outside_dir / "nested.py"
    outside_dir_nested.write_text("SECRET_FROM_EXTERNAL_DIR = 'leak'\n", encoding="utf-8", newline="\n")

    checkout_dir = tmp_path / "checkout_repo"
    (checkout_dir / "app").mkdir(parents=True)
    valid_file = checkout_dir / "app" / "valid.py"
    valid_file.write_text("def healthy():\n    return 42\n", encoding="utf-8", newline="\n")

    # 1. Static directory link (symlink if privileged, real NTFS junction on unprivileged Windows)
    ext_dir_link = checkout_dir / "linked_outside_dir"
    if os.name == "nt":
        import _winapi
        _winapi.CreateJunction(str(outside_dir), str(ext_dir_link))
    else:
        os.symlink(str(outside_dir), str(ext_dir_link), target_is_directory=True)

    # 2. Static external hardlink (`os.link` succeeds unprivileged on Windows & POSIX)
    hardlink_file = checkout_dir / "hardlink_leak.py"
    os.link(str(outside_secret_file), str(hardlink_file))

    # 3. Static file symlink (attempt real OS symlink; unprivileged Windows without DevMode raises WinError 1314)
    file_symlink_created = False
    symlink_file = checkout_dir / "file_symlink_leak.py"
    try:
        os.symlink(str(outside_secret_file), str(symlink_file))
        file_symlink_created = True
    except OSError as exc:
        if os.name != "nt" or getattr(exc, "winerror", None) != 1314:
            raise

    # 4. Prepare entries for real OS-level TOCTOU swap between NtQueryDirectoryFile and NtOpenFile
    swap_dir = checkout_dir / "swap_dir"
    swap_dir.mkdir()
    (swap_dir / "inner.py").write_text("INNER_BEFORE_SWAP = 1\n", encoding="utf-8", newline="\n")

    swap_file = checkout_dir / "swap_file.py"
    swap_file.write_text("ORIGINAL_SAFE_CONTENT\n", encoding="utf-8", newline="\n")

    swap_triggered = False

    def perform_live_filesystem_swap(rel_prefix: str, entries: list[str]) -> None:
        nonlocal swap_triggered
        if rel_prefix == "" and not swap_triggered:
            swap_triggered = True
            # Replace swap_dir with a real NTFS junction / dir symlink to outside_dir
            shutil.rmtree(str(swap_dir))
            if os.name == "nt":
                import _winapi
                _winapi.CreateJunction(str(outside_dir), str(swap_dir))
            else:
                os.symlink(str(outside_dir), str(swap_dir), target_is_directory=True)

            # Replace swap_file.py with a symlink (or external hardlink on unprivileged Windows)
            os.unlink(str(swap_file))
            if file_symlink_created:
                os.symlink(str(outside_secret_file), str(swap_file))
            else:
                os.link(str(outside_secret_file), str(swap_file))

    try:
        batches = list(
            GitService._iter_checkout_batches(
                temp_dir=str(checkout_dir),
                owner="sec-org",
                repo_name="symlink-repo",
                batch_limit=50,
                on_after_dir_list=perform_live_filesystem_swap,
            )
        )
        assert swap_triggered is True

        emitted_files = []
        for b in batches:
            emitted_files.extend(b["files"])

        emitted_paths = [f["path"] for f in emitted_files]
        assert emitted_paths == ["app/valid.py"]
        assert emitted_files[0]["content"] == "def healthy():\n    return 42\n"

        # Guarantee external secrets NEVER appear anywhere in extracted batches
        all_contents = "\n".join(f["content"] or "" for f in emitted_files)
        assert "TOP_SECRET_CREDENTIAL_DO_NOT_READ" not in all_contents
        assert "SECRET_FROM_EXTERNAL_DIR" not in all_contents
        assert "hardlink_leak.py" not in emitted_paths
        assert "file_symlink_leak.py" not in emitted_paths
        assert "swap_file.py" not in emitted_paths
        assert not any("linked_outside_dir" in p or "swap_dir" in p for p in emitted_paths)

        # Windows kernel handle validation check against a real non-reparse external file handle
        if os.name == "nt":
            import ntpath
            from app.github.safe_checkout import (
                FILE_FLAG_BACKUP_SEMANTICS,
                FILE_FLAG_OPEN_REPARSE_POINT,
                FILE_LIST_DIRECTORY,
                FILE_READ_ATTRIBUTES,
                FILE_SHARE_ALL,
                GENERIC_READ,
                OPEN_EXISTING,
                SYNCHRONIZE,
                _kernel32,
                _win_close_handle,
                _win_get_final_path,
                _win_get_volume_and_links,
                _win_validate_opened_handle,
            )

            h_root = _kernel32.CreateFileW(
                str(checkout_dir),
                FILE_LIST_DIRECTORY | FILE_READ_ATTRIBUTES | SYNCHRONIZE,
                FILE_SHARE_ALL,
                None,
                OPEN_EXISTING,
                FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT,
                None,
            )
            h_ext = _kernel32.CreateFileW(
                str(outside_secret_file),
                GENERIC_READ | FILE_READ_ATTRIBUTES | SYNCHRONIZE,
                FILE_SHARE_ALL,
                None,
                OPEN_EXISTING,
                FILE_FLAG_OPEN_REPARSE_POINT,
                None,
            )
            try:
                root_final = _win_get_final_path(h_root).rstrip("\\")
                vol_serial, _ = _win_get_volume_and_links(h_root)
                assert (
                    _win_validate_opened_handle(
                        h_ext,
                        ntpath.normcase(root_final),
                        vol_serial,
                        f"{root_final}\\escaped.txt",
                        expect_dir=False,
                    )
                    is False
                )
            finally:
                _win_close_handle(h_ext)
                _win_close_handle(h_root)

        # Verify early generator termination closes all kernel handles cleanly on Windows
        gen = iter_safe_checkout_entries(str(checkout_dir), max_files=100, max_size_bytes=500 * 1024)
        first_entry, _ = next(gen)
        assert first_entry is not None and first_entry.rel_path == "app/valid.py"
        gen.close()

        # Verify entire checkout directory (including junctions) can be deleted without handle lock errors
        for link_p in (ext_dir_link, swap_dir):
            if os.name == "nt" and not os.path.islink(str(link_p)):
                os.rmdir(str(link_p))
        shutil.rmtree(str(checkout_dir))
        assert not checkout_dir.exists()
    finally:
        for link_p in (ext_dir_link, swap_dir):
            if link_p.exists() or os.path.islink(str(link_p)):
                try:
                    if os.path.islink(str(link_p)):
                        os.unlink(str(link_p))
                    elif os.name == "nt":
                        os.rmdir(str(link_p))
                except OSError:
                    shutil.rmtree(str(link_p), ignore_errors=True)


def test_real_git_checkout_limits_and_cleanup(tmp_path):
    """
    Exercise an end-to-end local GitPython clone + handle-pinned traversal with:
      - Valid source file (`app/ok.py`)
      - Ignored directory (`node_modules/lib.js`)
      - Oversized file (`big.py` > 500 KiB limit)
      - Git symlink index entry (`mode 120000`) cloned with `-c core.symlinks=false`
    Verifies file limits, ignored filtering, zero secret leakage, and clean temp cleanup.
    """
    outside_secret = tmp_path / "external_target.txt"
    outside_secret.write_text("EXTERNAL_TARGET_SECRET", encoding="utf-8", newline="\n")

    origin_dir = tmp_path / "origin_repo"
    origin_dir.mkdir()
    r = git.Repo.init(str(origin_dir))
    (origin_dir / "app").mkdir()
    (origin_dir / "app" / "ok.py").write_text("def run(): return 'ok'\n", encoding="utf-8", newline="\n")
    (origin_dir / "node_modules").mkdir()
    (origin_dir / "node_modules" / "lib.js").write_text("ignored()\n", encoding="utf-8", newline="\n")
    (origin_dir / "big.py").write_text("x" * (500 * 1024 + 50), encoding="utf-8", newline="\n")
    r.index.add(["app/ok.py", "node_modules/lib.js", "big.py"])

    # Add a committed symlink git blob (mode 120000) directly into Git index
    import subprocess
    blob = subprocess.run(
        ["git", "hash-object", "-w", "--stdin"],
        input=str(outside_secret).encode("utf-8"),
        cwd=str(origin_dir),
        capture_output=True,
        check=True,
    ).stdout.decode("utf-8").strip()
    r.git.update_index("--add", "--cacheinfo", "120000", blob, "sym_ptr.txt")
    r.index.commit("Commit with symlink entry and oversized file")
    r.close()

    clone_dir = tmp_path / "cloned_checkout"
    cloned = git.Repo.clone_from(
        str(origin_dir),
        str(clone_dir),
        depth=1,
        multi_options=[
            "-c", "core.hooksPath=/dev/null",
            "-c", "core.symlinks=false",
            "-c", "core.autocrlf=false",
            "-c", "submodule.recurse=false",
        ],
        allow_unsafe_options=True,
    )
    cloned.close()

    files = []
    for b in GitService._iter_checkout_batches(str(clone_dir), "org", "repo", batch_limit=2):
        files.extend(b["files"])

    by_path = {f["path"]: f for f in files}
    assert by_path["app/ok.py"]["content"] == "def run(): return 'ok'\n"
    assert by_path["big.py"]["content"] is None
    assert "node_modules/lib.js" not in by_path
    # Core symlinks disabled -> never points to outside file content
    all_content = "\n".join(f["content"] or "" for f in files)
    assert "EXTERNAL_TARGET_SECRET" not in all_content

    shutil.rmtree(str(clone_dir), onerror=_remove_readonly)
    assert not clone_dir.exists()


def test_windows_handle_lifecycle_single_close_exceptions_early_exit_and_reuse(tmp_path, monkeypatch):
    """
    Task 5 Handle Lifecycle Regression Tests:
      1. Recursive traversal across nested directories closes every opened handle exactly once.
      2. Early generator termination (`gen.close()`) with queued sibling child dirs closes every handle once.
      3. Exceptions raised mid-traversal release all queued and active handles without leaks or double closes.
      4. Real Windows LIFO handle slot reuse (`CreateFileW` immediately after `_OwnedWinHandle.close()`):
         both `_OwnedWinHandle` double-close guard AND mid-traversal handle reuse prove an unrelated
         open resource handle is never closed by traversal cleanup.
    """
    if os.name != "nt":
        pytest.skip("Windows Win32 kernel handle lifecycle test runs on Windows")

    from collections import Counter
    import app.github.safe_checkout as sc

    checkout = tmp_path / "nested_checkout"
    (checkout / "a" / "nested").mkdir(parents=True)
    (checkout / "b" / "deep").mkdir(parents=True)
    (checkout / "c").mkdir(parents=True)
    (checkout / "a" / "nested" / "f1.py").write_text("x = 1\n", encoding="utf-8", newline="\n")
    (checkout / "b" / "deep" / "f2.py").write_text("y = 2\n", encoding="utf-8", newline="\n")
    (checkout / "c" / "f3.py").write_text("z = 3\n", encoding="utf-8", newline="\n")

    unrelated = tmp_path / "unrelated_open_resource.txt"
    unrelated.write_text("UNRELATED_KEEP_OPEN", encoding="utf-8", newline="\n")

    opened_events: list[int] = []
    close_counts: Counter[int] = Counter()
    active_handles: set[int] = set()
    double_closes: list[int] = []
    unrelated_handles: list[int] = []
    unrelated_closed: list[int] = []

    real_nt_open = sc._win_nt_open_relative
    real_create_file = sc._kernel32.CreateFileW
    real_win_close = sc._win_close_handle
    injected_unrelated = False

    def spy_nt_open_relative(*args, **kwargs):
        owner = real_nt_open(*args, **kwargs)
        if owner.is_valid:
            h = owner.raw
            opened_events.append(h)
            active_handles.add(h)
        return owner

    def spy_close(h):
        nonlocal injected_unrelated
        if h is not None and h != sc.INVALID_HANDLE_VALUE and h != 0:
            if h in unrelated_handles:
                unrelated_closed.append(h)
            close_counts[h] += 1
            if h not in active_handles:
                double_closes.append(h)
            else:
                active_handles.remove(h)
            real_win_close(h)
            if not injected_unrelated and len(opened_events) >= 4:
                injected_unrelated = True
                h_u = real_create_file(
                    str(unrelated),
                    sc.GENERIC_READ | sc.FILE_READ_ATTRIBUTES | sc.SYNCHRONIZE,
                    sc.FILE_SHARE_ALL,
                    None,
                    sc.OPEN_EXISTING,
                    sc.FILE_FLAG_OPEN_REPARSE_POINT,
                    None,
                )
                assert h_u and h_u != sc.INVALID_HANDLE_VALUE
                unrelated_handles.append(int(h_u))

    def _reset_counters():
        nonlocal injected_unrelated
        for hu in unrelated_handles:
            real_win_close(hu)
        unrelated_handles.clear()
        unrelated_closed.clear()
        opened_events.clear()
        close_counts.clear()
        active_handles.clear()
        double_closes.clear()
        injected_unrelated = False

    monkeypatch.setattr(sc, "_win_nt_open_relative", spy_nt_open_relative)
    monkeypatch.setattr(sc, "_win_close_handle", spy_close)

    def _wrap_create_file_for_root(*args, **kwargs):
        h = real_create_file(*args, **kwargs)
        if h and h != sc.INVALID_HANDLE_VALUE and args and str(args[0]) == str(checkout):
            opened_events.append(int(h))
            active_handles.add(int(h))
        return h

    monkeypatch.setattr(sc._kernel32, "CreateFileW", _wrap_create_file_for_root)

    try:
        # 1. Recursive traversal: every handle opened must be closed cleanly with unrelated resource intact
        entries = [
            e for e, _ in sc.iter_safe_checkout_entries(str(checkout), 100, 500 * 1024) if e is not None
        ]
        assert sorted(e.rel_path for e in entries) == ["a/nested/f1.py", "b/deep/f2.py", "c/f3.py"]
        assert active_handles == set()
        assert double_closes == []
        assert unrelated_closed == []
        assert len(opened_events) >= 8
        # Verify the unrelated handle allocated mid-traversal was NEVER closed by traversal cleanup
        assert len(unrelated_handles) == 1
        h_u = unrelated_handles[0]
        assert close_counts[h_u] == opened_events.count(h_u)
        assert sc._win_read_handle_bounded(h_u, 64) == b"UNRELATED_KEEP_OPEN"

        # 2. Early generator close while sibling subdirectories ('b', 'c') remain queued
        _reset_counters()
        gen = sc.iter_safe_checkout_entries(str(checkout), 100, 500 * 1024)
        first, _ = next(gen)
        assert first is not None and first.rel_path == "a/nested/f1.py"
        gen.close()
        assert active_handles == set()
        assert double_closes == []
        assert unrelated_closed == []
        assert len(unrelated_handles) == 1
        assert sc._win_read_handle_bounded(unrelated_handles[0], 64) == b"UNRELATED_KEEP_OPEN"

        # 3. Exception raised mid-traversal after queueing child directory handles
        _reset_counters()

        def fail_in_nested(rel_prefix: str, names: list[str]) -> None:
            if rel_prefix == "a":
                raise RuntimeError("injected traversal fault")

        with pytest.raises(RuntimeError, match="injected traversal fault"):
            list(sc.iter_safe_checkout_entries(str(checkout), 100, 500 * 1024, on_after_dir_list=fail_in_nested))
        assert active_handles == set()
        assert double_closes == []
        assert unrelated_closed == []
        assert sc._win_read_handle_bounded(unrelated_handles[0], 64) == b"UNRELATED_KEEP_OPEN"

        # 4. Direct _OwnedWinHandle LIFO slot reuse immunity check (no double-close of reused OS handle)
        _reset_counters()
        monkeypatch.undo()
        h1 = sc._kernel32.CreateFileW(
            str(checkout / "c" / "f3.py"),
            sc.GENERIC_READ,
            sc.FILE_SHARE_ALL,
            None,
            sc.OPEN_EXISTING,
            sc.FILE_FLAG_OPEN_REPARSE_POINT,
            None,
        )
        owned = sc._OwnedWinHandle(int(h1))
        owned.close()
        h2 = sc._kernel32.CreateFileW(
            str(unrelated),
            sc.GENERIC_READ,
            sc.FILE_SHARE_ALL,
            None,
            sc.OPEN_EXISTING,
            sc.FILE_FLAG_OPEN_REPARSE_POINT,
            None,
        )
        try:
            # Windows kernel normally reuses h1 slot immediately for h2; either way calling owned.close()
            # a second time MUST be a safe no-op and leave h2 open and readable.
            owned.close()
            assert sc._win_read_handle_bounded(int(h2), 64) == b"UNRELATED_KEEP_OPEN"
        finally:
            sc._kernel32.CloseHandle(h2)
    finally:
        for hu in unrelated_handles:
            try:
                real_win_close(hu)
            except Exception:
                pass




