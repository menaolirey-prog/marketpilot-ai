---
name: marketpilot-creative
description: Criterios de dirección de arte, copywriting, calidad visual e identidad de marca de MarketPilot y dónde se aplican en el código. Úsalo al cambiar Creative Studio.
---

Este archivo no aplica nada por sí solo: cada criterio vive en el código del producto. No dupliques
reglas aquí; cambia el módulo indicado y su prueba. Complementa a las skills generales de diseño
(`impeccable`, `design-taste-frontend`), que guían a quien desarrolla y no se ejecutan en producción.

| Criterio | Dónde se aplica | Si falla |
| --- | --- | --- |
| La composición responde a la intención y al rol de la lámina | `creative/art_direction.py` (`plan`, `proposals`) | no se elige |
| No repetir composición, fondo seguido ni lugar de la imagen | `art_direction.review` | aviso |
| Una foto no se repite dentro de una pieza ni como principal sin aviso | `assign_photos`, `similarity.py` | bloqueo / aviso |
| El recorte conserva la zona principal | `creative/focus.py`, `quality.py` | aviso; punto focal manual |
| Letra mínima, márgenes, contraste liso, logo, URL entera | `creative/quality.py` | aviso |
| Texto que no cabe | `frontend/src/creative/fit.ts` | no se genera |
| Colores, tipografía y logo del kit aprobado | `api/creative.py` (`_approved_inputs`) | bloqueo |
| Titulares y frases distintos, textos breves, botón con destino claro | `agents/editorial.py` | aviso |
| Narrativa gancho → problema → posibilidades → evaluación → llamada | `agents/content.py`, `editorial.py` | aviso |
| Ninguna afirmación sin respaldo | `claims/verifier.py` | bloqueo |
| Licencia comercial declarada y revisada por otra persona | `creative/library.py` y aprobación | bloqueo |

Solo una persona juzga: legibilidad sobre fotografía, objetos o letras deformadas, marcas de agua,
coherencia entre imagen y mensaje y calidad creativa (`quality.HUMAN_REVIEW`).
