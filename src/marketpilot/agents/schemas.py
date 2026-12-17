"""Esquemas versionados de salida de los agentes (`StrategyPlan` v1, `ContentPiece` v1).

Distinguen HECHOS (siempre con la versión de KB que los respalda), HIPÓTESIS y RECOMENDACIONES.
La validación estructural es de Pydantic; las reglas de negocio (canales, presupuesto, cifras
inventadas, referencias a KB) se aplican en cada agente.
"""

from decimal import Decimal
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from marketpilot.agents.reel import ReelTemplate

Channel = Literal["email", "instagram", "facebook", "linkedin", "whatsapp", "sitio_web", "anuncios"]
Text = Annotated[str, Field(min_length=1, max_length=600)]
Short = Annotated[str, Field(min_length=1, max_length=160)]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


# ------------------------------------------------------------------ StrategyPlan v1
class VerifiedFact(_Model):
    statement: Text
    kb_version_id: str = Field(min_length=36, max_length=36)


class Hypothesis(_Model):
    statement: Text
    how_to_validate: Text


class Segment(_Model):
    name: Short
    description: Text
    needs: list[Short] = Field(min_length=1, max_length=6)


class Positioning(_Model):
    statement: Text
    differentiators: list[Short] = Field(min_length=1, max_length=6)


class ValueMessage(_Model):
    segment: Short
    message: Text
    kb_version_ids: list[str] = Field(default_factory=list, max_length=6)


class ChannelPlan(_Model):
    channel: Channel
    role: Short
    rationale: Text


class BudgetLine(_Model):
    channel: Channel
    amount: Decimal = Field(ge=0, max_digits=14, decimal_places=2)
    rationale: Text


class Kpi(_Model):
    name: Short
    description: Text
    measurement: Text  # cómo medirlo; SIN cifras objetivo inventadas


class Risk(_Model):
    risk: Text
    mitigation: Text


class CampaignAngle(_Model):
    """Una forma distinta de contar la campaña. El gancho es pregunta o tensión, nunca una promesa."""

    name: Short
    idea: Text  # la idea central de la campaña desde este ángulo
    hook: Short  # pregunta o tensión; sin precio, cifra, descuento, fecha ni promesa


ANGLE_COUNT = 3


class StrategyPlan(_Model):
    schema_version: Literal["strategy.v1"]
    summary: Text
    verified_facts: list[VerifiedFact] = Field(max_length=20)
    hypotheses: list[Hypothesis] = Field(max_length=10)
    segments: list[Segment] = Field(min_length=1, max_length=5)
    positioning: Positioning
    value_messages: list[ValueMessage] = Field(min_length=1, max_length=10)
    channels: list[ChannelPlan] = Field(min_length=1, max_length=7)
    budget_allocation: list[BudgetLine] = Field(max_length=7)
    budget_basis: Literal["propuesta"]  # siempre una PROPUESTA, nunca una estadística verificada
    kpis: list[Kpi] = Field(min_length=1, max_length=8)
    risks: list[Risk] = Field(max_length=8)
    assumptions: list[Text] = Field(max_length=8)
    recommendations: list[Text] = Field(min_length=1, max_length=8)
    missing_information: list[Text] = Field(max_length=10)
    # Fase 15c. Las estrategias anteriores no los tienen (de ahí el valor por defecto). El modelo propone
    # EXACTAMENTE 3 ángulos; `chosen_angle` (índice 0-2) lo fija una persona, nunca el modelo.
    angles: list[CampaignAngle] = Field(default_factory=list, max_length=ANGLE_COUNT)
    chosen_angle: int | None = Field(default=None, ge=0, le=ANGLE_COUNT - 1)
    # Fase 11b: plantilla de formato del reel; también la elige una persona (si falta, se deduce del ángulo).
    reel_template: ReelTemplate | None = None


# ------------------------------------------------------------------ ContentPiece v1
ClaimType = Literal[
    "precio",
    "descuento",
    "promocion",
    "fecha",
    "garantia",
    "certificacion",
    "condicion",
    "caracteristica",
    "otro",
]


class DeclaredClaim(_Model):
    """Afirmación comercial DECLARADA por el agente. No se confía en ella: el verificador la comprueba."""

    claim_type: ClaimType
    text: Text  # fragmento literal del contenido
    kb_version_id: str = Field(min_length=36, max_length=36)


Purpose = Literal["atraer", "educar", "interes", "objeciones", "convertir"]
SlideRole = Literal["gancho", "problema", "posibilidades", "evaluacion", "cta"]
NARRATIVE: tuple[str, ...] = ("gancho", "problema", "posibilidades", "evaluacion", "cta")
# Closed catalogue: only these keys choose the art (vector or AI scene). No company text reaches it.
VisualConcept = Literal[
    "flujo_conectado", "clasificacion", "conversacion", "evaluacion", "red_modular"
]


class CarouselSlide(_Model):
    """One idea per slide. Its text is verified like any other public text."""

    role: SlideRole
    headline: str = Field(min_length=1, max_length=160)
    body: str = Field(max_length=300)


