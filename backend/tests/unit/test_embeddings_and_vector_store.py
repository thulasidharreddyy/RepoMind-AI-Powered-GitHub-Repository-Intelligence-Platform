"""
RepoMind Unit Tests – Phase 4 Embedding Service, Code Formatter & ChromaVectorStore
====================================================================================
Executes strictly offline with zero PostgreSQL or remote network calls using deterministic
lightweight in-process embedding fakes and isolated temporary ChromaDB storage.
"""

from types import SimpleNamespace
import asyncio
import uuid
import numpy as np
import pytest
from pydantic import ValidationError

from app.services.concurrency import (
    RepositoryBusyError,
    acquire_repository_lock,
    get_repository_lock,
)

from app.core.config import Settings
from app.embeddings.code_unit_formatter import (
    build_code_unit_metadata,
    format_code_unit_for_embedding,
    is_code_unit_eligible,
    stable_vector_id,
)
from app.embeddings.embedding_service import (
    EmbeddingInputError,
    EmbeddingModelError,
    EmbeddingService,
)
from app.vector_store.chroma_store import (
    ChromaVectorStore,
    VectorStoreConfigError,
    VectorStoreError,
    build_collection_name,
)

pytestmark = pytest.mark.unit


class _FakeEncoderModel:
    """Deterministic lightweight vector model stub returning fixed-dimension normalized vectors."""

    def __init__(self, dim: int = 16, fail_on_batch: bool = False, bad_dim: bool = False, emit_nan: bool = False):
        self.dim = dim
        self.fail_on_batch = fail_on_batch
        self.bad_dim = bad_dim
        self.emit_nan = emit_nan
        self.encode_calls = []

    def get_sentence_embedding_dimension(self) -> int:
        return self.dim

    def encode(
        self,
        texts,
        batch_size=32,
        normalize_embeddings=True,
        show_progress_bar=False,
        convert_to_numpy=True,
    ):
        self.encode_calls.append(list(texts))
        if self.fail_on_batch:
            raise RuntimeError("Simulated inference OOM")

        rows = []
        for idx, txt in enumerate(texts):
            d = self.dim + 1 if (self.bad_dim and idx == len(texts) - 1 and len(texts) > 1) else self.dim
            vec = np.zeros(d, dtype=np.float32)
            # Hash text characters deterministically across dimensions
            for ch_i, ch in enumerate(txt.encode("utf-8")):
                vec[(ch + ch_i) % d] += 1.0
            norm = np.linalg.norm(vec)
            if norm > 0 and normalize_embeddings:
                vec = vec / norm
            if self.emit_nan:
                vec[0] = np.nan
            rows.append(vec)
        return np.array(rows, dtype=np.float32)


# ---------------------------------------------------------------------------
# 1. Embedding Service Tests
# ---------------------------------------------------------------------------

def test_embedding_service_lazy_singleton_load_and_dimension(tmp_path):
    """Verify model loads at most once lazily, exposes consistent dimension, and unloads cleanly."""
    loader_calls = []

    def fake_loader(model_name, cache_dir, device):
        loader_calls.append((model_name, cache_dir, device))
        return _FakeEncoderModel(dim=24)

    svc = EmbeddingService(
        model_name="BAAI/bge-small-en-v1.5",
        cache_dir=str(tmp_path / "models"),
        device="cpu",
        batch_size=4,
        model_loader=fake_loader,
    )

    assert svc.is_loaded is False
    assert svc.embedding_dimension is None

    v1 = svc.embed_texts(["def a(): return 1", "def b(): return 2"])
    v2 = svc.embed_query("how does a work")

    assert svc.is_loaded is True
    assert len(loader_calls) == 1  # Never reloaded across requests
    assert loader_calls[0][2] == "cpu"
    assert svc.embedding_dimension == 24
    assert len(v1) == 2 and all(len(v) == 24 for v in v1)
    assert len(v2) == 24

    svc.unload()
    assert svc.is_loaded is False


def test_embedding_service_batch_processing_and_normalization(tmp_path):
    """Verify large inputs execute in bounded batches with deterministic L2-normalized output."""
    fake = _FakeEncoderModel(dim=12)
    svc = EmbeddingService(
        model_name="BAAI/bge-small-en-v1.5",
        cache_dir=str(tmp_path),
        device="cpu",
        batch_size=5,
        normalize=True,
        model_loader=lambda *_: fake,
    )

    texts = [f"def func_{i}(x): return x + {i}" for i in range(13)]
    vectors = svc.embed_texts(texts)

    # 13 texts with batch_size=5 -> 3 encode calls (5, 5, 3)
    assert [len(c) for c in fake.encode_calls] == [5, 5, 3]
    assert len(vectors) == 13
    for vec in vectors:
        assert len(vec) == 12
        norm = sum(x * x for x in vec) ** 0.5
        assert abs(norm - 1.0) < 1e-4


