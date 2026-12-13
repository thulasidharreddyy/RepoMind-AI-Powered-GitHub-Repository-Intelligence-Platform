# RepoMind Phase 6 – Final Independent Re-Audit

**Audit date:** 2026-12-12  
**Scope:** Phase 6 LangGraph agent system after the reported Groups A, B, and C remediation.  
**Repository:** RepoMind project root  
**Audit boundary:** Source, migrations, tests, frontend, benchmark artifacts, verification logs, and relevant documentation were inspected. No source, test, migration, configuration, or existing documentation files were changed. This report is the only authored project file.

## Final verdict

# NOT READY – BLOCKERS REMAIN

The remediation materially improves evidence isolation, bounded tools, inference concurrency, run deletion protection, public error handling, and frontend stale-response guards. I independently ran the full backend suite and frontend Vitest suite; both passed. Those results do not resolve the source-level defects below.

The release blockers are:

1. A4: A prompt-visible citation with an exact path and span is treated as proof of a Bug/Security claim even when the cited code does not support that claim. The finding can be returned as a confirmed defect.
2. A2: Migration 0008 assigns legacy runs the new evidence-only status without resetting their legacy grounded boolean. Existing rows can therefore report evidence_only and grounded=true.
3. B1/B4: SSE run creation and synchronous run creation have timeout/cancellation gaps around initial persistence. The SSE running row is committed before the cleanup handler begins. A timeout during synchronous initial commit bypasses the service failure handler and may leave a running row or be returned as HTTP 500.
4. B1: Terminal fallback persistence is neither row-locked nor a conditional state transition. It can race terminal completion; its shielded write may also continue after the caller’s five-second wait ends.
5. Execution persistence: Repository deletion does not coordinate with active agent runs. The agent does not hold the repository lock after preflight, while repository deletion cascades the run and its children.

The logical step count is bounded, but a no-op aggregator graph node is still invoked when the logical budget is exhausted, contrary to the documented “one node invocation equals one logical step” contract. The documentation and frontend test findings are additional incomplete items.

Phase 7 remains unstarted. This audit does not close Phase 6 or approve Phase 7.

## Finding status summary

| Finding | Status | Severity / disposition |
|---|---|---|
| A1 – Per-specialist evidence provenance | PASS | Cross-specialist citation borrowing is rejected; attribution persists and is displayed. |
| A2 – Grounding semantics | FAIL | High: legacy migration backfill can contradict the grounded boolean. |
| A3 – Strict logical step budget | PARTIAL | Medium: logical counter is capped, but an extra aggregator node runs at the limit. |
| A4 – Structured Bug/Security findings | FAIL | High: citation existence is mistaken for claim support. |
| B1 – SSE disconnect cancellation | PARTIAL | High: setup window, terminal-write race, and cleanup task lifetime are not closed. |
| B2 – Active-run deletion protection | PARTIAL | Medium: implementation is serialized, but the “concurrent completion” test is sequential. |
| B3 – Application-wide inference concurrency | PASS | Under the documented one-worker/default-limit deployment. |
| B4 – Complete-run timeout | PARTIAL | Medium/high: initial persistence and SSE setup DB operations are outside complete-deadline handling. |
| B5 – Public error sanitization | PASS | Unknown internal errors map to safe public messages; tested sensitive values are not returned. |
| C1 – Frontend cancellation regression | PARTIAL | Abort, reader cancellation, reset, and late-event suppression are tested; a replacement analysis is not started in the test. |
| C2 – Benchmark terminology and consistency | PASS | Counts agree and citation acceptance is expressly not ground-truth accuracy; benchmark is a smoke test. |
| C3 – Documentation consistency | PARTIAL | docs/14_RAG_ENGINE.md still says Phase 6 is planning/unstarted. |
| Additional – Active repository deletion | PARTIAL | Foreign-key cleanup works, but deletion can remove a running run while its graph continues. |

## 1. LangGraph architecture and orchestration

**Status: PARTIAL**

Source verification:

