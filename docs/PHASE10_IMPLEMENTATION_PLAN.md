# Phase 10 implementation plan — Developer Underground

**M1–M8 implemented · reconciled 17 December 2026.** This record describes the approved scope, shipped routes and recorded verification. The full authenticated live-browser acceptance journey remains outstanding.

## 1. Scope decision

The original [roadmap](../DEVELOPMENT_PLAN.md) specified 15 pages across 13 page groups. The approved route map separates Login and Registration and gives Connect Repository its own page.

**Route count.** All 15 planned route purposes are implemented. Agent Workflows has a dedicated protected `/repositories/:repoId/agents` route. `/workspace` remains available as the transitional All Tools view. About, details and error states are embedded in the workspace.

The same roadmap requires Tailwind colors, typography, spacing and dark/light themes, React Query integration, SSE chat, React Flow diagrams, Prism.js, responsive layouts and loading, empty and error states. Add the approved React Router navigation, mandatory Motion and creator signature. **Acceptance journey:** register → connect a repository → wait for ingestion and analysis → sync embeddings as needed → ask a question → inspect an answer with citations. Exercise every visible control. No broken buttons. No Phase 11 endpoint work.

### Evidence and compatibility

- [Context](../PROJECT_CONTEXT.md), [architecture](../ARCHITECTURE.md), [Phase 9](18_USER_MANAGEMENT_AND_AUTH.md) and [status](../PROJECT_STATUS.md) describe the baseline. Preserve unfinished work on main, including modified manifests and untracked panels, utilities and tests. Inventory again before each slice. No reset, stash, cleanup, commits or pushes.
- **Phase 9 final independent audit — READY WITH DOCUMENTED NON-BLOCKING LIMITATIONS.** Its PostgreSQL evidence was historical. The late successful `/auth/me` case, missing at the time, is now covered by [Foundation.test.tsx](../frontend/src/Foundation.test.tsx). A separate [cross-tab regression](../frontend/src/utils/authCrossTab.test.tsx) covers a late successful protected fetch.
- **Phase 6 final correction completed after M8.** Assignment expressions and loop-target rebinding now pass specialist, aggregation, persistence and run-detail tests. Static evidence validation still has conservative limits. Agent panels retain their original caution from Phase 10. [Phase 6 handoff](../PHASE6_HANDOFF.md)
- [main.tsx](../frontend/src/main.tsx) renders App under StrictMode. [App.tsx](../frontend/src/App.tsx) owns the router, protected route gate, MotionConfig and Query client keyed by user, session ID and generation. [Nginx](../frontend/nginx.conf) provides SPA fallback and SSE proxy configuration.
- Inspected sibling `../RepoMind-Studio/` including README.md, REFINEMENT.md, src/main.tsx, Art.tsx, Tools.tsx, Creator.tsx, data.ts, styles.css, modes.css and refinement.css. Treat the offline build as a visual reference only. No sibling imports or runtime dependency on Studio.

## 2. Page traceability

All paths below are frontend URLs. API codes resolve to exact methods in §3. Pages 1–3 support anonymous entry. All others require the verified workspace boundary. Use opaque owned IDs. Preserve browser history, direct loads and back navigation. The current route is authoritative over a panel's initial repository selection.

