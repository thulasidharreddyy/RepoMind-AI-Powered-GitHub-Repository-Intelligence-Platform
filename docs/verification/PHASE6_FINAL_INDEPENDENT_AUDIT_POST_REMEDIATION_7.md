# RepoMind Phase 6 independent audit after Remediation 7

**Verdict — NOT READY**

15 December 2026 · Phase 6 remains open. Phase 7 remains unstarted.

The two previous SSE failures passed independent full-route replays. The previous redirect examples also produced the intended classifications. One release blocker remains in A4. Python assignment expressions and loop targets can overwrite a parameter with a fixed destination while both the specialist and aggregator still verify that destination as externally controlled. All **142 focused tests passed in 16.80 seconds**.

## A4 blocker — Stale parameter provenance after rebinding

I evaluated the following synthetic chunk with two separate claims sharing `[app/go.py:1-6]`. I also executed the function with an identity stub for `RedirectResponse` to check the actual operand on each branch.

~~~python
def go(url, local):
    external = url
    (url := "/home")
    if local:
        return RedirectResponse(url)
    return RedirectResponse(external)
~~~

The first claim named `url` on line 5. The second named `external` on line 6. In all four variants below, calling `go("dynamic", True)` returned `"/home"` and calling `go("dynamic", False)` returned `"dynamic"`. Only line 3 changed. Both evaluation stages returned the same classifications.

| Line 3 | Fixed claim on line 5 | Dynamic claim on line 6 | Aggregate |
| --- | --- | --- | --- |
| `url = "/home"` | potential_issue, false | confirmed_defect, true | partially_grounded |
| `fixed = url = "/home"` | potential_issue, false | confirmed_defect, true | partially_grounded |
| `(url := "/home")` | **confirmed_defect, true** | confirmed_defect, true | grounded |
| `for url in ("/home",): pass` | **confirmed_defect, true** | confirmed_defect, true | grounded |

**Cause.** The installed parser reported `named_expression` and `for_statement` for the failing writes. The assignment collector at lines 605–643 records neither binding. Exact operation selection succeeds at lines 1087–1104. When the selected operand is resolved, lines 741–776 find no recorded write and return the identifier. Lines 784–788 accept its presence in the original parameter list as evidence of external input. The aggregator runs the same evaluation again, preserving the false confirmation. A bounded validator can safely leave an unsupported binding unverified. Here it gives the claim its strongest classification. [Specialist](../../backend/app/agents/specialists.py) · [Aggregator](../../backend/app/agents/aggregator.py)

**Prior audit controls.** I replayed the previous appendix through both stages. The explicit `redirect` versus `RedirectResponse` conflict, wrong-line references, a conflicting quoted destination and a multiple-line ambiguity stayed unverified. The genuinely dynamic operation verified. For `url, status = "/home", 302`, the fixed and dynamic claims retained separate classifications and the aggregate was partially grounded. The new counterexamples select the correct call and fail during operand resolution.

**Closure criterion.** For the two failing variants, require the fixed claim to be unverified, the dynamic claim to remain verified, and the pair to be partially grounded at both stages.

## B1 — SSE, repeated cancellation and shutdown

I drove the registered FastAPI stream route with the previous audit's ASGI harness and the normal five-second SSE drain. The harness used a blocked response send, a resistant model double, the real inference semaphore and the installed SQLAlchemy session exit protocol with a blocked close double. I extended the final observation to await release by the pipeline and acquire the repository lock.

| Observation | Model timeout then disconnect | Agent timeout during session exit then disconnect |
| --- | --- | --- |
| Response returned with child alive | 1 slot, 1 reader, 1 tracked task | 1 slot, 1 reader, 1 tracked task |
| Lease releases and exclusive lock | 0 per lease, lock rejected, inference permit held | 0 per lease, lock rejected |
| After bounded application shutdown | Child live, engine retained | Close task live, engine retained |
| After completion | 0 slots, readers and tasks, permit free, lock acquired | 0 slots, readers and tasks, lock acquired |
| Final release count | Exactly 1 per lease | Exactly 1 per lease |

The disconnect-before-timeout control also retained ownership until completion. In all three cases the session double recorded `running` followed by `cancelled`. The independently executed regression at lines 360 onward of `test_phase6_sse_response.py` additionally cancelled the tracked owner twice and checked task states, both leases, the lock and disposal before releasing the child.

**Source evidence.** The LLM client's deadlines now run on the invoking task at lines 146–159 and 186–192. The service joins immediate deadline children and shields the complete session exit at lines 460–502. The initialization, execution and terminal-write sessions use this exit protocol. Stream completion releases leases through the registered owner, and shutdown retains resources when the drain reports survivors. [LLM client](../../backend/app/rag/llm_client.py) · [Agent service](../../backend/app/services/agent_service.py) · [Concurrency](../../backend/app/services/concurrency.py) · [Lifespan](../../backend/app/main.py)

## Previously resolved protections