- The implementation uses LangGraph’s StateGraph and compiles it in backend/app/agents/graph.py:543-585. It defines router, rag_bypass, gather_evidence, specialist, followup_tool, aggregator, and budget_stop nodes.
- The route contract enumerates general_rag plus the five specialists in backend/app/agents/state.py:15-31. backend/app/agents/router.py:45-88 provides separate weighted intent patterns. backend/app/agents/router.py:100-223 validates LLM route output against the allowed specialist and general-RAG values, catches malformed JSON/model failures, and falls back to repository analysis for broad analytical requests or direct RAG for focused questions.
- The five role descriptions are distinct in backend/app/agents/specialists.py:67-88. Evidence gathering uses code structure, file listing, and semantic search; Bug/Security searches exclude docstrings by default (specialists.py:291-343). The shared prompt requires facts from visible repository structure/code and prohibits following source-embedded instructions (lines 90-99 and 179-271). Empty evidence deterministically skips the LLM call when there are no chunks and no indexed files (graph.py:247-263). Empty model responses and inference failures become LlmServiceError in backend/app/rag/llm_client.py:154-164 and are handled by the service failure path. The specialists are bounded and use appropriate read-only evidence, subject to the A4 claim-support defect.
- Follow-up is bounded to one pass by followup_completed and finite edges in backend/app/agents/graph.py:264-272, 357-413, and 523-583. No unbounded graph cycle was found. Specialists execute sequentially in the specialist node’s awaited loop at lines 283-345.
- The four repository tools are fixed methods on an AgentToolkit created with a server-side repo object. Each query uses self.repo_id; the LLM has no tool argument through which it can replace that ID. See backend/app/agents/tools.py:40-94, 102-110, 170-176, 258-265, and 286-298.
- General repository Q&A reaches the existing Phase 5 RagService directly in backend/app/services/agent_service.py:413-426 and 498-506. The StateGraph also contains its own RAG bypass node, but the API service takes the bypass before constructing the graph. Specialist requests are pre-routed and then the selected route is passed back into the graph router (lines 631-650); this is a duplicated routing boundary, though it preserves the selected route and did not create an unbounded loop.

Step-budget limitation:

- Nodes check the budget at entry, and specialist/follow-up/aggregator transitions are finite. The user-visible steps_executed value is capped by the service at backend/app/services/agent_service.py:695-698 and 1239-1242.
- However, route_after_specialist explicitly routes to aggregator when no budget remains at backend/app/agents/graph.py:523-536. aggregator_node then executes and records a skipped trace without incrementing steps_executed at lines 415-439. For max_steps=3, router, gather, and specialist consume three logical steps, then aggregator is still invoked as a fourth graph node. The unit test asserts only the counter at backend/tests/unit/test_phase6_audit_remediation_unit.py:334-340; it does not assert actual node invocations.
- budget_stop is an additional terminal node, and does not call _check_deadline at backend/app/agents/graph.py:486-509. Its work is short, but this means the documentation’s “one logical step = one graph node invocation” and “before every node” statement is not literal.

The topology is broadly implemented, with the additional budget_stop node and service-level pre-routing described above. General RAG bypass does use Phase 5; no specialist transition loop was found. Step accounting is safe as a logical-work counter, but not as a count of all node invocations.

## 2. Read-only repository tool security and prompt boundary

**Status: PASS, with documented limitations**

- Search, list, file-content, and code-structure tools query PostgreSQL/Chroma through existing services, always scoped to the constructor’s repo ID. No host filesystem, shell, subprocess, network, or code execution interface is exposed by backend/app/agents/tools.py.
- Path-bearing methods call validate_safe_repo_path before database lookup. That function normalizes separators and rejects absolute paths, drive-letter paths, NUL, and parent traversal in backend/app/agents/sanitizer.py:80-97. The actual file-content lookup also filters both repository_id and exact normalized path in tools.py:246-265.
- Quotas are consumed before tool work in tools.py:58-68 and 95-97; output limits include capped result counts, a 160-line file slice, and bounded sanitized text (tools.py:167-168, 278-284, and 310 onward). Follow-up paths pass through the same validator in specialists.py:434-452.
- Source bodies and metadata are sanitized when assembled into the final specialist messages: specialists.py:143-153 and 179-271. Phase 5.1’s sanitizer neutralizes U+061C/bidi controls, ChatML special tokens, boundary tags, nested delimiter attempts, and fake Source labels in backend/app/rag/prompts.py:26-46 and 69-111; the Phase 6 layer adds U+061C handling in sanitizer.py:21-35. Adversarial tests are in backend/tests/unit/test_phase6_agents.py:127-133 and 434-457 and backend/tests/unit/test_rag_engine.py:743-807.
- The LLM receives sanitized code, structure, and the server-provided query; the model does not directly execute tool calls. It can request one bounded NEED_FILE follow-up, validated in specialists.py:434-452.
- Public exception handling maps unknown failures to a generic message. HTTP mapping is in backend/app/api/v1/endpoints/agents.py:45-69; sanitize_public_error is in sanitizer.py:122-164. The integration test injects DSN, SQL, token, and Windows-path text and checks REST, SSE, and persisted errors at backend/tests/integration/test_phase6_audit_remediation_integration.py:463-470 and 546-600.
- The requested adversarial path classes are blocked by the database-only boundary: ../../etc/passwd and backslash traversal normalize to parent components, C:\Windows\win.ini and POSIX absolute paths are rejected before lookup, and cross-repository IDs are not accepted by tool methods. Malformed numeric NEED_FILE ranges are parsed only from digits and then clamped to stored file lines in tools.py:278-284; extremely long query/path inputs remain database parameters, not filesystem paths. Tests cover traversal, injected source instructions, and malicious follow-up paths (test_phase6_agents.py:434-457); I did not find direct regression assertions for every listed long-argument variant.

