"""
RepoMind RAG – Tokenizer-Aligned & Conservative Prompt Token Estimator (Phase 5.1)
================================================================================
Provides conservative prompt token budgeting for Ollama models:
  1. Ollama `0.40.21` does not expose a native `/api/tokenize` endpoint (`404`).
     Therefore, local token counts cannot be assumed mathematically guaranteed across
     all arbitrary inputs or custom models and are explicitly tracked as ESTIMATES
     padded with a conservative safety margin inside `OLLAMA_NUM_CTX`.
  2. When a `qwen2.5*` model is configured, `ModelTokenCounter` loads the matching
     local HuggingFace `Qwen2Tokenizer` (`Qwen/Qwen2.5-3B` from `models_cache`),
     models Ollama's ChatML Go template framing (including Modelfile default system
     fallback and leading-newline BPE boundary merges), and marks
     `mode="qwen2_aligned_estimate"`.
  3. Whenever a local tokenizer is unavailable, unsupported, or fails, it falls back
     to `estimate_conservative_tokens()` (`mode="conservative_fallback_estimate"`),
     combining syntax-aware ASCII density with 1 token per non-ASCII UTF-8 byte.
"""

from dataclasses import dataclass
import math
import threading
from typing import Any, Dict, Optional, Sequence, Tuple

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage

from app.core.config import settings
from app.core.logging import get_logger

logger = get_logger(__name__)

# Matches Ollama `qwen2.5:3b` Modelfile default SYSTEM prompt when no SystemMessage is supplied
_OLLAMA_QWEN25_DEFAULT_SYSTEM = "You are Qwen, created by Alibaba Cloud. You are a helpful assistant."

# ChatML boundary constants (for isolated content estimates without rendering template tokens)
_CHATML_MSG_WRAPPER_TOKENS = 4  # <|im_start|> + role + <|im_end|> + \n (leading \n after role tokenized with content)
_CHATML_ASSISTANT_CUE_TOKENS = 3  # <|im_start|> + assistant + \n

# Conservative fallback overhead & safety buffers inside available context window
_FALLBACK_MSG_OVERHEAD_TOKENS = 6
_FALLBACK_ASSISTANT_CUE_TOKENS = 4
DEFAULT_ALIGNED_SAFETY_BUFFER_TOKENS = 32
DEFAULT_FALLBACK_SAFETY_BUFFER_TOKENS = 16

_TOKENIZER_LOCK = threading.Lock()
_TOKENIZER_CACHE: Dict[Tuple[str, str], Any] = {}


@dataclass(frozen=True, slots=True)
class TokenCountResult:
    """Estimated token count for an ordered message list."""

    token_count: int
    mode: str  # "qwen2_aligned_estimate" | "conservative_fallback_estimate"
    is_exact: bool  # Always False: local count is an estimate, verified empirically on parity suite
    uses_model_tokenizer: bool
    tokenizer_id: Optional[str]
    model_name: str
    safety_buffer_tokens: int


def resolve_hf_tokenizer_id(ollama_model_name: str) -> Optional[str]:
    """
    Map configured Ollama model identifiers to a verified local HuggingFace tokenizer ID.
    Returns None when no matching local tokenizer is available.
    """
    norm = (ollama_model_name or "").strip().lower()
    if norm.startswith(("qwen2.5:", "qwen2.5-", "qwen2:", "qwen2-")):
        return "Qwen/Qwen2.5-3B"
    return None


def estimate_conservative_tokens(text: str) -> int:
    """
    Conservative UTF-8 + syntax-aware ASCII fallback estimator that upper-bounds dense code
    punctuation/operators and multi-byte Unicode (CJK/emojis/RTL) without over-penalizing
    prose system instructions at tight context limits (`num_ctx=1024`).
    """
    if not text:
        return 0
    utf8_bytes = len(text.encode("utf-8", errors="replace"))
    ascii_chars = 0
    ascii_punct_or_newline = 0
    for ch in text:
        code = ord(ch)
        if code < 128:
            ascii_chars += 1
            if not (ch.isalnum() or ch == " "):
                ascii_punct_or_newline += 1
    ascii_regular = ascii_chars - ascii_punct_or_newline
    non_ascii_bytes = max(0, utf8_bytes - ascii_chars)

    ascii_tokens = (
        (math.ceil(ascii_regular / 3.2) if ascii_regular > 0 else 0)
        + (math.ceil(ascii_punct_or_newline * 0.65) if ascii_punct_or_newline > 0 else 0)
    )
    return max(1, ascii_tokens + non_ascii_bytes)


