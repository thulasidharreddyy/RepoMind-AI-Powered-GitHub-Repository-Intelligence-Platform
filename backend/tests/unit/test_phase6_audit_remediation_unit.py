"""
RepoMind Unit Tests – Phase 6 Independent Audit Remediation (Groups A & B)
==========================================================================
Covers every deterministic blocker required by the Phase 6 audit remediation:
  - A1: Per-specialist evidence & citation provenance isolation
  - A2: Explicit grounding semantics (grounded / partially_grounded / evidence_only / ungrounded / abstained)
  - A3: Strict `steps_executed <= max_steps` invariant across max_steps=1,2,4,5,6 & aggregator limit
  - A4: Structured bug/security finding categories (`confirmed_defect`, `evidence_supported`, `potential_issue`) & uncertainty
  - B3: App-wide shared inference semaphore across Agent & RAG (concurrent, cancel waiter, exception, timeout)
  - B5: Sanitized public error messages stripping DSNs, SQL, paths, tokens & stack traces
"""

import asyncio
import uuid

from langchain_core.messages import AIMessage
import pytest

from app.agents.aggregator import (
    AGENT_ABSTENTION_TEXT,
    aggregate_specialist_findings_detailed,
)
from app.agents.graph import build_agent_graph
from app.agents.sanitizer import sanitize_public_error, sanitize_public_text
from app.agents.specialists import (
    _bound_value,
    _extract_chunk_ast_facts,
    _has_input,
    evaluate_specialist_finding,
)
from app.agents.state import (
    FINDING_CONFIRMED_DEFECT,
    FINDING_EVIDENCE_SUPPORTED,
    FINDING_POTENTIAL_ISSUE,
    GROUNDING_ABSTAINED,
    GROUNDING_EVIDENCE_ONLY,
    GROUNDING_GROUNDED,
    GROUNDING_PARTIAL,
    GROUNDING_UNGROUNDED,
    ROUTE_ARCHITECTURE,
    ROUTE_BUG_ANALYSIS,
    ROUTE_GENERAL_RAG,
    ROUTE_SECURITY,
    AgentState,
    SpecialistFinding,
)
from app.core.config import settings
from app.models.agent_run import AgentRun
from app.rag.llm_client import OllamaLlmClient
from app.rag.retriever import CodeRetriever
from app.rag.tokenizer import ModelTokenCounter
from app.rag.types import LlmServiceError, RagInputError, RetrievedChunk
from app.schemas.agent import normalize_agent_grounding
import app.services.agent_service as agent_service_mod
from app.services.agent_service import (
    AgentService,
    clear_terminal_recovery_state,
    drain_terminal_recovery_tasks,
    get_pending_terminal_recovery_count,
    get_unresolved_terminal_recoveries,
)
from app.services.concurrency import (
    AgentRunBusyError,
    ApplicationShuttingDownError,
    RepositoryBusyError,
    RepositoryInvalidStateError,
    RepositoryNotFoundError,
    begin_agent_shutdown,
    drain_all_agent_tasks,
    drain_lingering_agent_tasks,
    get_inference_semaphore,
    get_lingering_agent_task_count,
    get_reserved_agent_run_count,
    is_agent_shutdown_in_progress,
    register_lingering_agent_task,
    reserve_agent_run_slot,
    reset_agent_shutdown,
    reset_inference_semaphores,
)
from app.services.rag_service import RagService

pytestmark = pytest.mark.unit


def _chunk(
    path: str,
    start: int = 1,
    end: int = 15,
    symbol: str = "fn",
    text: str = "def fn():\n    return True",
) -> RetrievedChunk:
    return RetrievedChunk(
        rank=1,
        code_unit_id=uuid.uuid4(),
        file_path=path,
        language="python",
        unit_type="function",
        symbol_name=symbol,
        start_line=start,
        end_line=end,
        similarity_score=0.9,
        distance=0.1,
        document=text,
        snippet=text,
    )


@pytest.mark.parametrize(("claim", "body", "verified", "reason"), [
    ("open redirect", 'return RedirectResponse("/home")', False, "destination"),
    ("open redirect", 'target = "/home"\nreturn RedirectResponse(target)', False, "destination"),
    ("open redirect", 'target = url\nurl = "/home"\nreturn RedirectResponse(url)', False, "destination"),
    ("open redirect", 'return RedirectResponse(url="/home", headers=url)', False, "destination"),
    ("open redirect", 'target = url\nurl = "/home"\nreturn RedirectResponse(url=target)', True, None),
    ("open redirect", 'response.headers["Location"] = url', True, None),
    ("open redirect", 'if not is_safe_url(other): raise ValueError()\nreturn redirect(url)', True, None),
    ("open redirect", 'response = redirect(url)\nif not is_safe_url(url): raise ValueError()', True, None),
    ("open redirect", 'if is_safe_url(url): log(url)\nreturn redirect(url)', True, None),
    ("open redirect", 'if other:\n    if not is_safe_url(url): raise ValueError()\nreturn redirect(url)', True, None),
    ("open redirect", 'target = url\nif not is_safe_url(target): raise ValueError()\nreturn redirect(url)', False, "check"),
    ("open redirect", 'if is_safe_url(url): return redirect(url)', False, "check"),
    ("open redirect", 'if not is_safe_url(url): return\nelse: return redirect(url)', False, "check"),
    ("open redirect", 'if url.startswith("/") and not url.startswith("//"): return redirect(url)', False, "check"),
    ("open redirect", 'if url.startswith("/") and not other.startswith("//"): return redirect(url)', True, None),
    ("open redirect", 'if not is_safe_url(url): return redirect(url)', True, None),
    ("open redirect", 'if not is_safe_url(url): return\nurl = other\nreturn redirect(url)', True, None),
    ("command injection", 'subprocess.run("echo fixed", shell=True)', False, "command"),
    ("command injection", 'cmd = "echo fixed"\nsubprocess.run(args=cmd, shell=True, cwd=url)', False, "command"),
    ("command injection", 'cmd = "fixed"\nos.system(f"echo {cmd}")', False, "command"),
    ("command injection", 'os.system("echo {{}}".format(url))', False, "command"),
    ("command injection", 'os.system("echo {0}".format("fixed", url))', False, "command"),
    ("command injection", 'os.system("echo {}".format(url))', True, None),
    ("command injection", 'if urlparse(url).hostname not in {"example.com"}: return\nos.system(url)', True, None),
    ("command injection", 'cmd = url\nsubprocess.run(args=cmd, shell=True)', True, None),
    ("command injection", 'cmd = f"echo {url}"\nsubprocess.run(cmd, shell=True)', True, None),
    ("command injection", 'os.system("echo " + request.args["q"])', True, None),
    ("command injection", 'if url not in {"date", "whoami"}: return\nos.system(url)', False, "check"),
    ("SSRF", 'return requests.get("https://fixed.example", params=url)', False, "destination"),
    ("SSRF", 'return requests.get(url)', False, "request input"),
    ("SSRF", 'if ipaddress.ip_address(other).is_private: raise ValueError()\nreturn requests.get(url)', False, "request input"),
    ("SSRF", 'reply = requests.get(url)\nif ipaddress.ip_address(url).is_private: return', False, "request input"),
])
def test_a4_sink_inputs_and_order(claim, body, verified, reason):
    code = "def go(url, other, request):\n    " + body.replace("\n", "\n    ")
    result = evaluate_specialist_finding(
        agent_name=ROUTE_SECURITY,
        summary_markdown=f"- [confirmed_defect] go allows {claim} in [app/go.py:1-15].",
        prompt_chunks=[_chunk("app/go.py", symbol="go", text=code)],
    )
    finding, = result.structured_findings
    assert finding["category"] == (FINDING_CONFIRMED_DEFECT if verified else FINDING_POTENTIAL_ISSUE)
    assert finding["evidence_verified"] is verified
    if reason:
        assert reason in finding["uncertainty_note"].lower()


@pytest.mark.parametrize(("body", "guarded"), [
    ("return requests.request('GET', target)", False),
    ("if ipaddress.ip_address(other).is_private: raise ValueError()\nreturn requests.get(target)", False),
    ("reply = requests.get(target)\nif addr.is_private: return", False),
    ("if addr.is_private or addr.is_loopback: raise ValueError()\nreturn requests.get(url=target)", True),
    ("if addr.is_private and other: return\nreturn requests.get(target)", False),
    ("if addr.is_private: return\ntarget = request.args['other']\nreturn requests.get(target)", False),
    ("if addr.is_private: return\nrequests.get(target)\nreturn requests.get(request.args['next'])", False),
])
def test_a4_ssrf_guard_must_cover_the_fetched_input(body, guarded):
    code = (
        "def fetch(request, other):\n"
        "    url = request.args.get('url')\n"
        "    target = url\n"
        "    addr = ipaddress.ip_address(urlparse(url).hostname)\n    "
    ) + body.replace("\n", "\n    ")
    result = evaluate_specialist_finding(
        agent_name=ROUTE_SECURITY,
        summary_markdown="- [confirmed_defect] fetch permits SSRF via requests in [app/fetch.py:1-15].",
        prompt_chunks=[_chunk("app/fetch.py", symbol="fetch", text=code)],
    )
    finding, = result.structured_findings
    assert finding["category"] == (FINDING_POTENTIAL_ISSUE if guarded else FINDING_CONFIRMED_DEFECT)
    assert finding["evidence_verified"] is not guarded
    if guarded:
        assert "check" in finding["uncertainty_note"].lower()