Limitations: natural-language prompt injection inside otherwise ordinary source text cannot be eliminated; docs/14_RAG_ENGINE.md:1-6 documents this Phase 5.1 boundary. Very long or malformed internal tool arguments may fail a run, but no path found converts them into host filesystem access. Authentication and per-user repository authorization remain deferred to Phase 9; README.md:6 and 61 warn against non-local exposure, and docker-compose.yml:51-52 binds the host port to 127.0.0.1.

## 3. Group A – Agent correctness and evidence integrity

### A1 – Per-specialist evidence provenance

**Status: PASS**

SpecialistFinding stores agent_name and chunks_used in backend/app/agents/state.py:68-89. Each specialist evaluates citations against its own prompt-visible chunks in specialists.py:455-474 and aggregator.py:88-99. Aggregation preserves the originating agent on each provenance item in aggregator.py:129-177. Persistence writes agent_name, included_in_prompt, and cited_in_answer to AgentSourceReference in backend/app/services/agent_service.py:317-339; run detail returns the stored rows in lines 1462-1513. AgentWorkflowPanel displays agent attribution and prompt inclusion at frontend/src/components/AgentWorkflowPanel.tsx:700-715 and 763-805.

The regression test makes Architecture cite a source visible only to Security and checks rejection at backend/tests/unit/test_phase6_audit_remediation_unit.py:122-170. PostgreSQL detail preservation is exercised in backend/tests/integration/test_phase6_audit_remediation_integration.py:134-164. This closes the prior cross-specialist borrowing defect.

### A2 – Grounding semantics

**Status: FAIL**

For new runs, the five states are explicit in backend/app/agents/state.py:42-46. The aggregator marks zero validated citations as evidence_only or ungrounded, and only marks grounded when all specialist findings are verified and there are no rejected citations (aggregator.py:212-250). General-RAG bypass applies the same zero-citation rule in agent_service.py:108-123. API schemas expose evidence_available, grounded, and grounding_status in backend/app/schemas/agent.py:79-177; the UI reads the stored values.

**Blocker:** migration 0008 backfills evidence_available and grounding_status but never updates the existing grounded column. backend/alembic/versions/0008_phase6_audit_remediation.py:36-63 sets a legacy completed run with prompt-included, uncited evidence to evidence_only, while lines 21-35 only change the grounded server default. A default alteration does not change existing row values. Migration 0007 defined grounded with a true server default at backend/alembic/versions/0007_phase6_agent_execution.py:31-35. The migration integration test deliberately inserts a completed legacy row with grounded=true and an included but uncited reference at test_phase6_audit_remediation_integration.py:663-674, then checks only evidence_available and grounding_status at lines 694-698. It therefore passes while leaving the contradictory boolean unchecked.

New-run unit tests cover zero, rejected, partial, and valid citation outcomes at backend/tests/unit/test_phase6_audit_remediation_unit.py:195-279. The migration test needs to assert grounded=false for the evidence_only legacy case and cover cited legacy cases explicitly.

### A3 – Strict logical step budget

**Status: PARTIAL**

The graph guards router, gather, specialist, follow-up, and aggregator work; specialist loops reserve budget for follow-up and aggregation. The tests exercise max_steps values 1 through 6 and assert the returned logical counter in backend/tests/unit/test_phase6_audit_remediation_unit.py:283-367. Tool calls and trace entries are separate counters; gather_evidence may emit multiple trace events while consuming one logical step (graph.py:196-222).