def _load_local_hf_tokenizer(hf_model_id: str, cache_dir: str) -> Any:
    """Thread-safe local-cache loader for verified HuggingFace tokenizers."""
    key = (hf_model_id, str(cache_dir))
    with _TOKENIZER_LOCK:
        cached = _TOKENIZER_CACHE.get(key)
        if cached is not None:
            return cached

        from transformers import AutoTokenizer

        tok = AutoTokenizer.from_pretrained(
            hf_model_id,
            cache_dir=cache_dir,
            local_files_only=True,
        )
        _TOKENIZER_CACHE[key] = tok
        return tok


def _message_role_label(msg: BaseMessage) -> str:
    if isinstance(msg, SystemMessage):
        return "system"
    if isinstance(msg, AIMessage):
        return "assistant"
    if isinstance(msg, HumanMessage):
        return "user"
    return (getattr(msg, "type", None) or "user").lower()


def _encode_plain_tokens(tok: Any, text: str) -> int:
    """Encode plain text without turning embedded special strings into special control tokens."""
    try:
        ids = tok.encode(text, add_special_tokens=False, split_special_tokens=True)
    except TypeError:
        ids = tok.encode(text, add_special_tokens=False)
    return len(ids)


class ModelTokenCounter:
    """
    Thread-safe prompt token estimator using cached HuggingFace `Qwen2Tokenizer` when
    compatible (replicating Ollama ChatML framing safely) or conservative UTF-8/ASCII fallback.
    """

    def __init__(
        self,
        *,
        model_name: Optional[str] = None,
        cache_dir: Optional[str] = None,
        tokenizer_override: Optional[Any] = None,
        force_fallback: bool = False,
    ) -> None:
        self.model_name = (model_name or settings.ollama_model).strip()
        self.cache_dir = str(cache_dir or settings.embedding_cache_dir)
        self._tokenizer_id = None if force_fallback else resolve_hf_tokenizer_id(self.model_name)
        self._tokenizer = tokenizer_override
        self._load_attempted = tokenizer_override is not None or force_fallback
        self._failed = bool(force_fallback)

    def _get_tokenizer(self) -> Optional[Any]:
        if self._failed or not self._tokenizer_id:
            return None
        if self._tokenizer is not None:
            return self._tokenizer
        if self._load_attempted:
            return None

        self._load_attempted = True
        try:
            self._tokenizer = _load_local_hf_tokenizer(self._tokenizer_id, self.cache_dir)
            return self._tokenizer
        except Exception as exc:
            logger.warning(
                "rag_tokenizer_fallback_activated",
                model=self.model_name,
                hf_tokenizer=self._tokenizer_id,
                error=str(exc)[:200],
            )
            self._failed = True
            return None

    @property
    def uses_model_tokenizer(self) -> bool:
        return self._get_tokenizer() is not None

    @property
    def is_exact(self) -> bool:
        # Honest guarantee: Ollama runs llama.cpp GGUF separately without `/api/tokenize`
        return False

    @property
    def mode(self) -> str:
        return (
            "qwen2_aligned_estimate"
            if self.uses_model_tokenizer
            else "conservative_fallback_estimate"
        )

    @property
    def safety_buffer_tokens(self) -> int:
        return (
            DEFAULT_ALIGNED_SAFETY_BUFFER_TOKENS
            if self.uses_model_tokenizer
            else DEFAULT_FALLBACK_SAFETY_BUFFER_TOKENS
        )

    @property
    def tokenizer_id(self) -> Optional[str]:
        return self._tokenizer_id if self.uses_model_tokenizer else None

    def count_text_tokens(self, text: str) -> int:
        """Estimate tokens for raw text using the aligned HF tokenizer or conservative fallback."""
        if not text:
            return 0
        tok = self._get_tokenizer()
        if tok is not None:
            try:
                return _encode_plain_tokens(tok, text)
            except Exception as exc:
                logger.warning(
                    "rag_tokenizer_encode_failed_fallback",
                    model=self.model_name,
                    error=str(exc)[:200],
                )
                self._failed = True
        return estimate_conservative_tokens(text)

    def count_messages(self, messages: Sequence[BaseMessage]) -> TokenCountResult:
        """
        Estimate tokens across an ordered LangChain message list modeling Ollama's ChatML template:
          - If no leading SystemMessage is provided, Ollama injects the Modelfile default system message.
          - Each message renders `<|im_start|>{role}\n{content}<|im_end|>\n`, so encoding
            `f"\n{content}"` captures leading-newline BPE merges without special-token smuggling.
          - When the final message is not `assistant`, Ollama appends `<|im_start|>assistant\n`.
        """
        tok = self._get_tokenizer()
        if tok is not None:
            try:
                if not messages:
                    return TokenCountResult(
                        token_count=0,
                        mode="qwen2_aligned_estimate",
                        is_exact=False,
                        uses_model_tokenizer=True,
                        tokenizer_id=self._tokenizer_id,
                        model_name=self.model_name,
                        safety_buffer_tokens=DEFAULT_ALIGNED_SAFETY_BUFFER_TOKENS,
                    )

                msg_items = [(_message_role_label(m), str(m.content or "")) for m in messages]
                if msg_items[0][0] != "system" and resolve_hf_tokenizer_id(self.model_name):
                    # Account for Ollama's Modelfile default system prompt when caller omits system role
                    effective_items = [("system", _OLLAMA_QWEN25_DEFAULT_SYSTEM), *msg_items]
                else:
                    effective_items = msg_items

                total = 0
                for role, content in effective_items:
                    if not content and role == "system":
                        continue
                    # Framing overhead: `<|im_start|>` (1) + role (1) + `<|im_end|>` (1) + trailing `\n` (1)
                    # while `\n{content}` encodes the newline right after role jointly with `content`.
                    total += _CHATML_MSG_WRAPPER_TOKENS + _encode_plain_tokens(tok, f"\n{content}")

                if effective_items[-1][0] != "assistant":
                    total += _CHATML_ASSISTANT_CUE_TOKENS

                return TokenCountResult(
                    token_count=total,
                    mode="qwen2_aligned_estimate",
                    is_exact=False,
                    uses_model_tokenizer=True,
                    tokenizer_id=self._tokenizer_id,
                    model_name=self.model_name,
                    safety_buffer_tokens=DEFAULT_ALIGNED_SAFETY_BUFFER_TOKENS,
                )
            except Exception as exc:
                logger.warning(
                    "rag_tokenizer_messages_failed_fallback",
                    model=self.model_name,
                    error=str(exc)[:200],
                )
                self._failed = True

        if not messages:
            return TokenCountResult(
                token_count=0,
                mode="conservative_fallback_estimate",
                is_exact=False,
                uses_model_tokenizer=False,
                tokenizer_id=None,
                model_name=self.model_name,
                safety_buffer_tokens=DEFAULT_FALLBACK_SAFETY_BUFFER_TOKENS,
            )

        total = _FALLBACK_ASSISTANT_CUE_TOKENS
        for m in messages:
            total += estimate_conservative_tokens(str(m.content or "")) + _FALLBACK_MSG_OVERHEAD_TOKENS
        return TokenCountResult(
            token_count=total,
            mode="conservative_fallback_estimate",
            is_exact=False,
            uses_model_tokenizer=False,
            tokenizer_id=None,
            model_name=self.model_name,
            safety_buffer_tokens=DEFAULT_FALLBACK_SAFETY_BUFFER_TOKENS,
        )

    def trim_text_to_token_limit(self, text: str, max_tokens: int, suffix: str = "") -> str:
        """
        Binary-search the longest valid character prefix of `text` so that
        `prefix + suffix` stays strictly within `max_tokens`.
        """
        if max_tokens <= 0 or not text:
            return ""
        if self.count_text_tokens(text) <= max_tokens:
            return text

        suffix_tokens = self.count_text_tokens(suffix) if suffix else 0
        target_tokens = max(1, max_tokens - suffix_tokens)
        if suffix_tokens >= max_tokens:
            return ""

        lo = 0
        hi = len(text)
        best = 0
        while lo <= hi:
            mid = (lo + hi) // 2
            cand = text[:mid]
            if self.count_text_tokens(cand) <= target_tokens:
                best = mid
                lo = mid + 1
            else:
                hi = mid - 1

        if best <= 0:
            return ""
        return text[:best].rstrip() + suffix


def get_token_counter(
    model_name: Optional[str] = None,
    cache_dir: Optional[str] = None,
) -> ModelTokenCounter:
    """Return a ModelTokenCounter configured for the target model and cache directory."""
    return ModelTokenCounter(model_name=model_name, cache_dir=cache_dir)
