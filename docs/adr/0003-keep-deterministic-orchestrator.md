# ADR-0003: Keep the deterministic orchestrator; no LangGraph, Redis, Celery or MinIO for now

- Status: Accepted (Portfolio Edition, P0)
- Date: 2026-11-24

## Context

MarketPilot already coordinates its agents through a deterministic orchestrator:
`campaigns/service.py` (`CampaignService.advance` / `_generate` / `_validate`) driven by a state machine
whose transitions are enforced **in PostgreSQL** (`campaigns/machine.py`, migrations 0008–0009:
`campaign_transition_rules`, `campaign_events_guard`). LLM execution goes through E3
(`llm/service.py`): per-tenant settings, atomic budget and provider-quota reservation, idempotency
keys, run records without prompts or responses. Human approval (four-eyes) and the deterministic
commercial-claim verifier are enforced by the database and the service layer. 714 automated tests,
including PostgreSQL integration tests, pass in CI.

The Portfolio Edition adds tool calling, a Sales Agent, a Research Agent, media rendering, simulators
and analytics. Frameworks such as LangGraph (graph orchestration), Redis/Celery (queues) and MinIO
(object storage) were considered.

## Decision

1. Keep the existing orchestrator and database state machine as the single source of truth for
   workflow state, approvals, retries and idempotency.
2. Agents remain **narrow functions** (`context -> prompt`, `text -> validated model`); deterministic
   work (orchestration, compliance, analytics aggregation, rendering) is **not** turned into agents.
3. Tool calling is added as a small in-house layer (registry + executor, P1.1) instead of a framework.
   Effectful tools call deterministic services with tenant, permission, argument, idempotency and
   limit checks; agents never get direct database access.
4. Background work (rendering, long tasks) uses a PostgreSQL-backed queue (`FOR UPDATE SKIP LOCKED`)
   and a separate worker container; files use a local Docker volume with content-addressed names.
5. Provider capabilities drive the agent loop: tool-calling requests and strict structured-output
   requests are designed as **separate calls** where the provider does not support both together
   (Groq documents that Structured Outputs do not support tool use); capabilities are verified per
   provider/model before use.

## Consequences

- Positive: one persistence model (PostgreSQL with RLS) for state, traces, queues and audit; no extra
  services to secure or host; costs stay at zero; existing tests and guarantees keep applying.
- Negative: no off-the-shelf graph visualisation or checkpointing; parallel fan-out and dynamic
  graphs need explicit code; the PostgreSQL queue suits portfolio volumes, not high throughput.
- Revisit when: workflows need dynamic branching beyond the state machine, sustained queue throughput
  exceeds what one PostgreSQL instance handles comfortably, or multi-instance deployment requires a
  shared rate limiter or object storage. Any new component needs a follow-up ADR with evidence.