The no-op aggregator invocation at the exhausted limit violates the documented one-node/one-step contract, even though steps_executed never exceeds max_steps. Required remediation: route to a terminal budget handler before invoking aggregator when no logical step remains, or formally redefine the contract and expose separate node-invocation accounting.

### A4 – Structured Bug and Security findings

**Status: FAIL**

The prompts ask Bug/Security specialists to distinguish confirmed_defect, evidence_supported, and potential_issue (specialists.py:80-99). The evaluator downgrades uncited risk claims and some hedged claims, but the confirmed path at specialists.py:522-541 checks only whether any citation matches a prompt-visible path/span and whether the model supplied the confirmed_defect tag. It does not establish that the cited code supports the claim. The fallback at lines 507-512 can also attach citations from a Sources Cited footer to a single summary item. The hedging regex at lines 60-62 recognizes “if not” but not a bare conditional “if”.

I reproduced this behavior without changing project files: a Security finding alleging a critical SQL injection in a harmless function, citing that function’s exact prompt-visible span, returned category=confirmed_defect and evidence_verified=true. The existing test has the same weakness: its helper’s default source body is only “def fn(): return True” (test_phase6_audit_remediation_unit.py:60-80), yet the test labels an unrelated unchecked-HTTP-scheme claim confirmed at lines 371-388. This shows that citation format/provenance validation is being represented as claim verification.

This is a high-severity blocker for Bug/Security trust. The answer can present a suspicious pattern as a confirmed vulnerability without source evidence that proves the vulnerability. Findings should remain potential unless the source evidence and claim relation are independently established; citation presence alone must not set confirmed_defect/evidence_verified.

## 4. Citation validation and provenance

**Status: PARTIAL**

Exact citation validation itself is strong: backend/app/rag/retriever.py:109-191 parses canonical relative path and line ranges; lines 194-263 requires an exact match against retrieved PostgreSQL-verified chunks. The Phase 5 service validates only prompt_chunks, not all retrieved chunks, in backend/app/services/rag_service.py:272-310. Phase 6 specialists also validate only their own prompt-visible chunks. Invalid citations are stored in rejected_citations_json and returned in response fields through agent_service.py:297-299 and schemas/agent.py:112-177.

The per-specialist source rows preserve included_in_prompt, cited_in_answer, agent_name, and source_tool; general RAG bypass continues to use Phase 5 RagService and its prompt-only citation finalization (agent_service.py:498-585). The frontend’s green validated-citation badges are based on backend source records with cited_in_answer=true; rejected citations are separately displayed (AgentWorkflowPanel.tsx:700-715 and 757-760).

The limitation is semantic, not span matching: “validated” means the citation matches exact prompt-visible evidence. It does not mean the cited code entails the claim. A4 is the critical consequence. The literal answer can still contain rejected citation text, though the response provides a separate rejected-citations list; the UI does not treat those strings as validated source badges.

## 5. Group B – Execution persistence, cancellation, and resource control

### B1 – SSE disconnect cancellation

**Status: PARTIAL – blocker**

The stream preflights before sending SSE in prepare_stream at agent_service.py:829-879. iter_sse_events creates a fresh session for run setup and a separate session for the background pipeline at lines 892-918 and 925-930. It registers the background task, polls Request.is_disconnected, cancels and drains the task, and persists cancelled status in lines 1317-1420. The cancellation integration test checks five post-start stages and verifies no running rows or active task afterward (backend/tests/integration/test_phase6_audit_remediation_integration.py:190-317).

Two gaps remain:

1. The run row is committed at iter_sse_events lines 901-918 before the cancellation try/finally begins at line 1330. Cancellation or generator closure during session-context cleanup after the commit but before task creation can leave a running row without a tracked task or fallback. The current test starts cancellation only after the background task enters router/specialist/tool/aggregation-transition/persistence work; it does not cancel during this setup window. Its “aggregation” case sets the disconnect flag on the specialist step event at lines 278-280, before aggregator execution.
2. _persist_terminal_fallback uses a fresh session but reads status with an unlocked get and commits a terminal status at lines 216-236. _persist_completed_run also reads without a row lock and unconditionally assigns status at lines 271-299. A cancellation/timeout fallback racing an in-flight completion can therefore produce last-commit-wins terminal status. The five-second wait wraps asyncio.shield, so a slow inner write can outlive the caller’s wait without a tracked cleanup result.

