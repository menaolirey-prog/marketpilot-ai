"""Guion de reel con gancho (Fase 11): plantillas de formato y reglas de longitud.

Las plantillas del modo DEMO solo usan texto genérico sin cifras, precios ni promesas: nombran la oferta y
nada más. Un modelo real escribe su propio guion con las mismas reglas (`rule_problems`). El trato (tú o
usted) sale del tono del perfil aprobado de la empresa. Nada de esto aprueba ni publica: el guion pasa por el
verificador de afirmaciones y por la aprobación humana como cualquier texto público.
"""

import re
from collections.abc import Mapping, Sequence
from types import MappingProxyType
from typing import Literal, get_args

from marketpilot.claims.textnorm import normalize

ReelTemplate = Literal[
    "tres_errores",
    "antes_y_despues",
    "pov",
    "mito_o_realidad",
    "lo_que_nadie_dice",
    "tutorial_3_pasos",
    "pregunta_incomoda",
]
TEMPLATE_IDS: tuple[str, ...] = get_args(ReelTemplate)
LABEL: Mapping[str, str] = MappingProxyType(
    {
        "tres_errores": "3 errores que…",
        "antes_y_despues": "Antes y después",
        "pov": "POV",
        "mito_o_realidad": "Mito o realidad",
        "lo_que_nadie_dice": "Lo que nadie te dice de…",
        "tutorial_3_pasos": "Tutorial en 3 pasos",
        "pregunta_incomoda": "Pregunta incómoda",
    }
)
# Plantilla por defecto según el ángulo elegido (índice del ángulo de la estrategia: pregunta previa,
# caso práctico, error común), para que reel y ángulo cuenten lo mismo.
BY_ANGLE: tuple[ReelTemplate, ...] = ("pregunta_incomoda", "tutorial_3_pasos", "tres_errores")

MIN_SCENES = 6
MAX_SCENES = 10
MAX_HOOK_WORDS = 8
MAX_SCREEN_WORDS = 6

_TU: Mapping[str, str] = MappingProxyType(
    {"est": "estás", "le": "te", "nec": "necesitas", "comp": "compara", "abre": "abre", "pide": "pide",
     "def": "define", "conf": "confirma", "rev": "revisa", "ya": "comparaste", "elij": "elijas",
     "ten": "tienes", "dec": "decides", "dim": "decide", "nodec": "decidas", "elige": "eliges", "su": "tu", "preg": "pregunta",
     "mira": "mira", "quiere": "quieres", "esc": "Escríbenos", "cta": "Escríbenos para conocer las condiciones."}
)  # fmt: skip
_USTED: Mapping[str, str] = MappingProxyType(
    {"est": "está", "le": "le", "nec": "necesita", "comp": "compare", "abre": "abra", "pide": "pida",
     "def": "defina", "conf": "confirme", "rev": "revise", "ya": "comparó", "elij": "elija",
     "ten": "tiene", "dec": "decide", "dim": "decida", "nodec": "decida", "elige": "elige", "su": "su", "preg": "pregunte",
     "mira": "mire", "quiere": "quiere", "esc": "Escríbanos", "cta": "Escríbanos para conocer las condiciones."}
)  # fmt: skip

