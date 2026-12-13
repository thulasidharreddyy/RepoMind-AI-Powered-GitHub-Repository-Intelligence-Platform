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

import re
from functools import lru_cache
from typing import List
from urllib.parse import unquote, urlparse
from cryptography.fernet import Fernet
from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def require_test_database_url(test_url: str, *application_urls: str) -> str:
    """Validate the explicit test target before pytest or benchmarks can connect."""
    test = urlparse(test_url)
    if (
        test.scheme != "postgresql+asyncpg"
        or not test.username
        or not unquote(test.path).endswith("_test")
        or "change_me" in unquote(test.password or "").lower()
    ):
        raise ValueError("Set TEST_DATABASE_URL to an asyncpg database ending in _test with a test-only role.")

    for url in application_urls:
        app = urlparse(url)
        same_server = (test.hostname, test.port or 5432) == (app.hostname, app.port or 5432)
        if same_server and (
            unquote(test.path) == unquote(app.path)
            or unquote(test.username) == unquote(app.username or "")
        ):
            raise ValueError("Use a separate test database and role.")
        if test.password and unquote(test.password) == unquote(app.password or ""):
            raise ValueError("Do not reuse the application database password in tests.")
    return test_url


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