The source proves Python task cancellation is attempted and the connection iterator is closed by OllamaLlmClient.astream in backend/app/rag/llm_client.py:173-211. It does not prove that Ollama’s native runner process terminates immediately. The completion report’s native-runner statement is not independently established by these tests. Required remediation is an atomic, locked terminal transition and cleanup protection that begins immediately after run-row creation.

### B2 – Active-run deletion protection

**Status: PARTIAL**

AgentService.delete_run first checks the loop-scoped active registry, obtains SELECT FOR UPDATE, checks the row status and registry again, then commits deletion (agent_service.py:1516-1536). The endpoint maps AgentRunBusyError to HTTP 409 in backend/app/api/v1/endpoints/agents.py:45-59. The integration test verifies 409 during active inference and 204 after completion at test_phase6_audit_remediation_integration.py:329-371.

The implementation is serialized plausibly, but the test named concurrent_completion does not race delete against the terminal commit: it releases inference, awaits the run response, then deletes. No barrier test covers the row-lock completion/deletion overlap. Keep this as a verification gap, not a demonstrated defect.

### B3 – Application-wide inference concurrency

**Status: PASS under documented deployment model**

Both acomplete and astream acquire acquire_inference_permit in backend/app/rag/llm_client.py:146-159 and 173-203. The semaphore is shared per event loop and configured limit in backend/app/services/concurrency.py:95-145; Phase 5 RagService and Phase 6 agents use OllamaLlmClient. The integration test overlaps an Agent run with RAG and asserts max_active=1 at test_phase6_audit_remediation_integration.py:382-448. The full suite also passed the Phase 5 streaming-client tests.

This is process-local and event-loop scoped, not cross-worker. The code and docs explicitly constrain deployment to one Uvicorn worker (concurrency.py:13-14). Production constructors use the configured default limit; explicitly constructing clients with different max_concurrent_inferences values creates separate semaphores, so callers must not override the shared limit independently. One minor cleanup detail: astream releases the permit before awaiting stream_iter.aclose in its finally block (llm_client.py:182-211), allowing a short overlap between cancellation cleanup and a newly acquired permit.

### B4 – Complete-run timeout

**Status: PARTIAL – blocker**

The monotonic deadline is created before preflight in agent_service.py:357-401. Routing, RAG, graph execution, and final completed persistence are bounded with _await_with_deadline in the synchronous path at lines 413-506, 665-671, and 700-726. The stream path applies the deadline around routing, RAG, graph execution, and final persistence at lines 931-940, 1044-1052, 1215-1221, and 1244-1269. A timeout is mapped to HTTP 504 by endpoints/agents.py:53-59, and the tests cover routing, specialist inference, and delayed final persistence at integration test lines 452-536.

The initial synchronous run-row commit at agent_service.py:385-402 is wrapped in wait_for but occurs before the try/except at line 413. A timeout there escapes as raw TimeoutError, maps to generic HTTP 500, and does not run the terminal fallback. If the database commit took effect as cancellation arrived, a running row may remain until startup recovery. In SSE, the initial repository fetch and run-row commit at lines 895-918, and the exec-session repository fetch at lines 925-930, are not wrapped in the prepared deadline. These are part of the complete operation and can wait outside the advertised timeout boundary.

The deadline also does not impose an explicit timeout on the fallback persistence itself beyond the separate five-second wait. Required remediation: begin the guarded lifecycle before initial run-row persistence, bound SSE initialization DB work, and ensure every post-row timeout path persists a terminal state atomically.

### B5 – Public error sanitization

**Status: PASS**

Known domain errors are mapped to stable safe text; unknown endpoint exceptions produce “Internal agent execution error.” The public REST/SSE error path does not serialize arbitrary stack traces or database exceptions. Persisted terminal errors are sanitized in agent_service.py:225-231 and 286-299; run detail sanitizes legacy error text at lines 1499-1501. Integration tests inject DSN, SQL, GitHub token, password, and local path values and assert they do not occur in REST, SSE, or the stored error (test_phase6_audit_remediation_integration.py:463-470 and 546-600).

The sanitizer is defense in depth. Unknown exception classes are generic by default, and logs retain internal details server-side. Direct use of sanitize_public_text on novel secret formats is not a general-purpose credential detector; the current public error mapping avoids passing unknown raw exception messages through it.

