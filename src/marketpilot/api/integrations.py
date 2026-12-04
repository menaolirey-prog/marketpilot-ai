"""Integrations and activation: the REAL state of every connector, read from configuration and data.

Levels: 1 implemented locally · 2 validated with a simulator · 3 connected to the real API ·
4 verified with a real account · 5 enabled for production. A level is only claimed when the server
can see the evidence for it; credentials are never shown, only whether they are present.
"""

import os
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from sqlalchemy import text

from marketpilot.api import social as social_api
from marketpilot.api.common import engine_of
from marketpilot.auth.deps import AccessContext, require
from marketpilot.auth.permissions import Action
from marketpilot.core.config import Settings
from marketpilot.creative import voice
from marketpilot.db.tenancy import tenant_transaction

router = APIRouter(prefix="/v1/integrations")
Reader = Annotated[AccessContext, Depends(require(Action.READ))]


def _item(
    key: str, name: str, state: str, level: int, evidence: str, missing: list[str],
    cost: str, external: bool = True,
) -> dict[str, Any]:  # fmt: skip
    return {"key": key, "name": name, "state": state, "level": level, "evidence": evidence,
            "missing": missing, "cost": cost, "external": external}  # fmt: skip


@router.get("")
def status(request: Request, access: Reader) -> list[dict[str, Any]]:
    settings: Settings = request.app.state.settings
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        llm = conn.execute(text("SELECT provider, model FROM tenant_llm_settings")).one_or_none()
        live_runs = conn.execute(
            text("SELECT count(*) FROM agent_runs WHERE mode = 'LIVE' AND status = 'ok'")
        ).scalar_one()
        images = conn.execute(text("SELECT count(*) FROM image_generations")).scalar_one()
        feeds = conn.execute(
            text(
                "SELECT count(*), count(*) FILTER (WHERE EXISTS (SELECT 1 FROM trend_fetches t "
                "WHERE t.feed_id = f.id AND t.status = 'ok')) FROM trend_feeds f"
            )
        ).one()
        wa = conn.execute(
            text("SELECT phone_number_id, active FROM whatsapp_accounts")
        ).one_or_none()
        wa_real = conn.execute(
            text(
                "SELECT count(*) FROM sandbox_conversations WHERE channel = 'whatsapp' AND NOT synthetic"
            )
        ).scalar_one()
        wa_sim = conn.execute(
            text(
                "SELECT count(*) FROM sandbox_conversations WHERE channel = 'whatsapp' AND synthetic"
            )
        ).scalar_one()
        published = {
            (r.channel, r.mode): r.n
            for r in conn.execute(
                text(
                    "SELECT channel, mode, count(*) AS n FROM publications WHERE status = 'publicada' GROUP BY 1, 2"
                )
            )
        }
        connections = {
            (r.provider, r.mode): r.n
            for r in conn.execute(
                text(
                    "SELECT provider, mode, count(*) AS n FROM social_connections WHERE status = 'activa' GROUP BY 1, 2"
                )
            )
        }
        agenda = conn.execute(text("SELECT count(*) FROM crm_appointments")).scalar_one()
    out: list[dict[str, Any]] = []

    groq_policy = settings.llm_providers.get("groq")
    groq_key = bool(groq_policy and os.environ.get(groq_policy.api_key_env))
    if llm is not None and llm.provider == "groq" and groq_key and live_runs:
        out.append(_item("groq", "Groq (texto)", "operativo", 4,
                         f"modelo {llm.model}; {live_runs} ejecuciones reales correctas", [],
                         "cuota del plan gratuito"))  # fmt: skip
    else:
        missing = []
        if not groq_key:
            missing.append("Clave GROQ_API_KEY en el servidor")
        if not (groq_policy and groq_policy.free_tier_confirmed):
            missing.append("Confirmar el plan gratuito en la política del operador")
        if llm is None or llm.provider != "groq":
            missing.append("Elegir Groq en Configuración → IA de esta empresa")
        out.append(_item("groq", "Groq (texto)", "pendiente de configuración", 1,
                         f"proveedor actual: {llm.provider if llm else 'ninguno'}", missing, "cuota del plan gratuito"))  # fmt: skip

    cf_ok = settings.cloudflare_account_id is not None and settings.cloudflare_api_token is not None
    if cf_ok and settings.cloudflare_free_plan_confirmed:
        out.append(_item("cloudflare", "Cloudflare Workers AI (imágenes)", "operativo", 4 if images else 3,
                         f"{images} generaciones registradas; cada lote requiere autorización", [],
                         "cuota diaria gratuita (neurons)"))  # fmt: skip
    else:
        out.append(_item("cloudflare", "Cloudflare Workers AI (imágenes)", "pendiente de configuración", 1, "sin credenciales en el servidor",
                         ["CLOUDFLARE_ACCOUNT_ID y CLOUDFLARE_API_TOKEN", "Confirmar plan gratuito"], "cuota diaria gratuita"))  # fmt: skip

    voices = [v for v in voice.VOICES.values() if voice.installed(v.id)]
    out.append(_item("voz", "Voz local (Piper y Kokoro)", "operativo" if voices else "error", 5 if voices else 1,
                     f"{len(voices)} voces instaladas en el servidor; sin servicios externos", [] if voices else ["Instalar las voces en la imagen"],
                     "gratuito (local)", external=False))  # fmt: skip

    total, ok = feeds
    out.append(_item("rss", "Fuentes RSS/Atom (tendencias)", "operativo" if ok else "pendiente de configuración", 3 if ok else 1,
                     f"{total} fuentes, {ok} consultadas con éxito", [] if total else ["Añadir fuentes en Tendencias"], "gratuito"))  # fmt: skip

    wa_server = (
        settings.whatsapp_app_secret is not None
        and settings.whatsapp_verify_token is not None
        and getattr(request.app.state, "scheduler_engine", None) is not None
    )
    wa_missing = []
    if not wa_server:
        wa_missing += ["App de Meta: secreto de la app (MARKETPILOT_WHATSAPP_APP_SECRET)",
                       "Token de verificación del webhook (MARKETPILOT_WHATSAPP_VERIFY_TOKEN)",
                       "URL pública con HTTPS para el webhook", "Rol de enrutamiento mp_scheduler"]  # fmt: skip
    if wa is None:
        wa_missing.append("Phone Number ID y WABA ID de la cuenta de WhatsApp Business")
    wa_missing.append(
        "Envío: plantillas aprobadas por Meta, consentimiento y autorización explícita (deshabilitado)"
    )
    level = 4 if wa_real else 3 if wa_server and wa else 2 if wa_sim else 1
    out.append(_item("whatsapp", "WhatsApp Business Cloud API", "operativo (recepción)" if wa_real else
                     "probado con simulador" if wa_sim else "pendiente de credenciales", level,
                     f"{wa_real} conversaciones reales, {wa_sim} simuladas; respuestas solo en borrador", wa_missing,
                     "conversaciones de servicio gratuitas; las plantillas de marketing tienen tarifa de Meta"))  # fmt: skip

    for key, name, provider, channels, perms in (
        ("meta_publish", "Publicación en Facebook e Instagram", "meta", ("facebook", "instagram"),
         "pages_show_list, pages_manage_posts, pages_read_engagement, instagram_basic, instagram_content_publish, business_management"),
        ("linkedin", "Publicación en LinkedIn", "linkedin", ("linkedin",),
         "w_member_social; para página de empresa: w_organization_social y r_organization_admin (Community Management API)"),
    ):  # fmt: skip
        sim_posts = sum(published.get((c, "SIMULADOR"), 0) for c in channels)
        real_posts = sum(published.get((c, "REAL"), 0) for c in channels)
        demo_posts = sum(published.get((c, "DEMO"), 0) for c in channels)
        real_conn = connections.get((provider, "real"), 0)
        missing = social_api.missing_for(settings, provider)
        if not real_conn:
            missing.append(f"Revisión de la app por la plataforma con los permisos: {perms}")
            missing.append(
                "Una persona administradora autoriza la cuenta con OAuth desde Integraciones"
            )
        if provider == "meta" and not settings.public_media_base_url:
            missing.append(
                "MARKETPILOT_PUBLIC_MEDIA_BASE_URL: alojamiento HTTPS público para que Instagram descargue las imágenes"
            )
        if not settings.social_real_publishing:
            missing.append(
                "Activar MARKETPILOT_SOCIAL_REAL_PUBLISHING (interruptor general; apagado)"
            )
        level = (
            5
            if real_posts and settings.social_real_publishing
            else 4
            if real_conn
            else 2
            if sim_posts
            else 1
        )
        state = ("operativo" if real_posts else "cuenta conectada" if real_conn else
                 "probado con simulador" if sim_posts else "pendiente de credenciales")  # fmt: skip
        evidence = (f"adaptador oficial; {sim_posts} publicaciones en el simulador, {real_posts} reales, "
                    f"{demo_posts} DEMO; {real_conn} cuentas reales conectadas")  # fmt: skip
        out.append(
            _item(
                key,
                name,
                state,
                level,
                evidence,
                missing,
                f"gratuito (API de {'Meta' if provider == 'meta' else 'LinkedIn'})",
            )
        )
    out.append(_item("agenda", "Agenda interna y archivo .ics", "operativo", 5,
                     f"{agenda} citas registradas; sin calendarios externos", [], "gratuito (local)", external=False))  # fmt: skip
    out.append(_item("google_calendar", "Google Calendar (opcional)", "no implementado", 0,
                     "la agenda interna exporta .ics; la sincronización directa no está construida",
                     ["Decidir si hace falta: el .ics ya permite añadir citas a cualquier calendario"], "gratuito"))  # fmt: skip
    return out