def test_a4_shared_citation_proves_only_the_sql_claim():
    chunk = _chunk("app/go.py", symbol="go", text=(
        "def go(url):\n"
        "    cursor.execute(f'SELECT * FROM t WHERE id = {url}')\n"
        "    return RedirectResponse('/home')\n"
    ))
    finding = evaluate_specialist_finding(
        agent_name=ROUTE_SECURITY,
        summary_markdown=(
            "- [confirmed_defect] go allows SQL injection in [app/go.py:1-15].\n"
            "- [confirmed_defect] go allows open redirect in [app/go.py:1-15]."
        ),
        prompt_chunks=[chunk],
    )
    aggregate = aggregate_specialist_findings_detailed(
        findings=[finding], all_evidence_chunks=[chunk], prompt_visible_chunks=[chunk],
    )
    for stage in (finding, aggregate):
        assert [(f["category"], f["evidence_verified"]) for f in stage.structured_findings] == [
            (FINDING_CONFIRMED_DEFECT, True), (FINDING_POTENTIAL_ISSUE, False),
        ]


@pytest.mark.parametrize(("fixed", "dynamic"), [
    ("via `local_target` on line 4", "via `url` on line 5"),
    ("via local_target", "via url"),
    ("on line 4", "on line 5"),
    ("via `RedirectResponse(local_target)`", "via `RedirectResponse(url)`"),
])
def test_a4_shared_citation_binds_each_redirect_to_its_own_destination(fixed, dynamic):
    chunk = _chunk("app/go.py", end=5, symbol="go", text=(
        "def go(url, use_local):\n"
        '    local_target = "/home"\n'
        "    if use_local:\n"
        "        return RedirectResponse(local_target)\n"
        "    return RedirectResponse(url)"
    ))
    finding = evaluate_specialist_finding(
        agent_name=ROUTE_SECURITY,
        summary_markdown=(
            f"- [confirmed_defect] go allows open redirect {fixed} in [app/go.py:1-5].\n"
            f"- [confirmed_defect] go allows open redirect {dynamic} in [app/go.py:1-5]."
        ),
        prompt_chunks=[chunk],
    )
    aggregate = aggregate_specialist_findings_detailed(
        findings=[finding], all_evidence_chunks=[chunk], prompt_visible_chunks=[chunk],
    )
    for stage in (finding, aggregate):
        local, external = stage.structured_findings
        assert local["category"] == FINDING_POTENTIAL_ISSUE
        assert local["evidence_verified"] is False
        assert "destination" in local["uncertainty_note"].lower()
        assert external["category"] == FINDING_CONFIRMED_DEFECT
        assert external["evidence_verified"] is True
        assert external["uncertainty_note"] is None
        assert stage.grounding_status == GROUNDING_PARTIAL
    assert aggregate.grounded is False


@pytest.mark.parametrize(("write", "resolved_type"), [
    ('url = "/home"', "string"),
    ('fixed = url = "/home"', "string"),
    ('(url := "/home")', "string"),
    ('for url in ("/home",): pass', None),
    ('for url, *rest in (("/home",),): pass', None),
    ('url += "/home"', None),
    ('local and (url := "/home")', None),
])
def test_a4_rebinding_shadows_parameter_without_erasing_earlier_alias(write, resolved_type):
    chunk = _chunk("app/go.py", end=6, symbol="go", text=(
        "def go(url, local):\n"
        "    external = url\n"
        f"    {write}\n"
        "    if local:\n"
        "        return RedirectResponse(url)\n"
        "    return RedirectResponse(external)"
    ))
    scopes, _ = _extract_chunk_ast_facts(chunk)
    scope = next(scope for scope in scopes if scope.name == "go")
    local, external = (call.pos_args[0] for call in scope.calls)
    resolved = _bound_value(scope, local)
    assert (resolved.type if resolved is not None else None) == resolved_type
    assert not _has_input(scope, local, "redirect")
    assert _has_input(scope, external, "redirect")

    finding = evaluate_specialist_finding(
        agent_name=ROUTE_SECURITY,
        summary_markdown=(
            "- [confirmed_defect] go allows open redirect via `url` on line 5 in [app/go.py:1-6].\n"
            "- [confirmed_defect] go allows open redirect via `external` on line 6 in [app/go.py:1-6]."
        ),
        prompt_chunks=[chunk],
    )
    aggregate = aggregate_specialist_findings_detailed(
        findings=[finding], all_evidence_chunks=[chunk], prompt_visible_chunks=[chunk],
    )
    for stage in (finding, aggregate):
        local_finding, external_finding = stage.structured_findings
        assert local_finding["category"] == FINDING_POTENTIAL_ISSUE
        assert local_finding["evidence_verified"] is False
        assert external_finding["category"] == FINDING_CONFIRMED_DEFECT
        assert external_finding["evidence_verified"] is True
        assert stage.grounding_status == GROUNDING_PARTIAL
    assert aggregate.grounded is False


@pytest.mark.parametrize(("hint", "verified"), [
    ("", False),
    ("via RedirectResponse", False),
    ("to an arbitrary url", False),
    ("from the first RedirectResponse call using a user-provided url", False),
    ("via the url parameter", True),
    ("via local_target on line 45", False),
    ("via url on line 44", False),
    ("via use_local on line 45", False),
    ("for `use_local` on line 45", False),
    ('via `RedirectResponse("/home")` on line 45', False),
    ("on line 5", False),
    ("on lines 44-45", False),
    ("on lines 45 and 44", False),
    ("via url on line 45", True),
    ("via user-controlled input on line 45", True),
    ("(line 45)", True),
    ("on line 46", True),
])
def test_a4_redirect_location_and_operand_must_agree(hint, verified):
    chunk = _chunk("app/go.py", start=41, end=47, symbol="go", text=(
        "def go(url, use_local):\n"
        '    local_target = "/home"\n'
        "    if use_local:\n"
        "        return RedirectResponse(url=local_target, headers=url)\n"
        "    return RedirectResponse(\n"
        "        url=url\n"
        "    )"
    ))
    result = evaluate_specialist_finding(
        agent_name=ROUTE_SECURITY,
        summary_markdown=f"- [confirmed_defect] go allows open redirect {hint} in [app/go.py:41-47].",
        prompt_chunks=[chunk],
    )
    item, = result.structured_findings
    assert item["category"] == (FINDING_CONFIRMED_DEFECT if verified else FINDING_POTENTIAL_ISSUE)
    assert item["evidence_verified"] is verified
    if not verified:
        assert item["uncertainty_note"]


@pytest.mark.parametrize(("hint", "verified"), [
    ("via target", False),
    ("via target on line 3", False),
    ("via target on line 5", True),
    ("via redirect(target) on line 5", False),
    ("via Location header", True),
])
def test_a4_reused_redirect_operand_requires_a_specific_operation(hint, verified):
    chunk = _chunk("app/go.py", end=5, symbol="go", text=(
        "def go(url):\n"
        '    target = "/home"\n'
        "    response = redirect(target)\n"
        "    target = url\n"
        '    response.headers["Location"] = target'
    ))
    result = evaluate_specialist_finding(
        agent_name=ROUTE_SECURITY,
        summary_markdown=f"- [confirmed_defect] go allows open redirect {hint} in [app/go.py:1-5].",
        prompt_chunks=[chunk],
    )
    item, = result.structured_findings
    assert item["category"] == (FINDING_CONFIRMED_DEFECT if verified else FINDING_POTENTIAL_ISSUE)
    assert item["evidence_verified"] is verified
    if not verified:
        assert item["uncertainty_note"]


class _DummyChatModel:
    def __init__(self, responses):
        self._responses = list(responses)
        self.calls = []

    async def ainvoke(self, messages):
        self.calls.append(messages)
        reply = self._responses.pop(0) if self._responses else "Fallback NEED_FILE: app/x.py:1-5"
        return AIMessage(
            content=reply,
            usage_metadata={"input_tokens": 90, "output_tokens": 30, "total_tokens": 120},
        )


def _base_state(query: str, max_steps: int = 6, requested_agent: str = "auto", enable_multi: bool = False) -> AgentState:
    return {
        "repository_id": uuid.uuid4(),
        "repository_full_name": "org/remediation",
        "query": query,
        "requested_agent": requested_agent,
        "max_steps": max_steps,
        "max_tool_calls": 4,
        "enable_multi_agent": enable_multi,
        "max_specialists": 2 if enable_multi else 1,
        "steps_executed": 0,
        "tool_calls_count": 0,
        "step_budget_exhausted": False,
        "evidence_chunks": [],
        "chunk_source_tools": {},
        "specialist_findings": [],
        "prompt_visible_chunks": [],
        "source_provenance": [],
        "findings": [],
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "step_traces": [],
    }


