"""Clasificación DETERMINISTA de las cifras de un StrategyPlan (sin LLM, sin red).

Cada cifra de cada campo de texto recibe una clase, una categoría y un código:

A. `verificada`   — aparece en la KB autorizada o en el brief (precio, duración, presupuesto, fecha...).
B. `derivada`     — se obtiene de datos autorizados por una operación determinista y trazable, siempre
                    como PROPUESTA: importes de `budget_allocation` y el porcentaje que cada importe
                    representa del presupuesto del brief, citado junto a "presupuesto" y a su canal.
C. `no_comercial` — enumeraciones de estructura ("Paso 1", "2) ..."), identificadores (UUID) y
                    fechas/horas de PLANIFICACIÓN de la campaña (frase con un término de programación
                    y sin ningún término comercial).
D. `bloqueada`    — todo lo demás: cifras comerciales, metas de KPI, porcentajes, fechas u horas que no
                    pueden clasificarse con seguridad. Falla cerrada: ante la duda, se bloquea.

Correspondencia valor-unidad: una cifra autorizada solo vale con la unidad con la que aparece en la
fuente ("111.11 USD", "8 semanas"); usada con otra unidad ("111.11 alumnos") se bloquea
(`unidad_no_respaldada`). Si la fuente la cita sin unidad, cualquier unidad se bloquea (falla cerrada).
Una cifra seguida de una palabra funcional o de puntuación no tiene unidad y se trata como antes.

Los comentarios de revisión del brief son DATOS de un revisor, no hechos: no autorizan cifras. Las
partes de una fecha autorizada (año, mes, día) no autorizan cifras sueltas.
El diagnóstico solo expone ruta del campo, cifra, categoría y código; nunca el texto.
"""

import re
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from marketpilot.agents.context import AgentContext
from marketpilot.agents.schemas import StrategyPlan
from marketpilot.claims.textnorm import find_numbers, normalize, parse_amount

# Campos que no son texto libre (identificadores, valores del esquema, importes numéricos).
_SKIP_KEYS = frozenset(
    {"kb_version_id", "kb_version_ids", "amount", "schema_version", "budget_basis", "channel"}
)
_UUID = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b")
_MONTHS = {"enero": 1, "febrero": 2, "marzo": 3, "abril": 4, "mayo": 5, "junio": 6, "julio": 7,
           "agosto": 8, "septiembre": 9, "setiembre": 9, "octubre": 10, "noviembre": 11,
           "diciembre": 12}  # fmt: skip
_ISO_DATE = re.compile(r"(?<!\d)(\d{4})-(\d{2})-(\d{2})(?!\d)")
_DMY_DATE = re.compile(r"(?<![\d/])(\d{1,2})/(\d{1,2})/(\d{4})(?![\d/])")
_TEXT_DATE = re.compile(r"(?<!\d)(\d{1,2}) de (" + "|".join(_MONTHS) + r")(?: de (\d{4}))?(?!\d)")
# Horas: "22:00" o "a las 22 h". Una cantidad de horas ("8 horas") NO es una hora: es una cifra.
_TIMES = (
    re.compile(r"(?<![\d:.,])(?:[01]?\d|2[0-3]):[0-5]\d(?![\d:]|[.,]\d)(?: ?hs?\b)?"),
    re.compile(r"\ba las (?:[01]?\d|2[0-3])(?![\d:]|[.,]\d)(?: ?hs?\b)?"),
)
_PERCENT = re.compile(r"(?<![\d.,])(\d{1,3}(?:[.,]\d{1,2})?) ?(?:%|por ?ciento)")
_ENUM_LEADING = re.compile(r"^\s*(\d{1,2})[.)-](?=\s)")
# Solo etiquetas de estructura del plan; "dia 22", "semana 3" o "nivel 2" pueden ser afirmaciones.
_ENUM_LABEL = re.compile(r"\b(?:paso|fase|etapa|opcion|prioridad|ola|bloque) (\d{1,2})\b")
_SENTENCE = re.compile(r"(?<!\d)[.;!?](?!\d)|\n")

# Frase de planificación: al menos un término de programación de la CAMPAÑA...
_SCHEDULING = frozenset({"publicar", "publicacion", "publicaciones", "enviar", "envio", "programar",
                         "lanzar", "lanzamiento", "campana", "anuncio", "anuncios", "post", "posts",
                         "correo", "email", "boletin", "historia", "historias", "reel", "reels",
                         "recordatorio", "calendario"})  # fmt: skip
