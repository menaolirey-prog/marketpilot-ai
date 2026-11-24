"""API for the tool-using agents: Sales sandbox (synthetic conversations), Research and agent traces.

Agent-triggering endpoints are rate limited per user/tenant with a per-tenant concurrency cap. Tenant and
actor always come from the verified access context; no endpoint accepts them in the body.
"""

import uuid
from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text

from marketpilot.agents import research as research_agent
from marketpilot.agents import sales as sales_agent
from marketpilot.api.common import engine_of, fail
from marketpilot.api.ratelimit import AgentLimiter
from marketpilot.auth.deps import AccessContext, require
from marketpilot.auth.permissions import Action
from marketpilot.db.tenancy import tenant_transaction
from marketpilot.llm.service import LlmService

router = APIRouter(prefix="/v1/agents")
Reader = Annotated[AccessContext, Depends(require(Action.READ))]
Writer = Annotated[AccessContext, Depends(require(Action.CAMPAIGN_WRITE))]


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class ConversationIn(_In):
    contact_name: Annotated[str, Field(min_length=1, max_length=80)]


class MessageIn(_In):
    body: Annotated[str, Field(min_length=1, max_length=1000)]
    client_message_id: Annotated[
        str, Field(min_length=1, max_length=80, pattern=r"^[A-Za-z0-9_-]+$")
    ]


class OperatorIn(_In):
    body: Annotated[str, Field(min_length=1, max_length=1000)]
    reopen: bool = False


class SourceIn(_In):
    title: Annotated[str, Field(min_length=1, max_length=200)]
    competitor: Annotated[str, Field(min_length=1, max_length=120)] | None = None
    source_kind: Literal["competidor", "mercado", "nota"]
    reference: Annotated[str, Field(max_length=500)] | None = None
    provenance: Annotated[str, Field(min_length=1, max_length=300)]
    content: Annotated[str, Field(min_length=1, max_length=20000)]
    synthetic: bool


class ReportIn(_In):
    title: Annotated[str, Field(min_length=1, max_length=200)]
    source_ids: list[uuid.UUID] = Field(min_length=1, max_length=research_agent.MAX_SOURCES)


def _llm(request: Request) -> LlmService:
    service: LlmService = request.app.state.llm_service
    return service


def _limiter(request: Request) -> AgentLimiter:
    limiter: AgentLimiter = request.app.state.agent_limiter
    return limiter


def _rows(result: Any) -> list[dict[str, Any]]:
    return [dict(r._mapping) for r in result]


# ------------------------------------------------------------------ Sales sandbox
@router.get("/conversations")
def list_conversations(request: Request, access: Reader) -> list[dict[str, Any]]:
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        return _rows(conn.execute(text(
            "SELECT id, contact_name, status, handoff_reason, synthetic, created_at, updated_at "
            "FROM sandbox_conversations ORDER BY updated_at DESC LIMIT 100")))  # fmt: skip


@router.post("/conversations", status_code=201)
def create_conversation(body: ConversationIn, request: Request, access: Writer) -> dict[str, Any]:
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        cid = conn.execute(
            text(
                "INSERT INTO sandbox_conversations (tenant_id, contact_name, created_by) "
                "VALUES (:t, :n, :u) RETURNING id"
            ),
            {"t": access.tenant_id, "n": body.contact_name, "u": access.principal.user_id},
        ).scalar_one()
    return conversation(uuid.UUID(str(cid)), request, access)


@router.get("/conversations/{conversation_id}")
def conversation(conversation_id: uuid.UUID, request: Request, access: Reader) -> dict[str, Any]:
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        row = conn.execute(
            text(
                "SELECT id, contact_name, status, handoff_reason, synthetic, created_at, updated_at "
                "FROM sandbox_conversations WHERE id = :i"
            ),
            {"i": conversation_id},
        ).one_or_none()
        if row is None:
            raise fail(404, "conversation_not_found")
        messages = _rows(conn.execute(
            text("SELECT m.id, m.role, m.body, m.run_id, m.created_at, r.mode, r.status AS run_status "
                 "FROM sandbox_messages m LEFT JOIN agent_runs r ON r.id = m.run_id "
                 "WHERE m.conversation_id = :i ORDER BY m.created_at"), {"i": conversation_id}))  # fmt: skip
        runs = _rows(conn.execute(
            text("SELECT id, mode, status, error_code, started_at FROM agent_runs "
                 "WHERE subject_type = 'conversation' AND subject_id = :i ORDER BY started_at"),
            {"i": conversation_id}))  # fmt: skip
    return {**dict(row._mapping), "messages": messages, "runs": runs}