def test_a1_per_specialist_provenance_and_cross_specialist_isolation():
    ch_arch = _chunk("app/core/router.py", 10, 30, symbol="route_req")
    ch_sec = _chunk("app/security/auth.py", 5, 25, symbol="check_token")
    ch_shared = _chunk("app/shared/config.py", 1, 20, symbol="Settings")

    # Case 1 & 2 & 3: Specialist A cites own chunk AND tries to cite B's exclusive chunk (`auth.py`)
    f_arch = SpecialistFinding(
        agent_name=ROUTE_ARCHITECTURE,
        summary_markdown="Routing flows via [app/core/router.py:10-30] and wrongly steals [app/security/auth.py:5-25].",
        chunks_used=[ch_arch],
    )
    f_sec = SpecialistFinding(
        agent_name=ROUTE_SECURITY,
        summary_markdown="[evidence_supported] Token validated at [app/security/auth.py:5-25].",
        chunks_used=[ch_sec],
    )
    res = aggregate_specialist_findings_detailed(
        findings=[f_arch, f_sec],
        all_evidence_chunks=[ch_arch, ch_sec],
        prompt_visible_chunks=[ch_arch, ch_sec],
    )
    # Cross-specialist citation `[app/security/auth.py:5-25]` MUST be rejected for architecture
    assert "[app/security/auth.py:5-25]" in res.rejected_citations
    assert res.grounding_status == GROUNDING_PARTIAL
    assert res.grounded is False
    by_agent_path = {(p.agent_name, p.chunk.file_path): p.chunk for p in res.provenance_sources}
    assert by_agent_path[(ROUTE_ARCHITECTURE, "app/core/router.py")].cited_in_answer is True
    assert by_agent_path[(ROUTE_SECURITY, "app/security/auth.py")].cited_in_answer is True

    # Case 3b: A cites ONLY B's exclusive evidence while B emits uncited text
    f_a_only_b = SpecialistFinding(
        agent_name=ROUTE_ARCHITECTURE,
        summary_markdown="Trying [app/security/auth.py:5-25].",
        chunks_used=[ch_arch],
    )
    f_b_none = SpecialistFinding(
        agent_name=ROUTE_SECURITY,
        summary_markdown="Generic prose without citation.",
        chunks_used=[ch_sec],
    )
    res_cross = aggregate_specialist_findings_detailed(
        findings=[f_a_only_b, f_b_none],
        all_evidence_chunks=[ch_arch, ch_sec],
        prompt_visible_chunks=[ch_arch, ch_sec],
    )
    assert res_cross.validated_citations_count == 0
    assert res_cross.grounding_status == GROUNDING_UNGROUNDED
    assert res_cross.grounded is False
    assert all(not p.chunk.cited_in_answer for p in res_cross.provenance_sources)

    # Case 4 & 5 & 6: Overlapping evidence (`ch_shared`) where only A cites it, plus fabricated path in B
    f_ov_a = SpecialistFinding(
        agent_name=ROUTE_ARCHITECTURE,
        summary_markdown="Uses [app/shared/config.py:1-20].",
        chunks_used=[ch_shared],
    )
    f_ov_b = SpecialistFinding(
        agent_name=ROUTE_SECURITY,
        summary_markdown="[potential_issue] Suspect fabricated [app/nonexistent.py:99-120].",
        chunks_used=[ch_shared],
    )
    res_ov = aggregate_specialist_findings_detailed(
        findings=[f_ov_a, f_ov_b],
        all_evidence_chunks=[ch_shared],
        prompt_visible_chunks=[ch_shared],
    )
    ov_map = {(p.agent_name, p.chunk.file_path): p.chunk for p in res_ov.provenance_sources}
    assert ov_map[(ROUTE_ARCHITECTURE, "app/shared/config.py")].cited_in_answer is True
    assert ov_map[(ROUTE_SECURITY, "app/shared/config.py")].cited_in_answer is False
    assert "[app/nonexistent.py:99-120]" in res_ov.rejected_citations
    assert [f["agent_name"] for f in res_ov.structured_findings] == [ROUTE_ARCHITECTURE, ROUTE_SECURITY]


def test_a2_grounding_semantics_explicit_states():
    ch1 = _chunk("app/a.py", 1, 12, symbol="func_a")
    ch2 = _chunk("app/b.py", 1, 12, symbol="func_b")

    # 1. Zero validated citations with evidence in prompt -> evidence_only (grounded=False)
    f_ev_only = SpecialistFinding(
        agent_name=ROUTE_ARCHITECTURE,
        summary_markdown="The module processes payloads dynamically.",
        chunks_used=[ch1],
    )
    res_ev = aggregate_specialist_findings_detailed(
        findings=[f_ev_only],
        all_evidence_chunks=[ch1],
        prompt_visible_chunks=[ch1],
    )
    assert res_ev.evidence_available is True
    assert res_ev.grounded is False
    assert res_ev.grounding_status == GROUNDING_EVIDENCE_ONLY
    assert res_ev.abstained is False
    assert "processes payloads dynamically" in res_ev.final_answer

    # 2. Zero validated citations + rejected citation -> ungrounded (grounded=False)
    f_ungr = SpecialistFinding(
        agent_name=ROUTE_SECURITY,
        summary_markdown="[confirmed_defect] Flaw in [app/fake.py:1-5].",
        chunks_used=[ch1],
    )
    res_ungr = aggregate_specialist_findings_detailed(
        findings=[f_ungr],
        all_evidence_chunks=[ch1],
        prompt_visible_chunks=[ch1],
    )
    assert res_ungr.evidence_available is True
    assert res_ungr.grounded is False
    assert res_ungr.grounding_status == GROUNDING_UNGROUNDED
    assert "[app/fake.py:1-5]" in res_ungr.rejected_citations

    # 3. Partial citation validation (1 finding/specialist supported, 1 uncited) -> partially_grounded
    f_p1 = SpecialistFinding(
        agent_name=ROUTE_ARCHITECTURE,
        summary_markdown="Router dispatches via [app/a.py:1-12].",
        chunks_used=[ch1],
    )
    f_p2 = SpecialistFinding(
        agent_name=ROUTE_SECURITY,
        summary_markdown="1. No validation check spotted without citation.",
        chunks_used=[ch2],
    )
    res_part = aggregate_specialist_findings_detailed(
        findings=[f_p1, f_p2],
        all_evidence_chunks=[ch1, ch2],
        prompt_visible_chunks=[ch1, ch2],
    )
    assert res_part.evidence_available is True
    assert res_part.grounded is False
    assert res_part.grounding_status == GROUNDING_PARTIAL
    assert res_part.validated_citations_count == 1

    # 4. Complete citation validation -> grounded=True
    f_full = SpecialistFinding(
        agent_name=ROUTE_ARCHITECTURE,
        summary_markdown="Verified flow in [app/a.py:1-12].",
        chunks_used=[ch1],
    )
    res_full = aggregate_specialist_findings_detailed(
        findings=[f_full],
        all_evidence_chunks=[ch1],
        prompt_visible_chunks=[ch1],
    )
    assert res_full.evidence_available is True
    assert res_full.grounded is True
    assert res_full.grounding_status == GROUNDING_GROUNDED
    assert res_full.validated_citations_count == 1

    # 5. Abstention -> abstained
    res_abs = aggregate_specialist_findings_detailed(
        findings=[],
        all_evidence_chunks=[],
        prompt_visible_chunks=[],
    )
    assert res_abs.abstained is True
    assert res_abs.evidence_available is False
    assert res_abs.grounded is False
    assert res_abs.grounding_status == GROUNDING_ABSTAINED
    assert res_abs.final_answer == AGENT_ABSTENTION_TEXT