# ...y ningún término comercial (si aparece, la fecha/hora podría ser una afirmación sobre la oferta).
_COMMERCIAL = frozenset({"curso", "cursos", "clase", "clases", "sesion", "sesiones", "inicio", "inicia",
                         "comienza", "empieza", "inscripcion", "inscripciones", "matricula", "cupo",
                         "cupos", "precio", "precios", "descuento", "descuentos", "beca", "becas",
                         "promocion", "oferta", "gratis", "gratuito", "gratuita", "empleo", "garantia",
                         "garantizado", "garantizamos", "certificado", "egresados", "alumnos",
                         "estudiantes", "conversion", "tasa", "resultado", "resultados", "ventas",
                         "ingresos", "retorno", "roi", "cierre", "cierran", "vence", "plazo"})  # fmt: skip

# Palabra que sigue a la cifra = su unidad, salvo palabras funcionales (entonces no hay unidad).
_UNIT_AFTER = re.compile(r"\s*([a-z$]+)")
_NOT_UNITS = frozenset({"y", "o", "e", "u", "de", "del", "en", "a", "al", "para", "por", "con", "sin",
                        "que", "el", "la", "lo", "los", "las", "un", "una", "como", "se", "es", "son",
                        "cada", "entre", "hasta", "desde", "segun", "mas", "menos", "ni"})  # fmt: skip
# Alias de moneda (la KB y el brief usan códigos ISO).
_CURRENCY = {"usd": {"usd", "us", "us$", "dolar", "dolares", "dls"}, "mxn": {"mxn", "peso", "pesos"},
             "eur": {"eur", "euro", "euros"}, "pen": {"pen", "sol", "soles"}}  # fmt: skip

VERIFICADA, DERIVADA, NO_COMERCIAL, BLOQUEADA = (
    "verificada",
    "derivada",
    "no_comercial",
    "bloqueada",
)


@dataclass(frozen=True)
class Figure:
    path: str  # p. ej. "recommendations[2]"
    value: str  # cifra tal como se clasificó, p. ej. "22", "33.33" o "22:00"
    kind: str  # verificada | derivada | no_comercial | bloqueada
    category: str  # presupuesto | dato_kb_o_brief | fecha | hora | porcentaje | enumeracion | ...
    code: str  # código estable del resultado

    @property
    def blocked(self) -> bool:
        return self.kind == BLOQUEADA

    def as_finding(self) -> dict[str, str]:
        """Diagnóstico seguro: solo ruta, cifra, categoría y código (nunca el texto)."""
        return {
            "ruta": self.path,
            "cifra": self.value,
            "categoria": self.category,
            "codigo": self.code,
        }


@dataclass(frozen=True)
class _Authorized:
    numbers: set[Decimal]
    budget_numbers: set[Decimal]
    percents: set[Decimal]
    dates: set[date]
    proposed_amounts: set[Decimal]
    shares: list[tuple[set[str], Decimal]]  # (palabras del canal, % exacto del presupuesto)
    units: dict[Decimal, set[str | None]]  # unidades con que cada cifra aparece en la fuente


def _fmt(value: Decimal) -> str:
    return format(value.normalize(), "f")


def _safe_date(y: int, mo: int, d: int) -> set[date]:
    try:
        return {date(y, mo, d)}
    except ValueError:
        return set()


def _dates_in(text: str) -> set[date]:
    out: set[date] = set()
    for m in _ISO_DATE.finditer(text):
        out |= _safe_date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    for m in _DMY_DATE.finditer(text):
        out |= _safe_date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
    return out


def _unit_after(text: str, end: int) -> str | None:
    m = _UNIT_AFTER.match(text, end)
    word = m.group(1) if m else None
    return None if word is None or word in _NOT_UNITS else word


def _same_unit(a: str, b: str) -> bool:
    """Singular/plural ("semana"/"semanas", "mes"/"meses") y alias de moneda."""
    if a == b or a in (b + "s", b + "es") or b in (a + "s", a + "es"):
        return True
    return any(a in names and b in names for names in _CURRENCY.values())


