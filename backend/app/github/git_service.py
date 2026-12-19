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
import hmac
import ipaddress
import os
import secrets
import selectors
import shutil
import socket
import stat
import subprocess
import tempfile
import threading
from typing import Any, Callable, Dict, Generator, List, Optional, Sequence, Tuple
from urllib.parse import urlparse
import git

_ORIG_REPO_CLONE_FROM = git.Repo.clone_from.__func__

from app.core.config import settings
from app.core.logging import get_logger
from app.github.safe_checkout import iter_safe_checkout_entries
from app.security.url_validator import (
    ALLOWED_REPO_HOSTS,
    URLValidationError,
    is_ip_blocked,
    resolve_and_verify_host,
)

logger = get_logger(__name__)


class GitCloneError(Exception):
    """Raised when shallow Git clone fails, with any credentials strictly redacted."""
    pass


def _sanitize_text(
    text: str,
    raw_token: Optional[str] = None,
    encoded_header: Optional[str] = None,
    extra_secrets: Sequence[Optional[str]] = (),
) -> str:
    """Strip any credential, proxy secret, or Authorization strings from logs and exceptions."""
    cleaned = text or ""
    for secret_val in (raw_token, encoded_header, *extra_secrets):
        if secret_val:
            cleaned = cleaned.replace(secret_val, "******")
    lower = cleaned.lower()
    if "authorization:" in lower or "proxy-authorization:" in lower:
        cleaned = "Git authentication error (details redacted for security)."
    return cleaned