@pytest.mark.asyncio
async def test_a3_strict_step_limits_invariant():
    ch1 = _chunk("app/core/service.py", 1, 20, symbol="Service")

    class _StepMockToolkit:
        def __init__(self):
            self.max_tool_calls = 4
            self.tool_calls_count = 0

        async def get_code_structure(self, **kwargs):
            self.tool_calls_count += 1
            return {
                "args": {},
                "analysis_summary": {"total_files": 1, "parsed_files": 1, "total_code_units": 1, "languages": {"python": 1}, "unit_types": {"function": 1}},
                "units": [],
                "latency_ms": 1,
                "summary": "1 unit",
            }

        async def list_files(self, **kwargs):
            self.tool_calls_count += 1
            return {"args": {}, "files": [{"path": "app/core/service.py", "language": "python", "is_binary": False}], "total_matching": 1, "latency_ms": 1, "summary": "1 file"}

        async def search_code(self, **kwargs):
            self.tool_calls_count += 1
            return {"args": {}, "chunks": [ch1], "latency_ms": 1, "summary": "1 hit"}

        async def get_file_content(self, **kwargs):
            self.tool_calls_count += 1
            return {"args": kwargs, "chunk": ch1, "found": True, "latency_ms": 1, "summary": "slice"}

    counter = ModelTokenCounter(model_name="non-qwen-fallback", force_fallback=True)

    # 1. max_steps=1 -> terminates right after router, zero tool/LLM calls
    tk1 = _StepMockToolkit()
    llm1 = _DummyChatModel(["Unused"])
    g1 = build_agent_graph(toolkit=tk1, llm_client=OllamaLlmClient(model="qwen2.5:3b", chat_model=llm1), token_counter=counter)
    r1 = await g1.ainvoke(_base_state("explain the architecture", max_steps=1), config={"recursion_limit": 8})
    assert r1["steps_executed"] == 1 <= 1
    assert r1["step_budget_exhausted"] is True
    assert tk1.tool_calls_count == 0
    assert len(llm1.calls) == 0

    # 2. max_steps=2 -> router + gather_evidence, terminates before specialist LLM call
    tk2 = _StepMockToolkit()
    llm2 = _DummyChatModel(["Unused"])
    g2 = build_agent_graph(toolkit=tk2, llm_client=OllamaLlmClient(model="qwen2.5:3b", chat_model=llm2), token_counter=counter)
    r2 = await g2.ainvoke(_base_state("explain the architecture", max_steps=2), config={"recursion_limit": 8})
    assert r2["steps_executed"] == 2 <= 2
    assert r2["step_budget_exhausted"] is True
    assert len(llm2.calls) == 0

    # 3. max_steps=3 -> specialist runs step 3; graph routes straight to END without invoking aggregator!
    tk3 = _StepMockToolkit()
    llm3 = _DummyChatModel(["Flow in [app/core/service.py:1-20]."])
    g3 = build_agent_graph(toolkit=tk3, llm_client=OllamaLlmClient(model="qwen2.5:3b", chat_model=llm3), token_counter=counter)
    r3 = await g3.ainvoke(_base_state("explain the architecture", max_steps=3), config={"recursion_limit": 8})
    assert r3["steps_executed"] == 3 <= 3
    assert r3["step_budget_exhausted"] is True
    r3_nodes = [t.node_name for t in r3["step_traces"]]
    assert "aggregator" not in r3_nodes
    assert "budget_stop" not in r3_nodes

    # 4. Composite specialist with max_steps=4 -> specialist 1 runs (3), skips specialist 2 to preserve aggregator (4)
    tk4 = _StepMockToolkit()
    llm4 = _DummyChatModel(["Architecture uses [app/core/service.py:1-20].", "Should not run sec"])
    g4 = build_agent_graph(toolkit=tk4, llm_client=OllamaLlmClient(model="qwen2.5:3b", chat_model=llm4), token_counter=counter)
    r4 = await g4.ainvoke(_base_state("explain architecture and audit security", max_steps=4, enable_multi=True), config={"recursion_limit": 10})
    assert r4["steps_executed"] == 4 <= 4
    assert len(llm4.calls) == 1
    assert any("Skipped secondary specialist" in t.summary for t in r4["step_traces"])
    r4_nodes = [t.node_name for t in r4["step_traces"]]
    assert "aggregator" in r4_nodes
    assert "budget_stop" not in r4_nodes

    # 5. Follow-up tool exhaustion at max_steps=5 -> NEED_FILE disabled cleanly, completes <= 5
    tk5 = _StepMockToolkit()
    llm5 = _DummyChatModel(["Overview in [app/core/service.py:1-20]. NEED_FILE: app/other.py:1-10"])
    g5 = build_agent_graph(toolkit=tk5, llm_client=OllamaLlmClient(model="qwen2.5:3b", chat_model=llm5), token_counter=counter)
    r5 = await g5.ainvoke(_base_state("explain the architecture", max_steps=5), config={"recursion_limit": 10})
    assert r5["steps_executed"] <= 5
    assert len(llm5.calls) == 1

    # 6. Normal maximum execution max_steps=6 -> completes cleanly <= 6
    tk6 = _StepMockToolkit()
    llm6 = _DummyChatModel(["Clear overview citing [app/core/service.py:1-20]."])
    g6 = build_agent_graph(toolkit=tk6, llm_client=OllamaLlmClient(model="qwen2.5:3b", chat_model=llm6), token_counter=counter)
    r6 = await g6.ainvoke(_base_state("explain the architecture", max_steps=6), config={"recursion_limit": 12})
    assert r6["steps_executed"] == 4 <= 6
    assert r6["step_budget_exhausted"] is False
    assert r6["grounded"] is True
    assert r6["grounding_status"] == GROUNDING_GROUNDED


def test_a2_grounding_normalization_invariant():
    assert normalize_agent_grounding(
        evidence_available=True,
        grounded=True,
        grounding_status=GROUNDING_EVIDENCE_ONLY,
        abstained=False,
    ) == (False, GROUNDING_EVIDENCE_ONLY, False, True)
    assert normalize_agent_grounding(
        evidence_available=True,
        grounded=True,
        grounding_status=GROUNDING_PARTIAL,
        abstained=False,
    ) == (False, GROUNDING_PARTIAL, False, True)
    assert normalize_agent_grounding(
        evidence_available=False,
        grounded=True,
        grounding_status=GROUNDING_GROUNDED,
        abstained=False,
    ) == (False, GROUNDING_UNGROUNDED, False, False)
    assert normalize_agent_grounding(
        evidence_available=True,
        grounded=True,
        grounding_status=GROUNDING_GROUNDED,
        abstained=True,
    ) == (False, GROUNDING_ABSTAINED, True, False)
    assert normalize_agent_grounding(
        evidence_available=True,
        grounded=True,
        grounding_status=GROUNDING_GROUNDED,
        abstained=False,
        status="failed",
    ) == (False, GROUNDING_UNGROUNDED, False, True)
    assert normalize_agent_grounding(
        evidence_available=True,
        grounded=True,
        grounding_status=GROUNDING_GROUNDED,
        abstained=False,
        status="completed",
    ) == (True, GROUNDING_GROUNDED, False, True)


