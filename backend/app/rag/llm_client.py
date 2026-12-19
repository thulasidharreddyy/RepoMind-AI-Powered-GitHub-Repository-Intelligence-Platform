"""
RepoMind RAG – Ollama Local LLM Client (Phase 5)
================================================
Wraps `langchain_ollama.ChatOllama` with configuration-driven parameters,
async invocation, token streaming (`astream`), token-usage extraction, and
sanitized error mapping for offline/local workstation operation.
"""

import asyncio
from typing import Any, AsyncIterator, Optional, Sequence, Tuple

import httpx
from langchain_core.messages import BaseMessage
from langchain_ollama import ChatOllama
import ollama

from app.core.config import settings
from app.core.logging import get_logger
from app.rag.types import LlmResponse, LlmServiceError, LlmStreamDelta
from app.services.concurrency import acquire_inference_permit

logger = get_logger(__name__)


def _extract_message_text(msg: Any) -> str:
    """Safely normalize string or multi-part content from a LangChain message/chunk."""
    content = getattr(msg, "content", msg)
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict) and isinstance(item.get("text"), str):
                parts.append(item["text"])
        return "".join(parts)
    return str(content or "")


def _extract_token_counts(msg: Any) -> Tuple[Optional[int], Optional[int]]:
    """Extract prompt and completion token counts when provided by ChatOllama."""
    usage = getattr(msg, "usage_metadata", None)
    if isinstance(usage, dict):
        in_tok = usage.get("input_tokens")
        out_tok = usage.get("output_tokens")
        if in_tok is not None or out_tok is not None:
            return (
                int(in_tok) if in_tok is not None else None,
                int(out_tok) if out_tok is not None else None,
            )

    meta = getattr(msg, "response_metadata", None)
    if isinstance(meta, dict):
        p_eval = meta.get("prompt_eval_count")
        c_eval = meta.get("eval_count")
        if p_eval is not None or c_eval is not None:
            return (
                int(p_eval) if p_eval is not None else None,
                int(c_eval) if c_eval is not None else None,
            )

    return None, None


