# RepoMind Technical Documentation – Module 11: GitHub Repository Integration

> Document: `docs/11_GITHUB_INTEGRATION.md`  
> Phase: 2 – GitHub Repository Integration (Audited & Corrected)  
> Date: 2026-11-26  
> Security Notice: **Trusted local development use only** until Phase 9 authentication & user isolation are implemented.

---

## 1. Purpose & Capabilities

The **GitHub Repository Integration** module is RepoMind's ingestion gateway for public and authorized private GitHub repositories. It securely validates repository URLs, retrieves latest branch commit metadata (`commit_sha`, `commit_message`), fetches file trees and eligible source contents into PostgreSQL (`repositories` and `repository_files`), and triggers Phase 3 Tree-sitter analysis.

Note on Commit History Scope: Both the REST API (`get_latest_commit`) and shallow Git clone fallback (`--depth 1`) retrieve only the **single latest commit** on the default branch. Full historical git log indexing is intentionally omitted to minimize memory and transfer volume.

---

## 2. Security Architecture

### 2.1 Centralized SSRF & Redirect Validation (`app/security/url_validator.py`)

Every repository URL (`validate_github_url`) and HTTP 3xx redirect (`validate_redirect_url`) passes through centralized validation:
1. **Scheme Whitelist**: Strictly `https://` only. `http://`, `ftp://`, `file://`, and `javascript:` are rejected.
2. **Host Whitelist**: `github.com` / `www.github.com` for repository connection URLs; GitHub API and CDN hosts (`github.com`, `www.github.com`, `api.github.com`, `codeload.github.com`, `raw.githubusercontent.com`, `objects.githubusercontent.com`) for HTTP redirects.
3. **Structure & Smuggling Rejection**: Rejects embedded credentials (`user:pass@`), non-443 ports, backslashes, query strings, fragments, path traversal (`..`, `//`), and subpaths.
4. **DNS Resolution & Private IP Blocking (`is_ip_blocked`)**: Resolves hostnames via `socket.getaddrinfo` and blocks IPv4 loopback (`127.0.0.0/8`), RFC1918 (`10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`), link-local / cloud metadata (`169.254.169.254`), IPv6 loopback (`::1`), link-local/zone-IDs (`fe80::/10`), unique local (`fc00::/7`), and unwrapped IPv4-mapped IPv6 addresses (`::ffff:127.0.0.1`).

### 2.2 Token Validation, Encryption & Redaction

- **Input Format Guard**: `validate_github_token` enforces `^[a-zA-Z0-9_]{10,255}$`, blocking shell delimiters, spaces, and CRLF header injections.
- **Fernet Encryption at Rest**: Tokens are encrypted with AES-128-CBC + HMAC-SHA256 via `GITHUB_TOKEN_ENCRYPTION_KEY` before PostgreSQL storage and masked in API responses (`ghp_****xxxx`).
- **Least Privilege Guidance**: Read-only `Contents: Read-only` token scope is sufficient. Never grant repository admin or write scopes.
- **Error & Log Sanitization**: Any raw token or base64 credential strings are redacted (`******`) before storing error status messages or emitting structured logs.

### 2.3 Secure Git Smart Protocol Fallback & Handle-Pinned Traversal (`app/github/git_service.py`, `app/github/safe_checkout.py`)

When unauthenticated REST API quota is exhausted or a recursive tree cannot complete via REST:
- Clone URL NEVER contains tokens (`https://github.com/owner/repo.git`).
- Credentials (when present) are written into an ephemeral, `0600`-permission temporary `GIT_CONFIG_GLOBAL` file scoped solely to `[http "https://github.com/"] extraheader = Authorization: Basic ...`, overwritten and wiped immediately after network handshake in a `finally:` block.
- Prompts are disabled (`GIT_TERMINAL_PROMPT=0`, `GCM_INTERACTIVE=never`, `-c credential.helper=`).
- Disables git hooks (`-c core.hooksPath=/dev/null`), git symlinks (`-c core.symlinks=false`), CRLF mutation (`-c core.autocrlf=false`), unexpected transports (`-c protocol.allow=never -c protocol.https.allow=always`), redirects (`-c http.followRedirects=false`), and submodules (`-c submodule.recurse=false`).
- **Race-Resistant Handle-Pinned Traversal (`safe_checkout.py`)**:
  - **Windows**: Eliminates pathname-based `os.walk` / `open` races. Opens checkout root via `CreateFileW(..., FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT)`, lists directory entries directly from open handles via `NtQueryDirectoryFile`, opens each child strictly relative to the parent handle via `NtOpenFile(RootDirectory=hParent, FILE_OPEN_REPARSE_POINT)`, validates the **opened `HANDLE` itself** before traversing or reading (`GetFileType == FILE_TYPE_DISK`, `FileAttributeTagInfo` rejects `FILE_ATTRIBUTE_REPARSE_POINT` and non-zero `ReparseTag`, `BY_HANDLE_FILE_INFORMATION` verifies matching volume serial and `nNumberOfLinks == 1` blocking external hardlinks, `GetFinalPathNameByHandleW` verifies normalized final handle path equals exact expected child path inside root), and reads bounded bytes directly from the validated `HANDLE` using `kernel32.ReadFile`.
  - **POSIX**: Traverses using single-owner `_OwnedPosixFd` wrappers (`dir_fd` + `O_NOFOLLOW`, `os.scandir(dir_fd)`, `os.fstat` device/type/`st_nlink == 1` validation, `deque.popleft()` queue ownership) without pathname re-opening or double-close risk.