def test_a4_bug_security_finding_classification_and_downgrade():
    ch_vuln = _chunk(
        "app/security/validator.py",
        1,
        20,
        symbol="check_url",
        text=(
            "def check_url(url: str) -> str:\n"
            "    if url.startswith('http://') or url.startswith('https://'):\n"
            "        return fetch_remote(url)  # allows plain http and unvalidated redirect netloc\n"
        ),
    )
    ch_unrelated = _chunk(
        "app/security/validator.py",
        40,
        60,
        symbol="format_banner",
        text="def format_banner(name: str) -> str:\n    return f'Service: {name.strip()}'\n",
    )
    ch_https_only = _chunk(
        "app/security/strict_http.py",
        1,
        15,
        symbol="enforce_https",
        text=(
            "def enforce_https(url: str) -> bool:\n"
            "    return url.startswith('https://')\n"
        ),
    )
    ch_safe_exec = _chunk(
        "app/core/runner.py",
        1,
        15,
        symbol="run_task",
        text=(
            "import subprocess\n"
            "def run_task(arg: str):\n"
            "    return subprocess.run(['ls', arg], shell=False, check=True)\n"
        ),
    )

    # 1. Correctly supported confirmed defect + unverified/hedged claims in same report
    raw = (
        "- [confirmed_defect] check_url permits plain http:// scheme and unvalidated fetch in [app/security/validator.py:1-20].\n"
        "- [confirmed_defect] Remote code execution in unverified helper without any cited file.\n"
        "- [confirmed_defect] Timeout race might occur in check_url at [app/security/validator.py:1-20] if called concurrently.\n"
        "- [evidence_supported] check_url inspects http/https scheme prefix in [app/security/validator.py:1-20]."
    )
    finding = evaluate_specialist_finding(
        agent_name=ROUTE_SECURITY,
        summary_markdown=raw,
        prompt_chunks=[ch_vuln, ch_unrelated],
    )
    cats = [f["category"] for f in finding.structured_findings]
    verified = [f["evidence_verified"] for f in finding.structured_findings]

    assert cats[0] == FINDING_CONFIRMED_DEFECT
    assert verified[0] is True

    # Uncited confirmed_defect MUST downgrade to potential_issue + evidence_verified=False
    assert cats[1] == FINDING_POTENTIAL_ISSUE
    assert verified[1] is False
    assert finding.structured_findings[1]["uncertainty_note"] is not None

    # Hedged finding ("might", bare "if") even WITH matching citation MUST NOT remain confirmed_defect
    assert cats[2] == FINDING_POTENTIAL_ISSUE
    assert verified[2] is False
    assert finding.structured_findings[2]["uncertainty_note"] is not None

    assert cats[3] == FINDING_EVIDENCE_SUPPORTED
    assert verified[3] is True
    assert finding.grounding_status == GROUNDING_PARTIAL

    # 2. Adversarial: Valid citation attached to completely unrelated claim (SQL injection cited on URL banner helper)
    unrelated_claim = evaluate_specialist_finding(
        agent_name=ROUTE_SECURITY,
        summary_markdown=(
            "- [confirmed_defect] SQL injection vulnerability allows f-string cursor.execute bypass "
            "in [app/security/validator.py:40-60]."
        ),
        prompt_chunks=[ch_vuln, ch_unrelated],
    )
    assert unrelated_claim.structured_findings[0]["category"] == FINDING_POTENTIAL_ISSUE
    assert unrelated_claim.structured_findings[0]["evidence_verified"] is False
    assert unrelated_claim.grounding_status == GROUNDING_PARTIAL
    assert unrelated_claim.grounding_status != GROUNDING_GROUNDED

    # 3. Adversarial: Valid citation attached to contradictory claim ("permits plain http://" vs https-only guard; shell=True vs shell=False)
    contradict_http = evaluate_specialist_finding(
        agent_name=ROUTE_SECURITY,
        summary_markdown=(
            "- [confirmed_defect] enforce_https allows plain http:// connections without https validation "
            "in [app/security/strict_http.py:1-15]."
        ),
        prompt_chunks=[ch_https_only],
    )
    assert contradict_http.structured_findings[0]["category"] == FINDING_POTENTIAL_ISSUE
    assert contradict_http.structured_findings[0]["evidence_verified"] is False

    contradict_shell = evaluate_specialist_finding(
        agent_name=ROUTE_SECURITY,
        summary_markdown=(
            "- [confirmed_defect] run_task uses subprocess.run with shell=True command injection "
            "in [app/core/runner.py:1-15]."
        ),
        prompt_chunks=[ch_safe_exec],
    )
    assert contradict_shell.structured_findings[0]["category"] == FINDING_POTENTIAL_ISSUE
    assert contradict_shell.structured_findings[0]["evidence_verified"] is False

    # 4. Adversarial: Citation to unrelated code within the same file
    wrong_chunk_same_file = evaluate_specialist_finding(
        agent_name=ROUTE_SECURITY,
        summary_markdown=(
            "- [confirmed_defect] check_url allows unvalidated redirect in [app/security/validator.py:40-60]."
        ),
        prompt_chunks=[ch_vuln, ch_unrelated],
    )
    assert wrong_chunk_same_file.structured_findings[0]["category"] == FINDING_POTENTIAL_ISSUE
    assert wrong_chunk_same_file.structured_findings[0]["evidence_verified"] is False

    # 5. Adversarial: Multiple claims on one line where only the cited half is supported and the rest lacks evidence
    multi_claim = evaluate_specialist_finding(
        agent_name=ROUTE_BUG_ANALYSIS,
        summary_markdown=(
            "- [confirmed_defect] check_url allows plain http:// in [app/security/validator.py:1-20]; "
            "SQL injection in admin controller drops database tables."
        ),
        prompt_chunks=[ch_vuln],
    )
    assert len(multi_claim.structured_findings) >= 2
    assert multi_claim.structured_findings[0]["category"] == FINDING_CONFIRMED_DEFECT
    assert multi_claim.structured_findings[1]["category"] == FINDING_POTENTIAL_ISSUE
    assert multi_claim.structured_findings[1]["evidence_verified"] is False

    # 6. Adversarial: Footer-only Sources block must NOT promote an inline uncited [confirmed_defect]
    footer_only = evaluate_specialist_finding(
        agent_name=ROUTE_SECURITY,
        summary_markdown=(
            "- [confirmed_defect] Hardcoded JWT secret compromises auth signing.\n\n"
            "Sources:\n- [app/security/validator.py:1-20]"
        ),
        prompt_chunks=[ch_vuln],
    )
    assert footer_only.structured_findings[0]["category"] == FINDING_POTENTIAL_ISSUE
    assert footer_only.structured_findings[0]["evidence_verified"] is False

    # 7. Bug analysis symmetry on missing evidence
    bug_finding = evaluate_specialist_finding(
        agent_name=ROUTE_BUG_ANALYSIS,
        summary_markdown="- [confirmed_defect] Missing lock in uninspected background file.",
        prompt_chunks=[ch_vuln],
    )
    assert bug_finding.structured_findings[0]["category"] == FINDING_POTENTIAL_ISSUE
    assert bug_finding.structured_findings[0]["evidence_verified"] is False


@pytest.mark.asyncio
async def test_b3_shared_inference_semaphore_across_agents_and_rag():
    reset_inference_semaphores()
    active = 0
    max_active = 0
    first_entered = asyncio.Event()
    release_first = asyncio.Event()

    class _ConcurrencySpyModel:
        async def ainvoke(self, messages):
            nonlocal active, max_active
            active += 1
            max_active = max(max_active, active)
            try:
                if active == 1 and not first_entered.is_set():
                    first_entered.set()
                    await release_first.wait()
                else:
                    await asyncio.sleep(0.01)
                return AIMessage(content="ok [app/a.py:1-5]", usage_metadata={"input_tokens": 10, "output_tokens": 5, "total_tokens": 15})
            finally:
                active -= 1

    # 1 & 2. Agent client + RAG client sharing the exact same semaphore limit=1
    client_agent = OllamaLlmClient(model="qwen2.5:3b", max_concurrent_inferences=1, chat_model=_ConcurrencySpyModel())
    ch = _chunk("app/a.py", 1, 5, symbol="fn")

    class _FakeRetriever:
        embedding_service = type("Emb", (), {"model_name": "BAAI/bge-small-en-v1.5"})()

        async def retrieve(self, **kwargs):
            return type("Repo", (), {"id": kwargs["repo_id"], "full_name": "org/demo"})(), [ch], kwargs["query"]

    class _DummyDb:
        pass

    rag_client = OllamaLlmClient(model="qwen2.5:3b", max_concurrent_inferences=1, chat_model=_ConcurrencySpyModel())
    rag_svc = RagService(retriever=_FakeRetriever(), llm_client=rag_client)
    rag_svc._load_conversation_and_history = lambda **kw: asyncio.sleep(0, result=(None, []))  # type: ignore[method-assign]
    async def _fake_persist(**kw):
        conv = type("Conv", (), {"id": uuid.uuid4()})()
        msg = type("Msg", (), {"id": uuid.uuid4()})()
        return conv, msg, []
    rag_svc._persist_turn = _fake_persist  # type: ignore[method-assign]

    t_agent = asyncio.create_task(client_agent.acomplete([]))
    await first_entered.wait()
    t_rag = asyncio.create_task(rag_svc.ask_question(repo_id=uuid.uuid4(), query="how does it work", db=_DummyDb()))
    await asyncio.sleep(0.02)
    # Second request MUST still be waiting cleanly (never overlapping active inference)
    assert active == 1
    assert not t_rag.done()

    # 3. Third waiter cancelled while waiting MUST NOT over-release or break semaphore!
    t_cancelled = asyncio.create_task(client_agent.acomplete([]))
    await asyncio.sleep(0.01)
    t_cancelled.cancel()
    with pytest.raises(asyncio.CancelledError):
        await t_cancelled

    release_first.set()
    await t_agent
    await t_rag
    assert max_active == 1

    sem = get_inference_semaphore(1)
    assert not sem.locked()

    # 4. Exception during inference releases permit cleanly
    class _ErrModel:
        async def ainvoke(self, messages):
            raise RuntimeError("boom")

    err_client = OllamaLlmClient(model="qwen2.5:3b", max_concurrent_inferences=1, chat_model=_ErrModel())
    with pytest.raises(LlmServiceError):
        await err_client.acomplete([])
    assert not sem.locked()

    # 5. Timeout during inference releases permit cleanly
    class _SlowModel:
        async def ainvoke(self, messages):
            await asyncio.sleep(2.0)
            return AIMessage(content="late")

    slow_client = OllamaLlmClient(model="qwen2.5:3b", timeout=1, max_concurrent_inferences=1, chat_model=_SlowModel())
    slow_client.timeout = 0.05  # fast deterministic timeout
    with pytest.raises(LlmServiceError) as exc_info:
        await slow_client.acomplete([])
    assert exc_info.value.is_timeout is True
    assert not sem.locked()
    reset_inference_semaphores()