class OllamaLlmClient:
    """
    Configurable wrapper around `langchain_ollama.ChatOllama` for RepoMind RAG.
    Zero hardcoded model or URL constants; reads defaults from `app.core.config.settings`.
    """

    def __init__(
        self,
        *,
        model: Optional[str] = None,
        base_url: Optional[str] = None,
        timeout: Optional[int] = None,
        num_ctx: Optional[int] = None,
        num_predict: Optional[int] = None,
        temperature: Optional[float] = None,
        max_concurrent_inferences: Optional[int] = None,
        chat_model: Optional[Any] = None,
    ) -> None:
        self.model = (model or settings.ollama_model).strip()
        self.base_url = (base_url or settings.ollama_base_url).strip().rstrip("/")
        self.timeout = int(timeout if timeout is not None else settings.ollama_timeout)
        self.num_ctx = int(num_ctx if num_ctx is not None else settings.ollama_num_ctx)
        self.num_predict = int(num_predict) if num_predict is not None else None
        self.temperature = float(
            settings.rag_temperature if temperature is None else temperature
        )
        self.max_concurrent_inferences = (
            int(max_concurrent_inferences)
            if max_concurrent_inferences is not None
            else None
        )
        self._chat_model = chat_model

    def _get_chat_model(self) -> Any:
        if self._chat_model is None:
            kwargs = {
                "model": self.model,
                "base_url": self.base_url,
                "temperature": self.temperature,
                "num_ctx": self.num_ctx,
                "client_kwargs": {"timeout": self.timeout},
            }
            if self.num_predict is not None:
                kwargs["num_predict"] = self.num_predict
            self._chat_model = ChatOllama(**kwargs)
        return self._chat_model

    def _map_exception(self, exc: Exception) -> LlmServiceError:
        """Translate transport, timeout, or missing-model exceptions cleanly."""
        if isinstance(exc, LlmServiceError):
            return exc
        if isinstance(exc, (httpx.TimeoutException, asyncio.TimeoutError, TimeoutError)):
            logger.error("ollama_timeout", model=self.model, timeout=self.timeout)
            return LlmServiceError(
                f"Local LLM generation timed out after {self.timeout}s. "
                "Try shortening your question or increasing OLLAMA_TIMEOUT.",
                is_timeout=True,
            )
        if isinstance(exc, (httpx.ConnectError, ConnectionError, OSError)):
            logger.error("ollama_unreachable", base_url=self.base_url, error=str(exc))
            return LlmServiceError(
                "Local Ollama server is unavailable. Start Ollama with `ollama serve`."
            )
        if isinstance(exc, ollama.ResponseError):
            detail = str(exc.error or exc)
            logger.error("ollama_response_error", model=self.model, status=exc.status_code, error=detail)
            if exc.status_code == 404 or "not found" in detail.lower():
                return LlmServiceError(
                    f"Ollama model '{self.model}' is not available locally. Run: ollama pull {self.model}"
                )
            return LlmServiceError(f"Ollama generation failed ({exc.status_code}): {detail[:300]}")

        detail = str(exc or "Unexpected Ollama error.")[:300]
        if "connection" in detail.lower() or "connecterror" in detail.lower():
            return LlmServiceError(
                "Local Ollama server is unavailable. Start Ollama with `ollama serve`."
            )
        logger.error("ollama_unexpected_error", model=self.model, error=detail)
        return LlmServiceError(f"Local LLM error: {detail}")

    async def acomplete(self, messages: Sequence[BaseMessage]) -> LlmResponse:
        """Run non-streaming async LLM completion via ChatOllama under app-wide inference semaphore."""
        llm = self._get_chat_model()

        async def _guarded_invoke() -> Any:
            async with acquire_inference_permit(self.max_concurrent_inferences):
                return await llm.ainvoke(list(messages))

        try:
            # Apply the deadline to the owning task, including permit acquisition.
            async with asyncio.timeout(self.timeout):
                ai_msg = await _guarded_invoke()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            raise self._map_exception(exc) from exc

        text = _extract_message_text(ai_msg).strip()
        prompt_tokens, completion_tokens = _extract_token_counts(ai_msg)
        if not text:
            raise LlmServiceError("Local LLM returned an empty response.")

        return LlmResponse(
            content=text,
            model_name=self.model,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
        )

    async def astream(self, messages: Sequence[BaseMessage]) -> AsyncIterator[LlmStreamDelta]:
        """Stream incremental tokens from ChatOllama under app-wide inference semaphore."""
        llm = self._get_chat_model()
        last_prompt_tokens: Optional[int] = None
        last_completion_tokens: Optional[int] = None
        emitted_any_text = False

        try:
            async with acquire_inference_permit(self.max_concurrent_inferences):
                stream_iter = None
                try:
                    stream_iter = llm.astream(list(messages))
                    while True:
                        try:
                            async with asyncio.timeout(self.timeout):
                                chunk = await anext(stream_iter)
                        except StopAsyncIteration:
                            break

                        token = _extract_message_text(chunk)
                        p_tok, c_tok = _extract_token_counts(chunk)
                        if p_tok is not None:
                            last_prompt_tokens = p_tok
                        if c_tok is not None:
                            last_completion_tokens = c_tok

                        if token:
                            emitted_any_text = True
                            yield LlmStreamDelta(token=token, done=False, model_name=self.model)
                finally:
                    if stream_iter is not None:
                        aclose = getattr(stream_iter, "aclose", None)
                        if callable(aclose):
                            try:
                                await aclose()
                            except Exception:
                                pass
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            raise self._map_exception(exc) from exc

        if not emitted_any_text:
            raise LlmServiceError("Local LLM stream ended without producing an answer.")

        yield LlmStreamDelta(
            token="",
            done=True,
            model_name=self.model,
            prompt_tokens=last_prompt_tokens,
            completion_tokens=last_completion_tokens,
        )