| # | Roadmap group and purpose | Implemented route | Existing reuse | APIs | Data and interaction | Narrow layout | Required tests | Milestone |
|---|---|---|---|---|---|---|---|---|
| 01 | Landing · introduce RepoMind and enter | `/` | App health, Button, Studio Logo/Terrain | H, S if signed in | Real health summary with retry, sign in, register or resume | Stack actions, trim terrain | Anonymous, degraded health, signed-in CTA | M1 |
| 02 | Auth · sign in | `/login` | AuthPanel login mode | A, S | Email/password, generic failure, validated local destination | Single column, visible errors | 401, stale submit, safe redirect | M1 |
| 03 | Auth · create account | `/register` | AuthPanel registration mode | A, S | Existing name/email/password payload, UTF-8 byte guidance, enter Dashboard | Stacked fields with inline feedback | 409, validation, multibyte password, success | M1 |
| 04 | Dashboard · resume owned work | `/dashboard` | Repository pages and Creator | R | Filter owned repositories, show recently updated repository and connect/open actions | Stacked catalog and creator | Empty, error, filter, session isolation | M2 |
| 05 | Dashboard · connect repository | `/repositories/new` | RepositoryManager form | R | GitHub URL, optional token in body only, clear secret, open returned ID | Full-width form, private help inline | Duplicate, invalid URL, private failure, no secret retention, double submit | M2 |
| 06 | Repo Overview · manage lifecycle | `/repositories/:repoId` | Repository pages | R, I | Metadata, analyze, sync embeddings, disconnect confirmation and feature links, including dedicated Agent Workflows | Compact metadata, stacked actions | Busy, failed ingestion, readiness, destructive confirmation, stale ID, tool entry | M2 + M5 |
| 07 | Code Explorer · inspect source | `/repositories/:repoId/code` | RepositoryManager tree/file, Studio Source layout | F, I, Q | Tree, file, unit filters, line focus, retrieval results and Prism preview | Drawer tree, scroll code locally | Path encoding, binary/null, unsupported language, late response, citation jump | M3 |
| 08 | Chat · ask grounded questions | `/repositories/:repoId/chat` | RagChatPanel | I, Q, C | New/resumed conversations, sync readiness, send, stop, inspect sources and abstentions | Sticky composer, expandable citations | Fragmented SSE, abort, no evidence, New Chat, stale tokens | M4 |
| 09 | Visualization · architecture view | `/repositories/:repoId/visualization` | DependencyGraphPanel, MermaidDiagramView | G | Default architecture diagram, React Flow and combined view, truncation warnings, safe text fallback | Single diagram mode, full-width controls | Invalid Mermaid, sanitizer, truncation, keyboard switching | M6 |
| 10 | Dependency Explorer · inspect relationships | `/repositories/:repoId/dependencies` | DependencyGraphPanel graph and inspector | G, F | Filters, cycles, inbound/outbound navigation, zoom, open internal files | Inspector sheet and equivalent list | Filter race, bounds, cycle, external node, back and focus | M6 |
| 11 | Docs Generator · draft documentation | `/repositories/:repoId/docs` | AgentWorkflowPanel documentation preset | W | Prompt for README/API notes, stream steps, review draft and evidence, reopen run | Stack prompt, output and expandable sources | Preset payload, empty evidence, cancel, history | M5 |
| 12 | Security Dashboard · review findings | `/repositories/:repoId/security` | AgentWorkflowPanel security preset | W | User-triggered review, status, structured findings, uncertainty, rejected citations, prior runs | Findings list with expandable details | Partial/abstained, known evidence limitation, no false clean verdict | M5 |
| 13 | Comparison · compare two repositories | `/compare` | ComparisonPanel | R, P | Two different owned IDs, focus areas, stage/metrics, A/B citations, history and delete | Stack labeled sides, keep side context | Same ID, cancellation, partial grounding, historical deleted side | M7 |
| 14 | Conversation History · find and resume | `/history` | RagChatPanel history and detail | C, R | Filter by repository, inspect, resume in Chat, confirm delete | Master/detail navigation with back | Empty, race, missing owner, deleted active thread | M4 |
| 15 | Settings · profile and preferences | `/settings` | App user/sign-out, theme controls, Creator About | S, H | Read-only profile, theme and motion preference, health, About, sign out | Stacked groups, keyboard dialogs | Theme persistence, expired profile, sign-out and cross-tab cleanup | M1 + M2 |

Citation targets use transient navigation state. Repository tool routes retain the owned repository ID. Agent Workflows sits at `/repositories/:repoId/agents`, with access to auto routing and the specialist modes.

## 3. Backend contract map

Source of truth is the [v1 router](../backend/app/api/v1/router.py), its endpoint modules and corresponding schemas. Prefix all paths with `/api/v1`. Below, **RId** means `/repositories/{repo_id}`. No invented services. H and A are public entry operations. Use authFetch for protected calls including response streams. Do not add a second refresh owner.

