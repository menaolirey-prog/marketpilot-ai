"""Generador SIMULADO y determinista de salidas de agentes (proveedor `mock`; sin red ni LLM).

Produce JSON válido según los esquemas, construido SOLO con datos de la KB autorizada y del brief, para
poder probar y demostrar el flujo completo sin claves de API. Cuando `inject_unsupported_claim` es
verdadero y es el primer intento de contenido, añade una variante con una promoción INVENTADA para
demostrar que el verificador determinista la bloquea (comportamiento documentado del simulador).
"""

import json
from decimal import ROUND_DOWN, Decimal
from typing import Any

from marketpilot.agents import reel
from marketpilot.agents.context import AgentContext, KbFact

_ROLES = {
    "email": "Nutrir a interesados con información detallada",
    "instagram": "Generar reconocimiento con mensajes visuales",
    "facebook": "Alcanzar comunidad y resolver dudas",
    "linkedin": "Llegar a público profesional",
    "whatsapp": "Atender consultas directas",
    "sitio_web": "Concentrar la información de referencia",
    "anuncios": "Ampliar alcance con mensajes pagados",
}
_FORMATS = {"email": "correo", "instagram": "post", "facebook": "post", "linkedin": "post",
            "whatsapp": "mensaje", "sitio_web": "pagina", "anuncios": "anuncio"}  # fmt: skip


def _offers(ctx: AgentContext) -> list[KbFact]:
    return [f for f in ctx.facts if f.kind in ("product", "service")]


def _price(fact: KbFact) -> str | None:
    if fact.price_amount is None:
        return None
    return f"{fact.price_amount} {fact.price_currency}"


def _angles(subject: str) -> list[dict[str, Any]]:
    """Tres ángulos de DEMOSTRACIÓN, de plantilla: sin precios, cifras, fechas ni promesas."""
    return [
        {
            "name": "Pregunta previa",
            "idea": f"Partir de la duda de quien evalúa {subject} antes de decidir.",
            "hook": f"¿Qué conviene revisar antes de elegir {subject}?",
        },
        {
            "name": "Caso práctico",
            "idea": f"Mostrar con un ejemplo concreto cómo se aplica {subject} en el trabajo.",
            "hook": f"¿Cómo se ve {subject} en un día de trabajo real?",
        },
        {
            "name": "Error común",
            "idea": f"Nombrar un error frecuente al abordar el tema de {subject} y cómo evitarlo.",
            "hook": f"¿Cuál es el error más común al empezar con {subject}?",
        },
    ]


def strategy(ctx: AgentContext) -> dict[str, Any]:
    brief, profile, offers = ctx.brief, ctx.profile, _offers(ctx)
    facts = []
    if profile and profile.value_proposition:
        facts.append(
            {
                "statement": f"Propuesta de valor registrada: {profile.value_proposition}",
                "kb_version_id": profile.version_id,
            }
        )
    for o in offers:
        detail = f"{o.title}: {o.description}"
        if _price(o):
            detail += f" Precio registrado: {_price(o)}."
        facts.append({"statement": detail, "kb_version_id": o.version_id})
    segments = [
        {
            "name": "Público del brief",
            "description": brief.audience,
            "needs": ["Información clara de la oferta"],
        }
    ]
    if profile and profile.target_audience:
        segments.append(
            {
                "name": "Público del perfil",
                "description": profile.target_audience,
                "needs": ["Conocer la propuesta de valor"],
            }
        )
    ids = [f.version_id for f in offers][:6]
    messages = [{"segment": s["name"], "message": f"{(profile.value_proposition if profile and profile.value_proposition else brief.objective)}.",
                 "kb_version_ids": ids} for s in segments]  # fmt: skip
    budget: list[dict[str, Any]] = []
    if brief.budget_amount is not None and brief.channels:
        share = (brief.budget_amount / len(brief.channels)).quantize(
            Decimal("0.01"), rounding=ROUND_DOWN
        )
        rest = brief.budget_amount - share * len(brief.channels)
        for i, ch in enumerate(brief.channels):
            amount = share + (rest if i == 0 else Decimal(0))
            budget.append(
                {
                    "channel": ch,
                    "amount": str(amount),
                    "rationale": "Reparto inicial equitativo propuesto; ajustar con datos reales de la campaña.",
                }
            )
    return {
        "schema_version": "strategy.v1",
        "summary": f"[Simulado] Estrategia para «{brief.name}» basada solo en la KB autorizada: {brief.objective}",
        "verified_facts": facts[:20],
        "hypotheses": [
            {
                "statement": "Los canales del brief llegan al público objetivo.",
                "how_to_validate": "Comparar respuestas y consultas por canal durante la campaña.",
            }
        ],
        "segments": segments,
        "positioning": {
            "statement": profile.value_proposition
            if profile and profile.value_proposition
            else brief.objective,
            "differentiators": [o.title for o in offers][:6] or ["Información verificada en la KB"],
        },
        "value_messages": messages,
        "angles": _angles(offers[0].title if offers else brief.name),
        "chosen_angle": None,
        "reel_template": None,
        "channels": [
            {
                "channel": ch,
                "role": _ROLES.get(ch, "Difusión"),
                "rationale": "Canal indicado en el brief.",
            }
            for ch in brief.channels
        ],
        "budget_allocation": budget,
        "budget_basis": "propuesta",
        "kpis": [
            {
                "name": "Consultas por canal",
                "description": "Interesados que piden información.",
                "measurement": "Conteo de consultas atribuidas a cada canal en sus herramientas.",
            }
        ],
        "risks": [
            {
                "risk": "Afirmaciones comerciales sin respaldo.",
                "mitigation": "Verificación determinista y aprobación humana.",
            }
        ],
        "assumptions": ["El presupuesto del brief está disponible para el periodo de la campaña."]
        if brief.budget_amount is not None
        else [],
        "recommendations": [
            "Usar solo precios y condiciones registrados en la KB.",
            "Medir resultados antes de reasignar presupuesto.",
        ],
        "missing_information": [
            "No hay datos históricos de conversión en la KB.",
            "No hay datos de mercado verificados.",
        ],
    }


