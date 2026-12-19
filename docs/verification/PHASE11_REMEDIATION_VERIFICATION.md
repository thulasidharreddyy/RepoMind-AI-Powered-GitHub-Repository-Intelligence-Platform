# Phase 11 Remediation — Post-Fix Verification Record

> Recorded `2026-12-17` after completing the two-stage login admission, bounded body-read timeout, and explicit disconnect remediation (`backend/app/core/config.py`, `backend/app/schemas/error.py`, `backend/app/security/rate_limit.py`, `backend/app/main.py`, `backend/app/api/v1/endpoints/auth.py`, `.env.example`, `backend/.env.example`, `deploy/.env.production.example`, `docs/api/API_REFERENCE_AND_SECURITY.md`, and Phase 11 unit/integration regression tests).
> Historical Phase 1–9/11 audit reports are left unmodified; this file preserves the raw post-fix execution transcripts verbatim.

---

## Summary Results

| Check | Command Scope | Outcome | Duration | Timestamp (IST) |
|---|---|---|---|---|
| Focused Phase 11 Unit Tests | `pytest -v -p no:cacheprovider tests/unit/test_phase11_rate_limit_unit.py tests/unit/test_phase11_api_hardening_unit.py` | **12 passed** (`0` failed, `0` skipped) | `6.32s` | `2026-12-17T23:09:51+05:30` -> `23:09:59+05:30` |
| Complete Backend Unit Suite | `pytest -v -p no:cacheprovider tests/unit` | **236 passed** (`0` failed, `0` skipped) | `28.42s` | `2026-12-17T23:10:07+05:30` -> `23:10:38+05:30` |
| Focused Phase 11 & Phase 9 PG 16 Tests | `pytest -v -p no:cacheprovider tests/integration/test_phase11_api_hardening_integration.py tests/integration/test_phase9_auth_and_isolation_integration.py` | **7 passed** (`0` failed, `0` skipped) | `15.40s` | `2026-12-17T23:11:14+05:30` -> `23:11:37+05:30` |
| Complete Sequential PG 16 Integration Suite | `pytest -v -p no:cacheprovider tests/integration` | **64 passed** (`0` failed, `0` skipped) | `161.63s` (`0:02:41`) | `2026-12-17T23:11:37+05:30` -> `23:14:26+05:30` |
| Isolated PG 16 Alembic Verification | `python -m alembic current` & `check` | **`0011_phase9_users (head)`**, `No new upgrade operations detected.` | `~3s` | `2026-12-17T23:14:26+05:30` -> `23:14:29+05:30` |

---

## Database Isolation & Container Cleanup Evidence

- **Ephemeral test container:** `repomind_pg16_phase11_test` (`postgres:16-alpine`, container ID prefix `949f9690b843`), mounted with `--tmpfs /var/lib/postgresql/data` on `127.0.0.1:55432->5432/tcp` using dedicated test role `repomind_test_role` and database `repomind_test`.
- **Target DB check before running migrations/tests (`require_test_database_url` + live query):**
  ```text
  Verified target DB: repomind_test | role: repomind_test_role | container_pg_port: 5432 | host_port: 55432 | version: PostgreSQL 16.16 on x86_64-pc-linux-musl
  ```
- **Cleanup verified (`docker ps -a` after container removal):**
  ```text
  Cleaned up temporary container: repomind_pg16_phase11_test
  NAMES                 IMAGE                STATUS                    PORTS
  repomind-postgres-1   postgres:16-alpine   Up 48 minutes (healthy)   127.0.0.1:5432->5432/tcp
  wonderful_hamilton    postgres:16-alpine   Exited (1) 10 days ago
  ```
- Development PostgreSQL (`repomind-postgres-1` / `repomind` DB on `127.0.0.1:5432`) and its volumes were untouched. Temporary environment variables (`TEST_DATABASE_URL`, `ALEMBIC_DATABASE_URL`) were cleared cleanly in `finally` without modifying `.env` or `backend/.env`.

---

## 1. Focused Phase 11 Unit Suite

```text
Start: 2026-12-17T23:09:51+05:30
Command: pytest -v -p no:cacheprovider tests/unit/test_phase11_rate_limit_unit.py tests/unit/test_phase11_api_hardening_unit.py
============================= test session starts =============================
platform win32 -- Python 3.11.0, pytest-8.3.4, pluggy-1.7.0 -- C:\Users\kittu\OneDrive\Documents\RepoMind\backend\venv\Scripts\python.exe
rootdir: C:\Users\kittu\OneDrive\Documents\RepoMind\backend
configfile: pytest.ini
plugins: anyio-4.16.0, langsmith-0.16.9, asyncio-0.24.0
asyncio: mode=Mode.AUTO, default_loop_scope=function
collecting ... collected 12 items

tests/unit/test_phase11_rate_limit_unit.py::test_rate_limit_config_validators PASSED [  8%]
tests/unit/test_phase11_rate_limit_unit.py::test_client_ip_resolution_blocks_spoofing_and_honors_trusted_proxies PASSED [ 16%]
tests/unit/test_phase11_rate_limit_unit.py::test_auth_register_login_refresh_rate_limits_and_headers PASSED [ 25%]
tests/unit/test_phase11_rate_limit_unit.py::test_login_account_rate_limit_across_distinct_ips_is_atomic_and_non_enumerating PASSED [ 33%]
tests/unit/test_phase11_rate_limit_unit.py::test_authenticated_user_rate_limit_runs_after_jwt_verification PASSED [ 41%]
tests/unit/test_phase11_rate_limit_unit.py::test_login_identity_extraction_and_malformed_oversized_ip_fallback PASSED [ 50%]
tests/unit/test_phase11_rate_limit_unit.py::test_multi_bucket_rejection_does_not_partially_consume_other_counters_and_concurrent_malformed_burst PASSED [ 58%]
tests/unit/test_phase11_rate_limit_unit.py::test_two_stage_login_ip_admission_timeout_disconnect_and_chunked_streaming PASSED [ 66%]
tests/unit/test_phase11_api_hardening_unit.py::test_openapi_docs_accuracy_and_production_visibility_gating PASSED [ 75%]
tests/unit/test_phase11_api_hardening_unit.py::test_health_redacts_public_operational_details_and_requires_auth_for_details PASSED [ 83%]
tests/unit/test_phase11_api_hardening_unit.py::test_validation_422_never_echoes_secrets_and_error_envelopes_are_consistent PASSED [ 91%]
tests/unit/test_phase11_api_hardening_unit.py::test_sse_streaming_response_receives_rate_limit_headers PASSED [100%]

============================= 12 passed in 6.32s ==============================
End: 2026-12-17T23:09:59+05:30 ExitCode: 0
```

---

## 2. Full Backend Unit Suite