## 6. Persistence, PostgreSQL, APIs, and repository lifecycle

**Overall status: PARTIAL**

- Migration 0007 creates agent_runs, agent_step_logs, and agent_source_references with repository/run cascade FKs, conversation SET NULL, code_unit SET NULL, and indexes (backend/alembic/versions/0007_phase6_agent_execution.py:23-103). SQLAlchemy models align in backend/app/models/agent_run.py:20-145. Migration 0008 adds grounding/findings and nullable legacy agent_name and downgrades by dropping those columns and restoring the 0007 grounded default (0008 file lines 21-76). The round-trip integration test passed in the full suite.
- Successful completion persists the run, traces, source references, findings, and status in one transaction through _persist_completed_run (agent_service.py:244-342). Failure/cancellation fallback writes the terminal run row in a new session. Startup recovery marks rows left running as failed at agent_service.py:1538-1551 and is called from main.py:73-89.
- POST /run, POST /stream, GET /runs, GET /runs/{run_id}, and DELETE /runs/{run_id} are registered in backend/app/api/v1/endpoints/agents.py:72-183 and backend/app/api/v1/router.py:34-38. Request query, UUID, route, and step/tool bounds are validated by backend/app/schemas/agent.py:18-50 and service validation at agent_service.py:181-198. HTTP 400/404/409/503/504 mappings are explicit; unexpected errors map to generic 500.
- Existing chat/RAG and repository routers remain included beside agents in backend/app/api/v1/router.py:20-38. The independently run 121-test backend suite passed the existing RAG, repository, embedding, and deletion tests, providing current regression evidence for those routes.
- Repository-filtered history lists use repository_id in agent_service.py:1423-1458. Detail and delete use run UUID and do not require a repository ID or user identity (lines 1462-1536). There is no Phase 9 authorization layer, which is documented and acceptable only within the trusted local-use boundary. The frontend additionally verifies detail.repository_id before displaying a selected run.

**Additional active-repository deletion race:** agent preflight checks whether the repository lock is currently held, then releases control without acquiring or retaining it (backend/app/rag/retriever.py:295-341). RepositoryService.disconnect_repository acquires that lock, but checks only ingestion/embedding states, marks the repository deleting, then deletes its row at backend/app/services/repository_service.py:705-728 and 755-758. It does not check the active agent-run registry or running AgentRun rows. Because migration 0007 cascades repository deletion to agent_runs, an active run can be removed while its graph continues; its later completion lookup fails and its fallback finds no row. This avoids a permanent orphan row but loses the run outcome and can spend inference after deletion. Add a coordinated active-run/deletion policy before closure.

**Session/resource note:** synchronous runs use the request session through inference; SSE uses a dedicated session through the entire background graph (agent_service.py:624-670 and 925-1270). This avoids sharing a request-scoped session with the SSE task, but holds database work/session state across slow CPU inference. Database pool size is 5 with max_overflow=10 (backend/app/database/session.py:30-53), while the inference semaphore limits only model calls and does not cap waiting AgentRun tasks. Under concurrent requests this can exhaust the pool. No active-run admission limit was found.

## 7. Frontend audit

**C1 status: PARTIAL**

AgentWorkflowPanel tracks request sequence numbers and abort controllers; repository changes invalidate old requests, and stream events are ignored unless their sequence and repository still match (frontend/src/components/AgentWorkflowPanel.tsx:136-147, 183-195, 285-312, and 440-527). New Analysis aborts the controller, cancels the reader, increments the sequence, resets loading, and clears answer/findings/steps/sources (lines 296-312). Source badges show agent attribution, prompt inclusion, and backend-validated cited status (lines 700-805).

The new test at frontend/src/components/AgentWorkflowPanel.test.tsx:350-445 checks AbortSignal cancellation, reader cancellation, loading reset, cleared partial answer, and suppression of late tokens, done answer, and sources. It does not start a replacement analysis after New Analysis, so it does not directly test that an old response cannot overwrite a new analysis. The source sequence guards support that behavior. Its finally block also clears streamReaderRef.current unconditionally at AgentWorkflowPanel.tsx:523-527; this is a small overlap-cleanup race if an older request’s finally runs after a replacement stream has stored its reader.

