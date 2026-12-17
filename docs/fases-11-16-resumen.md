# Fases 11 y 16 — resumen y punto de reanudación

Estado: **Fase 11 completa** (PR #84, #85). **Fase 16 completa salvo 16d** (PR #86, #87). Siguiente: **Fase 9**.

## Fase 11 — guiones de reel con gancho
- Reel propio en el agente de contenido (`content@8`): gancho de hasta 8 palabras, 6 a 10 escenas, texto en pantalla de hasta 6 palabras, llamada a la acción final. Reglas en `agents/reel.py` (`rule_problems`), aplicadas a cualquier proveedor.
- 7 plantillas de formato (`reel.TEMPLATE_IDS`) con trato tú/usted según el tono del perfil aprobado (`reel.uses_usted`). Por defecto la plantilla sigue al ángulo elegido; la persona puede elegir otra (`StrategyPlan.reel_template`, nunca la rellena el modelo).
- Puntaje de ganchos en `agents/critic.py` (0 a 12: curiosidad, concreción, tensión, segunda persona, menos largo) y 5 ganchos candidatos para elegir (`GET /v1/campaigns/{id}/reel-hooks`, componente `ReelHookChooser`).
- Escenas, texto en pantalla y llamada final pasan por el verificador como cualquier texto público.

## Fase 16 — modo director
- 16a/16b: hoja de rodaje por reel (`agents/shoot.py`, derivada del guion vigente, no la escribe el modelo) y teleprompter en pantalla completa para el celular (`ShootSheetView.tsx`).
- 16c: sesión de grabación (junta las tomas de varios reels agrupadas por encuadre; teleprompter de la sesión) dentro del plan semanal (`WeeklyPlan.tsx`).
- 16e: reaprovechar una idea sin repetir texto: el carrusel abre con el nombre del ángulo y el gancho queda para la publicación principal (prueba en `tests/test_angles.py`).
- 16f: plan semanal de 5 a 7 hojas de rodaje (`agents/weekly.py`, `GET /v1/campaigns/{id}/weekly-plan`): borradores sin aprobar, verificados, sin llamadas al modelo.
- **16d pendiente** (subir los clips, ordenarlos según la hoja, subtitularlos y animarlos): depende de subtítulos y movimiento de las Fases 12 y 13, que aún no existen. Retomarlo después de la 13.

## Decisiones y avisos
- Elegir ángulo, gancho o piezas guarda una versión nueva a nombre de quien elige; esa persona no puede aprobarla (cuatro ojos).
- Palabras como «oferta» o «título» activan el verificador (promoción, certificación): las plantillas las evitan.
- Sin llamadas reales a modelos: el guion de un modelo real debe validarse con `validate_real` antes de activarlo.

## Siguiente: Fase 9
El prompt pide proponer una dirección visual en 5 líneas (estilo, tipografía, color de acento, densidad, tono) con la skill frontend-design y **esperar el «sigue»** de la usuaria antes de escribir código.