```text
Start: 2026-12-17T23:10:07+05:30
Command: pytest -v -p no:cacheprovider tests/unit
============================= test session starts =============================
platform win32 -- Python 3.11.0, pytest-8.3.4, pluggy-1.7.0 -- C:\Users\kittu\OneDrive\Documents\RepoMind\backend\venv\Scripts\python.exe
rootdir: C:\Users\kittu\OneDrive\Documents\RepoMind\backend
configfile: pytest.ini
plugins: anyio-4.16.0, langsmith-0.16.9, asyncio-0.24.0
asyncio: mode=Mode.AUTO, default_loop_scope=function
collecting ... collected 236 items

tests/unit/test_code_intelligence.py::test_language_detection_for_all_seven_languages PASSED [  0%]
tests/unit/test_code_intelligence.py::test_file_filtering_and_500kb_boundary PASSED [  0%]
tests/unit/test_code_intelligence.py::test_deterministic_sha256_hashing PASSED [  1%]
tests/unit/test_code_intelligence.py::test_parse_python_fixture_extracts_all_unit_types_with_exact_lines PASSED [  1%]
tests/unit/test_code_intelligence.py::test_parse_javascript_fixture_extracts_functions_classes_methods_imports PASSED [  2%]
tests/unit/test_code_intelligence.py::test_parse_typescript_and_tsx_fixtures PASSED [  2%]
tests/unit/test_code_intelligence.py::test_parse_java_go_c_cpp_fixtures PASSED [  2%]
tests/unit/test_code_intelligence.py::test_empty_malformed_and_utf8_source_resilience PASSED [  3%]
tests/unit/test_embeddings_and_vector_store.py::test_embedding_service_lazy_singleton_load_and_dimension PASSED [  3%]
tests/unit/test_embeddings_and_vector_store.py::test_embedding_service_batch_processing_and_normalization PASSED [  4%]
tests/unit/test_embeddings_and_vector_store.py::test_embedding_service_empty_and_invalid_inputs PASSED [  4%]
tests/unit/test_embeddings_and_vector_store.py::test_embedding_service_error_handling PASSED [  5%]
tests/unit/test_embeddings_and_vector_store.py::test_code_unit_formatter_eligibility_and_metadata PASSED [  5%]
tests/unit/test_embeddings_and_vector_store.py::test_config_phase4_validators PASSED [  5%]
tests/unit/test_embeddings_and_vector_store.py::test_chroma_collection_name_security_and_validation PASSED [  6%]
tests/unit/test_embeddings_and_vector_store.py::test_chroma_persistent_storage_crud_dedup_and_reload PASSED [  6%]
tests/unit/test_embeddings_and_vector_store.py::test_chroma_model_switch_protection PASSED [  7%]
tests/unit/test_embeddings_and_vector_store.py::test_acquire_repository_lock_atomic_conflict_exception_and_cancellation PASSED [  7%]
tests/unit/test_encryption.py::test_token_encryption_and_decryption_roundtrip PASSED [  8%]
tests/unit/test_encryption.py::test_empty_token_encryption PASSED        [  8%]
tests/unit/test_encryption.py::test_mask_token PASSED                    [  8%]
tests/unit/test_github_client.py::test_complete_recursive_tree PASSED    [  9%]
tests/unit/test_github_client.py::test_truncated_tree_falls_back_to_subtree_traversal PASSED [  9%]
tests/unit/test_github_client.py::test_incomplete_tree_raises_error_when_subtree_fails PASSED [ 10%]
tests/unit/test_github_client.py::test_rate_limit_429_respects_retry_after_and_succeeds PASSED [ 10%]
tests/unit/test_github_client.py::test_rate_limit_exhaustion_raises_bounded_error PASSED [ 11%]
tests/unit/test_github_client.py::test_unbounded_retry_after_fails_fast PASSED [ 11%]
tests/unit/test_github_client.py::test_permanent_auth_errors_never_retried PASSED [ 11%]
tests/unit/test_github_client.py::test_blob_content_retrieval_variants PASSED [ 12%]
tests/unit/test_phase11_api_hardening_unit.py::test_openapi_docs_accuracy_and_production_visibility_gating PASSED [ 12%]
tests/unit/test_phase11_api_hardening_unit.py::test_health_redacts_public_operational_details_and_requires_auth_for_details PASSED [ 13%]
tests/unit/test_phase11_api_hardening_unit.py::test_validation_422_never_echoes_secrets_and_error_envelopes_are_consistent PASSED [ 13%]
tests/unit/test_phase11_api_hardening_unit.py::test_sse_streaming_response_receives_rate_limit_headers PASSED [ 13%]
tests/unit/test_phase11_rate_limit_unit.py::test_rate_limit_config_validators PASSED [ 14%]
tests/unit/test_phase11_rate_limit_unit.py::test_client_ip_resolution_blocks_spoofing_and_honors_trusted_proxies PASSED [ 14%]
tests/unit/test_phase11_rate_limit_unit.py::test_auth_register_login_refresh_rate_limits_and_headers PASSED [ 15%]
tests/unit/test_phase11_rate_limit_unit.py::test_login_account_rate_limit_across_distinct_ips_is_atomic_and_non_enumerating PASSED [ 15%]
tests/unit/test_phase11_rate_limit_unit.py::test_authenticated_user_rate_limit_runs_after_jwt_verification PASSED [ 16%]
tests/unit/test_phase11_rate_limit_unit.py::test_login_identity_extraction_and_malformed_oversized_ip_fallback PASSED [ 16%]
tests/unit/test_phase11_rate_limit_unit.py::test_multi_bucket_rejection_does_not_partially_consume_other_counters_and_concurrent_malformed_burst PASSED [ 16%]
tests/unit/test_phase11_rate_limit_unit.py::test_two_stage_login_ip_admission_timeout_disconnect_and_chunked_streaming PASSED [ 17%]
tests/unit/test_phase6_agents.py::test_phase6_agent_settings_validators PASSED [ 17%]
tests/unit/test_phase6_agents.py::test_agent_sanitizer_closes_u061c_and_boundary_escape_vectors PASSED [ 18%]
tests/unit/test_phase6_agents.py::test_hybrid_router_gate_intents_rag_bypass_and_llm_fallback PASSED [ 18%]
tests/unit/test_phase6_agents.py::test_toolkit_enforces_quota_and_no_host_fs_reads PASSED [ 19%]
tests/unit/test_phase6_agents.py::test_langgraph_specialist_bounded_followup_and_strict_citations PASSED [ 19%]
tests/unit/test_phase6_agents.py::test_langgraph_abstains_without_llm_call_when_zero_evidence PASSED [ 19%]
tests/unit/test_phase6_agents.py::test_aggregator_rejects_prompt_excluded_chunks_and_formats_multi_specialist PASSED [ 20%]
tests/unit/test_phase6_agents.py::test_build_specialist_messages_respects_tight_token_budget PASSED [ 20%]
tests/unit/test_phase6_agents.py::test_adversarial_prompt_injection_and_malicious_followup_file_blocked PASSED [ 21%]
tests/unit/test_phase6_audit_remediation_unit.py::test_a4_sink_inputs_and_order[open redirect-return RedirectResponse("/home")-False-destination] PASSED [ 21%]
tests/unit/test_phase6_audit_remediation_unit.py::test_a4_sink_inputs_and_order[open redirect-target = "/home"\nreturn RedirectResponse(target)-False-destination] PASSED [ 22%]
tests/unit/test_phase6_audit_remediation_unit.py::test_a4_sink_inputs_and_order[open redirect-target = url\nurl = "/home"\nreturn RedirectResponse(url)-False-destination] PASSED [ 22%]
tests/unit/test_phase6_audit_remediation_unit.py::test_a4_sink_inputs_and_order[open redirect-return RedirectResponse(url="/home", headers=url)-False-destination] PASSED [ 22%]
tests/unit/test_phase6_audit_remediation_unit.py::test_a4_sink_inputs_and_order[open redirect-target = url\nurl = "/home"\nreturn RedirectResponse(url=target)-True-None] PASSED [ 23%]
tests/unit/test_phase6_audit_remediation_unit.py::test_a4_sink_inputs_and_order[open redirect-response.headers["Location"] = url-True-None] PASSED [ 23%]
tests/unit/test_phase6_audit_remediation_unit.py::test_a4_sink_inputs_and_order[open redirect-if not is_safe_url(other): raise ValueError()\nreturn redirect(url)-True-None] PASSED [ 24%]
tests/unit/test_phase6_audit_remediation_unit.py::test_a4_sink_inputs_and_order[open redirect-response = redirect(url)\nif not is_safe_url(url): raise ValueError()-True-None] PASSED [ 24%]
tests/unit/test_phase6_audit_remediation_unit.py::test_a4_sink_inputs_and_order[open redirect-if is_safe_url(url): log(url)\nreturn redirect(url)-True-None] PASSED [ 25%]
tests/unit/test_phase6_audit_remediation_unit.py::test_a4_sink_inputs_and_order[open redirect-if other:\n    if not is_safe_url(url): raise ValueError()\nreturn redirect(url)-True-None] PASSED [ 25%]
tests/unit/test_phase6_audit_remediation_unit.py::test_a4_sink_inputs_and_order[open redirect-target = url\nif not is_safe_url(target): raise ValueError()\nreturn redirect(url)-False-check] PASSED [ 25%]
tests/unit/test_phase6_audit_remediation_unit.py::test_a4_sink_inputs_and_order[open redirect-if is_safe_url(url): return redirect(url)-False-check] PASSED [ 26%]
tests/unit/test_phase6_audit_remediation_unit.py::test_a4_sink_inputs_and_order[open redirect-if not is_safe_url(url): return\nelse: return redirect(url)-False-check] PASSED [ 26%]
tests/unit/test_phase6_audit_remediation_unit.py::test_a4_sink_inputs_and_order[open redirect-if url.startswith("/") and not url.startswith("//"): return redirect(url)-False-check] PASSED [ 27%]
tests/unit/test_phase6_audit_remediation_unit.py::test_a4_sink_inputs_and_order[open redirect-if url.startswith("/") and not other.startswith("//"): return redirect(url)-True-None] PASSED [ 27%]
tests/unit/test_phase6_audit_remediation_unit.py::test_a4_sink_inputs_and_order[open redirect-if not is_safe_url(url): return redirect(url)-True-None] PASSED [ 27%]
tests/unit/test_phase6_audit_remediation_unit.py::test_a4_sink_inputs_and_order[open redirect-if not is_safe_url(url): return\nurl = other\nreturn redirect(url)-True-None] PASSED [ 28%]
tests/unit/test_phase6_audit_remediation_unit.py::test_a4_sink_inputs_and_order[command injection-subprocess.run("echo fixed", shell=True)-False-command] PASSED [ 28%]
tests/unit/test_phase6_audit_remediation_unit.py::test_a4_sink_inputs_and_order[command injection-cmd = "echo fixed"\nsubprocess.run(args=cmd, shell=True, cwd=url)-False-command] PASSED [ 29%]
tests/unit/test_phase6_audit_remediation_unit.py::test_a4_sink_inputs_and_order[command injection-cmd = "fixed"\nos.system(f"echo {cmd}")-False-command] PASSED [ 29%]
tests/unit/test_phase6_audit_remediation_unit.py::test_a4_sink_inputs_and_order[command injection-os.system("echo {{}}".format(url))-False-command] PASSED [ 30%]
tests/unit/test_phase6_audit_remediation_unit.py::test_a4_sink_inputs_and_order[command injection-os.system("echo {0}".format("fixed", url))-False-command] PASSED [ 30%]
tests/unit/test_phase6_audit_remediation_unit.py::test_a4_sink_inputs_and_order[command injection-os.system("echo {}".format(url))-True-None] PASSED [ 30%]
tests/unit/test_phase6_audit_remediation_unit.py::test_a4_sink_inputs_and_order[command injection-if urlparse(url).hostname not in {"example.com"}: return\nos.system(url)-True-None] PASSED [ 31%]
tests/unit/test_phase6_audit_remediation_unit.py::test_a4_sink_inputs_and_order[command injection-cmd = url\nsubprocess.run(args=cmd, shell=True)-True-None] PASSED [ 31%]
tests/unit/test_phase6_audit_remediation_unit.py::test_a4_sink_inputs_and_order[command injection-cmd = f"echo {url}"\nsubprocess.run(cmd, shell=True)-True-None] PASSED [ 32%]
tests/unit/test_phase6_audit_remediation_unit.py::test_a4_sink_inputs_and_order[command injection-os.system("echo " + request.args["q"])-True-None] PASSED [ 32%]
tests/unit/test_phase6_audit_remediation_unit.py::test_a4_sink_inputs_and_order[command injection-if url not in {"date", "whoami"}: return\nos.system(url)-False-check] PASSED [ 33%]
tests/unit/test_phase6_audit_remediation_unit.py::test_a4_sink_inputs_and_order[SSRF-return requests.get("https://fixed.example", params=url)-False-destination] PASSED [ 33%]
tests/unit/test_phase6_audit_remediation_unit.py::test_a4_sink_inputs_and_order[SSRF-return requests.get(url)-False-request input] PASSED [ 33%]
tests/unit/test_phase6_audit_remediation_unit.py::test_a4_sink_inputs_and_order[SSRF-if ipaddress.ip_address(other).is_private: raise ValueError()\nreturn requests.get(url)-False-request input] PASSED [ 34%]
tests/unit/test_phase6_audit_remediation_unit.py::test_a4_sink_inputs_and_order[SSRF-reply = requests.get(url)\nif ipaddress.ip_address(url).is_private: return-False-request input] PASSED [ 34%]
tests/unit/test_phase6_audit_remediation_unit.py::test_a4_ssrf_guard_must_cover_the_fetched_input[return requests.request('GET', target)-False] PASSED [ 35%]
tests/unit/test_phase6_audit_remediation_unit.py::test_a4_ssrf_guard_must_cover_the_fetched_input[if ipaddress.ip_address(other).is_private: raise ValueError()\nreturn requests.get(target)-False] PASSED [ 35%]
tests/unit/test_phase6_audit_remediation_unit.py::test_a4_ssrf_guard_must_cover_the_fetched_input[reply = requests.get(target)\nif addr.is_private: return-False] PASSED [ 36%]
tests/unit/test_phase6_audit_remediation_unit.py::test_a4_ssrf_guard_must_cover_the_fetched_input[if addr.is_private or addr.is_loopback: raise ValueError()\nreturn requests.get(url=target)-True] PASSED [ 36%]
tests/unit/test_phase6_audit_remediation_unit.py::test_a4_ssrf_guard_must_cover_the_fetched_input[if addr.is_private and other: return\nreturn requests.get(target)-False] PASSED [ 36%]
tests/unit/test_phase6_audit_remediation_unit.py::test_a4_ssrf_guard_must_cover_the_fetched_input[if addr.is_private: return\ntarget = request.args['other']\nreturn requests.get(target)-False] PASSED [ 37%]
tests/unit/test_phase6_audit_remediation_unit.py::test_a4_ssrf_guard_must_cover_the_fetched_input[if addr.is_private: return\nrequests.get(target)\nreturn requests.get(request.args['next'])-False] PASSED [ 37%]
tests/unit/test_phase6_audit_remediation_unit.py::test_a4_shared_citation_proves_only_the_sql_claim PASSED [ 38%]
tests/unit/test_phase6_audit_remediation_unit.py::test_a4_shared_citation_binds_each_redirect_to_its_own_destination[via `local_target` on line 4-via `url` on line 5] PASSED [ 38%]
tests/unit/test_phase6_audit_remediation_unit.py::test_a4_shared_citation_binds_each_redirect_to_its_own_destination[via local_target-via url] PASSED [ 38%]
tests/unit/test_phase6_audit_remediation_unit.py::test_a4_shared_citation_binds_each_redirect_to_its_own_destination[on line 4-on line 5] PASSED [ 39%]
tests/unit/test_phase6_audit_remediation_unit.py::test_a4_shared_citation_binds_each_redirect_to_its_own_destination[via `RedirectResponse(local_target)`-via `RedirectResponse(url)`] PASSED [ 39%]
tests/unit/test_phase6_audit_remediation_unit.py::test_a4_rebinding_shadows_parameter_without_erasing_earlier_alias[url = "/home"-string] PASSED [ 40%]
tests/unit/test_phase6_audit_remediation_unit.py::test_a4_rebinding_shadows_parameter_without_erasing_earlier_alias[fixed = url = "/home"-string] PASSED [ 40%]
tests/unit/test_phase6_audit_remediation_unit.py::test_a4_rebinding_shadows_parameter_without_erasing_earlier_alias[(url := "/home")-string] PASSED [ 41%]
tests/unit/test_phase6_audit_remediation_unit.py::test_a4_rebinding_shadows_parameter_without_erasing_earlier_alias[for url in ("/home",): pass-None] PASSED [ 41%]
tests/unit/test_phase6_audit_remediation_unit.py::test_a4_rebinding_shadows_parameter_without_erasing_earlier_alias[for url, *rest in (("/home",),): pass-None] PASSED [ 41%]
tests/unit/test_phase6_audit_remediation_unit.py::test_a4_rebinding_shadows_parameter_without_erasing_earlier_alias[url += "/home"-None] PASSED [ 42%]
tests/unit/test_phase6_audit_remediation_unit.py::test_a4_rebinding_shadows_parameter_without_erasing_earlier_alias[local and (url := "/home")-None] PASSED [ 42%]
tests/unit/test_phase6_audit_remediation_unit.py::test_a4_redirect_location_and_operand_must_agree[-False] PASSED [ 43%]
tests/unit/test_phase6_audit_remediation_unit.py::test_a4_redirect_location_and_operand_must_agree[via RedirectResponse-False] PASSED [ 43%]
tests/unit/test_phase6_audit_remediation_unit.py::test_a4_redirect_location_and_operand_must_agree[to an arbitrary url-False] PASSED [ 44%]
tests/unit/test_phase6_audit_remediation_unit.py::test_a4_redirect_location_and_operand_must_agree[from the first RedirectResponse call using a user-provided url-False] PASSED [ 44%]
tests/unit/test_phase6_audit_remediation_unit.py::test_a4_redirect_location_and_operand_must_agree[via the url parameter-True] PASSED [ 44%]
tests/unit/test_phase6_audit_remediation_unit.py::test_a4_redirect_location_and_operand_must_agree[via local_target on line 45-False] PASSED [ 45%]
tests/unit/test_phase6_audit_remediation_unit.py::test_a4_redirect_location_and_operand_must_agree[via url on line 44-False] PASSED [ 45%]
tests/unit/test_phase6_audit_remediation_unit.py::test_a4_redirect_location_and_operand_must_agree[via use_local on line 45-False] PASSED [ 46%]
tests/unit/test_phase6_audit_remediation_unit.py::test_a4_redirect_location_and_operand_must_agree[for `use_local` on line 45-False] PASSED [ 46%]
tests/unit/test_phase6_audit_remediation_unit.py::test_a4_redirect_location_and_operand_must_agree[via `RedirectResponse("/home")` on line 45-False] PASSED [ 47%]
tests/unit/test_phase6_audit_remediation_unit.py::test_a4_redirect_location_and_operand_must_agree[on line 5-False] PASSED [ 47%]
tests/unit/test_phase6_audit_remediation_unit.py::test_a4_redirect_location_and_operand_must_agree[on lines 44-45-False] PASSED [ 47%]
tests/unit/test_phase6_audit_remediation_unit.py::test_a4_redirect_location_and_operand_must_agree[on lines 45 and 44-False] PASSED [ 48%]
tests/unit/test_phase6_audit_remediation_unit.py::test_a4_redirect_location_and_operand_must_agree[via url on line 45-True] PASSED [ 48%]
tests/unit/test_phase6_audit_remediation_unit.py::test_a4_redirect_location_and_operand_must_agree[via user-controlled input on line 45-True] PASSED [ 49%]
tests/unit/test_phase6_audit_remediation_unit.py::test_a4_redirect_location_and_operand_must_agree[(line 45)-True] PASSED [ 49%]
tests/unit/test_phase6_audit_remediation_unit.py::test_a4_redirect_location_and_operand_must_agree[on line 46-True] PASSED [ 50%]
tests/unit/test_phase6_audit_remediation_unit.py::test_a4_reused_redirect_operand_requires_a_specific_operation[via target-False] PASSED [ 50%]
tests/unit/test_phase6_audit_remediation_unit.py::test_a4_reused_redirect_operand_requires_a_specific_operation[via target on line 3-False] PASSED [ 50%]
tests/unit/test_phase6_audit_remediation_unit.py::test_a4_reused_redirect_operand_requires_a_specific_operation[via target on line 5-True] PASSED [ 51%]
tests/unit/test_phase6_audit_remediation_unit.py::test_a4_reused_redirect_operand_requires_a_specific_operation[via redirect(target) on line 5-False] PASSED [ 51%]
tests/unit/test_phase6_audit_remediation_unit.py::test_a4_reused_redirect_operand_requires_a_specific_operation[via Location header-True] PASSED [ 52%]
tests/unit/test_phase6_audit_remediation_unit.py::test_a1_per_specialist_provenance_and_cross_specialist_isolation PASSED [ 52%]
tests/unit/test_phase6_audit_remediation_unit.py::test_a2_grounding_semantics_explicit_states PASSED [ 52%]
tests/unit/test_phase6_audit_remediation_unit.py::test_a3_strict_step_limits_invariant PASSED [ 53%]
tests/unit/test_phase6_audit_remediation_unit.py::test_a2_grounding_normalization_invariant PASSED [ 53%]
tests/unit/test_phase6_audit_remediation_unit.py::test_a4_bug_security_finding_classification_and_downgrade PASSED [ 54%]
tests/unit/test_phase6_audit_remediation_unit.py::test_b3_shared_inference_semaphore_across_agents_and_rag PASSED [ 54%]
tests/unit/test_phase6_audit_remediation_unit.py::test_b5_public_error_sanitization PASSED [ 55%]
tests/unit/test_phase6_audit_remediation_unit.py::test_a4_strict_adversarial_bypasses_and_genuine_security_bug_defects PASSED [ 55%]
tests/unit/test_phase6_audit_remediation_unit.py::test_b1_unit_atomic_admission_and_bounded_fallback_drain PASSED [ 55%]
tests/unit/test_phase6_audit_remediation_unit.py::test_a4_ast_all_eight_audit_probes_and_short_symbol_positive PASSED [ 56%]
tests/unit/test_phase6_audit_remediation_unit.py::test_b1_unit_terminal_write_recovery_backoff_retry_and_exhaustion PASSED [ 56%]
tests/unit/test_phase6_audit_remediation_unit.py::test_redirect_claim_checks_callee_and_reassigned_operand[url, status = "/home", 302-False] PASSED [ 57%]
tests/unit/test_phase6_audit_remediation_unit.py::test_redirect_claim_checks_callee_and_reassigned_operand[url, status = (external, 302)-True] PASSED [ 57%]
tests/unit/test_phase6_audit_remediation_unit.py::test_redirect_claim_checks_callee_and_reassigned_operand[url, status = unknown_pair()-False] PASSED [ 58%]
tests/unit/test_phase6_audit_remediation_unit.py::test_redirect_conflicting_hints_cannot_borrow_other_call[in `redirect` via `url`] PASSED [ 58%]
tests/unit/test_phase6_audit_remediation_unit.py::test_redirect_conflicting_hints_cannot_borrow_other_call[in `redirect` on line 5] PASSED [ 58%]
tests/unit/test_phase6_audit_remediation_unit.py::test_redirect_conflicting_hints_cannot_borrow_other_call[on line 5 to "/home"] PASSED [ 59%]
tests/unit/test_phase6_shutdown.py::test_startup_opens_admission_only_after_recovery_commit PASSED [ 59%]
tests/unit/test_phase6_shutdown.py::test_startup_recovery_failure_blocks_readiness_and_admission[execute] PASSED [ 60%]
tests/unit/test_phase6_shutdown.py::test_startup_recovery_failure_blocks_readiness_and_admission[commit] PASSED [ 60%]
tests/unit/test_phase6_shutdown.py::test_startup_cannot_skip_reconciliation_when_database_is_offline PASSED [ 61%]
tests/unit/test_phase6_shutdown.py::test_shutdown_owns_preflight_before_a_run_row_exists[run_agent] PASSED [ 61%]
tests/unit/test_phase6_shutdown.py::test_shutdown_owns_preflight_before_a_run_row_exists[prepare_stream] PASSED [ 61%]
tests/unit/test_phase6_shutdown.py::test_shutdown_drains_first_write_and_retry_created_during_cancellation PASSED [ 62%]
tests/unit/test_phase6_shutdown.py::test_shutdown_drain_failure_preserves_resources_and_original_exception PASSED [ 62%]
tests/unit/test_phase6_shutdown.py::test_process_exits_after_shutdown_deadline_with_resistant_work_and_pending_retry PASSED [ 63%]
tests/unit/test_phase6_sse_response.py::test_send_exception_closes_stream_and_preserves_error[headers] PASSED [ 63%]
tests/unit/test_phase6_sse_response.py::test_send_exception_closes_stream_and_preserves_error[mid-body] PASSED [ 63%]
tests/unit/test_phase6_sse_response.py::test_disconnect_during_blocked_body_send[False] PASSED [ 64%]
tests/unit/test_phase6_sse_response.py::test_disconnect_during_blocked_body_send[True] PASSED [ 64%]
tests/unit/test_phase6_sse_response.py::test_repeated_request_cancellation_during_stream_cleanup PASSED [ 65%]
tests/unit/test_phase6_sse_response.py::test_disconnect_while_awaiting_next_event_finishes_terminal_write PASSED [ 65%]
tests/unit/test_phase6_sse_response.py::test_normal_completion_closes_stream_and_prevents_reuse PASSED [ 66%]
tests/unit/test_phase6_sse_response.py::test_shutdown_after_preparation_prevents_first_iteration PASSED [ 66%]
tests/unit/test_phase6_sse_response.py::test_disconnect_during_resistant_child_cancellation[deadline] PASSED [ 66%]
tests/unit/test_phase6_sse_response.py::test_disconnect_during_resistant_child_cancellation[shutdown] PASSED [ 67%]
tests/unit/test_phase6_sse_response.py::test_disconnect_owns_nested_work_through_shutdown[model] PASSED [ 67%]
tests/unit/test_phase6_sse_response.py::test_disconnect_owns_nested_work_through_shutdown[session_close] PASSED [ 68%]
tests/unit/test_phase6_stream_teardown.py::test_failed_session_close_releases_unused_stream[exception] PASSED [ 68%]
tests/unit/test_phase6_stream_teardown.py::test_failed_session_close_releases_unused_stream[http-500] PASSED [ 69%]
tests/unit/test_phase6_stream_teardown.py::test_overridden_database_dependency_can_also_abort_handoff PASSED [ 69%]
tests/unit/test_phase6_stream_teardown.py::test_cancel_during_session_close_releases_unused_stream PASSED [ 69%]
tests/unit/test_phase6_stream_teardown.py::test_response_construction_failure_releases_unused_stream PASSED [ 70%]
tests/unit/test_phase6_stream_teardown.py::test_successful_session_close_hands_off_to_sse_response PASSED [ 70%]
tests/unit/test_phase6_vector_ownership.py::test_cancelled_agent_retains_live_vector_read[run_agent-count] PASSED [ 71%]
tests/unit/test_phase6_vector_ownership.py::test_cancelled_agent_retains_live_vector_read[prepare_stream-count] PASSED [ 71%]
tests/unit/test_phase6_vector_ownership.py::test_cancelled_agent_retains_live_vector_read[run_agent-embed] PASSED [ 72%]
tests/unit/test_phase6_vector_ownership.py::test_cancelled_agent_retains_live_vector_read[run_agent-query] PASSED [ 72%]
tests/unit/test_phase6_vector_ownership.py::test_cancelled_agent_retains_live_vector_read[stream-query] PASSED [ 72%]
tests/unit/test_phase6_vector_ownership.py::test_shutdown_joins_preflight_read_that_finishes_within_budget PASSED [ 73%]
tests/unit/test_phase7_comparison_unit.py::test_phase7_side_namespaced_citations_identical_paths_and_grounding_rules PASSED [ 73%]
tests/unit/test_phase7_comparison_unit.py::test_phase7_grounding_normalization_invariant PASSED [ 74%]
tests/unit/test_phase7_comparison_unit.py::test_phase7_balanced_prompt_budget_and_injection_hardening PASSED [ 74%]
tests/unit/test_phase7_comparison_unit.py::test_phase7_parse_llm_markdown_and_request_validation PASSED [ 75%]
tests/unit/test_phase7_comparison_unit.py::test_phase7_collect_repo_comparison_metrics_offline PASSED [ 75%]
tests/unit/test_phase7_comparison_unit.py::test_phase7_service_same_repo_rejected_and_shared_admission_cap PASSED [ 75%]
tests/unit/test_phase7_comparison_unit.py::test_phase7_service_abstention_and_completed_two_sided_run PASSED [ 76%]
tests/unit/test_phase7_comparison_unit.py::test_phase7_dual_leases_block_repo_locks_and_unconsumed_stream_releases_without_gc PASSED [ 76%]
tests/unit/test_phase7_comparison_unit.py::test_phase7_dependency_teardown_and_active_comparison_delete_409 PASSED [ 77%]
tests/unit/test_phase8_architecture_unit.py::test_normalize_repo_relative_path_rejects_traversal_and_unsafe_paths PASSED [ 77%]
tests/unit/test_phase8_architecture_unit.py::test_python_relative_multi_submodule_unresolved_and_root_escape PASSED [ 77%]
tests/unit/test_phase8_architecture_unit.py::test_multilanguage_extraction_js_ts_go_java_c_cpp PASSED [ 78%]
tests/unit/test_phase8_architecture_unit.py::test_java_wildcard_static_wildcard_unresolved_and_dedup PASSED [ 78%]
tests/unit/test_phase8_architecture_unit.py::test_cycle_edge_classification_all_topologies PASSED [ 79%]
tests/unit/test_phase8_architecture_unit.py::test_duplicate_dependency_aggregation_and_cyclic_dependencies PASSED [ 79%]
tests/unit/test_phase8_architecture_unit.py::test_graph_bounds_and_prefix_validation PASSED [ 80%]
tests/unit/test_phase8_architecture_unit.py::test_mermaid_generator_isolation_sanitization_and_bounds PASSED [ 80%]
tests/unit/test_phase8_architecture_unit.py::test_dependency_graph_api_and_repo_isolation_and_error_states PASSED [ 80%]
tests/unit/test_phase8_architecture_unit.py::test_dependency_graph_selectively_fetches_manifest_content_only PASSED [ 81%]
tests/unit/test_phase9_auth_unit.py::test_bcrypt_hashing_and_verification_bounds PASSED [ 81%]
tests/unit/test_phase9_auth_unit.py::test_jwt_access_and_refresh_claims_and_lifetimes PASSED [ 82%]
tests/unit/test_phase9_auth_unit.py::test_jwt_rejects_expired_tampered_wrong_issuer_and_none_alg PASSED [ 82%]
tests/unit/test_phase9_auth_unit.py::test_auth_schema_and_config_validation PASSED [ 83%]
tests/unit/test_phase9_auth_unit.py::test_public_vs_protected_routes_require_valid_access_jwt PASSED [ 83%]
tests/unit/test_phase9_auth_unit.py::test_service_layer_cross_user_isolation_and_anti_enumeration PASSED [ 83%]
tests/unit/test_rag_engine.py::test_normalize_user_query_and_bounds PASSED [ 84%]
tests/unit/test_rag_engine.py::test_phase5_settings_validators PASSED    [ 84%]
tests/unit/test_rag_engine.py::test_prompt_injection_hardening_and_untrusted_delimiters PASSED [ 85%]
tests/unit/test_rag_engine.py::test_combined_context_budget_for_long_history_oversized_query_and_max_context PASSED [ 85%]
tests/unit/test_rag_engine.py::test_exact_citation_validation_all_required_audit_cases PASSED [ 86%]
tests/unit/test_rag_engine.py::test_parse_answer_citations_ignores_source_index_labels_and_json_slices PASSED [ 86%]
tests/unit/test_rag_engine.py::test_ollama_llm_client_acomplete_and_error_mapping PASSED [ 86%]
tests/unit/test_rag_engine.py::test_ollama_llm_client_astream_yields_tokens_and_usage PASSED [ 87%]
tests/unit/test_rag_engine.py::test_retriever_guards_and_zero_unit_ready_behavior PASSED [ 87%]
tests/unit/test_rag_engine.py::test_rag_service_abstains_deterministically_when_retrieval_empty PASSED [ 88%]
tests/unit/test_rag_engine.py::test_retriever_prunes_redundant_nested_docstring_spans PASSED [ 88%]
tests/unit/test_rag_engine.py::test_extract_clean_snippet_preserves_head_and_tail PASSED [ 88%]
tests/unit/test_rag_engine.py::test_citation_provenance_rejects_retrieved_but_budget_excluded_chunks_across_rest_and_sse PASSED [ 89%]
tests/unit/test_rag_engine.py::test_reliable_token_budget_exact_and_conservative_fallback_cases PASSED [ 89%]
tests/unit/test_rag_engine.py::test_source_header_metadata_prompt_injection_hardening PASSED [ 90%]
tests/unit/test_rag_engine.py::test_prompt_injection_hardening_developer_chatml_nested_and_nl_comments PASSED [ 90%]
tests/unit/test_rag_engine.py::test_benchmark_code_level_scoring_rejects_irrelevant_same_file_chunks_and_checks_no_evidence PASSED [ 91%]
tests/unit/test_security_audit.py::test_validate_github_token_valid PASSED [ 91%]
tests/unit/test_security_audit.py::test_validate_github_token_injections_rejected PASSED [ 91%]
tests/unit/test_security_audit.py::test_httpx_redirect_blocks_non_https_and_unauthorized_hosts PASSED [ 92%]
tests/unit/test_security_audit.py::test_git_clean_clone_url_never_contains_credentials PASSED [ 92%]
tests/unit/test_security_audit.py::test_git_ephemeral_auth_config_and_cleanup PASSED [ 93%]
tests/unit/test_security_audit.py::test_git_clone_redacts_secrets_in_cli_args_and_exceptions PASSED [ 93%]
tests/unit/test_security_audit.py::test_settings_default_backend_host_is_loopback PASSED [ 94%]
tests/unit/test_security_audit.py::test_test_database_requires_a_separate_target_and_credentials PASSED [ 94%]
tests/unit/test_security_audit.py::test_production_rejects_placeholder_database_passwords[database_url] PASSED [ 94%]
tests/unit/test_security_audit.py::test_production_rejects_placeholder_database_passwords[database_url_sync] PASSED [ 95%]
tests/unit/test_security_audit.py::test_git_fallback_rejects_symlinks_junctions_and_outside_paths PASSED [ 95%]
tests/unit/test_security_audit.py::test_real_git_checkout_limits_and_cleanup PASSED [ 96%]
tests/unit/test_security_audit.py::test_windows_handle_lifecycle_single_close_exceptions_early_exit_and_reuse PASSED [ 96%]
tests/unit/test_url_validator.py::test_valid_github_urls PASSED          [ 97%]
tests/unit/test_url_validator.py::test_invalid_scheme_rejected PASSED    [ 97%]
tests/unit/test_url_validator.py::test_unsupported_host_rejected PASSED  [ 97%]
tests/unit/test_url_validator.py::test_path_traversal_and_smuggling_rejected PASSED [ 98%]
tests/unit/test_url_validator.py::test_custom_port_and_credentials_rejected PASSED [ 98%]
tests/unit/test_url_validator.py::test_ip_blocking_ipv4_ipv6_and_mapped PASSED [ 99%]
tests/unit/test_url_validator.py::test_dns_rebinding_private_ip_blocked PASSED [ 99%]
tests/unit/test_url_validator.py::test_redirect_validation_rules PASSED  [100%]

============================ 236 passed in 28.42s ==============================
End: 2026-12-17T23:10:38+05:30 ExitCode: 0
```