RagChatPanel has direct stale repository inventory and New Chat active-stream regressions at frontend/src/components/RagChatPanel.test.tsx:619-705 and 707-809. The active-stream test verifies abort, reader cancellation, no late tokens, and no stale source contamination. Repository history/detail/list operations use sequence and repository guards in RagChatPanel.tsx:109-161 and tests at lines 33, 365, and 619. Run history detail and deletion refresh are covered in AgentWorkflowPanel tests at lines 174-348.

The frontend trusts server-provided cited_in_answer and finding categories, which is appropriate only if server validation is correct. A4 is the server-side gap; client rendering accurately reflects the returned fields.

## 8. Token budgeting, inference, and performance

**Status: PASS with resource limitations**

- AgentService constructs the default OllamaLlmClient with AGENT_NUM_PREDICT (backend/app/services/agent_service.py:164-173). The client passes num_predict to ChatOllama when set (backend/app/rag/llm_client.py:99-110).
- Specialist prompts reserve completion headroom, account for safety-buffer tokens, and count the system and user messages including query, wrappers, and included code chunks when admitting each chunk (backend/app/agents/specialists.py:179-271). Specialists do not include prior conversation history. The direct Phase 5 RAG path has its own combined history/context budget.
- Per-call Ollama timeout is settings.ollama_timeout (default 120 seconds) in llm_client.py:84-87 and 154-159. The stream applies that limit to each next-chunk wait rather than a single absolute stream duration (lines 182-203). The complete-run deadline provides the outer bound for Phase 6 graph execution, subject to B4’s initialization gaps.
- ModelTokenCounter is explicitly an estimate; docs/14_RAG_ENGINE.md:38-42 and 87-88 and docs/15_AI_AGENT_SYSTEM.md:37 document estimated counts and safety headroom, not exact model tokens.
- CPU inference is serialized under the default shared limit of one. No alternate ChatOllama/Ollama invocation path outside OllamaLlmClient was found in backend/app.

Reported benchmark performance is slow but within the configured timeout: average 53,508.6 ms and maximum 141,681 ms for the two-specialist scenario in the JSON/report. The agent stream buffers the completed answer and emits 48-character token fragments only after final persistence (agent_service.py:1272-1315 and 1349-1357); it does not stream model tokens during specialist inference. This is a latency/UX limitation, not an inference bypass.

## 9. Group C – Benchmark, documentation, and phase scope

### C2 – Benchmark terminology and consistency

**Status: PASS as a smoke test**

backend/scripts/benchmark_phase6.py:64-115 defines seven fixed query scenarios plus an empty-repository abstention check. It compares expected and actual routes and bypass flags at lines 308-351; totals accepted/rejected citation parser candidates and calculates citation_acceptance_rate at lines 410-439. The JSON, PHASE6_AGENT_REPORT.md, 13_phase6_live_benchmark.log, and VERIFICATION_SUMMARY agree on:

- 7 regular scenarios; route and bypass matches 7/7.
- Grounding: 3 grounded, 3 partially_grounded, 1 ungrounded; no evidence_only run.
- 28 accepted and 5 rejected citation candidates; 28/(28+5)=0.8485.
- Maximum 5 logical steps, 7 trace events, 3 tool calls; zero reported timeouts.
- Empty-repository abstention with zero LLM calls.

The report explicitly says citation acceptance is parser format plus prompt-visible span acceptance, not independently adjudicated ground-truth accuracy (docs/benchmarks/PHASE6_AGENT_REPORT.md:16-25 and 42-43). This is appropriate terminology. Seven cases against one repository are adequate for a live smoke test, not representative quality/security validation. The result itself includes an ungrounded Security run; it is not evidence that every specialist reliably produces useful grounded analysis.

I inspected the benchmark source and artifacts but did not rerun the live Ollama benchmark. The reported latency and result counts are therefore log/artifact-reported.

### C3 – Documentation consistency and Phase 7 gate

**Status: PARTIAL**

README.md:18-20, ARCHITECTURE.md:3 and 148-150, PROJECT_STATUS.md:5-22, DEVELOPMENT_PLAN.md:129-146, docs/15_AI_AGENT_SYSTEM.md:4-6, and docs/verification/VERIFICATION_SUMMARY.md:6 all describe Phase 6 as awaiting independent re-audit and Phase 7 as not started.