@router.post("/conversations/{conversation_id}/messages")
def customer_message(
    conversation_id: uuid.UUID, body: MessageIn, request: Request, access: Writer
) -> dict[str, Any]:
    """Synthetic customer message -> Sales Agent run (idempotent by client_message_id)."""
    engine = engine_of(request)
    with tenant_transaction(engine, access.tenant_id, access.actor) as conn:
        status = conn.execute(
            text("SELECT status FROM sandbox_conversations WHERE id = :i"), {"i": conversation_id}
        ).scalar_one_or_none()
        if status is None:
            raise fail(404, "conversation_not_found")
        exists = conn.execute(
            text("SELECT 1 FROM sandbox_messages WHERE conversation_id = :c AND client_message_id = :k"),
            {"c": conversation_id, "k": body.client_message_id},
        ).first()  # fmt: skip
    if exists:
        return conversation(conversation_id, request, access)  # repeated request: no new run
    if status != "abierta":
        raise fail(409, "conversation_not_open")
    with _limiter(request).slot(access.tenant_id, access.principal.user_id):
        with tenant_transaction(engine, access.tenant_id, access.actor) as conn:
            conn.execute(
                text(
                    "INSERT INTO sandbox_messages (tenant_id, conversation_id, role, body, client_message_id, "
                    "created_by) VALUES (:t, :c, 'cliente', :b, :k, :u) ON CONFLICT DO NOTHING"
                ),
                {"t": access.tenant_id, "c": conversation_id, "b": body.body,
                 "k": body.client_message_id, "u": access.principal.user_id},
            )  # fmt: skip
        outcome = sales_agent.respond(
            engine, _llm(request), tenant_id=access.tenant_id, actor=access.actor,
            role=access.role, conversation_id=conversation_id,
        )  # fmt: skip
    detail = conversation(conversation_id, request, access)
    detail["last_run"] = {
        "id": outcome.run_id,
        "status": outcome.status,
        "error_code": outcome.error_code,
    }
    return detail


@router.post("/conversations/{conversation_id}/operator")
def operator_reply(
    conversation_id: uuid.UUID, body: OperatorIn, request: Request, access: Writer
) -> dict[str, Any]:
    """Human operator answer (human-in-the-loop); optionally returns the conversation to the agent."""
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        status = conn.execute(
            text("SELECT status FROM sandbox_conversations WHERE id = :i FOR UPDATE"),
            {"i": conversation_id},
        ).scalar_one_or_none()
        if status is None:
            raise fail(404, "conversation_not_found")
        if status == "cerrada":
            raise fail(409, "conversation_closed")
        conn.execute(
            text(
                "INSERT INTO sandbox_messages (tenant_id, conversation_id, role, body, created_by) "
                "VALUES (:t, :c, 'operador', :b, :u)"
            ),
            {
                "t": access.tenant_id,
                "c": conversation_id,
                "b": body.body,
                "u": access.principal.user_id,
            },
        )
        if body.reopen and status == "derivada":
            conn.execute(
                text(
                    "UPDATE sandbox_conversations SET status = 'abierta', handoff_reason = NULL WHERE id = :i"
                ),
                {"i": conversation_id},
            )
    return conversation(conversation_id, request, access)


# ------------------------------------------------------------------ Research
@router.get("/research/sources")
def list_sources(request: Request, access: Reader) -> list[dict[str, Any]]:
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        return _rows(conn.execute(text(
            "SELECT id, title, competitor, source_kind, reference, provenance, synthetic, created_at, "
            "left(content, 400) AS excerpt, char_length(content) AS length FROM research_sources "
            "ORDER BY created_at DESC LIMIT 200")))  # fmt: skip


@router.post("/research/sources", status_code=201)
def create_source(body: SourceIn, request: Request, access: Writer) -> dict[str, Any]:
    """User-provided source: the text is stored as given; URLs are references only (never fetched)."""
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        row = conn.execute(
            text(
                "INSERT INTO research_sources (tenant_id, title, competitor, source_kind, reference, "
                "provenance, content, synthetic, created_by) VALUES (:t, :ti, :co, :k, :r, :p, :c, :s, :u) "
                "RETURNING id, created_at"
            ),
            {"t": access.tenant_id, "ti": body.title, "co": body.competitor, "k": body.source_kind,
             "r": body.reference, "p": body.provenance, "c": body.content, "s": body.synthetic,
             "u": access.principal.user_id},
        ).one()  # fmt: skip
    return {"id": row.id, "created_at": row.created_at}