| Code | Existing contract | Integration rule |
|---|---|---|
| H | [health](../backend/app/api/v1/endpoints/health.py) GET /health, GET /health/ping | Preserve full health and retry access. Optional public availability must not gate login. |
| A | [auth](../backend/app/api/v1/endpoints/auth.py) POST /auth/register, /auth/login, /auth/refresh | Reuse AuthPanel submission and session setter. Refresh belongs exclusively to authFetch. No server logout endpoint. |
| S | GET /auth/me | Keep startup verification and current-session checks. Settings reads verified identity. Sign out through the existing local lifecycle. |
| R | [repositories](../backend/app/api/v1/endpoints/repositories.py) GET /repositories, POST /repositories/connect, GET RId, GET RId/status, DELETE RId | Body uses url and optional token. Creation schedules background ingestion. Poll only connected, fetching_tree, fetching_files and parsing work while relevant. Stop on terminal state, deletion, route exit or identity change. Never equate connection with readiness. |
| I | GET RId/analysis, POST RId/analyze, GET/POST/DELETE RId/embeddings | Preserve explicit force options on analysis and sync, separate repository and embedding status, confirm deletion, invalidate affected summaries and graph. No automatic expensive retries. |
| F | GET RId/tree, RId/files/{file_path:path}, RId/code-units | Encode path segments individually. Unit filters file_path, language, unit_type, limit 1–1000 and offset. Prevent traversal. Binary, ignored, inaccessible and empty files need distinct handling. |
| Q | [chat](../backend/app/api/v1/endpoints/chat.py) POST /chat/retrieve, /chat/ask, /chat/stream | Retrieval is semantic context, not exhaustive text search. Keep /ask available as the direct contract. Prefer /stream with repository_id, query and optional conversation_id. Never silently replay a failed stream. |
| C | GET /chat/conversations, GET/DELETE /chat/conversations/{conversation_id} | Verify returned repository matches selection before reuse. Retain source references and included_in_prompt true, false or unknown independently of cited status. |
| W | [agents](../backend/app/api/v1/endpoints/agents.py) POST /agents/run, /agents/stream, GET /agents/runs, GET/DELETE /agents/runs/{run_id} | Use repository_id, query and requested_agent per [schema](../backend/app/schemas/agent.py). Preserve requested versus routed specialist, bypass, validated/rejected evidence, steps, status and final output. Direct /run is not an automatic fallback. |
| G | [architecture](../backend/app/api/v1/endpoints/architecture.py) GET RId/dependency-graph | Share one response between both views for identical filters. Include include_external, language, path_prefix, max_nodes 10–500 and max_edges 10–2000. Respect truncation, warning and Mermaid fields. |
| P | [comparisons](../backend/app/api/v1/endpoints/comparisons.py) POST /comparisons/run, /comparisons/stream, GET /comparisons, GET/DELETE /comparisons/{comparison_id} | Preserve ordered repository_a_id, repository_b_id, query and focus_areas. Bind citations to their side. Keep snapshot history readable if a repository reference becomes null. |

C, W and P list endpoints expose optional repository ID and limit filters (default 50, maximum 200). The dashboard ships the owned repository catalog and the most recently updated repository. The proposed merged conversation, agent and comparison activity summary was not implemented. Those histories remain available in their individual tools.

### API boundaries that affect acceptance

- Docs Generator and Security Dashboard use the existing read-only specialists. Outputs are drafts and evidence-qualified findings. No write-back, security coverage scores, scheduled scanning or additional services. A missing finding cannot establish safety.
- Explain evidence limitations beside live and historical specialist output. The original Phase 10 redirect warning remains in the UI. The subsequent Phase 6 fix covers the two audited rebinding cases. Ambiguous evidence and historical findings still require review. [Phase 6 handoff](../PHASE6_HANDOFF.md)
- No profile update, password change, server-side preference sync, token revocation or new auth provider is assumed. Theme preferences are local only. No WebSocket upgrade. Missing capabilities require a separately approved scope decision.
- Disconnect and embedding deletion are distinct operations. Preserve current API outcomes, including conflicts and recoverable errors. Never invoke maintenance, migration or database commands from the UI.

## 4. Studio transfer map

