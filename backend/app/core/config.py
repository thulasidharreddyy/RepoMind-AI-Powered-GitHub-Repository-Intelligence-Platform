"""
RepoMind Backend – Application Settings
========================================
All configuration is loaded from environment variables (via .env file).
No hard-coded values. Every setting has a documented purpose.

How it works:
  - pydantic-settings reads from .env automatically
  - Settings are a singleton: import `settings` from anywhere
  - Changing a value = edit .env, restart server. No code changes needed.
"""

import math
import os
import re
from functools import lru_cache
from typing import List, Optional, Tuple
from urllib.parse import unquote, urlparse
from cryptography.fernet import Fernet
from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


PERMITTED_CONNECTABLE_TEST_DB_HOSTS = frozenset(
    {"127.0.0.1", "localhost", "::1", "postgres-test", "postgres_test"}
)
PERMITTED_TEST_DB_HOSTS = PERMITTED_CONNECTABLE_TEST_DB_HOSTS | frozenset({"db.invalid"})
PROHIBITED_TEST_DB_NAMES = frozenset({"", "repomind", "postgres", "template0", "template1", "_test"})
PROHIBITED_TEST_DB_ROLES = frozenset({"", "postgres", "pgadmin", "repomind", "root"})


def _canonical_db_host(hostname: Optional[str]) -> str:
    h = (hostname or "").strip().lower()
    if h in {"localhost", "127.0.0.1", "::1"}:
        return "__loopback__"
    return h


def require_test_database_url(
    test_url: str,
    *application_urls: str,
    require_connectable_host: bool = False,
    environment: Optional[str] = None,
) -> str:
    """
    Validate an explicit isolated test PostgreSQL target before pytest, E2E harnesses,
    or benchmarks can connect or apply migrations.
    """
    active_env = (
        environment if environment is not None else os.environ.get("ENVIRONMENT", "")
    ).strip().lower()
    if active_env != "testing":
        raise ValueError(
            "Refusing test database operation outside explicit ENVIRONMENT=testing configuration."
        )

    test = urlparse(test_url)
    host = (test.hostname or "").strip().lower()
    allowed_hosts = (
        PERMITTED_CONNECTABLE_TEST_DB_HOSTS if require_connectable_host else PERMITTED_TEST_DB_HOSTS
    )
    db_name = unquote(test.path).lstrip("/")
    username = unquote(test.username or "")
    password = unquote(test.password or "")

    if (
        test.scheme != "postgresql+asyncpg"
        or host not in allowed_hosts
        or not username
        or username.lower() in PROHIBITED_TEST_DB_ROLES
        or not password
        or "change_me" in password.lower()
        or db_name in PROHIBITED_TEST_DB_NAMES
        or not db_name.endswith("_test")
        or len(db_name) <= len("_test")
    ):
        raise ValueError(
            "Set TEST_DATABASE_URL to an isolated asyncpg test database on a permitted test host "
            "(ending in _test, using test-only role and credentials)."
        )

    for url in application_urls:
        if not url or not str(url).strip():
            continue
        app = urlparse(url)
        same_server = (
            _canonical_db_host(test.hostname),
            test.port or 5432,
        ) == (_canonical_db_host(app.hostname), app.port or 5432)
        if same_server and (
            db_name == unquote(app.path).lstrip("/")
            or username == unquote(app.username or "")
        ):
            raise ValueError("Use a separate test database and role.")
        if password and password == unquote(app.password or ""):
            raise ValueError("Do not reuse the application database password in tests.")
    return test_url