@router.post("/research/reports", status_code=201)
def create_report(body: ReportIn, request: Request, access: Writer) -> dict[str, Any]:
    with _limiter(request).slot(access.tenant_id, access.principal.user_id):
        outcome = research_agent.run_research(
            engine_of(request), _llm(request), tenant_id=access.tenant_id, actor=access.actor,
            title=body.title, source_ids=body.source_ids,
        )  # fmt: skip
    if outcome.report_id is None:
        return {
            "run_id": outcome.run_id,
            "status": outcome.status,
            "error_code": outcome.error_code,
        }
    return {**report(outcome.report_id, request, access), "run_id": outcome.run_id}


@router.get("/research/reports")
def list_reports(request: Request, access: Reader) -> list[dict[str, Any]]:
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        return _rows(conn.execute(text(
            "SELECT p.id, p.title, p.status, p.created_at, p.run_id, r.mode, "
            "cardinality(p.source_ids) AS sources, (p.body ->> 'synthetic_sources')::boolean AS synthetic "
            "FROM research_reports p JOIN agent_runs r ON r.id = p.run_id ORDER BY p.created_at DESC LIMIT 100")))  # fmt: skip


@router.get("/research/reports/{report_id}")
def report(report_id: uuid.UUID, request: Request, access: Reader) -> dict[str, Any]:
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        row = conn.execute(
            text(
                "SELECT p.id, p.title, p.status, p.body, p.source_ids, p.created_at, p.run_id, r.mode "
                "FROM research_reports p JOIN agent_runs r ON r.id = p.run_id WHERE p.id = :i"
            ),
            {"i": report_id},
        ).one_or_none()
    if row is None:
        raise fail(404, "report_not_found")
    return dict(row._mapping)


# ------------------------------------------------------------------ Traces
class RunOut(BaseModel):
    id: uuid.UUID
    agent: str
    mode: str
    provider: str
    model: str | None
    status: str
    error_code: str | None
    subject_type: str
    subject_id: uuid.UUID | None
    llm_calls: int
    tool_calls: int
    retries: int
    tokens_in: int
    tokens_out: int
    latency_ms: int
    started_at: datetime
    finished_at: datetime | None


_RUNS_SQL = text(
    "SELECT id, agent, mode, provider, model, status, error_code, subjec"
    "t_type, subject_id, llm_calls, tool_calls, retries, tokens_in, tokens_out, latency_ms, started_at, finished_at FROM agent_runs "
    "WHERE (CAST(:a AS text) IS NULL OR agent = :a) ORDER BY started_at DESC LIMIT :l"
)
_RUN_SQL = text(
    "SELECT id, agent, mode, provider, model, status, error_code, subjec"
    "t_type, subject_id, llm_calls, tool_calls, retries, tokens_in, tokens_out, latency_ms, started_at, finished_at FROM agent_runs WHERE id = :i"
)


@router.get("/runs", response_model=list[RunOut])
def list_runs(request: Request, access: Reader, agent: str | None = None, limit: int = 50) -> Any:
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        return _rows(conn.execute(
            _RUNS_SQL,
            {"a": agent, "l": max(1, min(limit, 200))}))  # fmt: skip


@router.get("/runs/{run_id}")
def run_detail(run_id: uuid.UUID, request: Request, access: Reader) -> dict[str, Any]:
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        row = conn.execute(_RUN_SQL, {"i": run_id}).one_or_none()
        if row is None:
            raise fail(404, "run_not_found")
        steps = _rows(conn.execute(text(
            "SELECT seq, kind, name, status, latency_ms, tokens_in, tokens_out, detail, created_at "
            "FROM agent_steps WHERE run_id = :i ORDER BY seq"), {"i": run_id}))  # fmt: skip
        tools = _rows(conn.execute(text(
            "SELECT tool, effect, outcome, arguments, latency_ms, created_at FROM tool_calls "
            "WHERE run_id = :i ORDER BY created_at"), {"i": run_id}))  # fmt: skip
    return {
        **RunOut.model_validate(dict(row._mapping)).model_dump(),
        "steps": steps,
        "tool_call_log": tools,
    }
