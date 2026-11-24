"""Concrete tools. Read tools only see the AUTHORISED KB of the context tenant (RLS); the write tool is a
deterministic service on the context conversation (never one chosen by the model)."""

import re
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import Connection, text

from marketpilot.agentic.tools import ToolContext, ToolSpec
from marketpilot.agents.context import KbFact, load_tenant_facts
from marketpilot.auth.permissions import Action
from marketpilot.claims.textnorm import normalize

HandoffReason = Literal[
    "solicitud_cliente", "precio_o_negociacion", "queja", "fuera_de_alcance",
    "afirmacion_no_verificable",
]  # fmt: skip
_UUID = r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"


class _Args(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class KbSearchArgs(_Args):
    query: Annotated[str, Field(min_length=1, max_length=200)]
    limit: Annotated[int, Field(ge=1, le=5)] = 3


class GetOfferArgs(_Args):
    kb_version_id: Annotated[str, Field(pattern=_UUID)]


class HandoffArgs(_Args):
    reason: HandoffReason
    note: Annotated[str, Field(max_length=300)] = ""


def _summary(fact: KbFact) -> dict[str, Any]:
    return {
        "kb_version_id": fact.version_id,
        "tipo": fact.kind,
        "titulo": fact.title,
        "descripcion": fact.description[:300],
        "precio": str(fact.price_amount) if fact.price_amount is not None else None,
        "moneda": fact.price_currency,
        "caracteristicas": list(fact.features[:5]),
        "condiciones": fact.conditions[:300],
    }


def _words(value: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", normalize(value)) if len(w) > 2}


def kb_search(conn: Connection, ctx: ToolContext, args: KbSearchArgs) -> dict[str, Any]:
    facts = load_tenant_facts(conn)
    query = _words(args.query)
    scored = sorted(
        ((len(query & _words(f.text_corpus())), f) for f in facts if f.kind != "business_profile"),
        key=lambda x: (-x[0], x[1].title),
    )
    hits = [f for score, f in scored if score > 0][: args.limit] or [f for _, f in scored][:1]
    profile = next((f for f in facts if f.kind == "business_profile"), None)
    return {
        "resultados": [_summary(f) for f in hits],
        "perfil": (
            {"kb_version_id": profile.version_id, "tono": profile.tone,
             "restricciones": list(profile.restrictions[:5])} if profile else None
        ),
    }  # fmt: skip


def get_offer(conn: Connection, ctx: ToolContext, args: GetOfferArgs) -> dict[str, Any]:
    fact = next((f for f in load_tenant_facts(conn) if f.version_id == args.kb_version_id), None)
    if fact is None:
        return {"encontrado": False}
    data = _summary(fact)
    data["fechas"] = [{"etiqueta": label, "fecha": d} for label, d in fact.key_dates]
    data["vigente_hasta"] = fact.valid_until.date().isoformat() if fact.valid_until else None
    return {"encontrado": True, "oferta": data}


def request_human_handoff(conn: Connection, ctx: ToolContext, args: HandoffArgs) -> dict[str, Any]:
    if ctx.subject_id is None:
        raise ValueError("sin conversación en el contexto")
    row = conn.execute(
        text(
            "UPDATE sandbox_conversations SET status = 'derivada', handoff_reason = :r "
            "WHERE id = :c AND status = 'abierta' RETURNING status"
        ),
        {"r": args.reason, "c": ctx.subject_id},
    ).one_or_none()
    if row is None:
        current = conn.execute(
            text("SELECT status FROM sandbox_conversations WHERE id = :c"), {"c": ctx.subject_id}
        ).scalar_one()
        return {"derivada": current == "derivada", "estado": current}
    conn.execute(
        text(
            "INSERT INTO sandbox_messages (tenant_id, conversation_id, role, body, run_id) "
            "VALUES (:t, :c, 'sistema', :b, :r)"
        ),
        {"t": ctx.tenant_id, "c": ctx.subject_id, "r": ctx.run_id,
         "b": f"Conversación derivada a un operador humano (motivo: {args.reason})."},
    )  # fmt: skip
    return {"derivada": True, "estado": "derivada"}


TOOLS: dict[str, ToolSpec] = {
    spec.name: spec
    for spec in (
        ToolSpec("kb_search", "Busca productos y servicios AUTORIZADOS de la empresa (KB).",
                 KbSearchArgs, "read", frozenset({"sales", "research"}), Action.READ, kb_search),
        ToolSpec("get_offer", "Devuelve una oferta AUTORIZADA por su kb_version_id.",
                 GetOfferArgs, "read", frozenset({"sales"}), Action.READ, get_offer),
        ToolSpec("request_human_handoff", "Deriva la conversación a un operador humano.",
                 HandoffArgs, "write", frozenset({"sales"}), Action.CAMPAIGN_WRITE,
                 request_human_handoff, max_calls_per_run=1),
    )
}  # fmt: skip
