"""Visual-only prompts. The approved piece chooses the SCENE by keywords; no company text, names,
contacts or claims are sent, and the image must carry no words or logos (the design engine adds the
approved text, the logo and the brand colours afterwards)."""

import colorsys
import re

_SCENES: tuple[tuple[str, str], ...] = (
    (r"automatiz|tareas repetitivas|flujos de trabajo|rpa",
     "an abstract automation system: smooth blank frosted-glass cubes and rounded modules linked by "
     "luminous ribbons of light that flow in one clear direction and converge into one larger glowing "
     "central core, which is the single focal point, placed in the upper right"),
    (r"chatbot|atenci[oó]n al cliente|asistente",
     "a modern customer service desk with a laptop and abstract blank speech bubble shapes"),
    (r"dato|anal[ií]tica|business intelligence",
     "a modern desk with abstract data visualisation shapes made of simple geometric blocks"),
    (r"capacitaci|programa|curso|formaci[oó]n",
     "a bright modern training room with laptops and notebooks on a shared table"),
)  # fmt: skip
_DEFAULT = "a bright modern business workspace with abstract connected geometric shapes"
# One distinct scene per visual concept of the closed catalogue (see agents.schemas.VisualConcept).
CONCEPT_SCENES = {
    "flujo_conectado": "low side view, close perspective, a process being transformed from left to right: "
    "rough irregular tumbled glass blocks on the left pass through one large upright luminous ring, the "
    "single focal point, and come out as evenly aligned polished modules on the right. The whole scene "
    "sits in the lower half of the frame, the upper half is calm empty dark space",
    "clasificacion": "seen from directly above, many identical small smooth cubes circling in repeating "
    "loops, then merging into three straight orderly lanes of light that meet at one bright round hub, "
    "the single focal point. The scene is centred in the middle of the frame with calm dark margins",
    "conversacion": "two large smooth rounded glass forms facing each other, joined by soft arcs of "
    "light travelling both ways, close-up, on the right",
    "evaluacion": "a large circular glass lens hovering over a field of identical small blank tiles, "
    "lifting a few of them in bright light, low diagonal viewpoint, on the right",
    "red_modular": "a wide constellation of small blank glass nodes linked by fine luminous lines, "
    "one brighter hub, seen in deep perspective, on the right",
}
STYLES = {
    "a": "Premium enterprise technology key visual, cinematic macro studio photograph of a sculptural "
    "installation, dramatic rim light, shallow depth of field",
    "b": "Premium enterprise technology key visual, sophisticated abstract dimensional render, glass and "
    "satin metal, volumetric glow, crisp depth, bespoke art direction",
}
# Described only in positive terms: naming unwanted things (words, logos) tends to make the model draw them.
_RULES = (
    "Modern, clean and minimal composition with few large elements. Every surface is perfectly smooth, "
    "plain and unmarked, pure geometry and light, with generous calm negative space."
)


def colour_name(value: str) -> str:
    """Colour words for the model: a hex code in a prompt can end up drawn in the image."""
    r, g, b = (int(value[i : i + 2], 16) / 255 for i in (1, 3, 5))
    hue, light, saturation = colorsys.rgb_to_hls(r, g, b)
    if saturation < 0.15 or light > 0.92 or light < 0.06:
        return "white" if light > 0.7 else "black" if light < 0.25 else "grey"
    limits = ((15, "red"), (45, "orange"), (70, "yellow"), (165, "green"), (205, "cyan blue"),
              (255, "blue"), (290, "violet"), (345, "magenta"), (361, "red"))  # fmt: skip
    name = next(name for limit, name in limits if hue * 360 < limit)
    if name == "blue" and light < 0.25:
        return "deep navy blue"
    return f"dark {name}" if light < 0.25 else f"light {name}" if light > 0.75 else f"vivid {name}"


def build_prompt(
    approved_text: str, variant: str, accent: str, ink: str, concept: str | None = None
) -> str:
    scene = CONCEPT_SCENES.get(concept or "") or next(
        (scene for rule, scene in _SCENES if re.search(rule, approved_text, re.IGNORECASE)),
        _DEFAULT,
    )
    return (
        f"{STYLES[variant]}. Scene: {scene}. Strict colour palette: {colour_name(ink)} background, "
        f"{colour_name(accent)} light accents and soft white highlights. {_RULES}"
    )
