# Block 1 — AI Engineering Core

Tool calling, Sales Agent, Research Agent and structured traces on top of the existing orchestrator
([ADR-0003](../adr/0003-keep-deterministic-orchestrator.md)). Zero additional cost.

## Provider capabilities (verified in official docs, 2026-11-24)

| Groq `openai/gpt-oss-120b` | Status | Design consequence |
|---|---|---|
| Local tool use (`tools`, `tool_choice`, `tool_calls`, role `tool`) | Supported | Tool phase uses local function tools only |
| Parallel tool use | **Not supported** | One tool call per turn; the executor still handles lists safely |
| Strict Structured Outputs | Supported | Final answers use `strict: true` |
| Tool use **with** Structured Outputs in one request | Not supported | Tool calls and the final structured answer are **separate calls** (`TOOLS_WITH_SCHEMA` guard) |
| Built-in tools (browser search, code execution) | Exist; cost not documented on the pages read | **Never used** |
| Gemini tools | Not enabled | Explicit `TOOLS_NOT_SUPPORTED` error, never a silent fallback |

## Architecture

```
user/API ─► agent (sales | research)            DB (RLS per tenant)
             │  E3 LlmService.run (budget, quota, idempotency, llm_runs)
             │  ├─ tool phase: model proposes calls ─► ToolExecutor ─► deterministic services
             │  └─ final phase: strict JSON (separate call)
             ├─ deterministic validation (grounding + det-2 / verbatim evidence)
             └─ Trace ─► agent_runs / agent_steps / tool_calls
```

- **ToolExecutor** (`agentic/tools.py`): the only path from a model tool call to code. Checks, in order:
  unknown tool, agent allow-list, strict argument schema (`extra="forbid"`), role permission, per-run and
  per-tool limits, write idempotency, DB statement timeout, result size. Tenant, actor and subject (the
  conversation) come from the server context; models can never choose them. Write effects and their
  record share one transaction keyed by an idempotency key, so concurrent duplicates have one effect.
- **Tools** (`agentic/toolset.py`): `kb_search`, `get_offer` (read, authorised KB of the tenant only) and
  `request_human_handoff` (write, deterministic service on the context conversation).
- **Sales Agent** (`agents/sales.py`): tool phase (≤3 rounds) + strict `sales_reply.v1`. Cited sources must
  come from tool results of the same run and the reply must pass det-2; otherwise it is **withheld** and the
  conversation is handed off to a human. Human operators can answer and return the conversation.
- **Research Agent** (`agents/research.py`): user-provided sources only (URLs are references, never
  fetched). Strict `research.v1`; every finding must quote its source **verbatim**, competitors must
  appear in the sources and KB references must be the tenant's. Failing reports are stored as `bloqueado`.
- **Traces** (`agentic/trace.py`, migration 0010): agent, mode (`LIVE` real provider / `DEMO` simulated),
  provider, model, tokens, latency, retries, tool calls, validations. Strategy and Content generations are
  traced too. No prompts, raw responses or model reasoning are stored.
- **Limits**: per-agent output cap (E3 uses `min(tenant setting, agent cap)`; sales 1200, research 3000) so a
  multi-call turn fits 8000 TPM; per-user/per-tenant rate limit and per-tenant concurrency on agent
  endpoints (`429` + `Retry-After`, in-process, single instance).

## Real validation (Groq free tier, 7 requests in total)

Free tier without a payment method as verified by the operator in the Groq console on 2026-11-23
(`verified_source` in the provider policy). Evidence files are local and not versioned.

| Run | Requests | Result |
|---|---|---|
| Strategy (strict mode) | 1 | Rejected by our validator: fields named `description` were missing → found a real bug (the strict-schema transform dropped property names that look like JSON-Schema keywords). Fixed + regression test |
| Strategy + Content | 2 | Strategy **valid**. Content generated for the first time; det-2 blocked it (25 findings). 16 were false positives from typographic hyphens in dates (`2027‐02‐01`) → normalisation fixed + regression test; re-verifying the same output offline leaves 9 legitimate findings (guarantee, promised result, urgency, superlative, unsupported benefit, profile restriction, non-literal declared claims) |
| Sales (app, E3) | 3 | `tools-1` → `kb_search` → `tools-2` → strict final; grounded reply with the KB price; det-2 clean; 1850+406 tokens, 7.0 s |
| Research (app, E3) | 1 (+1 rejected locally) | First attempt rejected **before** the network by E3's per-minute quota (correct protection). Retry: grounded report, all evidence verbatim |

## Known limitations

- The in-process rate limiter is per API instance.
- Research quality: the model may list as "missing" data that exists in the KB; human review applies.
- Real Content output is still blocked by det-2 in practice (the model adds unsupported claims): human
  correction is required before approval, by design.
- Sandbox conversations and research sources are synthetic or user-provided; nothing is sent externally.