def verify_live_test_database_identity(
    test_async_url: str,
    alembic_sync_url: str,
    *application_urls: str,
    require_connectable_host: bool = True,
    environment: Optional[str] = None,
) -> Tuple[str, str]:
    """
    Validate TEST_DATABASE_URL + Alembic target parity, open a synchronous DB connection,
    query `SELECT current_database(), current_user`, and verify the live PostgreSQL
    database and role match the isolated test target (never dev DB) before migrations.
    """
    validated_async = require_test_database_url(
        test_async_url,
        *application_urls,
        require_connectable_host=require_connectable_host,
        environment=environment,
    )
    expected_sync = validated_async.replace("postgresql+asyncpg://", "postgresql+psycopg2://", 1)
    if not alembic_sync_url or alembic_sync_url != expected_sync:
        raise ValueError(
            "ALEMBIC_DATABASE_URL must match validated TEST_DATABASE_URL synchronously."
        )

    parsed_test = urlparse(validated_async)
    expected_db = unquote(parsed_test.path).lstrip("/")
    expected_user = unquote(parsed_test.username or "")

    from sqlalchemy import create_engine, text

    privilege_query = text(
        """
        SELECT
            current_database(),
            current_user,
            r.rolsuper,
            r.rolcreatedb,
            r.rolcreaterole,
            r.rolbypassrls,
            r.rolreplication,
            COALESCE(
                (
                    SELECT bool_or(
                        pg_has_role(current_user, m.oid, 'MEMBER')
                        AND (
                            m.rolsuper
                            OR m.rolcreatedb
                            OR m.rolcreaterole
                            OR m.rolbypassrls
                            OR m.rolreplication
                            OR m.rolname IN (
                                'pg_execute_server_program',
                                'pg_read_server_files',
                                'pg_write_server_files',
                                'pg_signal_backend',
                                'pg_read_all_data',
                                'pg_write_all_data'
                            )
                        )
                    )
                    FROM pg_catalog.pg_roles AS m
                    WHERE m.oid <> r.oid
                ),
                false
            ) AS has_elevated_membership
        FROM pg_catalog.pg_roles AS r
        WHERE r.rolname = current_user
        """
    )

    probe_engine = create_engine(alembic_sync_url, pool_pre_ping=True)
    try:
        with probe_engine.connect() as conn:
            row = conn.execute(privilege_query).fetchone()
            if not row or len(row) < 8:
                raise RuntimeError(
                    "SAFETY ABORT: Failed to retrieve live PostgreSQL database identity and role privileges."
                )
            live_db, live_user = str(row[0]), str(row[1])
            priv_flags = {
                "rolsuper": row[2],
                "rolcreatedb": row[3],
                "rolcreaterole": row[4],
                "rolbypassrls": row[5],
                "rolreplication": row[6],
                "elevated_role_membership": row[7],
            }
    except Exception as exc:
        if isinstance(exc, (ValueError, RuntimeError)):
            raise
        raise RuntimeError(f"Live PostgreSQL target verification failed: {exc}") from exc
    finally:
        probe_engine.dispose()

    if any(type(val) is not bool for val in priv_flags.values()):
        raise RuntimeError(
            f"SAFETY ABORT: Could not verify PostgreSQL role privilege attributes for '{live_user}'."
        )

    denied_privs = [name for name, enabled in priv_flags.items() if enabled is True]
    if denied_privs:
        raise RuntimeError(
            f"SAFETY ABORT: PostgreSQL role '{live_user}' holds prohibited elevated privileges "
            f"({', '.join(denied_privs)}); use a dedicated unprivileged test role."
        )

    if (
        live_db != expected_db
        or live_user != expected_user
        or not live_db.endswith("_test")
        or live_db in PROHIBITED_TEST_DB_NAMES
        or live_user.lower() in PROHIBITED_TEST_DB_ROLES
    ):
        raise RuntimeError(
            f"SAFETY ABORT: Connected PostgreSQL target ({live_db} as {live_user}) "
            f"does not match validated isolated test target ({expected_db} as {expected_user})."
        )

    for app_url in application_urls:
        if not app_url or not str(app_url).strip():
            continue
        parsed_app = urlparse(app_url)
        same_server = (
            _canonical_db_host(parsed_test.hostname),
            parsed_test.port or 5432,
        ) == (_canonical_db_host(parsed_app.hostname), parsed_app.port or 5432)
        app_db = unquote(parsed_app.path).lstrip("/")
        if same_server and app_db and live_db == app_db:
            raise RuntimeError(
                f"SAFETY ABORT: Connected database '{live_db}' matches application target database."
            )

    return live_db, live_user


