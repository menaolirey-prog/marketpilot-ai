"""Visual-only prompts. The approved piece chooses the SCENE by keywords; no company text, names,
contacts or claims are sent, and the image must carry no words or logos (the design engine adds the
approved text, the logo and the brand colours afterwards)."""

import re

_SCENES: tuple[tuple[str, str], ...] = (
    (r"automatiz|tareas repetitivas|flujos de trabajo|rpa",
     "an organised modern office workspace where stacks of paperwork turn into a clean flow of connected "
     "digital document tiles, suggesting business process automation"),
    (r"chatbot|atenci[oó]n al cliente|asistente",
     "a modern customer service desk with a laptop and abstract blank speech bubble shapes"),
    (r"dato|anal[ií]tica|business intelligence",
     "a modern desk with abstract data visualisation shapes made of simple geometric blocks"),
    (r"capacitaci|programa|curso|formaci[oó]n",
     "a bright modern training room with laptops and notebooks on a shared table"),
)  # fmt: skip
_DEFAULT = "a bright modern business workspace with abstract connected geometric shapes"
STYLES = {
    "a": "Premium editorial photograph, soft natural light, shallow depth of field, realistic materials",
    "b": "Clean isometric 3D illustration, matte materials, soft studio shadows, minimal composition",
}
_RULES = (
    "Generous empty negative space. Absolutely no text, no letters, no numbers, no signs, no screens with "
    "writing, no logos, no brand marks, no watermarks, no charts, no recognisable people or faces."
)


def build_prompt(approved_text: str, variant: str, accent: str, ink: str) -> str:
    scene = next(
        (scene for rule, scene in _SCENES if re.search(rule, approved_text, re.IGNORECASE)),
        _DEFAULT,
    )
    return f"{STYLES[variant]}. Scene: {scene}. Colour palette dominated by {accent} and {ink} with white. {_RULES}"
