# Phase 5.1 – Ollama Tokenizer & Prompt Budget Verification Report

> **Verified At:** `2026-12-07T15:25:37Z` (updated `2026-12-07T21:10:03+05:30` strictly post-edit)  
> **Ollama Server Version:** `0.40.21` (`POST /api/tokenize` returns `HTTP 404 page not found`)  
> **Active Model / Artifact:** `qwen2.5:3b` (`digest=357c53fb659c5076de1d65ccb0b397446227b71a42be9d1603d46168015c9e4b`, GGUF `Q4_K_M`, family `qwen2`, `3.1B`, `context_length=32768`)  
> **Local HuggingFace Tokenizer:** `Qwen/Qwen2.5-3B` (`revision=3aab1f1954e9cc14eb9509a215f9e5ca08227a9b`, offline cached in `backend/models_cache`)  
> **Reproducible Script:** [`backend/scripts/verify_ollama_tokenizer_parity.py`](../../backend/scripts/verify_ollama_tokenizer_parity.py)  
> **Raw Evidence:** [`phase5_1_tokenizer_parity.json`](phase5_1_tokenizer_parity.json) | [`11_tokenizer_parity_audit.log`](11_tokenizer_parity_audit.log)

---

## 1. Guarantee Classification

**Guarantee Classification:** `tokenizer_aligned_estimate_with_safety_buffer` (explicitly NOT guaranteed universally exact).

Why local prompt token counts are conservatively modeled as **estimates (`is_exact=False`)** rather than claimed universally exact:
1. **No Ollama Tokenization Endpoint:** Ollama `0.40.21` returns `HTTP 404` on `/api/tokenize`, so the client cannot invoke Ollama's live C++/llama.cpp tokenizer before inference.
2. **Runtime Boundary Differences:** Ollama executes GGUF/ggml tokenization alongside a Go ChatML template (`{{- if .Messages }}...`) rather than the HuggingFace Python runtime directly.
3. **Empirical Literal-Special-Token Edge Case (`P11`):** Because `_encode_plain_tokens()` passes `split_special_tokens=True` to neutralize untrusted literal control text like `<|im_end|>`, raw unsanitized `<|im_end|>` and `<|endoftext|>` in `P11` yielded `local=36` vs Ollama `29` (`diff=+7` conservative overcount, safely inside `safety_buffer_tokens=32`). Notice sanitized RAG prompts already strip control tokens (`[untrusted-tag-redacted]`) before reaching the model (`P10` matched `487==487`).
4. **Alternative / Unrecognized Ollama Models:** Non-Qwen models or environments without a cached HuggingFace tokenizer automatically fall back to `mode="conservative_fallback_estimate"` with `DEFAULT_FALLBACK_SAFETY_BUFFER_TOKENS=16`.

---

## 2. Inspected ChatOllama Serialization & Template Mechanics

- **`langchain_ollama._convert_messages_to_ollama_messages`**: Maps `SystemMessage -> role="system"`, `HumanMessage -> role="user"`, `AIMessage -> role="assistant"`, preserving plain string `content` without client-side template wrapping.
- **Modelfile Default System Injection (`P07`)**: When no `SystemMessage` is supplied, Ollama's `qwen2.5:3b` Go template injects `_OLLAMA_QWEN25_DEFAULT_SYSTEM` (`"You are Qwen, created by Alibaba Cloud. You are a helpful assistant."`). `ModelTokenCounter.count_messages_detail()` replicates this rule explicitly.
- **Role-Header Newline Merging (`P06`)**: In Qwen2 BPE, the `\n` at the end of `<|im_start|>user\n` merges with leading `\n\n` in message content (`\n\n\n`). Encoding each rendered ChatML turn string via `_encode_plain_tokens()` (rather than summing message bodies + constant `5*N`) matched `P06` (`321==321`) and `P12` (`499==499`) with zero drift.
- **Explicit Safety Buffers Inside `OLLAMA_NUM_CTX`**:
  - `qwen2_aligned_estimate`: reserves `DEFAULT_ALIGNED_SAFETY_BUFFER_TOKENS = 32` inside `available_input_tokens = num_ctx - generation_reserve_tokens - safety_buffer_tokens` (`min_viable_code_tokens = 64`).
  - `conservative_fallback_estimate`: reserves `DEFAULT_FALLBACK_SAFETY_BUFFER_TOKENS = 16`.

---

## 3. Reproducible 12-Case Parity Suite Results (`qwen2.5:3b` vs `ModelTokenCounter`)

Source: [`phase5_1_tokenizer_parity.json`](phase5_1_tokenizer_parity.json) (`total_cases=12`, `exact_matches=11`, `within_safety_buffer_count=12`, `max_abs_diff_tokens=7`, `all_exact_parity=false`):

| Case ID | Scenario Tested | Local Mode | Local Tokens | Ollama `prompt_eval_count` | Diff (`local - ollama`) | Within Buffer (`32`) | Exact Parity |
|---|---|---|---:|---:|---:|:---:|:---:|
| `P01_rag_system_empty_history_ascii` | Full `RAG_SYSTEM_PROMPT` + empty history + ASCII code | `qwen2_aligned_estimate` | `453` | `453` | `+0` | ✅ | ✅ |
| `P02_rag_4turn_history_multi_chunk` | System + 4-turn history + multi-turn code | `qwen2_aligned_estimate` | `607` | `607` | `+0` | ✅ | ✅ |
| `P03_unicode_cjk_emoji_rtl_2turn` | CJK (`你好世界`), emoji (`🚀`), Arabic RTL, accented UTF-8 | `qwen2_aligned_estimate` | `515` | `515` | `+0` | ✅ | ✅ |
| `P04_long_path_generics_jsx` | Deep path + TS generics & JSX (`<T>`, `<button>`) | `qwen2_aligned_estimate` | `501` | `501` | `+0` | ✅ | ✅ |
| `P05_budget_trimmed_num_ctx_1024` | Full budget trim pipeline under tight `num_ctx=1024` | `qwen2_aligned_estimate` | `524` | `524` | `+0` | ✅ | ✅ |
| `P06_leading_trailing_newlines` | Leading/trailing `\n\n` BPE newline merge boundary | `qwen2_aligned_estimate` | `321` | `321` | `+0` | ✅ | ✅ |
| `P07_no_system_message_default_ollama_sys` | No explicit `SystemMessage` (Modelfile default system prompt) | `qwen2_aligned_estimate` | `38` | `38` | `+0` | ✅ | ✅ |
| `P08_6_history_messages` | Max history window (`6` alternating messages) | `qwen2_aligned_estimate` | `513` | `513` | `+0` | ✅ | ✅ |
| `P09_regex_decorators_json_specials` | Regex escapes, `@dataclass`, curly braces, backticks | `qwen2_aligned_estimate` | `490` | `490` | `+0` | ✅ | ✅ |
| `P10_redacted_adversarial_header_and_body` | Adversarial metadata & body after `prompts.py` sanitization | `qwen2_aligned_estimate` | `487` | `487` | `+0` | ✅ | ✅ |
| `P11_literal_special_token_text` | Raw unsanitized `<|im_end|>` & `<|endoftext|>` literal text (`split_special_tokens=True`) | `qwen2_aligned_estimate` | `36` | `29` | **`+7`** | ✅ | ❌ |
| `P12_crlf_history_and_code` | Windows CRLF (`\r\n`) across history and snippet lines | `qwen2_aligned_estimate` | `499` | `499` | `+0` | ✅ | ✅ |