- Streams working-tree files in bounded batches (`INGESTION_BATCH_SIZE`, default 100) and closes every OS handle strictly once via RAII (`_OwnedWinHandle` / `_OwnedPosixFd`) + `deque.popleft()` queue transfer before deleting temp directories.
- Note on Host Binding & CORS: Default backend bind address is `127.0.0.1` (`BACKEND_HOST=127.0.0.1`). `CORSMiddleware` restricts only browser cross-origin reads and is **not** an authentication or network access control mechanism.

---

## 3. Dual-Mode Ingestion, Tree Retrieval & Rate-Limit Behavior

```
POST /api/v1/repositories/connect
  └─ validate_github_url + validate_github_token + duplicate 409 check
  └─ GitHubClient.get_repository_metadata (no fallback on 401/403-auth/404/SSRF)
  └─ Background task: ingest_repository_task
       ├─ Mode 1: GitHubClient REST API
       │    ├─ get_latest_commit (HEAD SHA + message)
       │    ├─ get_git_tree:
       │    │    ├─ 1 recursive request (?recursive=1)
       │    │    └─ if truncated=true: BFS non-recursive subtree traversal
       │    │         (skips ignored dirs, enforces GITHUB_MAX_TREE_REQUESTS)
       │    └─ get_blob_content for eligible files in bounded batches
       │         ├─ skips ignored dirs, binary extensions, >500 KB files
       │         ├─ detects empty files ("") & binary null bytes
       │         └─ marks repository status='error' if eligible blob retrieval fails
       ├─ Mode 2 (Controlled Fallback): GitService.clone_and_iter_batches
       │    └─ single-shot --depth 1 clone on unauthenticated 429 or incomplete tree
       └─ Phase 3 Trigger: CodeIntelligenceService.analyze_repository_files
```

### Bounded Rate-Limit Retries (`GitHubClient._request`)
- Retries transient network errors, HTTP 5xx, HTTP 429, and HTTP 403 rate limits up to `GITHUB_MAX_RETRIES` (default: 3).
- Honors `Retry-After` and `X-RateLimit-Reset` headers when wait duration <= `GITHUB_RETRY_MAX_WAIT` (default: 10s); otherwise fails fast with `GitHubRateLimitError` instead of blocking workers.
- Never retries permanent errors: HTTP 400 / SSRF, HTTP 401, non-rate-limit HTTP 403, or HTTP 404.
- Never bypasses authenticated rate-limit or auth rejections with unauthenticated Git cloning.

---

## 4. Configuration Reference (`.env`)

| Variable | Default | Purpose |
|---|---|---|
| `MAX_FILE_SIZE_KB` | `500` | Maximum source file size (512,000 bytes) fetched & parsed |
| `MAX_REPO_FILES` | `5000` | Maximum repository files indexed per repository |
| `INGESTION_BATCH_SIZE` | `100` | Bounded file batch size for memory-safe DB upsert |
| `GITHUB_MAX_RETRIES` | `3` | Maximum bounded retry attempts on transient/429 responses |
| `GITHUB_RETRY_MIN_WAIT` | `1.0` | Minimum exponential backoff seconds |
| `GITHUB_RETRY_MAX_WAIT` | `10.0` | Maximum wait ceiling for retries and `Retry-After` |
| `GITHUB_MAX_TREE_REQUESTS` | `100` | Request ceiling for subtree BFS fallback on truncated trees |