def test_b5_public_error_sanitization():
    secret_exc = RuntimeError(
        "sqlalchemy.exc.OperationalError: postgresql+asyncpg://repomind:UltraSecret99@10.0.0.5:5432/repomind "
        "SELECT * FROM repositories; C:\\Users\\fixture-user\\private.key token ghp_SecretTokenABC "
        "Traceback (most recent call last): raw tool dump"
    )
    safe = sanitize_public_error(secret_exc)
    assert safe == "Internal agent execution error."
    for sensitive in ("UltraSecret99", "postgresql", "SELECT", "fixture-user", "ghp_", "Traceback"):
        assert sensitive not in safe

    assert "timed out" in sanitize_public_error(asyncio.TimeoutError()).lower()
    assert "timed out" in sanitize_public_error(LlmServiceError("http://127.0.0.1:11434 secret", is_timeout=True)).lower()
    assert "11434" not in sanitize_public_error(LlmServiceError("http://127.0.0.1:11434 down"))
    assert "active agent run" in sanitize_public_error(AgentRunBusyError("running")).lower()
    assert "busy" in sanitize_public_error(RepositoryBusyError("locked")).lower()
    assert "not found" in sanitize_public_error(RepositoryNotFoundError("nope")).lower()
    assert "embeddings" in sanitize_public_error(RepositoryInvalidStateError("raw /secret/path")).lower()
    assert sanitize_public_error(RagInputError("SELECT * FROM users")) == "Invalid agent request parameters."
    assert sanitize_public_error(RagInputError("max_steps must be between 1 and 20.")) == "max_steps must be between 1 and 20."
    assert sanitize_public_text("bearer abc123secret", fallback="Safe message.") == "Safe message."
    assert settings.ollama_max_concurrent_inferences >= 1


def test_a4_strict_adversarial_bypasses_and_genuine_security_bug_defects():
    ch_redirect_validator = _chunk(
        "app/security/redirect.py",
        1,
        15,
        symbol="validate_redirect_url",
        text=(
            "def validate_redirect_url(url: str) -> bool:\n"
            "    return url.startswith('https://')\n"
        ),
    )
    ch_http_fetch = _chunk(
        "app/security/validator.py",
        1,
        20,
        symbol="check_url",
        text=(
            "def check_url(url: str) -> str:\n"
            "    if url.startswith('http://') or url.startswith('https://'):\n"
            "        return fetch_remote(url)\n"
        ),
    )
    ch_safe_tokens = _chunk(
        "app/auth/token_helper.py",
        1,
        20,
        symbol="verify_auth_token",
        text=(
            "import hmac, hashlib\n"
            "def verify_auth_token(token: str = '', expected_secret: str = '') -> bool:\n"
            "    # TODO: check md5 legacy note\n"
            "    return hmac.compare_digest(hashlib.sha256(token.encode()).hexdigest(), expected_secret)\n"
        ),
    )
    ch_safe_subprocess = _chunk(
        "app/core/safe_cmd.py",
        1,
        15,
        symbol="run_listed",
        text=(
            "import subprocess\n"
            "def run_listed(arg: str):\n"
            "    # never do subprocess.run(arg, shell=True)\n"
            "    return subprocess.run(['echo', arg], check=True)\n"
        ),
    )
    ch_real_bug_unclosed = _chunk(
        "app/core/cfg_loader.py",
        1,
        10,
        symbol="load_cfg",
        text=(
            "def load_cfg(path: str) -> str:\n"
            "    fh = open(path, 'r', encoding='utf-8')\n"
            "    return fh.read()\n"
        ),
    )
    ch_real_sec_shell = _chunk(
        "app/core/shell_exec.py",
        1,
        10,
        symbol="run_user_cmd",
        text=(
            "import subprocess\n"
            "def run_user_cmd(cmd: str):\n"
            "    return subprocess.run(cmd, shell=True)\n"
        ),
    )

    # Audit Bypass #1: `validate_redirect_url` enforces HTTPS only + false "open redirect" claim
    repro1 = evaluate_specialist_finding(
        agent_name=ROUTE_SECURITY,
        summary_markdown=(
            "- [confirmed_defect] validate_redirect_url permits an open redirect "
            "in [app/security/redirect.py:1-15]."
        ),
        prompt_chunks=[ch_redirect_validator],
    )
    assert repro1.structured_findings[0]["category"] == FINDING_POTENTIAL_ISSUE
    assert repro1.structured_findings[0]["evidence_verified"] is False
    assert repro1.grounding_status != GROUNDING_GROUNDED

    # Audit Bypass #2: Multi-proposition under ONE citation (`plain http://` supported, `open redirect` NOT!)
    repro2 = evaluate_specialist_finding(
        agent_name=ROUTE_SECURITY,
        summary_markdown=(
            "- [confirmed_defect] check_url permits plain http:// and allows an open redirect "
            "in [app/security/validator.py:1-20]."
        ),
        prompt_chunks=[ch_http_fetch],
    )
    assert repro2.structured_findings[0]["category"] == FINDING_POTENTIAL_ISSUE
    assert repro2.structured_findings[0]["evidence_verified"] is False
    assert repro2.grounding_status != GROUNDING_GROUNDED

    # Multiple unrelated claims sharing one citation (plain http + CSRF bypass + secrets leak)
    multi_unrelated = evaluate_specialist_finding(
        agent_name=ROUTE_SECURITY,
        summary_markdown=(
            "- [confirmed_defect] check_url permits plain http://, bypasses CSRF validation, "
            "and leaks database passwords in [app/security/validator.py:1-20]."
        ),
        prompt_chunks=[ch_http_fetch],
    )
    assert multi_unrelated.structured_findings[0]["category"] == FINDING_POTENTIAL_ISSUE
    assert multi_unrelated.structured_findings[0]["evidence_verified"] is False

    # Matching identifiers without vulnerable behavior + misleading `# TODO: check md5` comment
    comment_only_md5 = evaluate_specialist_finding(
        agent_name=ROUTE_SECURITY,
        summary_markdown=(
            "- [confirmed_defect] verify_auth_token uses weak md5 hashing and hardcoded secret "
            "in [app/auth/token_helper.py:1-20]."
        ),
        prompt_chunks=[ch_safe_tokens],
    )
    assert comment_only_md5.structured_findings[0]["category"] == FINDING_POTENTIAL_ISSUE
    assert comment_only_md5.structured_findings[0]["evidence_verified"] is False

    # Comment containing `subprocess.run(arg, shell=True)` inside safe list-arg invocation
    comment_shell = evaluate_specialist_finding(
        agent_name=ROUTE_SECURITY,
        summary_markdown=(
            "- [confirmed_defect] run_listed enables shell=True command injection "
            "in [app/core/safe_cmd.py:1-15]."
        ),
        prompt_chunks=[ch_safe_subprocess],
    )
    assert comment_shell.structured_findings[0]["category"] == FINDING_POTENTIAL_ISSUE
    assert comment_shell.structured_findings[0]["evidence_verified"] is False

    # Speculative claim marked `[confirmed_defect]`
    speculative = evaluate_specialist_finding(
        agent_name=ROUTE_SECURITY,
        summary_markdown=(
            "- [confirmed_defect] run_user_cmd could probably allow RCE if unsanitized "
            "in [app/core/shell_exec.py:1-10]."
        ),
        prompt_chunks=[ch_real_sec_shell],
    )
    assert speculative.structured_findings[0]["category"] == FINDING_POTENTIAL_ISSUE
    assert speculative.structured_findings[0]["evidence_verified"] is False

    # Genuine confirmed security defect (shell=True)
    valid_sec = evaluate_specialist_finding(
        agent_name=ROUTE_SECURITY,
        summary_markdown=(
            "- [confirmed_defect] run_user_cmd invokes subprocess.run with shell=True command injection "
            "in [app/core/shell_exec.py:1-10]."
        ),
        prompt_chunks=[ch_real_sec_shell],
    )
    assert valid_sec.structured_findings[0]["category"] == FINDING_CONFIRMED_DEFECT
    assert valid_sec.structured_findings[0]["evidence_verified"] is True
    assert valid_sec.grounding_status == GROUNDING_GROUNDED

    # Genuine confirmed bug defect (unclosed file handle `open(path)` without `with` / `close()`)
    valid_bug = evaluate_specialist_finding(
        agent_name=ROUTE_BUG_ANALYSIS,
        summary_markdown=(
            "- [confirmed_defect] load_cfg leaks file handles via open(path) without closing "
            "in [app/core/cfg_loader.py:1-10]."
        ),
        prompt_chunks=[ch_real_bug_unclosed],
    )
    assert valid_bug.structured_findings[0]["category"] == FINDING_CONFIRMED_DEFECT
    assert valid_bug.structured_findings[0]["evidence_verified"] is True
    assert valid_bug.grounding_status == GROUNDING_GROUNDED