def test_embedding_service_empty_and_invalid_inputs(tmp_path):
    """Verify empty batch returns [] safely while invalid/blank inputs fail clearly."""
    loader_calls = 0

    def fake_loader(*_):
        nonlocal loader_calls
        loader_calls += 1
        return _FakeEncoderModel(dim=8)

    svc = EmbeddingService(cache_dir=str(tmp_path), model_loader=fake_loader)

    assert svc.embed_texts([]) == []
    assert loader_calls == 0  # Empty input avoids wasted model load

    for bad_input in ("bare string", ["", "valid"], ["   \n\t  "], [None], [123]):
        with pytest.raises(EmbeddingInputError):
            svc.embed_texts(bad_input)  # type: ignore[arg-type]

    for bad_query in ("", "   ", None, 42):
        with pytest.raises(EmbeddingInputError):
            svc.embed_query(bad_query)  # type: ignore[arg-type]


def test_embedding_service_error_handling(tmp_path):
    """Verify loader crashes, runtime errors, NaNs, and inconsistent dims raise EmbeddingModelError."""
    bad_load_svc = EmbeddingService(
        cache_dir=str(tmp_path),
        model_loader=lambda *_: (_ for _ in ()).throw(OSError("Disk missing")),
    )
    with pytest.raises(EmbeddingModelError, match="Failed to initialize"):
        bad_load_svc.embed_texts(["def ok(): pass"])

    fail_runtime_svc = EmbeddingService(
        cache_dir=str(tmp_path),
        model_loader=lambda *_: _FakeEncoderModel(fail_on_batch=True),
    )
    with pytest.raises(EmbeddingModelError, match="Embedding generation failed"):
        fail_runtime_svc.embed_texts(["def ok(): pass"])

    nan_svc = EmbeddingService(
        cache_dir=str(tmp_path),
        model_loader=lambda *_: _FakeEncoderModel(emit_nan=True),
    )
    with pytest.raises(EmbeddingModelError, match="Non-finite vector"):
        nan_svc.embed_texts(["def ok(): pass"])

    bad_dim_model = _FakeEncoderModel(dim=8, bad_dim=True)
    # Override get_sentence_embedding_dimension -> None so mismatch is caught cleanly inside encode output check
    bad_dim_model.get_sentence_embedding_dimension = lambda: None  # type: ignore[method-assign]
    bad_dim_svc = EmbeddingService(cache_dir=str(tmp_path), model_loader=lambda *_: bad_dim_model)
    with pytest.raises(EmbeddingModelError):
        bad_dim_svc.embed_texts(["one", "two"])


# ---------------------------------------------------------------------------
# 2. Formatting, Eligibility & Configuration Tests
# ---------------------------------------------------------------------------

def test_code_unit_formatter_eligibility_and_metadata():
    """Verify unit eligibility rules, bounded text formatting, and flat non-sensitive Chroma metadata."""
    assert is_code_unit_eligible("function", "def f(): pass") == (True, None)
    assert is_code_unit_eligible("function", "   \n") == (False, "empty_source_text")
    assert is_code_unit_eligible("function", "def f(): pass", file_is_ignored=True) == (False, "ignored_file")
    assert is_code_unit_eligible("function", "def f(): pass", file_is_binary=True) == (False, "binary_file")
    assert is_code_unit_eligible("unknown_type", "x = 1")[0] is False

    unit = SimpleNamespace(
        id=uuid.uuid4(),
        repository_id=uuid.uuid4(),
        file_id=uuid.uuid4(),
        file_path="app/auth/service.py",
        language="python",
        unit_type="method",
        name="verify_password",
        qualified_name="AuthService.verify_password",
        start_line=14,
        end_line=28,
        source_text="def verify_password(self, raw, hashed):\n" + ("    x = 1\n" * 300),
        docstring="Verify plaintext candidate against bcrypt hash.",
        file_hash="a" * 64,
    )

    formatted = format_code_unit_for_embedding(
        file_path=unit.file_path,
        language=unit.language,
        unit_type=unit.unit_type,
        start_line=unit.start_line,
        end_line=unit.end_line,
        source_text=unit.source_text,
        name=unit.name,
        qualified_name=unit.qualified_name,
        docstring=unit.docstring,
        max_chars=512,
    )
    assert len(formatted) <= 512
    assert "# File: app/auth/service.py (L14-L28)" in formatted
    assert "AuthService.verify_password" in formatted
    assert "... [truncated]" in formatted

    meta = build_code_unit_metadata(unit, embedding_model="BAAI/bge-small-en-v1.5")
    assert meta["repository_id"] == str(unit.repository_id)
    assert meta["code_unit_id"] == str(unit.id)
    assert meta["start_line"] == 14 and meta["end_line"] == 28
    assert meta["content_hash"] == "a" * 64
    assert all(isinstance(v, (str, int, float, bool)) for v in meta.values())
    assert stable_vector_id(str(unit.id)) == str(unit.id)