# (hook, escenas intermedias); cada escena es (lo que se dice, texto en pantalla). La última escena es la CTA.
_SCRIPTS: Mapping[str, tuple[str, Sequence[tuple[str, str]]]] = MappingProxyType(
    {
        "tres_errores": (
            "Tres errores al elegir {short}",
            (
                ("Primer error: decidir sin comparar opciones.", "Error uno: no comparar"),
                ("Segundo error: no revisar qué incluye exactamente.", "Error dos: no revisar"),
                ("Tercer error: no pensar si encaja con lo que {nec}.", "Error tres: no encajar"),
                ("Para evitarlos, {comp} {title} con su objetivo.", "{comp} con {su} objetivo"),
            ),
        ),
        "antes_y_despues": (
            "Antes y después de elegir {short}",
            (
                ("Antes: muchas dudas y poca información clara.", "Antes: dudas"),
                ("Mientras tanto, se comparan opciones sin un criterio.", "Sin criterio"),
                ("Después: {ten} claro qué incluye {title}.", "Después: todo claro"),
                ("Y {dec} con información, no con prisa.", "{dim} con calma"),
            ),
        ),
        "pov": (
            "POV: {est} evaluando {short}",
            (
                ("{abre} la información sobre {title}.", "{abre} la información"),
                ("Surgen las preguntas: qué incluye y para quién es.", "Surgen preguntas"),
                ("{comp} el contenido con lo que {nec}.", "{comp} con {su} objetivo"),
                ("Con eso claro, el siguiente paso es sencillo.", "El paso sencillo"),
            ),
        ),
        "mito_o_realidad": (
            "Mito o realidad sobre {short}",
            (
                ("Mito: da igual qué opción {elij}.", "Mito: da igual"),
                ("Realidad: conviene comparar antes de decidir.", "Realidad: comparar"),
                ("Mito: todo está a la vista desde el principio.", "Mito: todo visible"),
                ("Realidad: {pide} los detalles de {title}.", "Realidad: {pide} detalles"),
            ),
        ),
        "lo_que_nadie_dice": (
            "Lo que nadie {le} dice sobre {short}",
            (
                ("Primero: {rev} qué incluye realmente.", "Primero: {rev}"),
                ("Después: {preg} cómo encaja con {su} situación.", "Después: {preg}"),
                ("Por último: no {nodec} solo por el nombre.", "No solo el nombre"),
                ("Con eso, {dec} con más seguridad.", "{dim} con seguridad"),
            ),
        ),
        "tutorial_3_pasos": (
            "Tutorial: elegir {short} en tres pasos",
            (
                ("Paso uno: {def} qué {quiere} lograr.", "Paso uno: {su} objetivo"),
                ("Paso dos: {comp} {title} con otras opciones.", "Paso dos: {comp}"),
                ("Paso tres: {conf} los detalles antes de decidir.", "Paso tres: {conf}"),
                ("Así {elige} con información clara.", "{dim} con claridad"),
            ),
        ),
        "pregunta_incomoda": (
            "¿Ya {ya} {short} con otras alternativas?",
            (
                ("Es una pregunta incómoda, pero útil.", "Pregunta incómoda"),
                ("Elegir primero y preguntar después cuesta tiempo.", "Primero {comp}"),
                ("{mira} qué incluye {title} y para quién es.", "Qué incluye"),
                ("Con esas respuestas, {dec} mejor.", "{dim} mejor"),
            ),
        ),
    }
)  # fmt: skip


def uses_usted(tone: str) -> bool:
    """El tono del perfil aprobado pide «usted» si lo menciona; en cualquier otro caso se tutea."""
    return re.search(r"\busted(es)?\b", normalize(tone)) is not None


def cta_for(tone: str) -> str:
    return (_USTED if uses_usted(tone) else _TU)["cta"]


def template_for(chosen: object, angle: object) -> ReelTemplate:
    """La plantilla elegida por la persona; si no hay, la que corresponde al ángulo elegido."""
    if isinstance(chosen, str) and chosen in TEMPLATE_IDS:
        return chosen  # type: ignore[return-value]
    if isinstance(angle, int) and 0 <= angle < len(BY_ANGLE):
        return BY_ANGLE[angle]
    return BY_ANGLE[0]


def _short(title: str) -> str:
    return title if len(title.split()) <= 3 else "esta opción"


def first_cap(text: str) -> str:
    return text[:1].upper() + text[1:]


def build(template: str, title: str, tone: str) -> list[dict[str, str]]:
    """Guion de DEMOSTRACIÓN: el gancho (hasta 8 palabras), 4 escenas y la llamada a la acción."""
    forms = dict(_USTED if uses_usted(tone) else _TU)
    forms.update(title=title, short=_short(title))
    hook, scenes = _SCRIPTS[template]
    beats = [
        {
            "say": first_cap(hook.format(**forms)),
            "on_screen": " ".join(first_cap(hook.format(**forms)).split()[:MAX_SCREEN_WORDS]),
        }
    ]
    beats += [
        {"say": first_cap(say.format(**forms)), "on_screen": first_cap(screen.format(**forms))}
        for say, screen in scenes
    ]
    beats.append({"say": forms["cta"], "on_screen": forms["esc"]})
    return beats


def _words(text: str) -> int:
    return len(text.split())


def rule_problems(script: Sequence[tuple[str, str]], cta: str) -> list[str]:
    """Reglas del reel sobre (dicho, texto en pantalla): escenas, gancho, texto en pantalla y llamada final."""
    problems: list[str] = []
    if not MIN_SCENES <= len(script) <= MAX_SCENES:
        problems.append("reel_sin_guion")
        return problems
    if _words(script[0][0]) > MAX_HOOK_WORDS:
        problems.append("reel_gancho_largo")
    if any(_words(screen) > MAX_SCREEN_WORDS for _, screen in script):
        problems.append("reel_texto_pantalla_largo")
    if normalize(cta).strip(" .") not in normalize(script[-1][0]):
        problems.append("reel_sin_llamada")
    return problems