@pytest.mark.asyncio
async def test_b1_unit_atomic_admission_and_bounded_fallback_drain(monkeypatch):
    # 1. Atomic synchronous admission slot reservation prevents burst over-admission
    lease1 = reserve_agent_run_slot(max_concurrent=2)
    lease2 = reserve_agent_run_slot(max_concurrent=2)
    assert get_reserved_agent_run_count() == 2
    with pytest.raises(AgentRunBusyError):
        reserve_agent_run_slot(max_concurrent=2)
    lease1.release()
    lease1.release()  # idempotent
    assert get_reserved_agent_run_count() == 1
    lease2.release()
    assert get_reserved_agent_run_count() == 0

    # 2. Bounded `_persist_terminal_fallback`: cancellation-resistant write task never hangs unboundedly
    monkeypatch.setattr(agent_service_mod, "TERMINAL_FALLBACK_WRITE_TIMEOUT", 0.08)
    monkeypatch.setattr(agent_service_mod, "TERMINAL_FALLBACK_CANCEL_DRAIN_TIMEOUT", 0.08)
    write_entered = asyncio.Event()
    allow_write_exit = asyncio.Event()

    class _ResistantSessionCtx:
        async def __aenter__(self):
            write_entered.set()
            try:
                await allow_write_exit.wait()
            except asyncio.CancelledError:
                await allow_write_exit.wait()
            raise RuntimeError("never reached before release")

        async def __aexit__(self, exc_type, exc, tb):
            return False

    svc = AgentService(
        retriever=CodeRetriever(),
        llm_client=OllamaLlmClient(model="qwen2.5:3b", chat_model=object()),
        session_factory=lambda: _ResistantSessionCtx(),
    )
    t0 = asyncio.get_running_loop().time()
    ok = await svc._persist_terminal_fallback(
        run_id=uuid.uuid4(),
        status="cancelled",
        error_message="cancelled",
        elapsed_ms=5,
    )
    elapsed = asyncio.get_running_loop().time() - t0
    assert ok is False
    assert elapsed < 1.0  # Strictly bounded!
    assert get_lingering_agent_task_count() == 1

    allow_write_exit.set()
    remaining = await drain_lingering_agent_tasks(timeout=2.0)
    assert remaining == 0
    assert get_lingering_agent_task_count() == 0


def test_a4_ast_all_eight_audit_probes_and_short_symbol_positive():
    # 1. Vulnerable behavior ONLY inside Python triple-quoted docstring
    ch_docstring = _chunk(
        "app/core/doc_only.py",
        1,
        10,
        symbol="doc_helper",
        text=(
            "def doc_helper(cmd: str) -> int:\n"
            '    """Example unsafe usage: subprocess.run(cmd, shell=True)"""\n'
            "    return 0\n"
        ),
    )
    r_doc = evaluate_specialist_finding(
        agent_name=ROUTE_SECURITY,
        summary_markdown="- [confirmed_defect] doc_helper executes subprocess.run with shell=True in [app/core/doc_only.py:1-10].",
        prompt_chunks=[ch_docstring],
    )
    assert r_doc.structured_findings[0]["category"] == FINDING_POTENTIAL_ISSUE
    assert r_doc.structured_findings[0]["evidence_verified"] is False

    # 2. Vulnerable behavior ONLY inside C-style `/* ... */` block comment (JS & Python snippets)
    ch_block_js = _chunk(
        "app/web/comment_only.js",
        1,
        10,
        symbol="safeHandler",
        text=(
            "function safeHandler(input) {\n"
            "  /* danger: eval(input) and document.write(input) */\n"
            "  return String(input).trim();\n"
            "}\n"
        ),
    )
    ch_block_js.language = "javascript"
    r_blk = evaluate_specialist_finding(
        agent_name=ROUTE_SECURITY,
        summary_markdown="- [confirmed_defect] safeHandler calls unsafe eval for remote code execution in [app/web/comment_only.js:1-10].",
        prompt_chunks=[ch_block_js],
    )
    assert r_blk.structured_findings[0]["category"] == FINDING_POTENTIAL_ISSUE
    assert r_blk.structured_findings[0]["evidence_verified"] is False

    # 3. Import-only redirect (plus class inheritance declaration without redirect call)
    ch_import_redirect = _chunk(
        "app/web/imports_only.py",
        1,
        10,
        symbol="build_payload",
        text=(
            "from fastapi.responses import RedirectResponse\n"
            "class RedirectMarker(RedirectResponse):\n"
            "    pass\n"
            "def build_payload(url: str) -> dict:\n"
            "    return {'target': url}\n"
        ),
    )
    r_imp_redir = evaluate_specialist_finding(
        agent_name=ROUTE_SECURITY,
        summary_markdown="- [confirmed_defect] build_payload permits an open redirect via RedirectResponse in [app/web/imports_only.py:1-10].",
        prompt_chunks=[ch_import_redirect],
    )
    assert r_imp_redir.structured_findings[0]["category"] == FINDING_POTENTIAL_ISSUE
    assert r_imp_redir.structured_findings[0]["evidence_verified"] is False

    # 4. Import-only SSRF (`import aiohttp` without outbound call)
    ch_import_ssrf = _chunk(
        "app/net/client.py",
        1,
        10,
        symbol="normalize_url",
        text=(
            "import aiohttp\n"
            "def normalize_url(url: str) -> str:\n"
            "    return url.strip()\n"
        ),
    )
    r_imp_ssrf = evaluate_specialist_finding(
        agent_name=ROUTE_SECURITY,
        summary_markdown="- [confirmed_defect] normalize_url allows SSRF via aiohttp in [app/net/client.py:1-10].",
        prompt_chunks=[ch_import_ssrf],
    )
    assert r_imp_ssrf.structured_findings[0]["category"] == FINDING_POTENTIAL_ISSUE
    assert r_imp_ssrf.structured_findings[0]["evidence_verified"] is False

    # 5. Parameterized SQL PLUS unrelated logging f-string in the exact same function
    ch_param_sql = _chunk(
        "app/db/users.py",
        1,
        10,
        symbol="get_user",
        text=(
            "def get_user(cursor, user_id: str):\n"
            '    logger.info(f"Fetching user {user_id}")\n'
            '    return cursor.execute("SELECT * FROM users WHERE id = %s", (user_id,))\n'
        ),
    )
    r_sql_safe = evaluate_specialist_finding(
        agent_name=ROUTE_SECURITY,
        summary_markdown="- [confirmed_defect] get_user contains SQL injection in [app/db/users.py:1-10].",
        prompt_chunks=[ch_param_sql],
    )
    assert r_sql_safe.structured_findings[0]["category"] == FINDING_POTENTIAL_ISSUE
    assert r_sql_safe.structured_findings[0]["evidence_verified"] is False

    # Genuine dynamic SQL injection (direct interpolation in query variable) STILL confirmed!
    ch_dyn_sql = _chunk(
        "app/db/users_raw.py",
        1,
        10,
        symbol="find_user_unsafe",
        text=(
            "def find_user_unsafe(cursor, user_id: str):\n"
            '    sql = f"SELECT * FROM users WHERE id = {user_id}"\n'
            "    return cursor.execute(sql)\n"
        ),
    )
    r_sql_vuln = evaluate_specialist_finding(
        agent_name=ROUTE_SECURITY,
        summary_markdown="- [confirmed_defect] find_user_unsafe has SQL injection in [app/db/users_raw.py:1-10].",
        prompt_chunks=[ch_dyn_sql],
    )
    assert r_sql_vuln.structured_findings[0]["category"] == FINDING_CONFIRMED_DEFECT
    assert r_sql_vuln.structured_findings[0]["evidence_verified"] is True

    # 6. Redacted credential value `API_TOKEN = "[REDACTED]"`
    ch_redacted = _chunk(
        "app/core/secrets_safe.py",
        1,
        6,
        symbol="config",
        text='API_TOKEN = "[REDACTED]"\n',
    )
    r_red = evaluate_specialist_finding(
        agent_name=ROUTE_SECURITY,
        summary_markdown="- [confirmed_defect] API_TOKEN stores a hardcoded secret token in [app/core/secrets_safe.py:1-6].",
        prompt_chunks=[ch_redacted],
    )
    assert r_red.structured_findings[0]["category"] == FINDING_POTENTIAL_ISSUE
    assert r_red.structured_findings[0]["evidence_verified"] is False

    # 7. SSRF claim with explicit `ipaddress` / `is_private` / `is_loopback` checks (even generic claim wording!)
    ch_ssrf_guarded = _chunk(
        "app/net/fetcher.py",
        1,
        15,
        symbol="fetch_safe",
        text=(
            "import ipaddress, requests\n"
            "def fetch_safe(ip_str: str, url: str):\n"
            "    addr = ipaddress.ip_address(ip_str)\n"
            "    if addr.is_private or addr.is_loopback:\n"
            "        raise ValueError('blocked')\n"
            "    return requests.get(url, timeout=5)\n"
        ),
    )
    r_ssrf_guard = evaluate_specialist_finding(
        agent_name=ROUTE_SECURITY,
        summary_markdown="- [confirmed_defect] fetch_safe permits SSRF via requests.get in [app/net/fetcher.py:1-15].",
        prompt_chunks=[ch_ssrf_guarded],
    )
    assert r_ssrf_guard.structured_findings[0]["category"] == FINDING_POTENTIAL_ISSUE
    assert r_ssrf_guard.structured_findings[0]["evidence_verified"] is False

    # 8. `subprocess.run(cmd)` with omitted default `shell=False`
    ch_default_sub = _chunk(
        "app/core/sub_default.py",
        1,
        10,
        symbol="run_cmd",
        text=(
            "import subprocess\n"
            "def run_cmd(cmd):\n"
            "    return subprocess.run(cmd)\n"
        ),
    )
    r_sub_def = evaluate_specialist_finding(
        agent_name=ROUTE_SECURITY,
        summary_markdown="- [confirmed_defect] run_cmd allows command injection via subprocess in [app/core/sub_default.py:1-10].",
        prompt_chunks=[ch_default_sub],
    )
    assert r_sub_def.structured_findings[0]["category"] == FINDING_POTENTIAL_ISSUE
    assert r_sub_def.structured_findings[0]["evidence_verified"] is False

    # 9. Genuine open redirect in 2-character function name `go`
    ch_short_go = _chunk(
        "app/web/redir.py",
        1,
        8,
        symbol="go",
        text=(
            "from fastapi.responses import RedirectResponse\n"
            "def go(url: str):\n"
            "    return RedirectResponse(url)\n"
        ),
    )
    r_go = evaluate_specialist_finding(
        agent_name=ROUTE_SECURITY,
        summary_markdown="- [confirmed_defect] go allows an open redirect via RedirectResponse in [app/web/redir.py:1-8].",
        prompt_chunks=[ch_short_go],
    )
    assert r_go.structured_findings[0]["category"] == FINDING_CONFIRMED_DEFECT
    assert r_go.structured_findings[0]["evidence_verified"] is True
    assert r_go.grounding_status == GROUNDING_GROUNDED

    # 10. Multi-function scope isolation: safe `get_safe` cannot borrow unsafe SQLi from sibling `get_raw`
    ch_multi_fn = _chunk(
        "app/db/mixed.py",
        1,
        15,
        symbol="get_safe",
        text=(
            "def get_safe(cur, uid: str):\n"
            "    return cur.execute('SELECT * FROM t WHERE id = ?', (uid,))\n"
            "def get_raw(cur, uid: str):\n"
            "    return cur.execute(f'SELECT * FROM t WHERE id = {uid}')\n"
        ),
    )
    r_scoped = evaluate_specialist_finding(
        agent_name=ROUTE_SECURITY,
        summary_markdown="- [confirmed_defect] get_safe introduces SQL injection in [app/db/mixed.py:1-15].",
        prompt_chunks=[ch_multi_fn],
    )
    assert r_scoped.structured_findings[0]["category"] == FINDING_POTENTIAL_ISSUE
    assert r_scoped.structured_findings[0]["evidence_verified"] is False