---

## 3. Focused Phase 11 & Phase 9 PostgreSQL 16 Integration Tests

```text
Verified target DB: repomind_test | role: repomind_test_role | container_pg_port: 5432 | host_port: 55432 | version: PostgreSQL 16.16 on x86_64-pc-linux-musl
Start: 2026-12-17T23:11:14+05:30
Command: pytest -v -p no:cacheprovider tests/integration/test_phase11_api_hardening_integration.py tests/integration/test_phase9_auth_and_isolation_integration.py
============================= test session starts =============================
platform win32 -- Python 3.11.0, pytest-8.3.4, pluggy-1.7.0 -- C:\Users\kittu\OneDrive\Documents\RepoMind\backend\venv\Scripts\python.exe
rootdir: C:\Users\kittu\OneDrive\Documents\RepoMind\backend
configfile: pytest.ini
plugins: anyio-4.16.0, langsmith-0.16.9, asyncio-0.24.0
asyncio: mode=Mode.AUTO, default_loop_scope=function
collecting ... collected 7 items

tests/integration/test_phase11_api_hardening_integration.py::test_pg_auth_rate_limiting_concurrency_and_failure_scenarios PASSED [ 14%]
tests/integration/test_phase11_api_hardening_integration.py::test_pg_health_exposure_and_per_user_isolation_with_rate_limits PASSED [ 28%]
tests/integration/test_phase11_api_hardening_integration.py::test_pg_malformed_and_oversized_login_fallback_isolation PASSED [ 42%]
tests/integration/test_phase11_api_hardening_integration.py::test_pg_two_stage_login_timeout_disconnect_chunked_and_quota PASSED [ 57%]
tests/integration/test_phase9_auth_and_isolation_integration.py::test_migration_0011_upgrade_downgrade_preserves_legacy_data PASSED [ 71%]
tests/integration/test_phase9_auth_and_isolation_integration.py::test_phase9_auth_lifecycle_and_token_validation_pg PASSED [ 85%]
tests/integration/test_phase9_auth_and_isolation_integration.py::test_phase9_same_repo_independence_and_full_idor_isolation_pg PASSED [100%]

============================= 7 passed in 15.40s ==============================
End: 2026-12-17T23:11:37+05:30 ExitCode: 0
```