class Settings(BaseSettings):
    """
    Central configuration object for RepoMind.
    Fields map 1-to-1 with environment variables in .env.example
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",  # Silently ignore unknown env vars
    )

    # ---- Application ----
    app_name: str = "RepoMind"
    app_version: str = "0.1.0"
    environment: str = "development"
    debug: bool = True

    # ---- Server ----
    # Default strictly to localhost so unauthenticated pre-Phase-9 APIs are never exposed on LAN
    backend_host: str = "127.0.0.1"
    backend_port: int = 8000
    frontend_url: str = "http://localhost:5173"

    # ---- Security ----
    secret_key: str
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 30
    refresh_token_expire_days: int = 7
    github_token_encryption_key: str

    # ---- Database ----
    database_url: str           # Async URL (asyncpg)
    database_url_sync: str      # Sync URL (psycopg2, Alembic only)
    test_database_url: str = "" # Dedicated test database URL (never dev DB)

    # ---- Ollama / LLM ----
    ollama_base_url: str = "http://localhost:11434"
    ollama_model: str = "qwen2.5:3b"
    ollama_timeout: int = 120   # Seconds — CPU inference can be slow
    ollama_num_ctx: int = 4096  # Context window tokens bounded for 16 GB RAM CPU systems
    ollama_max_concurrent_inferences: int = 1  # App-wide CPU inference semaphore limit

    # ---- Embeddings ----
    embedding_model: str = "BAAI/bge-small-en-v1.5"
    embedding_device: str = "cpu"
    embedding_normalize: bool = True
    embedding_batch_size: int = 32
    embedding_max_text_chars: int = 4000
    embedding_cache_dir: str = "./models_cache"

    # ---- ChromaDB ----
    chroma_persist_dir: str = "./chroma_db"
    chroma_collection_prefix: str = "repomind_repo_"
    chroma_anonymized_telemetry: bool = False

    # ---- RAG ----
    rag_top_k: int = 5
    chunk_size: int = 512
    chunk_overlap: int = 50
    rag_max_context_chars: int = 8000
    rag_max_history_messages: int = 6
    rag_temperature: float = 0.1
    rag_min_similarity_score: float = 0.0

    # ---- Phase 6: AI Agents (LangGraph) ----
    agent_max_steps: int = 6
    agent_max_tool_calls: int = 4
    agent_max_tool_output_chars: int = 4000
    agent_num_predict: int = 768
    agent_timeout_seconds: int = 240
    agent_enable_multi_agent: bool = True
    agent_max_specialists_per_run: int = 2
    agent_temperature: float = 0.1
    agent_max_concurrent_runs: int = 8

    # ---- Phase 7: Multi-Repository Comparison ----
    comparison_timeout_seconds: int = 240
    comparison_top_k_per_repo: int = 6
    comparison_num_predict: int = 1024

    # ---- Repository Ingestion Limits ----
    max_file_size_kb: int = 500
    max_repo_files: int = 5000
    github_api_timeout: int = 30
    github_max_retries: int = 3
    github_retry_min_wait: float = 1.0
    github_retry_max_wait: float = 10.0
    github_max_tree_requests: int = 100
    ingestion_batch_size: int = 100

    # ---- GitHub OAuth (optional) ----
    github_client_id: str = ""
    github_client_secret: str = ""
    github_redirect_uri: str = "http://localhost:8000/api/v1/auth/github/callback"

    # ---- CORS ----
    cors_origins: str = "http://localhost:5173"

    # ---- Phase 11: Rate Limiting, Health & OpenAPI Exposure ----
    rate_limit_enabled: bool = True
    rate_limit_trust_proxy_headers: bool = False
    rate_limit_trusted_proxies: str = "127.0.0.1,::1"
    rate_limit_auth_register: str = "10/minute"
    rate_limit_auth_login: str = "10/minute"
    rate_limit_auth_login_account: str = "20/5 minutes"
    rate_limit_auth_malformed_login: str = "5/minute"
    login_body_read_timeout_seconds: float = 10.0
    rate_limit_auth_refresh: str = "30/minute"
    rate_limit_authenticated_write: str = "30/minute"
    rate_limit_authenticated_read: str = "120/minute"
    rate_limit_public_health: str = "60/minute"
    rate_limit_preauth_ip: str = "240/minute"

    expose_api_docs: bool | None = None
    expose_detailed_health: bool = False

    # ---- Logging ----
    log_level: str = "INFO"

    @field_validator("environment")
    @classmethod
    def validate_environment(cls, v: str) -> str:
        allowed = {"development", "production", "testing"}
        if v not in allowed:
            raise ValueError(f"environment must be one of {allowed}")
        return v

    @field_validator("embedding_batch_size")
    @classmethod
    def validate_embedding_batch_size(cls, v: int) -> int:
        if v < 1 or v > 256:
            raise ValueError("EMBEDDING_BATCH_SIZE must be between 1 and 256")
        return v

    @field_validator("embedding_max_text_chars")
    @classmethod
    def validate_embedding_max_text_chars(cls, v: int) -> int:
        if v < 256 or v > 32000:
            raise ValueError("EMBEDDING_MAX_TEXT_CHARS must be between 256 and 32000")
        return v

    @field_validator("embedding_device")
    @classmethod
    def validate_embedding_device(cls, v: str) -> str:
        norm = (v or "").strip().lower()
        allowed = {"cpu", "cuda", "mps", "auto"}
        if norm not in allowed:
            raise ValueError(f"EMBEDDING_DEVICE must be one of {allowed}")
        return norm

    @field_validator("embedding_model")
    @classmethod
    def validate_embedding_model(cls, v: str) -> str:
        cleaned = (v or "").strip()
        if not cleaned or "\x00" in cleaned or "\n" in cleaned or "\r" in cleaned or ".." in cleaned:
            raise ValueError("EMBEDDING_MODEL must be a valid non-empty model identifier.")
        return cleaned

    @field_validator("chroma_collection_prefix")
    @classmethod
    def validate_chroma_collection_prefix(cls, v: str) -> str:
        cleaned = (v or "").strip()
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{1,39}", cleaned):
            raise ValueError(
                "CHROMA_COLLECTION_PREFIX must be 2-40 characters matching ^[a-zA-Z0-9][a-zA-Z0-9_-]{1,39}$"
            )
        return cleaned

    @field_validator("embedding_cache_dir", "chroma_persist_dir")
    @classmethod
    def validate_local_dirs(cls, v: str) -> str:
        cleaned = (v or "").strip()
        if not cleaned or "\x00" in cleaned:
            raise ValueError("Directory path setting must be a non-empty valid string.")
        return cleaned

    @field_validator("ollama_base_url")
    @classmethod
    def validate_ollama_base_url(cls, v: str) -> str:
        cleaned = (v or "").strip().rstrip("/")
        parsed = urlparse(cleaned)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("OLLAMA_BASE_URL must be a valid http:// or https:// URL.")
        return cleaned

    @field_validator("ollama_model")
    @classmethod
    def validate_ollama_model(cls, v: str) -> str:
        cleaned = (v or "").strip()
        if not cleaned or "\x00" in cleaned or "\n" in cleaned or "\r" in cleaned:
            raise ValueError("OLLAMA_MODEL must be a valid non-empty model identifier.")
        return cleaned

    @field_validator("ollama_timeout")
    @classmethod
    def validate_ollama_timeout(cls, v: int) -> int:
        if v < 5 or v > 600:
            raise ValueError("OLLAMA_TIMEOUT must be between 5 and 600 seconds.")
        return v

    @field_validator("ollama_num_ctx")
    @classmethod
    def validate_ollama_num_ctx(cls, v: int) -> int:
        if v < 512 or v > 32768:
            raise ValueError("OLLAMA_NUM_CTX must be between 512 and 32768 tokens.")
        return v

    @field_validator("ollama_max_concurrent_inferences")
    @classmethod
    def validate_ollama_max_concurrent_inferences(cls, v: int) -> int:
        if v < 1 or v > 16:
            raise ValueError("OLLAMA_MAX_CONCURRENT_INFERENCES must be between 1 and 16.")
        return v

    @field_validator("rag_top_k")
    @classmethod
    def validate_rag_top_k(cls, v: int) -> int:
        if v < 1 or v > 20:
            raise ValueError("RAG_TOP_K must be between 1 and 20.")
        return v

    @field_validator("rag_max_context_chars")
    @classmethod
    def validate_rag_max_context_chars(cls, v: int) -> int:
        if v < 1000 or v > 64000:
            raise ValueError("RAG_MAX_CONTEXT_CHARS must be between 1000 and 64000 characters.")
        return v

    @field_validator("rag_max_history_messages")
    @classmethod
    def validate_rag_max_history_messages(cls, v: int) -> int:
        if v < 0 or v > 20:
            raise ValueError("RAG_MAX_HISTORY_MESSAGES must be between 0 and 20.")
        return v

    @field_validator("rag_temperature")
    @classmethod
    def validate_rag_temperature(cls, v: float) -> float:
        if v < 0.0 or v > 1.0:
            raise ValueError("RAG_TEMPERATURE must be between 0.0 and 1.0.")
        return v

    @field_validator("rag_min_similarity_score")
    @classmethod
    def validate_rag_min_similarity_score(cls, v: float) -> float:
        if v < -1.0 or v > 1.0:
            raise ValueError("RAG_MIN_SIMILARITY_SCORE must be between -1.0 and 1.0.")
        return v

    @field_validator("agent_max_steps")
    @classmethod
    def validate_agent_max_steps(cls, v: int) -> int:
        if v < 1 or v > 20:
            raise ValueError("AGENT_MAX_STEPS must be between 1 and 20.")
        return v

    @field_validator("agent_max_tool_calls")
    @classmethod
    def validate_agent_max_tool_calls(cls, v: int) -> int:
        if v < 1 or v > 12:
            raise ValueError("AGENT_MAX_TOOL_CALLS must be between 1 and 12.")
        return v

    @field_validator("agent_max_tool_output_chars")
    @classmethod
    def validate_agent_max_tool_output_chars(cls, v: int) -> int:
        if v < 500 or v > 24000:
            raise ValueError("AGENT_MAX_TOOL_OUTPUT_CHARS must be between 500 and 24000.")
        return v

    @field_validator("agent_num_predict")
    @classmethod
    def validate_agent_num_predict(cls, v: int) -> int:
        if v < 128 or v > 4096:
            raise ValueError("AGENT_NUM_PREDICT must be between 128 and 4096.")
        return v

    @field_validator("agent_timeout_seconds")
    @classmethod
    def validate_agent_timeout_seconds(cls, v: int) -> int:
        if v < 10 or v > 600:
            raise ValueError("AGENT_TIMEOUT_SECONDS must be between 10 and 600.")
        return v

    @field_validator("agent_max_specialists_per_run")
    @classmethod
    def validate_agent_max_specialists_per_run(cls, v: int) -> int:
        if v < 1 or v > 5:
            raise ValueError("AGENT_MAX_SPECIALISTS_PER_RUN must be between 1 and 5.")
        return v

    @field_validator("agent_temperature")
    @classmethod
    def validate_agent_temperature(cls, v: float) -> float:
        if v < 0.0 or v > 1.0:
            raise ValueError("AGENT_TEMPERATURE must be between 0.0 and 1.0.")
        return v

    @field_validator("agent_max_concurrent_runs")
    @classmethod
    def validate_agent_max_concurrent_runs(cls, v: int) -> int:
        if v < 1 or v > 64:
            raise ValueError("AGENT_MAX_CONCURRENT_RUNS must be between 1 and 64.")
        return v

    @field_validator("comparison_timeout_seconds")
    @classmethod
    def validate_comparison_timeout_seconds(cls, v: int) -> int:
        if v < 10 or v > 600:
            raise ValueError("COMPARISON_TIMEOUT_SECONDS must be between 10 and 600.")
        return v

    @field_validator("comparison_top_k_per_repo")
    @classmethod
    def validate_comparison_top_k_per_repo(cls, v: int) -> int:
        if v < 1 or v > 15:
            raise ValueError("COMPARISON_TOP_K_PER_REPO must be between 1 and 15.")
        return v

    @field_validator("comparison_num_predict")
    @classmethod
    def validate_comparison_num_predict(cls, v: int) -> int:
        if v < 128 or v > 4096:
            raise ValueError("COMPARISON_NUM_PREDICT must be between 128 and 4096.")
        return v

    @field_validator("jwt_algorithm")
    @classmethod
    def validate_jwt_algorithm(cls, v: str) -> str:
        alg = (v or "").strip().upper()
        if alg not in {"HS256", "HS384", "HS512"}:
            raise ValueError("JWT_ALGORITHM must be one of HS256, HS384, HS512.")
        return alg

    @field_validator("access_token_expire_minutes")
    @classmethod
    def validate_access_token_expire_minutes(cls, v: int) -> int:
        if v < 1 or v > 1440:
            raise ValueError("ACCESS_TOKEN_EXPIRE_MINUTES must be between 1 and 1440.")
        return v

    @field_validator("refresh_token_expire_days")
    @classmethod
    def validate_refresh_token_expire_days(cls, v: int) -> int:
        if v < 1 or v > 90:
            raise ValueError("REFRESH_TOKEN_EXPIRE_DAYS must be between 1 and 90.")
        return v

    @field_validator(
        "rate_limit_auth_register",
        "rate_limit_auth_login",
        "rate_limit_auth_login_account",
        "rate_limit_auth_malformed_login",
        "rate_limit_auth_refresh",
        "rate_limit_authenticated_write",
        "rate_limit_authenticated_read",
        "rate_limit_public_health",
        "rate_limit_preauth_ip",
    )
    @classmethod
    def validate_rate_limit_rule(cls, v: str) -> str:
        from limits import parse

        cleaned = (v or "").strip()
        try:
            item = parse(cleaned)
        except Exception as exc:
            raise ValueError(
                f"Invalid rate-limit specification '{v}'. Expected formats like '10/minute' or '20/5 minutes'."
            ) from exc
        if item.amount < 1:
            raise ValueError("Rate limit amount must be >= 1.")
        return cleaned

    @field_validator("login_body_read_timeout_seconds")
    @classmethod
    def validate_login_body_read_timeout_seconds(cls, v: float) -> float:
        if math.isnan(v) or math.isinf(v) or v <= 0.0 or v > 120.0:
            raise ValueError(
                "LOGIN_BODY_READ_TIMEOUT_SECONDS must be a finite number > 0 and <= 120."
            )
        return float(v)

    @field_validator("rate_limit_trusted_proxies")
    @classmethod
    def validate_trusted_proxies(cls, v: str) -> str:
        import ipaddress

        entries = [part.strip() for part in (v or "").split(",") if part.strip()]
        for entry in entries:
            try:
                ipaddress.ip_network(entry, strict=False)
            except ValueError as exc:
                raise ValueError(f"Invalid RATE_LIMIT_TRUSTED_PROXIES entry: '{entry}'") from exc
        return ",".join(entries)

    @model_validator(mode="after")
    def validate_security_settings(self) -> "Settings":
        """Enforce strong cryptographic keys in production and valid Fernet key format."""
        try:
            Fernet(self.github_token_encryption_key.encode("utf-8"))
        except Exception as exc:
            raise ValueError(
                "GITHUB_TOKEN_ENCRYPTION_KEY must be a valid 32-byte url-safe base64 Fernet key."
            ) from exc

        if self.environment == "production":
            if "CHANGE_ME" in self.secret_key or len(self.secret_key) < 32:
                raise ValueError(
                    "Production requires a cryptographically strong SECRET_KEY (>= 32 chars, no placeholders)."
                )
            # Check both drivers without storing the legacy development password.
            for url in (self.database_url, self.database_url_sync):
                password = unquote(urlparse(url).password or "")
                if re.search(
                    r"change[-_]?me|(?:^|[-_])dev(?:elopment)?[-_]pass(?:word)?(?:$|[-_])",
                    password,
                    re.IGNORECASE,
                ):
                    raise ValueError(
                        "Production cannot use default development database credentials."
                    )
        return self

    @property
    def has_weak_development_secret(self) -> bool:
        """Detect weak or placeholder SECRET_KEY for startup security warning."""
        lower = self.secret_key.lower()
        return "change_me" in lower or "dev" in lower or len(self.secret_key) < 32

    @property
    def cors_origins_list(self) -> List[str]:
        """Parse comma-separated CORS origins into a list."""
        return [origin.strip() for origin in self.cors_origins.split(",")]

    @property
    def is_production(self) -> bool:
        return self.environment == "production"

    @property
    def is_development(self) -> bool:
        return self.environment == "development"

    @property
    def should_expose_api_docs(self) -> bool:
        """Expose Swagger/ReDoc/OpenAPI automatically in dev/test; disabled in production unless opted in."""
        if self.expose_api_docs is not None:
            return bool(self.expose_api_docs)
        return not self.is_production


@lru_cache()
def get_settings() -> Settings:
    """
    Return a cached Settings instance.
    The @lru_cache ensures we read the .env file only once.
    Use: from app.core.config import settings
    """
    return Settings()


# Module-level singleton — import this everywhere
settings = get_settings()