| Studio source | Production destination under frontend/ | Keep and adapt | Exclude |
|---|---|---|---|
| src/main.tsx shell, dialogs, sidebar, catalog | src/layout/, pages/Dashboard, components/ui, routes | Labeled rail, compact rail, mobile drawer, breadcrumb, owned switcher, Ctrl/Cmd+K, focus return, filter recovery | Numeric page state, mode picker, JD avatar, sample activity, simulated connect |
| src/Art.tsx and public/mark.svg | src/components/brand/, public/mark.svg | Original logo and memoized terrain with real explorer, graph and agent links for current owned repo | Seeded Spark series, invented logos or fake counts |
| src/Tools.tsx Explorer and Source | RepositoryManager extractions, CodePreview and citation drawer | Tree, line numbers, keyboard file choice, inline preview | Sample files, regex grammar and mock search answers |
| Chat, Flow, Compare | RagChatPanel, AgentWorkflowPanel, ComparisonPanel | Composer, citation expansion, current-stage emphasis, proportional bars only for comparable real metrics | Scripted answers, fixed four-step timers and fake progress |
| Graph and network styles | DependencyGraphPanel and MermaidDiagramView | Restrained cyan, dotted canvas, selected links, inspector, safe decorative SVG | Four hard-coded nodes and replacing the existing React Flow renderer |
| styles.css, modes.css, refinement.css | tailwind.config.cjs, src/index.css, scoped component styles | Semantic tokens, focus, density, typography and breakpoints | Broad global selectors, different product layouts for themes and perpetual loops |
| Creator.tsx, public/thulasidhar-reddy.jpg | src/components/CreatorSignature.tsx, Footer, About dialog, public/thulasidhar-reddy.jpg | Original photograph, exact copy, accessible alt, double lime frame, orbits and restrained glow | AI replacement, face edits, base64 bundling, personal portfolio navigation |
| qa.mjs and screens/ | Frontend visual scenario checklist and approved browser harness | Viewports, portrait byte check, decoded image wait, graph label fit | Studio selectors, mock flows, screenshot claims as production proof |

**Creator placement.** Dashboard end before global footer, also available in About from navigation and Settings. Compact global credit everywhere. Keep “THE HUMAN BEHIND REPOMIND”, “Designed & Developed by”, “Thulasidhar Reddy”, “Building intelligent tools for developers.” and “An idea, a lot of curiosity, and countless lines of code.” Verify the Studio JPEG against the supplied original by checksum before copying after approval. Use a base-aware asset path on nested routes, reserved dimensions, lazy decoding and CSS-only crop. Desktop and tablet use two columns, phones stack centered. The unchanged public file is downloadable and may include metadata. Confirm publication scope before external release.

**Design rules.** Tailwind class-based dark mode is present. Default to charcoal #0d0e10, surface #121316, ink #f5f6f7, secondary #9b9fa9, lime #b5fa65 and graph cyan #72e5e0. Provide a true light theme with dark ink and a darker green for controls. Validate both instead of inverting colors. Use Manrope if locally licensed and available, system sans fallback, Georgia for signature and selective headings, monospace for code and metadata. Use 4/8px spacing increments, 12–16px row padding, 24–32px section gaps. Prefer a clear return point, dense lists and dividers. Limit glow to focus, graph selection and portrait accents. Avoid repeated KPI cards. Collapse navigation around 960px and stack panes around 660px, adapting for content length.

## 5. Dependency decisions and Motion contract

Compared [manifest](../frontend/package.json), [lockfile](../frontend/package-lock.json) and actual imports. Versions below are lock resolutions. A manifest entry alone does not establish feature integration.