def test_config_phase4_validators():
    """Verify invalid batch sizes, devices, models, or unsafe collection prefixes are rejected."""
    from cryptography.fernet import Fernet

    base_kwargs = {
        "secret_key": "a" * 64,
        "github_token_encryption_key": Fernet.generate_key().decode(),
        "database_url": "postgresql+asyncpg://u:p@localhost:5432/db",
        "database_url_sync": "postgresql+psycopg2://u:p@localhost:5432/db",
    }

    with pytest.raises(ValidationError):
        Settings(**base_kwargs, embedding_batch_size=0)
    with pytest.raises(ValidationError):
        Settings(**base_kwargs, embedding_batch_size=1000)
    with pytest.raises(ValidationError):
        Settings(**base_kwargs, embedding_device="tpu_unknown")
    with pytest.raises(ValidationError):
        Settings(**base_kwargs, chroma_collection_prefix="../escape")
    with pytest.raises(ValidationError):
        Settings(**base_kwargs, embedding_model="../local/secret")


# ---------------------------------------------------------------------------
# 3. ChromaVectorStore Persistence, CRUD & Security Tests
# ---------------------------------------------------------------------------

def test_chroma_collection_name_security_and_validation(tmp_path):
    """Collection naming rejects malformed UUIDs and unsafe user-supplied prefixes."""
    rid = uuid.uuid4()
    cname = build_collection_name(rid, prefix="repomind_repo_")
    assert cname == f"repomind_repo_{rid.hex}"
    assert len(cname) <= 63

    with pytest.raises(VectorStoreConfigError):
        build_collection_name("not-a-uuid")  # type: ignore[arg-type]

    for bad_prefix in ("../bad", "bad space_", "_starts_underscore", "x" * 35):
        with pytest.raises(VectorStoreConfigError):
            build_collection_name(rid, prefix=bad_prefix)

    with pytest.raises(VectorStoreConfigError):
        ChromaVectorStore(persist_dir=str(tmp_path), collection_prefix="../evil")


def test_chroma_persistent_storage_crud_dedup_and_reload(tmp_path):
    """
    Verify ChromaVectorStore persists vectors across client restarts, prevents duplicates
    on repeated upserts, supports ID retrieval & batch deletion, and deletes collections cleanly.
    """
    repo_id = uuid.uuid4()
    uid_1 = str(uuid.uuid4())
    uid_2 = str(uuid.uuid4())

    store1 = ChromaVectorStore(persist_dir=str(tmp_path / "chroma_store"), anonymized_telemetry=False)
    try:
        assert store1.collection_exists(repo_id) is False
        assert store1.count_vectors(repo_id) == 0

        embs = [[1.0, 0.0, 0.0, 0.0], [0.0, 1.0, 0.0, 0.0]]
        metas = [
            {"repository_id": str(repo_id), "code_unit_id": uid_1, "content_hash": "h1", "embedding_model": "m1"},
            {"repository_id": str(repo_id), "code_unit_id": uid_2, "content_hash": "h2", "embedding_model": "m1"},
        ]
        docs = ["def first(): pass", "def second(): pass"]

        store1.upsert_vectors(repo_id, [uid_1, uid_2], embs, docs, metas, embedding_model="m1")
        assert store1.count_vectors(repo_id) == 2

        # Repeated upsert of uid_1 updates metadata cleanly without creating duplicates
        updated_meta = dict(metas[0], content_hash="h1_v2")
        store1.upsert_vectors(
            repo_id,
            [uid_1],
            [[0.0, 0.0, 1.0, 0.0]],
            ["def first_v2(): pass"],
            [updated_meta],
            embedding_model="m1",
        )
        assert store1.count_vectors(repo_id) == 2
    finally:
        store1.close()

    # Re-open fresh client pointing to same persistent directory on disk
    store2 = ChromaVectorStore(persist_dir=str(tmp_path / "chroma_store"), anonymized_telemetry=False)
    try:
        assert store2.collection_exists(repo_id) is True
        assert store2.count_vectors(repo_id) == 2

        fetched = store2.get_vectors_by_ids(repo_id, [uid_1, uid_2])
        assert fetched[uid_1]["document"] == "def first_v2(): pass"
        assert fetched[uid_1]["metadata"]["content_hash"] == "h1_v2"
        assert fetched[uid_2]["document"] == "def second(): pass"

        # Minimal similarity query verification
        hits = store2.query_similar(repo_id, [0.0, 1.0, 0.0, 0.0], top_k=2)
        assert hits[0]["id"] == uid_2

        # Delete uid_1
        deleted = store2.delete_vectors(repo_id, [uid_1])
        assert deleted == 1
        assert store2.count_vectors(repo_id) == 1

        # Delete whole repository collection cleanly + verify idempotent second call
        assert store2.delete_repository_collection(repo_id) is True
        assert store2.delete_repository_collection(repo_id) is False
        assert store2.count_vectors(repo_id) == 0
    finally:
        store2.close()


