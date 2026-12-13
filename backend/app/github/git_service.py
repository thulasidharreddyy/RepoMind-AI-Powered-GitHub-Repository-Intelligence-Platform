"""
RepoMind GitHub Integration – Git Smart Protocol Service
=========================================================
Provides bounded depth-1 shallow Git cloning using GitPython as a fallback
when unauthenticated GitHub REST API rate limits are exhausted.

Security & Memory Measures:
  - HTTPS-only repository URLs; tokens are NEVER placed in clone URLs, CLI argv, or logs.
  - Ephemeral credential passing via temporary GIT_CONFIG_GLOBAL with scoped
    http.https://github.com/.extraheader and 0600 permissions, overwritten & wiped in finally.
  - Disables git hooks (-c core.hooksPath=/dev/null), symlinks (-c core.symlinks=false),
    non-HTTPS protocols (-c protocol.allow=never -c protocol.https.allow=always),
    redirects (-c http.followRedirects=false), credential prompts, and submodules.
  - Delegates filesystem traversal and reading strictly to handle-pinned
    `safe_checkout.iter_safe_checkout_entries` (Windows NtOpenFile/NtQueryDirectoryFile +
    GetFinalPathNameByHandleW + FileAttributeTagInfo; POSIX dir_fd + O_NOFOLLOW).
  - Streams repository files in bounded batches so entire repos are never held in RAM.
"""

import base64
import os
import shutil
import stat
import tempfile
from typing import Any, Callable, Dict, Generator, List, Optional, Tuple
from urllib.parse import urlparse
import git

from app.core.config import settings
from app.core.logging import get_logger
from app.github.safe_checkout import iter_safe_checkout_entries

logger = get_logger(__name__)


class GitCloneError(Exception):
    """Raised when shallow Git clone fails, with any credentials strictly redacted."""
    pass


def _sanitize_text(text: str, raw_token: Optional[str] = None, encoded_header: Optional[str] = None) -> str:
    """Strip any credential or Authorization strings from logs and exceptions."""
    cleaned = text or ""
    if raw_token:
        cleaned = cleaned.replace(raw_token, "******")
    if encoded_header:
        cleaned = cleaned.replace(encoded_header, "******")
    if "Authorization:" in cleaned or "authorization:" in cleaned:
        cleaned = "Git authentication error (details redacted for security)."
    return cleaned


def _remove_readonly(func, path, _):
    """Clear Windows read-only attributes on Git packfiles before unlinking."""
    try:
        os.chmod(path, stat.S_IWRITE)
        func(path)
    except OSError:
        pass