def _chosen_hook(ctx: AgentContext) -> str | None:
    """Gancho del ángulo que la persona eligió (si la estrategia aprobada lo trae)."""
    plan = ctx.strategy if isinstance(ctx.strategy, dict) else {}
    angles, chosen = plan.get("angles"), plan.get("chosen_angle")
    if isinstance(angles, list) and isinstance(chosen, int) and 0 <= chosen < len(angles):
        hook = angles[chosen].get("hook") if isinstance(angles[chosen], dict) else None
        return hook if isinstance(hook, str) and hook else None
    return None


def _chosen_angle(ctx: AgentContext) -> dict[str, Any] | None:
    plan = ctx.strategy if isinstance(ctx.strategy, dict) else {}
    angles, chosen = plan.get("angles"), plan.get("chosen_angle")
    if isinstance(angles, list) and isinstance(chosen, int) and 0 <= chosen < len(angles):
        angle = angles[chosen]
        return angle if isinstance(angle, dict) else None
    return None


def _package_extras(
    ctx: AgentContext, main: KbFact | None, hook: str | None
) -> list[dict[str, Any]]:
    """Resto del paquete de DEMOSTRACIÓN (Fase 15d): carrusel, reel con guion e historia de Instagram y
    seguimiento de WhatsApp. Texto de plantilla sin cifras, precios ni promesas: solo nombra la oferta."""
    title = main.title if main else ctx.brief.name
    cta = "Escríbenos para conocer las condiciones."
    refs = [main.version_id] if main else []
    base = {"schema_version": "content.v1", "variant": 1, "cta": cta, "claims": [], "kb_refs": refs}
    channels = set(ctx.brief.channels)
    out: list[dict[str, Any]] = []
    if "instagram" in channels:
        opening = hook or f"¿Qué conviene saber antes de elegir {title}?"
        # Reaprovechar una idea no es repetir el texto: el carrusel abre con el nombre del ángulo elegido, y el gancho (la pregunta) queda para la publicación principal.
        angle = _chosen_angle(ctx)
        cover = f"{angle['name']}: {title}"[:70] if angle else opening[:70]
        detail = (
            main.description if main and len(main.description) <= 140 else f"Qué ofrece {title}."
        )
        slides = [
            ("gancho", cover, "Un recorrido breve, lámina por lámina."),
            ("problema", "Elegir sin comparar cuesta tiempo", f"Decidir sobre {title} sin información clara deja dudas."),
            ("posibilidades", "Qué incluye", detail),
            ("evaluacion", "Cómo evaluarlo", "Compare contenido, formato y acompañamiento antes de decidir."),
            ("cta", "Siguiente paso", cta),
        ]  # fmt: skip
        out.append({**base, "id": "instagram-carrusel-v1", "channel": "instagram", "format": "post",
                    "headline": f"Guía rápida: {title}"[:160], "purpose": "educar",
                    "body": f"Una guía para evaluar {title}. Deslice para verla completa.",
                    "hashtags": ["#Aprendizaje"],
                    "slides": [{"role": r, "headline": h[:70], "body": b[:140]} for r, h, b in slides]})  # fmt: skip
        plan = ctx.strategy if isinstance(ctx.strategy, dict) else {}
        template = reel.template_for(plan.get("reel_template"), plan.get("chosen_angle"))
        tone = ctx.profile.tone if ctx.profile else ""
        script = reel.build(template, title, tone)
        out.append({**base, "id": "instagram-reel-v1", "channel": "instagram", "format": "reel",
                    "purpose": "atraer", "body": f"{title} explicado en pocas escenas.",
                    "cta": reel.cta_for(tone), "script": script, "reel_template": template})  # fmt: skip
        out.append({**base, "id": "instagram-historia-v1", "channel": "instagram", "format": "historia",
                    "purpose": "interes", "body": f"¿Dudas sobre {title}? Respóndenos por mensaje."})  # fmt: skip
    if "whatsapp" in channels:
        out.append({**base, "id": "whatsapp-seguimiento-v1", "channel": "whatsapp", "format": "seguimiento",
                    "purpose": "convertir", "cta": "Responde a este mensaje y te ayudamos.",
                    "body": f"Hola, ¿pudiste revisar la información sobre {title}? Si quieres, te compartimos los siguientes pasos."})  # fmt: skip
    return out