def test_chroma_model_switch_protection(tmp_path):
    """Verify switching embedding models prevents dimension crashes when reset_on_model_mismatch=True."""
    repo_id = uuid.uuid4()
    uid_1 = str(uuid.uuid4())
    store = ChromaVectorStore(persist_dir=str(tmp_path / "chroma_switch"), anonymized_telemetry=False)
    try:
        store.upsert_vectors(
            repo_id,
            [uid_1],
            [[0.1, 0.2, 0.3, 0.4]],
            ["doc1"],
            [{"repository_id": str(repo_id), "code_unit_id": uid_1, "content_hash": "h1", "embedding_model": "model_4d"}],
            embedding_model="model_4d",
        )

        with pytest.raises(VectorStoreError, match="cannot mix"):
            store.get_or_create_collection(repo_id, embedding_model="model_8d", reset_on_model_mismatch=False)

        # Explicitly reset collection on model change -> accepts 8-dim vector cleanly
        store.get_or_create_collection(repo_id, embedding_model="model_8d", reset_on_model_mismatch=True)
        store.upsert_vectors(
            repo_id,
            [uid_1],
            [[0.1] * 8],
            ["doc1"],
            [{"repository_id": str(repo_id), "code_unit_id": uid_1, "content_hash": "h1", "embedding_model": "model_8d"}],
            embedding_model="model_8d",
        )
        assert store.count_vectors(repo_id) == 1
    finally:
        store.close()


# ---------------------------------------------------------------------------
# 4. Atomic Repository Lock Lifecycle Tests
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_acquire_repository_lock_atomic_conflict_exception_and_cancellation():
    """
    Verify acquire_repository_lock():
      - Rejects overlapping acquisition atomically without waiting.
      - Releases reliably on injected exceptions and asyncio.CancelledError.
      - Does not block unrelated repository UUIDs.
    """
    repo_a = uuid.uuid4()
    repo_b = uuid.uuid4()
    entered = asyncio.Event()
    proceed = asyncio.Event()

    async def holder():
        async with acquire_repository_lock(repo_a):
            entered.set()
            await proceed.wait()

    task = asyncio.create_task(holder())
    await entered.wait()
    assert get_repository_lock(repo_a).locked() is True

    # Overlapping acquisition on same repo fails immediately
    with pytest.raises(RepositoryBusyError):
        async with acquire_repository_lock(repo_a):
            pass

    # Different repo UUID remains independently acquirable
    async with acquire_repository_lock(repo_b):
        assert get_repository_lock(repo_b).locked() is True
    assert get_repository_lock(repo_b).locked() is False

    # Cancellation cleanly releases lock via finally
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert get_repository_lock(repo_a).locked() is False

    # Exception cleanly releases lock
    with pytest.raises(RuntimeError, match="boom"):
        async with acquire_repository_lock(repo_a):
            raise RuntimeError("boom")
    assert get_repository_lock(repo_a).locked() is False

    # Lock remains cleanly reusable afterwards
    async with acquire_repository_lock(repo_a):
        assert get_repository_lock(repo_a).locked() is True
    assert get_repository_lock(repo_a).locked() is False