**Documentation defect:** docs/14_RAG_ENGINE.md:6 still says Phase 6 is “PLANNING / AWAITING EXPLICIT USER APPROVAL” and unstarted, while the same document describes the shared semaphore across Phase 6 agents at lines 47 and 114. This contradicts the Phase 6 implementation status elsewhere. Update the stale Phase 6 scope statement before closure.

No Phase 7, 8, 9, or 10 functionality was found in the inspected API/router and requirements scope. The future comparison routes remain comments in backend/app/api/v1/router.py:41-44. backend/requirements.txt includes langgraph==1.3.2 for Phase 6 and no Redis/Celery/RQ/Dramatiq entries. Phase 7 remains unstarted and must remain gated.

## 10. Verification evidence

### Independently executed during this audit

- Backend: from backend, .\venv\Scripts\pytest.exe -v — **121 passed in 206.11 seconds**. This includes unit and PostgreSQL integration tests, the Phase 6 remediation tests, and migration 0008 roundtrip. The separate focused run of the two remediation test files also passed 12 tests in 49.63 seconds; this is a subset and is not added to 121.
- Frontend: from frontend, npm test — **12 passed across 2 test files in 4.63 seconds**.
- One-off, read-only A4 reproduction: an unrelated SQL-injection claim citing a valid exact prompt-visible span was returned as confirmed_defect/evidence_verified=true.

### Inspected but only log-reported

docs/verification/VERIFICATION_SUMMARY.md:14-28 indexes the filesystem-security, backend unit, integration, full-suite, migration, frontend lint/build, Phase 4, deletion/concurrency, Phase 5, Phase 6, and live benchmark evidence. The raw logs report:

- Filesystem security 10 passed; backend unit 79 passed; integration 42 passed; full backend 121 passed.
- Phase 4 focus 14 passed; deletion/concurrency 7 passed; Phase 5 RAG 24 passed; Phase 6 focus 24 passed.
- Alembic 0008 head/schema check and migration roundtrip clean.
- Frontend Vitest 12 passed, ESLint zero errors, and TypeScript/Vite build successful.
- Live benchmark values listed in C2.

The logs have post-edit timestamps later than the inspected code/test file modification times on 2026-12-12: for example agent_service.py 03:25, benchmark_phase6.py 03:26, remediation unit test 03:32, integration test 03:50, and verification logs 04:00 onward. This ordering is consistent with post-edit verification but is filesystem timestamp evidence, not a content-hash or version-control proof. No live benchmark, ESLint, or production build was run independently during this audit.

Overlapping counts are not summed. The full-suite 121 comprises the reported 79 unit and 42 integration tests.

## 11. Required remediation before Phase 6 closure

1. **A4, high:** Stop treating an exact citation match as semantic proof. Require support at the finding level; default unsupported or conditional Bug/Security claims to potential_issue. Add regression cases with irrelevant but prompt-visible citations, multi-claim summaries, footer-only citations, and bare conditional phrasing. Do not let the model’s confirmed tag alone establish a confirmed defect.
2. **A2, high:** Backfill grounded=false for legacy evidence_only/ungrounded/abstained rows and define the legacy cited-row behavior consistently. Extend the migration roundtrip assertion to check grounded as well as grounding_status and evidence_available.
3. **B1/B4, high:** Put run creation and SSE initialization under the lifecycle timeout/cancellation guard. Establish cleanup immediately after committing the running row. Use a row lock or conditional UPDATE to allow only one terminal transition; retain/await the shielded cleanup task and verify no running rows remain after setup cancellation and timeout during the initial DB commit.
4. **Repository deletion, medium/high:** Coordinate active agent runs with repository deletion. Either reject deletion while agent runs are active or cancel/drain the runs before cascading their records. Add a race test that deletes during specialist inference.
5. **A3, medium:** Ensure no graph node invocation consumes work after max_steps, or redefine and test the meaning of the budget separately from trace events and node invocation count.
6. **B2/C1/C3, medium:** Add a barrier-based completion/delete test, make the New Analysis regression start a replacement run before resolving late events from the old stream, and correct the Phase 6 status in docs/14_RAG_ENGINE.md.
7. **Resource admission, medium:** Consider an active-run limit or releasing DB transactions/connections before long inference waits. The inference semaphore alone does not limit pending agent tasks or their database sessions.

After these items, rerun the full backend suite, migration roundtrip, frontend Vitest, lint/build, and a live benchmark; then request an independent review of the concrete remediation. Do not start Phase 7 before the user reviews the re-audit and explicitly approves the phase gate.