class ReelBeat(_Model):
    """Una toma del guion de un reel: lo que se dice y el texto que aparece en pantalla (la hoja de
    rodaje completa llega en la Fase 16). Se verifica como cualquier texto público."""

    say: Text
    on_screen: Short


MAX_BEATS = 10  # reel: de 6 a 10 escenas (mínimo en agents.reel)


class CalendarEntry(_Model):
    """Cuándo sugerimos publicar una pieza: semana y día RELATIVOS a la fecha de inicio que la persona elija."""

    piece_id: str = Field(pattern=r"^[a-z0-9_-]{1,40}$")
    week: int = Field(ge=1, le=4)
    day: Literal["lunes", "martes", "miércoles", "jueves", "viernes", "sábado"]


class ContentPiece(_Model):
    schema_version: Literal["content.v1"]
    id: str = Field(pattern=r"^[a-z0-9_-]{1,40}$")
    channel: Channel
    format: Literal[
        "post", "anuncio", "correo", "mensaje", "pagina", "reel", "historia", "seguimiento"
    ]
    variant: int = Field(ge=1, le=3)
    headline: str | None = Field(default=None, max_length=160)
    subject: str | None = Field(default=None, max_length=160)  # solo correo
    body: str = Field(min_length=1, max_length=3000)
    cta: str = Field(min_length=1, max_length=160)
    hashtags: list[Annotated[str, Field(pattern=r"^#[\wÀ-ÿ]{1,40}$")]] = Field(
        default_factory=list, max_length=10
    )
    claims: list[DeclaredClaim] = Field(default_factory=list, max_length=20)
    kb_refs: list[str] = Field(default_factory=list, max_length=10)
    purpose: Purpose | None = None
    visual_concept: VisualConcept | None = None
    slides: list[CarouselSlide] = Field(default_factory=list, max_length=5)
    script: list[ReelBeat] = Field(default_factory=list, max_length=MAX_BEATS)  # solo reels
    reel_template: ReelTemplate | None = None  # solo reels: plantilla de formato del guion


class ContentBundle(_Model):
    schema_version: Literal["content_bundle.v1"]
    pieces: list[ContentPiece] = Field(min_length=1, max_length=21)
    # DERIVADO de las piezas por el código (agents.calendar): el modelo no lo escribe ni se confía en él.
    calendar: list[CalendarEntry] = Field(default_factory=list, max_length=21)

    @model_validator(mode="after")
    def _derive_calendar(self) -> "ContentBundle":
        from marketpilot.agents import calendar

        self.calendar = [CalendarEntry(**e) for e in calendar.build(self.pieces)]
        return self


def piece_texts(piece: ContentPiece) -> dict[str, str]:
    """Campos de texto visibles de una pieza (lo que verá el público)."""
    out = {"body": piece.body, "cta": piece.cta}
    if piece.headline:
        out["headline"] = piece.headline
    if piece.subject:
        out["subject"] = piece.subject
    if piece.hashtags:
        out["hashtags"] = " ".join(piece.hashtags)
    for number, slide in enumerate(piece.slides, 1):
        out[f"slide_{number}_headline"] = slide.headline
        if slide.body:
            out[f"slide_{number}_body"] = slide.body
    for number, beat in enumerate(piece.script, 1):
        out[f"script_{number}_say"] = beat.say
        out[f"script_{number}_on_screen"] = beat.on_screen
    return out


MAX_SCHEMA_ERRORS = 10
# Pista de longitudes para el prompt: el esquema estricto de Groq no las transporta (ver
# llm.providers.strict_schema) y Pydantic las exige al validar.
LENGTH_RULES = (
    "- Longitudes máximas: nombres, roles, necesidades, diferenciadores, titulares, asuntos y llamadas a la "
    "acción hasta 160 caracteres; el resto de textos hasta 600 caracteres. Sin textos vacíos."
)


def schema_error_findings(exc: ValidationError) -> list[dict[str, str]]:
    """Diagnóstico SEGURO de un error de esquema: solo ruta del campo y tipo de error de Pydantic
    (p. ej. `positioning.differentiators[1]` / `string_too_long`). Nunca el valor ni el texto."""
    out: list[dict[str, str]] = []
    for error in exc.errors(include_input=False, include_url=False, include_context=False):
        path = ""
        for part in error.get("loc", ()):
            path += f"[{part}]" if isinstance(part, int) else (f".{part}" if path else str(part))
        out.append({"ruta": path or "$", "tipo": str(error.get("type", "desconocido"))})
    return out[:MAX_SCHEMA_ERRORS]


def provider_schema(model: type[BaseModel]) -> dict[str, Any]:
    """Esquema JSON sin $ref (los proveedores admiten subconjuntos de JSON Schema)."""
    schema = model.model_json_schema()
    defs = schema.pop("$defs", {})

    def inline(node: Any) -> Any:
        if isinstance(node, dict):
            if "$ref" in node:
                return inline(defs[node["$ref"].split("/")[-1]])
            return {k: inline(v) for k, v in node.items() if k not in ("title", "default")}
        if isinstance(node, list):
            return [inline(v) for v in node]
        return node

    result: dict[str, Any] = inline(schema)
    return result