| Dependency | Decision |
|---|---|
| React and React DOM 18.3.1, TypeScript, Vite, Tailwind 3 | Retain current build and StrictMode. No framework migration. Use existing class theme and extend tokens. |
| motion | Added in M1. The application uses the standard `motion` package through `motion/react`. Verify dependency changes against the checked-in lockfile. |
| react-router-dom 6.30.6 | Already locked. Use nested public and protected layouts, BrowserRouter and Outlet, no major upgrade. |
| @tanstack/react-query 5.107.1 | Already locked and required. Own remote reads and invalidation. Keep credentials and active streams outside the cache. |
| prismjs 1.30.0 and @types/prismjs 1.26.6 | Already locked. Load allowlisted grammars on demand. Render token trees as text spans with plain fallback for unsupported or oversized input. |
| @xyflow/react 12.12.1, mermaid 12.4.1 | Already used. Preserve React Flow and strict sanitized Mermaid. Retain lightweight SVG for brand and small visual accents. |
| lucide-react 1.73.0 | Reuse named icons with text or accessible labels. No second icon family. |
| axios 1.21.1, zustand 5.1.0 | Preserve installed packages. No parallel transport, auth owner or duplicated server store. |
| Monaco, Recharts, other chart/graph libraries | No addition. Read-only code, real metrics and existing renderers suffice. Evaluate font files and browser test tooling separately before accepting new dependencies. |