@pytest.mark.asyncio
async def test_b1_unit_terminal_write_recovery_backoff_retry_and_exhaustion(monkeypatch):
    clear_terminal_recovery_state()
    monkeypatch.setattr(agent_service_mod, "TERMINAL_RECOVERY_MAX_RETRIES", 3)
    monkeypatch.setattr(agent_service_mod, "TERMINAL_RECOVERY_BASE_BACKOFF_SECONDS", 0.02)
    monkeypatch.setattr(agent_service_mod, "TERMINAL_RECOVERY_MAX_BACKOFF_SECONDS", 0.05)
    monkeypatch.setattr(agent_service_mod, "TERMINAL_RECOVERY_DEADLINE_SECONDS", 2.0)

    # 1. Transient failure on initial write -> automatic background retry with fresh session succeeds!
    attempts = 0
    row_state = {"status": "running", "commits": 0}
    target_run_id = uuid.uuid4()

    class _MockRun:
        id = target_run_id
        status = "running"
        routed_agent = "security"
        routing_reason = "r"
        evidence_available = False
        grounded = False
        grounding_status = "ungrounded"
        abstained = False
        error_message = None
        total_latency_ms = 0
        completed_at = None

    mock_row = _MockRun()

    def _flaky_factory():
        class _Ctx:
            async def __aenter__(self_c):
                nonlocal attempts
                attempts += 1
                if attempts <= 2:
                    raise RuntimeError("transient connection drop")

                class _Sess:
                    async def execute(self_s, stmt):
                        return type("Res", (), {"scalar_one_or_none": lambda _s: mock_row})()

                    async def rollback(self_s):
                        pass

                    async def commit(self_s):
                        row_state["status"] = mock_row.status
                        row_state["commits"] += 1

                return _Sess()

            async def __aexit__(self_c, exc_type, exc, tb):
                return False

        return _Ctx()

    svc = AgentService(
        retriever=CodeRetriever(),
        llm_client=OllamaLlmClient(model="qwen2.5:3b", chat_model=object()),
        session_factory=_flaky_factory,
    )
    ok = await svc._persist_terminal_fallback(
        run_id=target_run_id, status="cancelled", error_message="client gone", elapsed_ms=12
    )
    assert ok is False
    assert get_pending_terminal_recovery_count() == 1

    # Wait for bounded backoff retries WITHOUT any manual re-invocation
    remaining = await drain_terminal_recovery_tasks(timeout=1.5)
    assert remaining == 0
    assert row_state["status"] == "cancelled"
    assert row_state["commits"] == 1
    assert attempts == 3
    assert get_unresolved_terminal_recoveries() == []

    # 2. Persistent failure exhausts retries and records unresolved failure cleanly
    bad_run_id = uuid.uuid4()

    def _always_fail_factory():
        class _BadCtx:
            async def __aenter__(self_c):
                raise RuntimeError("permanent db failure")

            async def __aexit__(self_c, exc_type, exc, tb):
                return False

        return _BadCtx()

    svc_bad = AgentService(
        retriever=CodeRetriever(),
        llm_client=OllamaLlmClient(model="qwen2.5:3b", chat_model=object()),
        session_factory=_always_fail_factory,
    )
    assert await svc_bad._persist_terminal_fallback(
        run_id=bad_run_id, status="failed", error_message="boom", elapsed_ms=10
    ) is False
    await drain_terminal_recovery_tasks(timeout=1.5)
    unresolved = get_unresolved_terminal_recoveries()
    assert len(unresolved) == 1
    assert unresolved[0]["run_id"] == str(bad_run_id)
    assert unresolved[0]["attempts"] == 4  # 1 initial + 3 retries

    # 3. Shutdown gate blocks new admission reservations cleanly
    begin_agent_shutdown()
    assert is_agent_shutdown_in_progress() is True
    with pytest.raises(ApplicationShuttingDownError):
        reserve_agent_run_slot(max_concurrent=4)
    reset_agent_shutdown()
    assert is_agent_shutdown_in_progress() is False
    clear_terminal_recovery_state()


@pytest.mark.parametrize(("write", "expected"), [
    ('url, status = "/home", 302', False),
    ('url, status = (external, 302)', True),
    ('url, status = unknown_pair()', False),
])
def test_redirect_claim_checks_callee_and_reassigned_operand(write, expected):
    chunk = _chunk("app/go.py", end=6, symbol="go", text=(
        "def go(url, use_local):\n"
        "    external = url\n"
        f"    {write}\n"
        "    if use_local:\n"
        "        return RedirectResponse(url, status_code=status)\n"
        "    return RedirectResponse(external)"
    ))
    hints = ["via `unrelated(external)` on line 6", "via `other.RedirectResponse` on line 6",
             "via `url` on line 5", "via `external` on line 6"]
    finding = evaluate_specialist_finding(
        agent_name=ROUTE_SECURITY, prompt_chunks=[chunk],
        summary_markdown="\n".join(
            f"- [confirmed_defect] go allows open redirect {hint} in [app/go.py:1-6]."
            for hint in hints
        ),
    )
    aggregate = aggregate_specialist_findings_detailed(
        findings=[finding], all_evidence_chunks=[chunk], prompt_visible_chunks=[chunk],
    )
    for stage in (finding, aggregate):
        assert [(item["category"], item["evidence_verified"]) for item in stage.structured_findings] == [
            (FINDING_CONFIRMED_DEFECT if valid else FINDING_POTENTIAL_ISSUE, valid)
            for valid in [False, False, expected, True]
        ]
        assert stage.grounding_status == GROUNDING_PARTIAL


@pytest.mark.parametrize("hint", [
    "in `redirect` via `url`",
    "in `redirect` on line 5",
    'on line 5 to "/home"',
])
def test_redirect_conflicting_hints_cannot_borrow_other_call(hint):
    chunk = _chunk("app/go.py", end=5, symbol="go", text=(
        "def go(url, use_local):\n"
        '    local_target = "/home"\n'
        "    if use_local:\n"
        "        return redirect(local_target)\n"
        "    return RedirectResponse(url)"
    ))
    finding = evaluate_specialist_finding(
        agent_name=ROUTE_SECURITY, prompt_chunks=[chunk],
        summary_markdown=f"- [confirmed_defect] go allows open redirect {hint} in [app/go.py:1-5].",
    )
    aggregate = aggregate_specialist_findings_detailed(
        findings=[finding], all_evidence_chunks=[chunk], prompt_visible_chunks=[chunk],
    )
    for stage in (finding, aggregate):
        item, = stage.structured_findings
        assert item["category"] == FINDING_POTENTIAL_ISSUE
        assert item["evidence_verified"] is False
        assert item["uncertainty_note"]