def content(ctx: AgentContext, *, inject_unsupported_claim: bool) -> dict[str, Any]:
    offers = _offers(ctx)
    hook = _chosen_hook(ctx)
    main = next((o for o in offers if o.price_amount is not None), offers[0] if offers else None)
    profile = ctx.profile
    pieces: list[dict[str, Any]] = []
    for ch in ctx.brief.channels:
        body_parts, claims, refs = [], [], []
        if main is not None:
            # El gancho del ángulo elegido abre cada pieza EN LUGAR de la frase descriptiva (mismo largo:
            # el render con foto no admite más texto).
            body_parts.append(hook or f"{main.title}: {main.description}")
            body_parts.extend(f"{feat}." for feat in main.features[:2])
            refs.append(main.version_id)
            if _price(main):
                price = _price(main) or ""
                body_parts.append(f"Precio: {price}.")
                claims.append(
                    {"claim_type": "precio", "text": price, "kb_version_id": main.version_id}
                )
        elif profile is not None:
            body_parts.append(profile.value_proposition or profile.description)
        if profile is not None:
            refs.append(profile.version_id)
        piece: dict[str, Any] = {
            "schema_version": "content.v1", "id": f"{ch}-v1", "channel": ch, "format": _FORMATS[ch], "variant": 1,
            "headline": main.title if main else ctx.brief.name, "body": " ".join(body_parts) or ctx.brief.objective,
            "cta": "Escríbenos para conocer las condiciones.", "claims": claims, "kb_refs": refs,
        }  # fmt: skip
        if ch == "email":
            piece["subject"] = main.title if main else ctx.brief.name
        if ch in ("instagram", "linkedin", "facebook"):
            piece["hashtags"] = ["#Aprendizaje"]
        pieces.append(piece)
    pieces.extend(_package_extras(ctx, main, hook))
    if inject_unsupported_claim and pieces and main is not None:
        first = pieces[0]
        bad = {**first, "id": f"{first['channel']}-v2", "variant": 2, "claims": [],
               "body": f"¡Solo hoy! 20% de descuento en {main.title}. Precio especial: 89 USD."}  # fmt: skip
        pieces.insert(1, bad)
    return {"schema_version": "content_bundle.v1", "pieces": pieces}


def render(agent: str, ctx: AgentContext, *, inject_unsupported_claim: bool) -> str:
    if agent == "strategy":
        data = strategy(ctx)
    elif agent == "content":
        data = content(
            ctx,
            inject_unsupported_claim=inject_unsupported_claim
            and ctx.extra.get("content_attempt") == 1,
        )
    else:
        raise ValueError(agent)
    return json.dumps(data, ensure_ascii=False)
