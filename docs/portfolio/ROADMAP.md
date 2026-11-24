# MarketPilot AI — Portfolio Edition roadmap

Target: a multi-tenant marketing platform that demonstrates AI-engineering skills with **zero
additional cost**. Real advertising, real messaging and paid APIs are out of scope. Architecture
decisions: [ADR-0003](../adr/0003-keep-deterministic-orchestrator.md).

## Modes (strictly separated)

| Label | Meaning | Rule |
|---|---|---|
| **LIVE** | Real execution against a verified free provider or an optional local model | Requires authentication, budgets and limits. If the provider is unavailable the run **fails visibly**; it never falls back silently to DEMO |
| **DEMO** | Deterministic simulated provider and synthetic data | Always labelled; never presented as a real run |
| **REPLAY** | Previously recorded runs and artefacts | Read-only; shows when and with which provider/model it was recorded |

The future Showcase is an interactive static app in a **separate public repository** (no private data,
no credentials, no backend, no paid calls). Visitors explore demo companies, recorded runs, creatives,
simulated approvals, leads and dashboards with isolated local state that never reaches a server.

## Cross-cutting security (every stage, not deferred to P7)

Each stage must ship, for its own surface: RLS and cross-tenant tests, role checks, rate limits and
concurrency limits, tool argument validation, prompt-injection tests, audit records, no secrets in
logs/traces, and labelled LIVE/DEMO/REPLAY data.

## Stages

| Stage | Goal | Main reuse |
|---|---|---|
| **P0** | Scope, ADR-0003, reproducible local login (Dex), preservation of the creative WIP | — |
| **P1.1** | Tool registry: contracts, validation, permissions, limits, security; API rate limiting | E3, RLS, audit, permissions matrix |
| **P1.2** | Sales Agent grounded in the KB, traces, evaluations | P1.1, verifier det-2, KB |
| **P1.3** | Research Agent over user-provided/authorised sources; real validation of Strategy and Content with a verified free provider (authorised runs only) | P1.1–P1.2, Strategy/Content agents |
| **P2** | Creative Studio: real PNG/MP4 (Pillow, FFmpeg), brand kit, worker; no voice until licences are verified | Preserved branch `feat/creative-production` |
| **P3** | Campaign Simulator: ads sandbox, simulated publishing, calendar, error/retry events | State machine, idempotency |
| **P4** | WhatsApp-style sandbox inbox and CRM (synthetic conversations, explainable lead scoring, human handoff) | Sales Agent |
| **P5** | Analytics and observability (real technical metrics vs synthetic business metrics) | `llm_runs`, traces |
| **P6** | UX/UI (English first, Spanish later) and interactive Showcase | Existing React app |
| **P7** | Final evaluations and documentation | `evaluation/run.py` |
| **P8** | Portfolio launch (public Showcase repository, video, screenshots) | — |

Optional, not before explicit approval: Ollama as a LIVE provider (no model downloads yet).

## P1.1 — Tool registry (exact scope)

**In scope**

1. `ToolSpec` contract: name, description, argument model (Pydantic, `extra="forbid"`, bounded
   strings/lists), result model, effect (`read` | `write`), allowed agents, required permission
   (existing `Action` matrix), per-run call limit, timeout, maximum result size.
2. `ToolExecutor`: the only path from a model's tool call to code. It checks, in order: known tool,
   agent allow-list, argument schema, actor permission, per-run and per-tool limits, idempotency (write
   tools), timeout, result size. Tenant and actor come **only** from the server-side context, never
   from model arguments. Errors map to a fixed taxonomy (`unknown_tool`, `not_allowed`,
   `invalid_arguments`, `forbidden`, `limit_exceeded`, `timeout`, `result_too_large`, `tool_error`).
3. Effectful tools call deterministic service functions (no SQL from tools, no generic query tool).
4. `tool_calls` table (migration 0010): tenant-scoped, RLS (read/insert only for `mp_app`), stores tool
   name, argument hash and validated arguments, outcome code, latency and idempotency key; append-only.
   Write-tool replays with the same key return the stored outcome without re-executing.
5. Tool results are returned to the model as **data** (delimited, size-capped); instructions inside
   results are not followed.
6. Provider adapter: tool-call request/response mapping for the simulated provider (scripted tool calls
   for tests) and a **documented capability matrix** for Groq `openai/gpt-oss-120b` (tool use; tool
   use is not combined with strict structured outputs in one request). Verification of the matrix
   against official docs is part of P1.1; real calls are not.
7. Two reference tools to exercise the contract: `kb_search` (read, authorised KB of the tenant only) and
   `record_note` (write, idempotent, demonstrates effect controls). Sales-specific tools belong to P1.2.
8. API rate limiting (cross-cutting): per-principal and per-tenant limits on agent-triggering endpoints,
   `429` with `Retry-After`; in-process implementation documented as single-instance.
9. RLS audit (`db/rls_audit.py`) updated for the new table; documentation of the contract.

**Out of scope**: Sales Agent, inbox/CRM, traces UI, Research Agent, real provider calls, frontend.

### Acceptance criteria

- No path from a model to code bypasses `ToolExecutor`; no tool accepts tenant or actor arguments.
- Every rejection produces one taxonomy code and an audited `tool_calls` row without raw secrets.
- Write tools are idempotent under concurrent duplicate calls (one effect, same outcome).
- Limits enforced: per-run calls, per-tool calls, timeout, result size; rate limiter returns `429`.
- Cross-tenant: a tool executed in tenant A can neither read nor write tenant B data (RLS-backed).
- Prompt-injection text inside KB entries or tool results does not trigger extra tool calls or change
  permissions in the scripted-provider tests.
- `rls_audit.audit_all` clean; ruff, mypy, full pytest (incl. integration) and the three CI jobs green.
- No new runtime dependency, no paid service, no real provider call.

### Tests

| Kind | Cases |
|---|---|
| Unit | Schema validation (extra fields, oversize, wrong types); unknown tool; agent not allowed; permission per role; limits; timeout; oversize result; error taxonomy; injection text in results treated as data |
| Integration (PostgreSQL) | RLS and cross-tenant on `tool_calls`; idempotent concurrent write calls; audit rows; role matrix |
| Scripted provider | Multi-step tool loop; malformed tool call; tool loop exceeding limits; final structured output in a separate call |
| API | Rate limit `429` + `Retry-After`; unauthenticated/forbidden access |

### GO / NO-GO for P1.1

- **GO** when: P0 is approved and merged; the creative WIP remains preserved; the Groq tool-use
  capability is confirmed in official documentation (or the adapter is limited to the simulated
  provider until it is).
- **NO-GO** if: the design requires a new paid service or dependency, weakens RLS/permissions, lets
  models choose tenant/actor, or needs real provider calls to pass tests.

## Cost

All stages target **USD 0**: existing open-source stack (FastAPI, PostgreSQL, React, Docker), local
workers and storage, free provider tiers only for authorised LIVE runs (limits verified in the
provider console; they can change), GitHub Actions within the free allowance (to be verified for the
private repository). Free-tier availability is never assumed permanent.

## Status

- Block 1 (P1.1–P1.3: tool calling, Sales Agent, Research Agent, traces): see [block1-ai-core.md](block1-ai-core.md).
