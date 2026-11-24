"""DEMO behaviour of the simulated provider for tool-using agents (deterministic, no network).

It proposes tool calls like a model would (one per turn) and builds final structured outputs ONLY from
tool results / provided sources, so every DEMO run exercises the real executor and validators.
"""

import json
import re
from typing import Any

from marketpilot.claims.textnorm import normalize
from marketpilot.llm.base import LlmRequest, ToolCallRequest

_HANDOFF = {
    "queja": r"\b(queja|reclamo|molest\w*|pesim\w*)\b",
    "precio_o_negociacion": r"\b(descuento|rebaja|negociar|mas barato)\b",
    "solicitud_cliente": r"\b(humano|persona|asesor\w*|operador\w*|alguien)\b",
}
_PRICE = r"\b(precio|cuesta|costo|valor|cuanto)\b"


def simulate(request: LlmRequest) -> tuple[str, tuple[ToolCallRequest, ...]]:
    agent = request.context.get("agent")
    if agent == "sales" and request.tools:
        return _sales_tools(request)
    if agent == "sales":
        return _sales_final(request.context), ()
    if agent == "research":
        return json.dumps(research_report(request.context), ensure_ascii=False), ()
    return "{}", ()


def _last_user(request: LlmRequest) -> str:
    for message in reversed(request.messages or ()):
        if message.get("role") == "user" and isinstance(message.get("content"), str):
            return str(message["content"])
    return request.prompt


def _sales_tools(request: LlmRequest) -> tuple[str, tuple[ToolCallRequest, ...]]:
    if any(m.get("role") == "tool" for m in request.messages or ()):
        return "Listo.", ()  # tool results received: move to the final answer
    text = normalize(_last_user(request))
    for reason, pattern in _HANDOFF.items():
        if re.search(pattern, text):
            args = {"reason": reason, "note": "Solicitud detectada en el mensaje del cliente."}
            return "", (ToolCallRequest("sim-1", "request_human_handoff", json.dumps(args)),)
    query = " ".join(re.findall(r"[a-z0-9]+", text))[:200] or "oferta"
    return "", (ToolCallRequest("sim-1", "kb_search", json.dumps({"query": query, "limit": 3})),)


def _sales_final(ctx: Any) -> str:
    data = list(ctx.get("tool_data") or [])
    customer = normalize(str(ctx.get("customer") or ""))
    handoff = next((d["data"] for d in data if d["tool"] == "request_human_handoff"), None)
    results = next((d["data"].get("resultados") for d in data if d["tool"] == "kb_search"), None)
    reply: dict[str, Any] = {"schema_version": "sales_reply.v1", "kb_version_ids": [],
                             "needs_handoff": False, "handoff_reason": None}  # fmt: skip
    if handoff:
        reply.update(reply="Gracias por escribirnos. Te pongo en contacto con una persona del equipo.",
                     intent="otro", needs_handoff=True, handoff_reason="solicitud_cliente")  # fmt: skip
    elif results:
        item = results[0]
        text = f"{item['titulo']}: {item['descripcion']}".strip()
        asks_price = bool(re.search(_PRICE, customer))
        if asks_price and item.get("precio"):
            text += f" Precio registrado: {item['precio']} {item.get('moneda') or ''}.".rstrip()
        reply.update(reply=text, intent="precio" if asks_price else "informacion_producto",
                     kb_version_ids=[item["kb_version_id"]])  # fmt: skip
    else:
        reply.update(reply="No tengo esa información registrada. Te derivo con una persona del equipo.",
                     intent="fuera_de_alcance", needs_handoff=True, handoff_reason="fuera_de_alcance")  # fmt: skip
    return json.dumps(reply, ensure_ascii=False)


def _sentences(text: str) -> list[str]:
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", text) if len(s.strip()) > 12]


def research_report(ctx: Any) -> dict[str, Any]:
    """Grounded DEMO report: every statement is a verbatim excerpt of a provided source."""
    sources = list(ctx.get("sources") or [])
    own = list(ctx.get("own_offers") or [])
    competitors: dict[str, dict[str, Any]] = {}
    for src in sources:
        name = src.get("competitor") or "Mercado"
        entry = competitors.setdefault(
            name, {"name": name, "value_propositions": [], "messages": []}
        )
        sentences = _sentences(src["content"])
        for sentence in sentences[:2]:
            entry["value_propositions"].append(
                {"statement": sentence[:300], "source_id": src["id"], "evidence": sentence[:300]}
            )
        for sentence in sentences[2:3]:
            entry["messages"].append(
                {"statement": sentence[:300], "source_id": src["id"], "evidence": sentence[:300]}
            )
    missing = []
    if not any(
        re.search(r"\d", s["content"]) and re.search(_PRICE, normalize(s["content"]))
        for s in sources
    ):
        missing.append("Precios de los competidores: no aparecen en las fuentes aportadas.")
    missing.append("Resultados comerciales de los competidores: no hay datos verificables.")
    opportunities = [
        {"statement": f"Destacar lo que la KB autorizada ya respalda: {o['titulo']}.",
         "rationale": "Diferencia basada en información propia autorizada, no en supuestos.",
         "source_ids": [sources[0]["id"]] if sources else [], "kb_version_ids": [o["kb_version_id"]]}
        for o in own[:2]
    ]  # fmt: skip
    return {
        "schema_version": "research.v1",
        "summary": f"Análisis de {len(sources)} fuente(s) aportada(s) sobre {len(competitors)} actor(es).",
        "competitors": list(competitors.values()),
        "opportunities": opportunities,
        "missing_information": missing,
    }