---

## 4. Full Sequential Isolated PostgreSQL 16 Integration Suite

```text
Start: 2026-12-17T23:11:37+05:30
Command: pytest -v -p no:cacheprovider tests/integration
============================= test session starts =============================
platform win32 -- Python 3.11.0, pytest-8.3.4, pluggy-1.7.0 -- C:\Users\kittu\OneDrive\Documents\RepoMind\backend\venv\Scripts\python.exe
rootdir: C:\Users\kittu\OneDrive\Documents\RepoMind\backend
configfile: pytest.ini
plugins: anyio-4.16.0, langsmith-0.16.9, asyncio-0.24.0
asyncio: mode=Mode.AUTO, default_loop_scope=function
collecting ... collected 64 items

tests/integration/test_agents_integration.py::test_phase6_agents_e2e_routing_rag_bypass_stream_and_crud PASSED [  1%]
tests/integration/test_agents_integration.py::test_phase6_agents_error_status_mapping_and_interrupted_recovery PASSED [  3%]
tests/integration/test_agents_integration.py::test_migration_0007_upgrade_downgrade_roundtrip PASSED [  4%]
tests/integration/test_deletion_and_concurrency_integration.py::test_deletion_failure_before_pg_intent_leaves_repo_and_vectors_intact PASSED [  6%]
tests/integration/test_deletion_and_concurrency_integration.py::test_chromadb_cleanup_failure_marks_delete_failed_and_allows_idempotent_retry PASSED [  7%]
tests/integration/test_deletion_and_concurrency_integration.py::test_disconnect_releases_lock_on_cancellation_and_errors PASSED [  9%]
tests/integration/test_deletion_and_concurrency_integration.py::test_startup_recovery_finishes_pending_deletions_across_boundaries PASSED [ 10%]
tests/integration/test_deletion_and_concurrency_integration.py::test_deletion_blocked_while_embedding_sync_holds_lock PASSED [ 12%]
tests/integration/test_deletion_and_concurrency_integration.py::test_deletion_blocked_while_ingestion_holds_lock PASSED [ 14%]
tests/integration/test_deletion_and_concurrency_integration.py::test_sync_analyze_and_competing_deletion_blocked_while_deletion_holds_lock PASSED [ 15%]
tests/integration/test_embeddings_integration.py::test_real_bge_small_model_repository_indexing_and_retrieval PASSED [ 17%]
tests/integration/test_embeddings_integration.py::test_incremental_embedding_unchanged_changed_and_stale_cleanup PASSED [ 18%]
tests/integration/test_embeddings_integration.py::test_interrupted_embedding_and_partial_failure_recovery PASSED [ 20%]
tests/integration/test_embeddings_integration.py::test_embeddings_api_validation_concurrency_reset_and_disconnect PASSED [ 21%]
tests/integration/test_phase11_api_hardening_integration.py::test_pg_auth_rate_limiting_concurrency_and_failure_scenarios PASSED [ 23%]
tests/integration/test_phase11_api_hardening_integration.py::test_pg_health_exposure_and_per_user_isolation_with_rate_limits PASSED [ 25%]
tests/integration/test_phase11_api_hardening_integration.py::test_pg_malformed_and_oversized_login_fallback_isolation PASSED [ 26%]
tests/integration/test_phase11_api_hardening_integration.py::test_pg_two_stage_login_timeout_disconnect_chunked_and_quota PASSED [ 28%]
tests/integration/test_phase6_audit_remediation_integration.py::test_a1_a2_a4_pg_persistence_and_grounding_states PASSED [ 29%]
tests/integration/test_phase6_audit_remediation_integration.py::test_b1_sse_disconnect_cancels_cleanly_at_all_five_stages PASSED [ 31%]
tests/integration/test_phase6_audit_remediation_integration.py::test_b1_b4_early_lifecycle_cancellation_timeouts_and_races PASSED [ 32%]
tests/integration/test_phase6_audit_remediation_integration.py::test_b2_active_run_deletion_conflict_and_concurrent_completion PASSED [ 34%]
tests/integration/test_phase6_audit_remediation_integration.py::test_b3_api_agent_and_rag_share_inference_semaphore PASSED [ 35%]
tests/integration/test_phase6_audit_remediation_integration.py::test_b4_complete_run_timeout_across_stages_and_b5_sanitization PASSED [ 37%]
tests/integration/test_phase6_audit_remediation_integration.py::test_migration_0008_to_0009_grounding_invariant_and_roundtrip PASSED [ 39%]
tests/integration/test_phase6_audit_remediation_integration.py::test_blocker4_repository_deletion_vs_active_agent_execution PASSED [ 40%]
tests/integration/test_phase6_audit_remediation_integration.py::test_a4_adversarial_persisted_classifications_in_pg PASSED [ 42%]
tests/integration/test_phase6_audit_remediation_integration.py::test_b1_comprehensive_sse_lifecycle_and_cancellation_resistant_drain PASSED [ 43%]
tests/integration/test_phase6_audit_remediation_integration.py::test_b1_b2_atomic_admission_cap_and_pg_row_lock_contention PASSED [ 45%]
tests/integration/test_phase6_audit_remediation_integration.py::test_a4_audit_eight_probes_persisted_in_pg_and_api PASSED [ 46%]
tests/integration/test_phase6_audit_remediation_integration.py::test_b1_in_process_terminal_recovery_retry_and_non_overwrite_in_pg PASSED [ 48%]
tests/integration/test_phase6_audit_remediation_integration.py::test_b1_atomic_admission_slots_and_unconsumed_prepared_streams PASSED [ 50%]
tests/integration/test_phase6_audit_remediation_integration.py::test_b1_shutdown_defers_engine_disposal_while_tracked_task_alive PASSED [ 51%]
tests/integration/test_phase6_shutdown.py::test_startup_recovers_only_running_markers_after_concurrent_completion PASSED [ 53%]
tests/integration/test_phase7_comparison_integration.py::test_migration_0010_upgrade_downgrade_roundtrip_and_constraints PASSED [ 54%]
tests/integration/test_phase7_comparison_integration.py::test_phase7_e2e_comparison_citations_and_on_delete_set_null PASSED [ 56%]
tests/integration/test_phase7_comparison_integration.py::test_phase7_running_comparison_blocks_repo_delete_409_and_startup_recovers PASSED [ 57%]
tests/integration/test_phase8_architecture_integration.py::test_phase8_e2e_python_dependency_graph_isolation_and_error_handling PASSED [ 59%]
tests/integration/test_phase8_architecture_integration.py::test_phase8_pg_manifest_selective_load_java_wildcards_and_cycle_bridge PASSED [ 60%]
tests/integration/test_phase9_auth_and_isolation_integration.py::test_migration_0011_upgrade_downgrade_preserves_legacy_data PASSED [ 62%]
tests/integration/test_phase9_auth_and_isolation_integration.py::test_phase9_auth_lifecycle_and_token_validation_pg PASSED [ 64%]
tests/integration/test_phase9_auth_and_isolation_integration.py::test_phase9_same_repo_independence_and_full_idor_isolation_pg PASSED [ 65%]
tests/integration/test_rag_integration.py::test_conversation_cascade_and_code_unit_set_null PASSED [ 67%]
tests/integration/test_rag_integration.py::test_real_bge_rag_retrieve_ask_stream_and_history_crud PASSED [ 68%]
tests/integration/test_rag_integration.py::test_no_evidence_abstention_stale_vectors_and_ownership_rejection PASSED [ 70%]
tests/integration/test_rag_integration.py::test_bounded_sql_history_query_on_long_conversation PASSED [ 71%]
tests/integration/test_rag_integration.py::test_rag_error_status_mapping_400_404_409_503_504 PASSED [ 73%]
tests/integration/test_rag_integration.py::test_rest_and_sse_citation_provenance_budget_exclusion PASSED [ 75%]
tests/integration/test_rag_integration.py::test_migration_0006_conservative_backfill_and_downgrade_roundtrip PASSED [ 76%]
tests/integration/test_repositories_api.py::test_connect_invalid_url_rejected PASSED [ 78%]
tests/integration/test_repositories_api.py::test_rest_ingestion_stores_content_and_parses_code_units PASSED [ 79%]
tests/integration/test_repositories_api.py::test_failed_blob_retrieval_reports_error PASSED [ 81%]
tests/integration/test_repositories_api.py::test_git_fallback_ingestion_and_parsing PASSED [ 82%]
tests/integration/test_repositories_api.py::test_private_repo_authorization_and_token_errors PASSED [ 84%]
tests/integration/test_repositories_api.py::test_large_repository_file_count_cap PASSED [ 85%]
tests/integration/test_repository_audit.py::test_duplicate_ingestion_rejected_409 PASSED [ 87%]
tests/integration/test_repository_audit.py::test_invalid_token_format_rejected_400 PASSED [ 89%]
tests/integration/test_repository_audit.py::test_recover_interrupted_ingestions PASSED [ 90%]
tests/integration/test_repository_audit.py::test_token_masking_in_api_response PASSED [ 92%]
tests/integration/test_repository_audit.py::test_incremental_hash_tracking_and_malformed_isolation PASSED [ 93%]
tests/integration/test_repository_audit.py::test_alembic_schema_and_tables_exist PASSED [ 95%]
tests/integration/test_repository_audit.py::test_analyze_rejected_409_during_ingestion_and_lock PASSED [ 96%]
tests/integration/test_repository_audit.py::test_concurrent_analyze_calls_do_not_duplicate_code_units PASSED [ 98%]
tests/integration/test_repository_audit.py::test_duplicate_file_paths_constraint_enforced_and_prechecked PASSED [100%]

======================= 64 passed in 161.63s (0:02:41) ========================
End: 2026-12-17T23:14:26+05:30 ExitCode: 0
```

---

## 5. Isolated PostgreSQL 16 Alembic Verification

```text
Start: 2026-12-17T23:14:26+05:30
INFO  [alembic.runtime.migration] Context impl PostgresqlImpl.
INFO  [alembic.runtime.migration] Will assume transactional DDL.
0011_phase9_users (head)
INFO  [alembic.runtime.migration] Context impl PostgresqlImpl.
INFO  [alembic.runtime.migration] Will assume transactional DDL.
No new upgrade operations detected.
End: 2026-12-17T23:14:29+05:30 ExitCode: 0
```
