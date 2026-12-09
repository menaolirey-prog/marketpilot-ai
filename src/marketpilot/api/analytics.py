"""Commercial analytics: funnel, conversions, pipeline value, leads, follow-ups, WhatsApp and campaigns.

Read-only. Every block separates observed from simulated records, and what cannot be measured
without connected accounts is listed as unavailable instead of estimated.
"""

import csv
import io
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import Response
from sqlalchemy import Connection, text

from marketpilot.analytics import commercial as calc
from marketpilot.api.common import engine_of
from marketpilot.auth.deps import AccessContext, require
from marketpilot.auth.permissions import Action
from marketpilot.db.tenancy import tenant_transaction

router = APIRouter(prefix="/v1/analytics")
Reader = Annotated[AccessContext, Depends(require(Action.READ))]
Days = Annotated[int, Query(ge=7, le=730)]

LEGEND = {
    "observado": "Registros reales de la empresa (contactos, oportunidades y mensajes no sintéticos).",
    "simulado": "Conversaciones de prueba, simulador de WhatsApp y publicaciones en modo DEMO.",
    "no_disponible": "No se puede medir sin una cuenta conectada; no se estima.",
}


def _rows(conn: Connection, sql: str, **params: Any) -> list[dict[str, Any]]:
    return [dict(r._mapping) for r in conn.execute(text(sql), params)]


def _opportunities(conn: Connection, days: int) -> list[dict[str, Any]]:
    return _rows(
        conn,
        "SELECT o.id, o.title, o.stage, o.synthetic, o.value_amount, o.value_currency, o.lost_reason, "
        "o.campaign_id, o.created_at, o.closed_at, c.name AS contact_name, c.source, "
        "coalesce((SELECT array_agg(a.body ORDER BY a.created_at) FROM crm_activities a "
        "WHERE a.opportunity_id = o.id AND a.kind = 'cambio_etapa'), ARRAY[]::text[]) AS notes "
        "FROM crm_opportunities o JOIN crm_contacts c ON c.id = o.contact_id "
        "WHERE o.created_at >= now() - make_interval(days => :d) ORDER BY o.created_at",
        d=days,
    )


def _opp(row: dict[str, Any]) -> calc.Opp:
    return calc.Opp(
        stage=row["stage"],
        synthetic=row["synthetic"],
        history=calc.stages_from_notes(row["notes"]),
        value=row["value_amount"],
        currency=row["value_currency"],
        lost_reason=row["lost_reason"],
    )


def _leads(conn: Connection, days: int) -> dict[str, Any]:
    rows = _rows(
        conn,
        "SELECT source, synthetic, date_trunc('week', created_at)::date AS week, count(*) AS n "
        "FROM crm_contacts WHERE created_at >= now() - make_interval(days => :d) "
        "GROUP BY 1, 2, 3 ORDER BY 3",
        d=days,
    )
    out: dict[str, Any] = {}
    for name, items in calc.split(rows).items():
        by_source: dict[str, int] = {}
        by_week: dict[str, int] = {}
        for r in items:
            by_source[r["source"]] = by_source.get(r["source"], 0) + r["n"]
            by_week[r["week"].isoformat()] = by_week.get(r["week"].isoformat(), 0) + r["n"]
        out[name] = {
            "total": sum(by_source.values()),
            "por_origen": by_source,
            "por_semana": sorted(by_week.items()),
        }
    return out


def _followups(conn: Connection) -> dict[str, Any]:
    rows = _rows(
        conn,
        "SELECT c.synthetic, f.due_at, d.created_at AS done_at, f.due_at < now() AS past "
        "FROM crm_activities f JOIN crm_contacts c ON c.id = f.contact_id "
        "LEFT JOIN crm_activities d ON d.ref_id = f.id WHERE f.kind = 'seguimiento'",
    )
    out: dict[str, Any] = {}
    for name, items in calc.split(rows).items():
        done = [r for r in items if r["done_at"] is not None]
        on_time = sum(r["done_at"] <= r["due_at"] for r in done)
        out[name] = {
            "programados": len(items),
            "pendientes": sum(r["done_at"] is None for r in items),
            "vencidos": sum(r["done_at"] is None and r["past"] for r in items),
            "cumplidos": len(done),
            "cumplidos_a_tiempo": calc.ratio(on_time, len(done)),
        }
    return out


def _whatsapp(conn: Connection, days: int) -> dict[str, Any]:
    rows = _rows(
        conn,
        "SELECT v.channel, v.synthetic, v.status, v.last_inbound_at > now() - interval '24 hours' AS window_open, "
        "(SELECT count(*) FROM sandbox_messages m WHERE m.conversation_id = v.id AND m.role = 'cliente') AS inbound, "
        "(SELECT count(*) FROM sandbox_messages m WHERE m.conversation_id = v.id AND m.role = 'agente') AS replies, "
        "EXISTS (SELECT 1 FROM crm_contacts c WHERE c.conversation_id = v.id) AS in_crm "
        "FROM sandbox_conversations v WHERE v.created_at >= now() - make_interval(days => :d)",
        d=days,
    )
    out: dict[str, Any] = {}
    for name, items in calc.split(rows).items():
        wa = [r for r in items if r["channel"] == "whatsapp"]
        out[name] = {
            "conversaciones": len(items),
            "por_canal": {
                "whatsapp": len(wa),
                "sandbox_agente_ventas": len(items) - len(wa),
            },
            "mensajes_cliente": sum(r["inbound"] for r in items),
            "respuestas_agente": sum(r["replies"] for r in items),
            "derivadas_a_persona": sum(r["status"] == "derivada" for r in items),
            "ventana_24h_abierta": sum(bool(r["window_open"]) for r in wa),
            "registradas_en_crm": calc.ratio(sum(r["in_crm"] for r in items), len(items)),
        }
    return out


