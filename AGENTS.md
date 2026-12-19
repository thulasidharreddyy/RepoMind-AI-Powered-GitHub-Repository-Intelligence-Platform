# RepoMind instructions for Codex

RepoMind is an existing application. Preserve its architecture, user work and completed features. Make the smallest coherent change that satisfies the authorized task.

## Start each session

1. Confirm the working directory. Read [PROJECT_CONTEXT.md](PROJECT_CONTEXT.md) and the current request. For agent work, read [PHASE6_HANDOFF.md](PHASE6_HANDOFF.md) and the latest independent audit it cites.
2. Check the actual files before relying on project summaries. Distinguish observed source behavior, historical reports and proposed work. If Git metadata is present, inspect the branch, staged, unstaged and untracked paths before editing. If absent, report that limitation. Do not initialize, reset, clean or commit the workspace without explicit authorization.
3. Stay within the requested phase and file scope. Inspection or documentation alone authorizes no implementation. Use [PROJECT_STATUS.md](PROJECT_STATUS.md) for current phase disposition. Begin Phase 11 only after explicit user authorization.

## Preserve behavior and data

- Prefer focused fixes. Do not overwrite or remove existing functionality without a technical justification and authorization for that scope. Preserve unrelated work. Avoid speculative redesigns, broad formatting changes and unnecessary dependencies.
- Preserve the separation between FastAPI endpoints, services, retrieval, agent orchestration and the React UI. Keep agent tools read-only. Protect source provenance, resource ownership, bounded execution and repository isolation.
- Protect PostgreSQL data, Chroma collections, local models and Docker volumes. Never run destructive database or volume operations against development or user data. Do not rewrite migration history. Justify any technically necessary schema change explicitly and use a forward migration within the approved scope.
- Keep credentials, real environment files, private repository content and generated runtime data out of commits, reports and command output. Keep development services on trusted local interfaces.

## Verify and report

- Run relevant tests after behavior changes. Add regression cases for reproduced failures. Never weaken, remove, skip or relax a test to obtain a pass. If an existing expectation conflicts with an audit, document the discrepancy and preserve coverage.
- Use the isolated PostgreSQL test database for integration and migration tests. Verify the target first. The integration fixtures apply migrations. Run suites sharing that database sequentially. See [verification guidance](PROJECT_CONTEXT.md#verification-infrastructure).
- For documentation-only work, check paths, references and scope without starting the application. Honor explicit read-only and no-execution requests.
- Report exact files changed, actual commands and results, failures, skipped or blocked checks, assumptions and remaining risks. Never claim a test passed unless you executed it and observed that result. Attribute earlier counts to the specific report or log.
- Distinguish implementation verification from an independent verdict. Consult the [Phase 6 handoff](PHASE6_HANDOFF.md) for the post-audit correction and its test record.