class GitService:
    """
    Handles secure shallow Git cloning and handle-pinned bounded filesystem traversal.
    """

    @staticmethod
    def get_clean_clone_url(canonical_url: str) -> str:
        """
        Return a clean HTTPS Git clone URL strictly without embedded credentials.
        Validates that canonical_url contains no userinfo component.
        """
        parsed = urlparse(canonical_url)
        if parsed.scheme.lower() != "https" or parsed.username or parsed.password:
            raise GitCloneError("Refusing non-HTTPS or credential-bearing clone URL.")
        clean_url = canonical_url.rstrip("/")
        return clean_url if clean_url.endswith(".git") else f"{clean_url}.git"

    @staticmethod
    def _create_ephemeral_git_env(token: Optional[str] = None) -> Tuple[Dict[str, str], Optional[str], Optional[str]]:
        """
        Build a subprocess environment with prompts disabled and, if token is provided,
        an isolated temporary GIT_CONFIG_GLOBAL file carrying scoped HTTPS auth header.

        Returns:
            (env_dict, temp_auth_dir_or_none, b64_secret_or_none)
        """
        env = os.environ.copy()
        env["GIT_TERMINAL_PROMPT"] = "0"
        env["GCM_INTERACTIVE"] = "never"

        if not token:
            return env, None, None

        creds = f"x-access-token:{token}".encode("utf-8")
        b64_secret = base64.b64encode(creds).decode("ascii")

        auth_dir = tempfile.mkdtemp(prefix="repomind_gitauth_")
        config_path = os.path.join(auth_dir, "gitconfig")
        with open(config_path, "w", encoding="utf-8") as cfg:
            cfg.write(
                '[credential]\n'
                '\thelper =\n'
                '[http "https://github.com/"]\n'
                f'\textraheader = Authorization: Basic {b64_secret}\n'
            )
        try:
            os.chmod(config_path, 0o600)
        except OSError:
            pass

        env["GIT_CONFIG_GLOBAL"] = config_path
        return env, auth_dir, b64_secret

    @staticmethod
    def _cleanup_ephemeral_auth(auth_dir: Optional[str]) -> None:
        """Overwrite temporary gitconfig contents before deleting temp auth directory."""
        if not auth_dir:
            return
        config_path = os.path.join(auth_dir, "gitconfig")
        try:
            if os.path.exists(config_path):
                size = os.path.getsize(config_path)
                with open(config_path, "w", encoding="utf-8") as f:
                    f.write(" " * max(size, 64))
        except OSError:
            pass
        try:
            shutil.rmtree(auth_dir, onerror=_remove_readonly)
        except Exception as e:
            logger.warning("git_auth_cleanup_failed", error=str(e))

    @classmethod
    def _iter_checkout_batches(
        cls,
        temp_dir: str,
        owner: str,
        repo_name: str,
        batch_limit: int,
        on_after_dir_list: Optional[Callable[[str, List[str]], None]] = None,
    ) -> Generator[Dict[str, Any], None, None]:
        """
        Traverse a checked-out directory strictly via handle-pinned kernel access
        (`iter_safe_checkout_entries`) and yield bounded file batches.
        """
        max_files = int(settings.max_repo_files)
        max_size_bytes = int(settings.max_file_size_kb) * 1024
        current_batch: List[Dict[str, Any]] = []
        truncated_by_limit = False

        for entry, is_truncated in iter_safe_checkout_entries(
            root_dir=temp_dir,
            max_files=max_files,
            max_size_bytes=max_size_bytes,
            on_after_dir_list=on_after_dir_list,
        ):
            if is_truncated:
                truncated_by_limit = True
                logger.warning("max_repo_files_reached", limit=max_files, repo=f"{owner}/{repo_name}")
                break

            if entry is not None:
                current_batch.append({
                    "path": entry.rel_path,
                    "size_bytes": entry.size_bytes,
                    "extension": entry.extension,
                    "is_binary": entry.is_binary,
                    "is_ignored": entry.is_ignored,
                    "content": entry.content,
                })
                if len(current_batch) >= batch_limit:
                    yield {"type": "batch", "files": current_batch, "truncated": False}
                    current_batch = []

        if current_batch or truncated_by_limit:
            yield {
                "type": "batch",
                "files": current_batch,
                "truncated": truncated_by_limit,
            }

    @classmethod
    def clone_and_iter_batches(
        cls,
        canonical_url: str,
        owner: str,
        repo_name: str,
        token: Optional[str] = None,
        batch_size: Optional[int] = None,
    ) -> Generator[Dict[str, Any], None, None]:
        """
        Perform a locked-down depth-1 shallow clone and stream extracted files in
        bounded batches so large repositories do not exhaust system RAM.
        """
        clean_url = cls.get_clean_clone_url(canonical_url)
        temp_dir = tempfile.mkdtemp(prefix=f"repomind_{owner}_{repo_name}_")
        env, auth_dir, b64_secret = cls._create_ephemeral_git_env(token=token)
        batch_limit = max(1, int(batch_size or settings.ingestion_batch_size))
        repo = None

        try:
            logger.info("git_cloning_shallow", repo=f"{owner}/{repo_name}")
            try:
                repo = git.Repo.clone_from(
                    clean_url,
                    temp_dir,
                    depth=1,
                    env=env,
                    multi_options=[
                        "-c", "core.hooksPath=/dev/null",
                        "-c", "core.symlinks=false",
                        "-c", "core.autocrlf=false",
                        "-c", "protocol.allow=never",
                        "-c", "protocol.https.allow=always",
                        "-c", "submodule.recurse=false",
                        "-c", "credential.helper=",
                        "-c", "http.followRedirects=false",
                    ],
                    allow_unsafe_options=True,
                )
            except Exception as exc:
                safe_msg = _sanitize_text(str(exc), raw_token=token, encoded_header=b64_secret)
                logger.error("git_clone_failed", repo=f"{owner}/{repo_name}", error=safe_msg)
                raise GitCloneError(f"Git shallow clone failed: {safe_msg}") from None
            finally:
                cls._cleanup_ephemeral_auth(auth_dir)
                auth_dir = None

            commit = repo.head.commit
            commit_sha = commit.hexsha
            commit_msg = commit.message.strip() if commit.message else ""
            try:
                active_branch = repo.active_branch.name
            except Exception:
                active_branch = "main"

            repo.close()
            repo = None

            yield {
                "type": "metadata",
                "default_branch": active_branch,
                "commit_sha": commit_sha,
                "commit_message": commit_msg,
            }

            yield from cls._iter_checkout_batches(
                temp_dir=temp_dir,
                owner=owner,
                repo_name=repo_name,
                batch_limit=batch_limit,
            )

        finally:
            cls._cleanup_ephemeral_auth(auth_dir)
            if repo is not None:
                try:
                    repo.close()
                except Exception:
                    pass
            try:
                shutil.rmtree(temp_dir, onerror=_remove_readonly)
            except Exception as e:
                logger.warning("temp_cleanup_failed", temp_dir=temp_dir, error=str(e))

    @classmethod
    def clone_and_extract_tree(
        cls,
        canonical_url: str,
        owner: str,
        repo_name: str,
        token: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Convenience wrapper consuming clone_and_iter_batches into a single response dict."""
        metadata: Dict[str, Any] = {}
        files: List[Dict[str, Any]] = []
        truncated = False

        for event in cls.clone_and_iter_batches(
            canonical_url=canonical_url,
            owner=owner,
            repo_name=repo_name,
            token=token,
        ):
            if event["type"] == "metadata":
                metadata = event
            elif event["type"] == "batch":
                files.extend(event["files"])
                if event.get("truncated"):
                    truncated = True

        return {
            "default_branch": metadata.get("default_branch", "main"),
            "commit_sha": metadata.get("commit_sha"),
            "commit_message": metadata.get("commit_message", ""),
            "files": files,
            "total_files": len(files),
            "truncated": truncated,
        }