def _campaigns(conn: Connection, opps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows = _rows(
        conn,
        "SELECT k.id, k.name, k.state, k.channels, k.created_at, "
        "(SELECT count(DISTINCT p.piece_ref) FROM creative_pieces p WHERE p.campaign_id = k.id "
        "AND p.status = 'aprobado') AS approved_pieces, "
        "(SELECT count(*) FROM creative_reels r WHERE r.campaign_id = k.id AND r.status = 'aprobado') AS approved_reels, "
        "(SELECT count(*) FROM publications u WHERE u.campaign_id = k.id AND u.status = 'publicada' AND u.mode <> 'REAL') AS demo_published, "
        "(SELECT count(*) FROM publications u WHERE u.campaign_id = k.id AND u.status = 'publicada' AND u.mode = 'REAL') AS real_published, "
        "(SELECT count(*) FROM publications u WHERE u.campaign_id = k.id AND u.status = 'programada' AND u.mode <> 'REAL') AS demo_scheduled, "
        "(SELECT count(*) FROM crm_contacts c WHERE c.campaign_id = k.id AND NOT c.synthetic) AS leads_observed "
        "FROM campaigns k ORDER BY k.created_at DESC LIMIT 50",
    )
    out = []
    for r in rows:
        mine = [o for o in opps if o["campaign_id"] == r["id"]]
        out.append(
            {
                "id": r["id"],
                "nombre": r["name"],
                "estado": r["state"],
                "canales": r["channels"],
                "produccion": {
                    "piezas_aprobadas": r["approved_pieces"],
                    "reels_aprobados": r["approved_reels"],
                },
                "publicaciones_simuladas": {
                    "publicadas_demo": r["demo_published"],
                    "programadas_demo": r["demo_scheduled"],
                },
                "publicaciones_reales": r["real_published"],
                "contactos_observados": r["leads_observed"],
                "oportunidades": calc.funnel(_opp(o) for o in mine)["observado"]["oportunidades"],
                "valor": calc.money(_opp(o) for o in mine)["observado"],
                "alcance_e_interacciones": "no_disponible",  # sin métricas de las plataformas
            }
        )
    return out


def _unavailable(conn: Connection) -> list[dict[str, str]]:
    wa = conn.execute(text("SELECT count(*) FROM whatsapp_accounts WHERE active")).scalar_one()
    items = [
        {
            "metrica": "Alcance, impresiones e interacciones en Instagram y Facebook",
            "motivo": "No hay cuenta de Meta conectada; las publicaciones son DEMO.",
        },
        {
            "metrica": "Alcance e interacciones en LinkedIn",
            "motivo": "No hay página de LinkedIn conectada.",
        },
        {
            "metrica": "Atribución de ventas a anuncios pagados",
            "motivo": "No hay campañas de pago ni píxel de conversión conectados.",
        },
        {
            "metrica": "Pronóstico de ventas",
            "motivo": "No se calcula: no hay histórico suficiente para validar un modelo predictivo.",
        },
    ]
    if not wa:
        items.insert(
            2,
            {
                "metrica": "Conversaciones reales de WhatsApp",
                "motivo": "No hay número de WhatsApp Business conectado; solo hay datos del simulador.",
            },
        )
    return items


@router.get("/commercial")
def commercial(request: Request, access: Reader, days: Days = 90) -> dict[str, Any]:
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        opps = _opportunities(conn, days)
        parsed = [_opp(o) for o in opps]
        return {
            "ventana_dias": days,
            "leyenda": LEGEND,
            "muestra_minima": calc.MIN_SAMPLE,
            "embudo": calc.funnel(parsed),
            "valor_pipeline": calc.money(parsed),
            "leads": _leads(conn, days),
            "seguimientos": _followups(conn),
            "whatsapp": _whatsapp(conn, days),
            "campanas": _campaigns(conn, opps),
            "no_disponible": _unavailable(conn),
        }


@router.get("/opportunities.csv")
def export_opportunities(request: Request, access: Reader, days: Days = 365) -> Response:
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        opps = _opportunities(conn, days)
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(
        ["oportunidad", "contacto", "origen_contacto", "etapa", "etapa_mas_avanzada", "valor",
         "moneda", "motivo_perdida", "creada", "cerrada", "dato"]
    )  # fmt: skip
    for o in opps:
        reached = calc.FUNNEL[calc.furthest(o["stage"], calc.stages_from_notes(o["notes"]))]
        writer.writerow(
            [_cell(o["title"]), _cell(o["contact_name"]), o["source"], o["stage"], reached,
             o["value_amount"] or "", o["value_currency"] or "", _cell(o["lost_reason"] or ""),
             o["created_at"].isoformat(), o["closed_at"].isoformat() if o["closed_at"] else "",
             calc.origin(o["synthetic"])]
        )  # fmt: skip
    return Response(
        "﻿" + buffer.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="oportunidades.csv"'},
    )


def _cell(value: str) -> str:
    """Neutralises spreadsheet formulas in user-provided text (CSV injection)."""
    return "'" + value if value[:1] in ("=", "+", "-", "@", "\t", "\r") else value