def _authorized(ctx: AgentContext, plan: StrategyPlan) -> _Authorized:
    brief = ctx.brief
    brief_text = " ".join(
        [brief.name, brief.objective, brief.audience]
    )  # sin comentarios de revisión
    kb_text = " ".join(f.text_corpus() for f in ctx.facts)
    corpus = normalize(brief_text + " " + kb_text)
    undated = _DMY_DATE.sub(" ", _ISO_DATE.sub(" ", corpus))
    units: dict[Decimal, set[str | None]] = {}
    for start, end, v in find_numbers(undated):
        # "S/ 700" lleva la moneda delante: la fuente respalda "700 soles".
        before = undated[:start].rstrip()
        soles = before.endswith(("s/", "s/."))
        units.setdefault(v.normalize(), set()).add("pen" if soles else _unit_after(undated, end))
    numbers = set(units)
    budget = {brief.budget_amount.normalize()} if brief.budget_amount is not None else set()
    currency = normalize(brief.budget_currency or "") or None
    for v in budget | {line.amount.normalize() for line in plan.budget_allocation}:
        units.setdefault(v, set()).add(currency)
    dates = _dates_in(corpus)
    for fact in ctx.facts:
        for _, raw in fact.key_dates:
            dates |= _dates_in(raw)
        if fact.valid_until is not None:
            dates.add(fact.valid_until.date())
    percents: set[Decimal] = set()
    for m in _PERCENT.finditer(corpus):
        value = parse_amount(m.group(1))
        if value is not None:
            percents.add(value.normalize())
    amounts = {line.amount.normalize() for line in plan.budget_allocation}
    shares: list[tuple[set[str], Decimal]] = []
    if brief.budget_amount:
        for line in plan.budget_allocation:
            words = set(re.findall(r"[a-z]+", normalize(line.channel)))
            shares.append((words, line.amount * 100 / brief.budget_amount))
    return _Authorized(numbers, budget, percents, dates, amounts, shares, units)


def _text_fields(node: Any, path: str = "") -> list[tuple[str, str]]:
    if isinstance(node, str):
        return [(path, node)]
    out: list[tuple[str, str]] = []
    if isinstance(node, dict):
        for key, value in node.items():
            if key not in _SKIP_KEYS:
                out += _text_fields(value, f"{path}.{key}" if path else key)
    elif isinstance(node, list):
        for i, value in enumerate(node):
            out += _text_fields(value, f"{path}[{i}]")
    return out


def _sentence_words(text: str, pos: int) -> set[str]:
    start = max((m.end() for m in _SENTENCE.finditer(text, 0, pos)), default=0)
    end = next((m.start() for m in _SENTENCE.finditer(text, pos)), len(text))
    return set(re.findall(r"[a-z]+", text[start:end]))


def _is_planning(words: set[str]) -> bool:
    return bool(words & _SCHEDULING) and not (words & _COMMERCIAL)


def _share_matches(value: Decimal, share: Decimal) -> bool:
    return any(value == share.quantize(Decimal(10) ** -d, ROUND_HALF_UP) for d in (0, 1, 2))


class _Field:
    """Cifras de un campo: cada tramo del texto se clasifica una sola vez (prioridad por orden)."""

    def __init__(self, path: str, text: str, out: list[Figure]) -> None:
        self.path, self.text, self.out = path, text, out
        self.taken = [False] * len(text)

    def free(self, a: int, b: int) -> bool:
        return not any(self.taken[a:b])

    def add(self, a: int, b: int, value: str, kind: str, category: str, code: str) -> None:
        self.taken[a:b] = [True] * (b - a)
        self.out.append(Figure(self.path, value, kind, category, code))


def _dates(f: _Field, auth: _Authorized) -> None:
    for rx in (_ISO_DATE, _DMY_DATE, _TEXT_DATE):
        for m in rx.finditer(f.text):
            if not f.free(m.start(), m.end()):
                continue
            if rx is _ISO_DATE:
                found = _safe_date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
            elif rx is _DMY_DATE:
                found = _safe_date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
            elif m.group(3):
                found = _safe_date(int(m.group(3)), _MONTHS[m.group(2)], int(m.group(1)))
            else:  # sin año: coincide si una fecha autorizada tiene ese día y mes
                day, month = int(m.group(1)), _MONTHS[m.group(2)]
                same = {d for d in auth.dates if (d.month, d.day) == (month, day)}
                found = same or _safe_date(2000, month, day)  # 2000: año bisiesto de referencia
            if not found:
                continue  # no es una fecha válida: se tratará como cifras sueltas
            label = m.group(0)
            if found & auth.dates:
                f.add(m.start(), m.end(), label, VERIFICADA, "fecha", "fecha_autorizada")
            elif _is_planning(_sentence_words(f.text, m.start())):
                f.add(m.start(), m.end(), label, NO_COMERCIAL, "fecha", "fecha_de_planificacion")
            else:
                f.add(m.start(), m.end(), label, BLOQUEADA, "fecha", "fecha_no_respaldada")


