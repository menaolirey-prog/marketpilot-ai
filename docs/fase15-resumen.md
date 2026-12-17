# Fase 15 — resumen y punto de reanudación

Estado: **completa** (PR #72–#78 integrados en main con merge commit).

## Qué se hizo
- **15a–b**: asistente de campaña (una frase → brief), producto reconocido, sin presupuesto por defecto.
- **15c**: la estrategia propone 3 ángulos (`strategy@6`); el contenido (`content@7`) sigue solo el ángulo elegido. Sin ángulo elegido, aprobar da `angle_required` (en DEMO se preselecciona el primero). Límite de entrada de estrategia para modelos reales: 3 000 tokens.
- **15d**: paquete por canal (carrusel, reel con guion de 3 a 6 tomas, historia, seguimiento de WhatsApp) y calendario de 2 a 4 semanas calculado por código (`agents/calendar.py`), nunca por el modelo.
- **15e**: enlaces de entrada (`wa.me`, `ig.me`, `m.me`) y código de campaña, calculados al leer a partir de los enlaces autorizados del perfil; sin enlaces inventados.
- **15f**: panel «Progreso de la campaña» y elección de piezas (`POST /v1/campaigns/{id}/content/select-pieces`).

## Decisiones que conviene recordar
- La elección de piezas la hace quien edita (editor/aprobador/admin/propietario) y la versión queda a **nombre de quien elige**: las políticas RLS de `campaign_artifacts` no permiten autoría ajena. Esa persona no puede aprobarla (cuatro ojos); la aprueba otra con rol aprobador. Lo mismo pasa con elegir el ángulo.
- Los artefactos son inmutables: elegir piezas crea una versión nueva, la anterior queda sustituida.
- El simulador bloquea a propósito la primera generación de contenido; se pasa con «Regenerar contenido».

## Pendiente / avisos
- No hay llamadas reales a modelos: el paquete (hasta ~8 piezas) debe validarse con `validate_real` antes de activarlo.
- El producto de CIIA2 no tiene público objetivo cargado.
- Las tarjetas manuales de tendencias son de la Fase 14 (aún no existen).
- 13 pruebas locales fallan por entorno (fuentes y ffmpeg); en CI pasan.
- Dex comparte red con `api`: tras recrear `api` hay que recrear `dex` (`up -d --force-recreate --no-deps dex`).
- Docker Desktop puede apagarse con la suspensión del equipo; hay que reiniciarlo.
- Pruebas de pantalla: Playwright MCP puede no conectar; se usa el paquete Python de Playwright con Chrome del sistema (`executable_path`), leyendo las credenciales ficticias del archivo en tiempo de ejecución.

## Siguiente: Fase 11
Leer la Fase 11 en `prompt-marketpilot.md` (ganchos y formatos de reel, voz «usted» para CIIA2), partir de `origin/main`, rama `feat/fase11-...`, un PR por parte; mismas reglas (cuatro ojos, verificador de afirmaciones, sin llamadas reales sin preguntar).