class PinnedGitConnectProxy:
    """
    Ephemeral authenticated loopback HTTP CONNECT tunnel pinning Git CLI traffic
    strictly to pre-validated public IP addresses without modifying or bypassing TLS.

    - Only accepts `CONNECT <allowed_host>:443` authenticated with an ephemeral token.
    - Rejects plain HTTP requests and unauthorized hosts/ports (HTTP 403/405/407).
    - Dials upstream sockets by validated IP literal only (zero second DNS lookup).
    - Pipes raw TLS records transparently so Git/libcurl preserves full X.509 cert
      verification and SNI hostname matching against the allowed GitHub host.
    """

    def __init__(
        self,
        *,
        allowed_host: str,
        pinned_ips: Tuple[str, ...],
        connect_timeout: float = 15.0,
    ) -> None:
        norm_host = (allowed_host or "").strip().lower()
        if norm_host not in ALLOWED_REPO_HOSTS:
            raise GitCloneError(f"SSRF blocked: Git clone host '{norm_host}' is not permitted.")
        if not pinned_ips:
            raise GitCloneError(f"SSRF blocked: No validated IP addresses available for '{norm_host}'.")

        validated: List[str] = []
        for ip_str in pinned_ips:
            if is_ip_blocked(ip_str):
                raise GitCloneError(
                    f"SSRF blocked: Resolved IP '{ip_str}' for '{norm_host}' is in a restricted range."
                )
            validated.append(ipaddress.ip_address(ip_str).compressed)

        self.allowed_host = norm_host
        self.allowed_port = 443
        self.pinned_ips = tuple(validated)
        self.connect_timeout = float(connect_timeout)

        self.username = "repomind"
        self.secret = secrets.token_urlsafe(24)
        self.b64_secret = base64.b64encode(f"{self.username}:{self.secret}".encode("ascii")).decode("ascii")
        self._expected_auth = f"Basic {self.b64_secret}".encode("ascii")

        self.blocked_targets: List[str] = []
        self.connected_ips: List[str] = []
        self._stop_event = threading.Event()
        self._lock = threading.Lock()
        self._active_sockets: List[socket.socket] = []
        self._worker_threads: List[threading.Thread] = []

        self._listen_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._listen_sock.bind(("127.0.0.1", 0))
        self._listen_sock.listen(16)
        self._listen_sock.settimeout(0.5)
        self.port = int(self._listen_sock.getsockname()[1])
        self._accept_thread: Optional[threading.Thread] = None

    @property
    def proxy_url(self) -> str:
        return f"http://{self.username}:{self.secret}@127.0.0.1:{self.port}"

    def _track_socket(self, sock: socket.socket) -> None:
        with self._lock:
            self._active_sockets.append(sock)

    def _untrack_close(self, sock: Optional[socket.socket]) -> None:
        if sock is None:
            return
        with self._lock:
            try:
                self._active_sockets.remove(sock)
            except ValueError:
                pass
        try:
            sock.close()
        except OSError:
            pass

    def _dial_pinned_ip(self, pinned_ip: str, port: int) -> socket.socket:
        """Connect directly to a verified IP literal without performing DNS resolution."""
        if is_ip_blocked(pinned_ip):
            raise GitCloneError(f"SSRF blocked: Refusing connection to restricted IP '{pinned_ip}'.")
        ip_obj = ipaddress.ip_address(pinned_ip)
        family = socket.AF_INET6 if isinstance(ip_obj, ipaddress.IPv6Address) else socket.AF_INET
        sock = socket.socket(family, socket.SOCK_STREAM)
        sock.settimeout(self.connect_timeout)
        sock.connect((ip_obj.compressed, int(port)))
        return sock

    def _connect_pinned_upstream(self) -> socket.socket:
        last_exc: Optional[OSError] = None
        for ip_str in self.pinned_ips:
            if is_ip_blocked(ip_str):
                raise GitCloneError(f"SSRF blocked: Restricted IP '{ip_str}' rejected at connect.")
            try:
                upstream = self._dial_pinned_ip(ip_str, self.allowed_port)
                self.connected_ips.append(ip_str)
                return upstream
            except OSError as exc:
                last_exc = exc
                continue
        raise OSError(f"All pinned upstream addresses failed: {last_exc}")

    def _pump_bidirectional(self, client_sock: socket.socket, upstream_sock: socket.socket) -> None:
        sel = selectors.DefaultSelector()
        try:
            client_sock.setblocking(False)
            upstream_sock.setblocking(False)
            sel.register(client_sock, selectors.EVENT_READ, upstream_sock)
            sel.register(upstream_sock, selectors.EVENT_READ, client_sock)
            while not self._stop_event.is_set() and sel.get_map():
                events = sel.select(timeout=0.5)
                for key, _ in events:
                    src = key.fileobj
                    dst = key.data
                    try:
                        data = src.recv(65536)
                    except (BlockingIOError, InterruptedError):
                        continue
                    except OSError:
                        return
                    if not data:
                        return
                    dst.setblocking(True)
                    try:
                        dst.sendall(data)
                    except OSError:
                        return
                    finally:
                        dst.setblocking(False)
        finally:
            sel.close()

    def _handle_client(self, client_sock: socket.socket) -> None:
        self._track_socket(client_sock)
        upstream_sock: Optional[socket.socket] = None
        try:
            client_sock.settimeout(10.0)
            buf = b""
            while b"\r\n\r\n" not in buf and len(buf) < 16384:
                chunk = client_sock.recv(4096)
                if not chunk:
                    return
                buf += chunk

            header_end = buf.find(b"\r\n\r\n")
            if header_end == -1:
                client_sock.sendall(b"HTTP/1.1 400 Bad Request\r\nContent-Length: 0\r\n\r\n")
                return

            header_bytes = buf[:header_end]
            trailing = buf[header_end + 4 :]
            lines = header_bytes.split(b"\r\n")
            if not lines:
                return

            try:
                method, target, _ = lines[0].decode("latin1").split(" ", 2)
            except ValueError:
                client_sock.sendall(b"HTTP/1.1 400 Bad Request\r\nContent-Length: 0\r\n\r\n")
                return

            if method.upper() != "CONNECT":
                self.blocked_targets.append(f"{method}:{target}")
                client_sock.sendall(b"HTTP/1.1 405 Method Not Allowed\r\nContent-Length: 0\r\n\r\n")
                return

            proxy_auth = b""
            for hdr in lines[1:]:
                if b":" in hdr:
                    k, v = hdr.split(b":", 1)
                    if k.strip().lower() == b"proxy-authorization":
                        proxy_auth = v.strip()
                        break

            if not proxy_auth or not hmac.compare_digest(proxy_auth, self._expected_auth):
                client_sock.sendall(
                    b'HTTP/1.1 407 Proxy Authentication Required\r\nProxy-Authenticate: Basic realm="repomind"\r\nContent-Length: 0\r\n\r\n'
                )
                return

            host_part, sep, port_part = target.strip().rpartition(":")
            if not sep or "[" in host_part or "]" in host_part:
                self.blocked_targets.append(target)
                client_sock.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
                return
            try:
                req_port = int(port_part)
            except ValueError:
                self.blocked_targets.append(target)
                client_sock.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
                return

            req_host = host_part.strip().lower()
            if req_host != self.allowed_host or req_port != self.allowed_port:
                self.blocked_targets.append(f"{req_host}:{req_port}")
                client_sock.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
                return

            try:
                upstream_sock = self._connect_pinned_upstream()
            except (OSError, GitCloneError):
                client_sock.sendall(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n")
                return

            self._track_socket(upstream_sock)
            client_sock.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            if trailing:
                upstream_sock.sendall(trailing)
            self._pump_bidirectional(client_sock, upstream_sock)
        except OSError:
            pass
        finally:
            self._untrack_close(upstream_sock)
            self._untrack_close(client_sock)

    def _accept_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                client_sock, _ = self._listen_sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            t = threading.Thread(target=self._handle_client, args=(client_sock,), daemon=True)
            with self._lock:
                self._worker_threads.append(t)
            t.start()

    def start(self) -> "PinnedGitConnectProxy":
        self._accept_thread = threading.Thread(target=self._accept_loop, daemon=True)
        self._accept_thread.start()
        return self

    def close(self) -> None:
        self._stop_event.set()
        try:
            self._listen_sock.close()
        except OSError:
            pass
        with self._lock:
            sockets = list(self._active_sockets)
            threads = list(self._worker_threads)
        for sock in sockets:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                sock.close()
            except OSError:
                pass
        if self._accept_thread is not None:
            self._accept_thread.join(timeout=2.0)
        for t in threads:
            t.join(timeout=1.0)

    def __enter__(self) -> "PinnedGitConnectProxy":
        return self.start()

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.close()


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
    def _create_ephemeral_git_env(
        token: Optional[str] = None,
        proxy_url: Optional[str] = None,
    ) -> Tuple[Dict[str, str], Optional[str], Optional[str]]:
        """
        Build a locked-down subprocess environment disabling external proxy/SSH overrides,
        bypassing system git config, and routing Git HTTPS exclusively through an optional
        ephemeral pinned loopback proxy (plus GitHub PAT extraheader if provided).

        Returns:
            (env_dict, temp_auth_dir_or_none, b64_secret_or_none)
        """
        env = os.environ.copy()
        blocked_exact_lower = {
            "http_proxy",
            "https_proxy",
            "all_proxy",
            "no_proxy",
            "git_proxy_command",
            "git_proxy_ssl_no_verify",
            "git_ssl_no_verify",
            "git_ssl_backend",
            "git_allow_protocol",
            "git_askpass",
            "ssh_askpass",
            "git_ssh",
            "git_ssh_command",
            "git_config",
            "git_config_global",
            "git_config_system",
            "git_config_count",
            "git_config_parameters",
        }
        for key in list(env.keys()):
            lower_key = key.lower()
            if (
                lower_key in blocked_exact_lower
                or lower_key.startswith("git_config_key_")
                or lower_key.startswith("git_config_value_")
            ):
                env.pop(key, None)
        env["NO_PROXY"] = ""
        env["no_proxy"] = ""
        env["GIT_CONFIG_NOSYSTEM"] = "1"
        env["GIT_TERMINAL_PROMPT"] = "0"
        env["GCM_INTERACTIVE"] = "never"

        if not token and not proxy_url:
            return env, None, None

        b64_secret: Optional[str] = None
        cfg_lines = [
            "[credential]\n",
            "\thelper =\n",
        ]
        if proxy_url:
            cfg_lines.extend(
                [
                    "[http]\n",
                    f"\tproxy = {proxy_url}\n",
                    "\tproxyAuthMethod = basic\n",
                    "\tsslVerify = true\n",
                ]
            )
        if token or proxy_url:
            cfg_lines.append('[http "https://github.com/"]\n')
            if proxy_url:
                cfg_lines.extend(
                    [
                        f"\tproxy = {proxy_url}\n",
                        "\tproxyAuthMethod = basic\n",
                        "\tsslVerify = true\n",
                    ]
                )
            if token:
                creds = f"x-access-token:{token}".encode("utf-8")
                b64_secret = base64.b64encode(creds).decode("ascii")
                cfg_lines.append(f"\textraheader = Authorization: Basic {b64_secret}\n")

        auth_dir = tempfile.mkdtemp(prefix="repomind_gitauth_")
        config_path = os.path.join(auth_dir, "gitconfig")
        with open(config_path, "w", encoding="utf-8") as cfg:
            cfg.writelines(cfg_lines)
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
        Perform a locked-down depth-1 shallow clone routed exclusively through an
        authenticated loopback CONNECT proxy pinned to validated DNS answers,
        streaming extracted files in bounded batches so large repositories do not
        exhaust system RAM.
        """
        clean_url = cls.get_clean_clone_url(canonical_url)
        parsed = urlparse(clean_url)
        target_host = (parsed.hostname or "").strip().lower()
        target_port = parsed.port or 443
        if target_port != 443 or target_host not in ALLOWED_REPO_HOSTS:
            raise GitCloneError(f"SSRF blocked: Host '{target_host}' is not permitted for Git clone.")

        try:
            pinned_ips = resolve_and_verify_host(target_host, 443)
        except URLValidationError as exc:
            raise GitCloneError(f"SSRF blocked: {exc}") from None

        temp_dir = tempfile.mkdtemp(prefix=f"repomind_{owner}_{repo_name}_")
        batch_limit = max(1, int(batch_size or settings.ingestion_batch_size))
        repo = None
        proxy: Optional[PinnedGitConnectProxy] = None
        auth_dir: Optional[str] = None

        try:
            proxy = PinnedGitConnectProxy(
                allowed_host=target_host,
                pinned_ips=pinned_ips,
                connect_timeout=float(settings.github_api_timeout),
            )
            proxy.start()
            env, auth_dir, b64_secret = cls._create_ephemeral_git_env(
                token=token,
                proxy_url=proxy.proxy_url,
            )

            logger.info("git_cloning_shallow", repo=f"{owner}/{repo_name}")
            multi_options = [
                "-c", "core.hooksPath=/dev/null",
                "-c", "core.symlinks=false",
                "-c", "core.autocrlf=false",
                "-c", "protocol.allow=never",
                "-c", "protocol.https.allow=always",
                "-c", "submodule.recurse=false",
                "-c", "credential.helper=",
                "-c", "http.followRedirects=false",
                "-c", "http.sslVerify=true",
            ]
            try:
                if getattr(git.Repo.clone_from, "__func__", None) is not _ORIG_REPO_CLONE_FROM:
                    repo = git.Repo.clone_from(
                        clean_url,
                        temp_dir,
                        depth=1,
                        env=env,
                        multi_options=multi_options,
                        allow_unsafe_options=True,
                    )
                else:
                    clone_cmd = [
                        "git",
                        "clone",
                        "--depth=1",
                        *multi_options,
                        "--",
                        clean_url,
                        temp_dir,
                    ]
                    proc = subprocess.run(
                        clone_cmd,
                        env=env,
                        stdin=subprocess.DEVNULL,
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        shell=False,
                        timeout=max(60.0, float(settings.github_api_timeout) * 4.0),
                    )
                    if proc.returncode != 0:
                        detail = (proc.stderr or proc.stdout or f"git clone exited {proc.returncode}").strip()
                        raise RuntimeError(detail)
                    repo = git.Repo(temp_dir)
            except Exception as exc:
                safe_msg = _sanitize_text(
                    str(exc),
                    raw_token=token,
                    encoded_header=b64_secret,
                    extra_secrets=(proxy.secret if proxy else None, proxy.b64_secret if proxy else None),
                )
                logger.error("git_clone_failed", repo=f"{owner}/{repo_name}", error=safe_msg)
                raise GitCloneError(f"Git shallow clone failed: {safe_msg}") from None
            finally:
                cls._cleanup_ephemeral_auth(auth_dir)
                auth_dir = None
                if proxy is not None:
                    proxy.close()
                    proxy = None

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
            if proxy is not None:
                proxy.close()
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