def _times(f: _Field) -> None:
    for rx in _TIMES:
        for m in rx.finditer(f.text):
            if not f.free(m.start(), m.end()):
                continue
            label = m.group(0).strip()
            if _is_planning(_sentence_words(f.text, m.start())):
                f.add(m.start(), m.end(), label, NO_COMERCIAL, "hora", "hora_de_planificacion")
            else:
                f.add(m.start(), m.end(), label, BLOQUEADA, "hora", "hora_no_respaldada")


def _enumerations(f: _Field) -> None:
    for rx in (_ENUM_LEADING, _ENUM_LABEL):
        for m in rx.finditer(f.text):
            a, b = m.span(1)
            if f.free(a, b) and int(m.group(1)) <= 20:
                f.add(a, b, m.group(1), NO_COMERCIAL, "enumeracion", "enumeracion")


def _percents(f: _Field, auth: _Authorized) -> None:
    for m in _PERCENT.finditer(f.text):
        value = parse_amount(m.group(1))
        if value is None or not f.free(m.start(), m.end()):
            continue
        words = _sentence_words(f.text, m.start())
        shown = _fmt(value)
        traced = (
            "presupuesto" in words
            and not (words & _COMMERCIAL)
            and any(ch <= words and _share_matches(value, share) for ch, share in auth.shares)
        )
        if value.normalize() in auth.percents:
            f.add(m.start(), m.end(), shown, VERIFICADA, "porcentaje", "porcentaje_autorizado")
        elif traced:
            f.add(m.start(), m.end(), shown, DERIVADA, "porcentaje", "porcentaje_del_presupuesto")
        else:
            f.add(m.start(), m.end(), shown, BLOQUEADA, "porcentaje", "porcentaje_no_respaldado")


def _numbers(f: _Field, auth: _Authorized, is_kpi: bool) -> None:
    for a, b, value in find_numbers(f.text):
        if not f.free(a, b):
            continue
        v, shown = value.normalize(), _fmt(value)
        unit = _unit_after(f.text, b)
        if (
            unit is not None
            and v in auth.units
            and not any(u is not None and _same_unit(unit, u) for u in auth.units[v])
        ):
            category = "meta_kpi" if is_kpi else "cifra_comercial"
            f.add(a, b, shown, BLOQUEADA, category, "unidad_no_respaldada")
        elif v in auth.budget_numbers:
            f.add(a, b, shown, VERIFICADA, "presupuesto", "presupuesto_del_brief")
        elif v in auth.numbers:
            f.add(a, b, shown, VERIFICADA, "dato_kb_o_brief", "cifra_autorizada")
        elif v in auth.proposed_amounts:
            f.add(a, b, shown, DERIVADA, "presupuesto", "importe_propuesto")
        elif is_kpi:
            f.add(a, b, shown, BLOQUEADA, "meta_kpi", "meta_kpi_no_respaldada")
        else:
            f.add(a, b, shown, BLOQUEADA, "cifra_comercial", "cifra_no_respaldada")


def classify(plan: StrategyPlan, ctx: AgentContext) -> list[Figure]:
    """Todas las cifras de los textos del plan, clasificadas (A/B/C/D)."""
    auth = _authorized(ctx, plan)
    figures: list[Figure] = []
    for path, raw in _text_fields(plan.model_dump(mode="json")):
        text = _UUID.sub(lambda m: " " * len(m.group(0)), normalize(raw))  # identificadores: fuera
        field = _Field(path, text, figures)
        _dates(field, auth)
        _times(field)
        _enumerations(field)
        _percents(field, auth)
        _numbers(field, auth, is_kpi=path.startswith("kpis"))
    return figures


def blocked(plan: StrategyPlan, ctx: AgentContext) -> list[Figure]:
    return [f for f in classify(plan, ctx) if f.blocked]