**Context7 verification performed.** Called resolve-library-id for Motion, then query-docs three times against the official site index `/websites/motion_dev` for installation/imports, presence transitions and accessibility. [Installation](https://motion.dev/docs/react-installation) requires React 18.2 or later, satisfied by the lock. Use [standard React imports](https://motion.dev/docs/react) from `motion/react` for motion, AnimatePresence, MotionConfig and useReducedMotion. [AnimatePresence](https://motion.dev/docs/react-animate-presence) in wait mode sequences a single keyed child. [Accessibility](https://motion.dev/docs/react-accessibility) explains that reducedMotion="user" suppresses transform/layout motion but may retain opacity and color. Explicitly disable remaining nonessential effects. Additional Context7 checks covered React Router 6.30.6 nested layouts, TanStack Query cancellation (returned nearby 5.107.2 docs, verify against locked types) and Prism 1.30.0 tokenization.

| Interaction | Motion behavior and constraint |
|---|---|
| Route change | Keep shell mounted. One keyed page surface, initial animation off, short opacity and 4px movement. Use wait only for ordinary navigation. Do not retain outgoing protected content on user or repository change. |
| Rail, drawer, menus, dialogs | Animate active marker, transform drawer, fade overlay and sequence dismissal. Preserve native Escape, focus lock, restoration and correct aria-expanded. |
| Creator | One short orbital pass on first reveal or intentional hover. Stop offscreen. Static nodes for reduced motion. |
| Agents, loading and progress | Animate observed stage changes and actual percentages. Use status text for unknown duration. No simulated completions, token-by-token motion or delayed cancellation. |
| Hover, tap and graph | Small hover/tap emphasis, equivalent focus indication, brief selected-node or inspector transition. Never animate graph layout per frame or interfere with renderer pan and zoom. |

Target 120–220ms for normal interactions. MotionConfig follows the OS, with Settings able to further reduce motion. Disable loops, smooth scrolling and residual CSS/pseudo-element animations under reduction. Handle changes during a session. Avoid hidden focus targets and duplicate live announcements.

## 6. Session, data and error architecture

1. Preserve [authStorage](../frontend/src/utils/authStorage.ts), [authFetch](../frontend/src/utils/authFetch.ts), AuthPanel and App event semantics as the sole session authority. No auth rewrite. Public registration/login remain existing submissions. Hydrate through the existing verification path before mounting private reads. Guard routes and delayed callbacks because authFetch intentionally passes anonymous requests through. Treat conflicts as stale, never as permission to send anonymously.
2. Scope a fresh Query client and protected subtree to the active user, session ID and generation. Never include credentials in keys. Inside it key by resource, repository UUID, normalized filters and relevant child ID. Comparison keys preserve side order. Verify the captured session with isAuthSessionCurrent **before dispatch and after awaits**, alongside AbortSignal and selection sequence. An old closure must never start a request under a replacement account. Preserve same-session token rotation without remounting normal work.
3. Keep storage, AUTH_SYNC_EVENT and AUTH_EXPIRED_EVENT reconciliation, single-flight refresh for the exact session and at most one authorized replay. No independent 401 retry. On switch, expiration or sign-out, detach the old workspace synchronously above AnimatePresence, invalidate callbacks, abort readers, cancel requests, discard cached data and reset dialogs, selections and drafts. Never wait for an exit animation. Re-check pending login/register results and bootstrap races against current behavior before moving code. Escalate any auth changes for separate approval.
4. Pass Query cancellation signals to authFetch. Keep mutations explicit, never replay non-idempotent work on focus, reconnect or retry. Invalidate only relevant list, detail and child keys after success. Remove disconnected resources and stale selections. Preserve surviving history snapshots. Avoid persistent Query caches, offline mutations and raw request bodies in mutation state, especially PATs. Clear credential inputs on completion or exit. Use short-lived or view-local source, prompts and answers. Store only non-sensitive UI preferences beyond existing auth storage.
5. Preserve authenticated POST streaming with existing readers, decoders and cancellation. Chat accepts metadata, token, done and error. Agents add step. Comparisons add stage and metrics. Preserve split frames, UTF-8, terminal events and sequence checks. On navigation, cancellation, New Chat, repository change or deletion, abort and ignore late chunks. Treat premature EOF as interrupted. Reconcile server history before offering an explicit retry. Never send bearer tokens via EventSource URLs.
6. Use fixed same-origin API paths, internal redirects only, neutral 404 for missing or foreign resources, no account enumeration. Do not log JWTs, PATs, headers, prompts, source, raw payloads or sensitive validation echoes. No token-bearing URLs, cache keys, analytics, screenshots or test reports. Keep existing ownership checks server-side. Preserve [strict Mermaid sanitization](../frontend/src/utils/mermaidSanitizer.ts), escaped text, untrusted link handling and plain fallback. Never execute repository content.
7. Every async view needs a pending state, empty next action, populated state, stale/refresh indicator and recoverable failure. Surface safe validation feedback for 422, existing auth handling for 401, denial for 403, unavailable for 404, busy/duplicate guidance for 409, and explicit recovery for network, service or model errors. Do not label intentional abort as failure. Never invent missing data or fake successful actions.

## 7. M1 through M8 implementation record

| Milestone | Implementation |
|---|---|
| M1 · Foundation | [App](../frontend/src/App.tsx), [shell and settings](../frontend/src/Foundation.tsx), session-scoped routing and Query, Motion and themes |
| M2 · Repositories | [Dashboard, Connect and Overview](../frontend/src/repositories/Pages.tsx), [Creator and About](../frontend/src/Creator.tsx) |
| M3 · Source | [Code Explorer](../frontend/src/code/CodeExplorer.tsx), semantic retrieval, source line focus and bounded Prism preview |
| M4 · Chat and history | [Chat route](../frontend/src/chat/ChatPage.tsx), [RAG panel](../frontend/src/components/RagChatPanel.tsx), SSE and citations |
| M5 · Specialists | [Agent routes](../frontend/src/agents/AgentPage.tsx) and read-only workflow, documentation and security presets |
| M6 · Architecture | [Visualization routes](../frontend/src/visualization/VisualizationPage.tsx), React Flow, sanitized Mermaid and source navigation |
| M7 · Comparison | [Comparison route](../frontend/src/comparison/ComparisonPage.tsx), ordered A/B results, evidence and saved history |
| M8 · Integration | Protected deep links, late response isolation, repository-bound tools and citations, light/mobile refinements and deferred Mermaid loading |

## 8. Verification and release risks

The existing milestone reports remain the record of what each run exercised. The M8 implementation report recorded 57 frontend tests, ESLint, TypeScript and the production build passing. Production-build Chrome checks with fixture responses covered route layouts in dark and light themes at 320, 390, 850 and 1440 px, citation navigation, keyboard interaction, cross-tab sign-out and account isolation. M8 deferred Mermaid loading. The optional ELK chunk still produces a size warning.

M8 also exercised the real API for degraded health, signed-out routing and rejection of unauthenticated requests. PostgreSQL was unavailable during that browser run, so authenticated login and the complete registration → connection → ingestion → embeddings → chat → citation journey were not verified live. The later isolated Phase 6 PostgreSQL suite validated agent persistence and APIs in a separate run. It did not provide Phase 10 browser acceptance or live Ollama inference evidence.

Retain the full live journey, endpoint and control coverage, and release readiness as outstanding verification. Keep historical audit verdicts and original milestone evidence intact. [Project status](../PROJECT_STATUS.md) · [Phase 11 handoff](../PHASE11_HANDOFF.md)
