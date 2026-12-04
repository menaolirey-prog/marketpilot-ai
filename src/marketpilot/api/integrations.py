"""Integrations and activation: the REAL state of every connector, read from configuration and data.

Levels: 1 implemented locally · 2 validated with a simulator · 3 connected to the real API ·
4 verified with a real account · 5 enabled for production. A level is only claimed when the server
can see the evidence for it; credentials are never shown, only whether they are present.
"""

import os
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from sqlalchemy import text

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
        demo_published = conn.execute(
            text("SELECT count(*) FROM publications WHERE status = 'publicada'")
        ).scalar_one()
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

    publish_missing = ["App de Meta con revisión de permisos (pages_manage_posts, instagram_content_publish)",
                       "Página de Facebook e Instagram profesional vinculadas", "Autorización OAuth desde MarketPilot (pendiente)"]  # fmt: skip
    out.append(_item("meta_publish", "Publicación en Facebook e Instagram", "probado con simulador" if demo_published else "pendiente de credenciales",
                     2 if demo_published else 1, f"{demo_published} publicaciones en modo DEMO (nada real)", publish_missing,
                     "gratuito (API de Meta)"))  # fmt: skip
    out.append(_item("linkedin", "Publicación en LinkedIn", "pendiente de credenciales", 1, "solo piezas adaptadas; sin adaptador de publicación todavía",
                     ["App de LinkedIn con producto «Share on LinkedIn» / Community Management", "Página de empresa y permisos w_organization_social"],
                     "gratuito (API de LinkedIn)"))  # fmt: skip
    out.append(_item("google_calendar", "Google Calendar (opcional)", "no implementado", 0, "la agenda interna aún no existe",
                     ["Pendiente de desarrollo antes de pedir credenciales"], "gratuito"))  # fmt: skip
    return out