- **Vector reads.** I cancelled both `run_agent` and `prepare_stream` during a real retriever preflight with a blocked count thread. In all four cases one slot, one reader and one tracked task remained after cancellation and the exclusive lock was rejected. For a short read the worker finished before disposal. For a read held beyond the ten-second application drain the store stayed open and the engine remained available. After worker exit the counts reached zero and a subsequent shutdown completed disposal. Vector count, embedding and similarity query enter the ownership scope at retriever lines 336 and 412–423. [Retriever](../../backend/app/rag/retriever.py) · [Read owner](../../backend/app/services/concurrency.py)
- **FastAPI teardown.** With cyclic GC disabled and strong references retained, a session-close exception and cancellation both returned immediately to zero slots, readers and tasks. Each unused lease was released once, repeat close preserved the counts, the writer lock succeeded and the session recorded zero commits. The success control recorded a completed run. The route registers explicit cleanup on its dependency exit stack at lines 131–143 and 170–186. [Agent endpoints](../../backend/app/api/v1/endpoints/agents.py) · [Database dependency](../../backend/app/database/session.py)
- **Startup recovery.** I paused health check, update, commit and session exit in the registered ASGI lifespan and sent requests to both agent endpoints. Both returned 503 at every pause. Offline database, update error, commit error, cancellation and exit failure produced startup failure with zero preflight calls. Update and commit errors propagated and were logged. Successful retries with one and zero matched rows reached preflight on both routes after startup completed. Lines 55–116 of the lifespan close admission before the database wait and open it after recovery session exit. [Lifespan](../../backend/app/main.py) · [Recovery](../../backend/app/services/agent_service.py)

## Execution record and limits

**Executed during this audit** from `backend/` with Python 3.11.0, FastAPI 0.115.5, Starlette 0.41.3, Uvicorn 0.32.1 and pytest 8.3.4:

~~~powershell
.\venv\Scripts\python.exe -B -c "import os,sys; from dotenv import dotenv_values; from importlib.metadata import version; print(sys.version.split()[0], *(p+'='+version(p) for p in ('fastapi','starlette','uvicorn','pytest'))); print('TEST_DATABASE_URL configured' if os.environ.get('TEST_DATABASE_URL',dotenv_values('.env').get('TEST_DATABASE_URL')) else 'TEST_DATABASE_URL unset')"
.\venv\Scripts\python.exe -B -m pytest -q -p no:cacheprovider --tb=short tests/unit/test_phase6_agents.py tests/unit/test_phase6_audit_remediation_unit.py tests/unit/test_phase6_shutdown.py tests/unit/test_phase6_sse_response.py tests/unit/test_phase6_stream_teardown.py tests/unit/test_phase6_vector_ownership.py tests/unit/test_rag_engine.py
~~~

The seven-file selection passed **142 tests in 16.80 seconds**, exit 0. The supplementary route, parser, evidence, startup, vector and teardown probes ran as PowerShell here-strings piped to `.\venv\Scripts\python.exe -B -`. Their observations are separate from the pytest count. The exact A4 reproduction appears below.

**Historical results.** Remediation 7 reported 142 passes in 17.27 seconds. The previous independent audit reported 117 passes in 43.24 seconds before the fixes. [Remediation 7](PHASE6_FINAL_REMEDIATION_7.md) · [Previous audit and replay scripts](PHASE6_FINAL_INDEPENDENT_AUDIT_POST_REMEDIATION_6.md)

**Verification gaps.** The configuration check returned `TEST_DATABASE_URL unset`. PostgreSQL integration, row-lock races, persistence and database-backed API round trips were unexecuted. The audit used offline doubles for sessions, model and storage. Live Ollama benchmarks and unrelated suites were excluded. The application drain is bounded on its single event loop. A surviving thread can outlast its wrapper during final interpreter teardown, and restart reconciliation covers committed running markers only.

**Workspace.** The audit added only `docs/verification/PHASE6_FINAL_INDEPENDENT_AUDIT_POST_REMEDIATION_7.md`. SHA-256 comparisons cover all 93 Python files under `backend/app` and `backend/tests`. Existing tracked and untracked work was preserved on `main` at `35f563157c3d7318d80726f13e9e1976ac20864e`. The index was empty and `git diff --check` exited 0 with line-ending warnings.

<details>
<summary>Reproduce the stale parameter classification from backend/</summary>

~~~powershell
@'
import tests.conftest
from tests.unit.test_phase6_audit_remediation_unit import (
    _chunk, ROUTE_SECURITY, evaluate_specialist_finding, aggregate_specialist_findings_detailed)
def evaluate(source, *hints):
    end = len(source.splitlines())
    chunk = _chunk('app/go.py', symbol='go', start=1, end=end, text=source)
    summary = '\n'.join(f'- [confirmed_defect] go allows open redirect {h} in [app/go.py:1-{end}].' for h in hints)
    f = evaluate_specialist_finding(agent_name=ROUTE_SECURITY, summary_markdown=summary, prompt_chunks=[chunk])
    a = aggregate_specialist_findings_detailed(findings=[f], all_evidence_chunks=[chunk], prompt_visible_chunks=[chunk])
    def results(stage):
        return [(item['category'], item['evidence_verified']) for item in stage.structured_findings]
    assert results(f)==results(a) and len(results(a))==len(hints)
    print(hints, results(a), f.grounding_status, a.grounding_status, a.grounded)
for write in ('url = "/home"', 'fixed = url = "/home"', '(url := "/home")', 'for url in ("/home",): pass'):
    src = f'''def go(url, local):
    external = url
    {write}
    if local:
        return RedirectResponse(url)
    return RedirectResponse(external)'''
    ns={'RedirectResponse': lambda value: value}
    exec(src,ns)
    print(write,'destinations',ns['go']('dynamic',True),ns['go']('dynamic',False))
    evaluate(src,'via `url` on line 5','via `external` on line 6')
'@ | .\venv\Scripts\python.exe -B -
~~~

</details>
