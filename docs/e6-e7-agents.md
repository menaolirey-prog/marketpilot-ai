# Agentes de estrategia (E6) y contenido (E7) — decisiones nuevas

Orquestador propio (sin CrewAI). Todo funciona y se prueba con el proveedor **simulado**; Groq y Gemini quedan integrados pero **pendientes de validación** con una solicitud real autorizada. Evidencia: `docs/evidence/agents/`.

## Proveedores (migración 0009, `llm/providers.py`, `llm/http.py`)
- **Adaptadores:** Groq (`/openai/v1/chat/completions`, `response_format: json_schema` en modo best‑effort) y Gemini (`generateContent`, `responseMimeType: application/json` + `responseJsonSchema`). Solo biblioteca estándar: https, sin redirecciones, respuesta ≤ 2 MB. La clave viaja solo en cabecera (`Authorization` / `x-goog-api-key`), nunca en la URL, errores ni registros.
- **Modelos (verificados en la documentación oficial el 2026‑11‑23):** Groq lista `openai/gpt-oss-120b` con salidas estructuradas; la documentación de límites es contradictoria y no declara explícitamente su gratuidad. Gemini: el Flash vigente es `gemini-3.8-flash`; el nivel gratuito figura explícitamente solo para `gemini-3-flash-preview`. **Por eso nada se asume gratuito:** el operador debe confirmarlo en su consola y declararlo.
- **Política del operador** (`MARKETPILOT_LLM_PROVIDERS`, por proveedor): `enabled`, `free_tier_confirmed`, `verified_source`, `api_key_env`, `default_model`, límites por minuto/día (solicitudes y tokens), concurrencia, circuit breaker y backoff. Sin `enabled` + `free_tier_confirmed` + clave presente, el proveedor **no se llama** (`PROVIDER_NOT_ENABLED` / `MISSING_API_KEY`) y la API no permite elegirlo.
- **Dos cuotas distintas:** presupuesto interno por empresa (E3, `usage_budgets`) y cuota REAL del proveedor (`llm_provider_usage`, global por clave del operador, ventanas minuto/día, reserva atómica antes de llamar). Agotar cualquiera detiene antes de la red.
- **Resiliencia:** reintentos solo para errores transitorios (429, 5xx, red, timeout), backoff exponencial acotado que respeta `Retry-After`; circuit breaker por proveedor; semáforo de concurrencia por proveedor. Cuota consumida por ejecución, no por reintento (límite conocido).

## Agentes (`agents/`)
- **Entradas:** brief + versiones de la KB de la instantánea de la campaña que **siguen autorizadas ahora** (filtro en SQL, `kb_authorized`). Nada pendiente, vencido o de otra empresa entra al prompt.
- **Prompt:** reglas solo en el mensaje de sistema; brief, KB y comentarios viajan como JSON etiquetado como DATOS.
- **`StrategyPlan` v1:** hechos verificados (cada uno con `kb_version_id`), hipótesis (con cómo validarlas), segmentos, posicionamiento, mensajes de valor, canales, reparto de presupuesto (`budget_basis = "propuesta"`), KPI sin cifras objetivo, riesgos, supuestos, recomendaciones e información faltante. **Reglas deterministas:** canales ⊆ brief; fuentes autorizadas; sin presupuesto en el brief no hay reparto; el reparto suma exactamente; **ninguna cifra** que no exista en brief o KB.
- **`ContentPiece` v1 / `ContentBundle`:** pieza por canal (post, anuncio, correo con asunto, mensaje, página), variantes, CTA, hashtags, afirmaciones declaradas y fuentes. Sin campos de publicación: **nada se publica**.
- **Salida inválida:** JSON roto, incompleto o que incumple reglas → un reintento → `GENERATION_FAILED` (`INVALID_OUTPUT`), sin artefacto.
- **Artefactos** (`campaign_artifacts`): cuerpo inmutable, versión, proveedor/modelo, ejecución E3 y **número de instantánea de KB**. Solo el contexto de sistema crea artefactos de agente; una persona solo crea correcciones (`human_edit`). La vista `artifact_stale_refs` marca **requiere revalidación** si una fuente se revoca, vence o sustituye.

## Verificador determinista (`claims/verifier.py`, `det-1`)
- Independiente del LLM: recalcula las afirmaciones desde el texto (no cree las declaradas). Precios+moneda (asociados al producto mencionado o referenciado), porcentajes, descuentos, promociones, gratuidad/becas/regalos, garantías, certificaciones, urgencias, superlativos, comparativos, resultados prometidos, fechas, cualquier otra cifra, enlaces (solo dominios autorizados), restricciones del perfil y fuentes revocadas/vencidas.
- **Falla cerrada:** lo que no se puede respaldar con la KB autorizada se bloquea. Sin KB autorizada, todo se bloquea.
- **Límite declarado:** comprueba trazabilidad y coincidencia de valores; una paráfrasis sin palabras clave ni cifras puede pasar. Por eso la aprobación humana (de otra persona) sigue siendo obligatoria.
- **Barreras en la BD:** `VALIDATION_PASSED` y `APPROVE_CONTENT` exigen una verificación `PASA` del último contenido **en la misma transacción** (`checked_at = now()`): aprobar re‑verifica siempre. Un bloqueo al aprobar queda registrado (`BLOQUEA`, `approval`). `APPROVE_STRATEGY` exige una estrategia en borrador. Quien corrigió el contenido no puede aprobarlo.
- **Simulador:** el primer contenido simulado incluye a propósito una variante con una promoción inventada (para demostrar el bloqueo); regenerar o corregir produce contenido válido.

## Evaluación (`evaluation/`)
5 escenarios ficticios (educación, inmobiliaria, comercio electrónico, servicios profesionales, B2B), mismos para todos los proveedores. `python -m marketpilot.evaluation.run --providers mock,groq,gemini [--allow-network]`. Sin `--allow-network`, política confirmada y clave, los reales se informan como **pendientes**. La calidad de estrategia y español queda para revisión humana. Pruebas reales opcionales: `MARKETPILOT_RUN_EXTERNAL_LLM_TESTS=1 pytest -m external_llm`.

## API
`GET /v1/campaigns/{id}/artifacts` (consumo de la ejecución solo para aprobador/admin/owner), `PUT /v1/campaigns/{id}/content` (corrección humana solo en `CONTENIDO_BLOQUEADO`; luego `REVALIDATE`), `GET /v1/llm/providers` (admin/owner; nunca devuelve claves).

## Riesgos / pendiente
- Groq y Gemini sin validar con una solicitud real; gratuidad sin confirmar por el operador.
- El verificador no detecta toda paráfrasis; mitigado con aprobación humana obligatoria.
- `REOPEN_STRATEGY` crea el borrador nuevo en una transacción separada; si falla, `APPROVE_STRATEGY` responde `no_strategy_artifact` y se regenera con «pedir cambios».
- Generación síncrona dentro de la solicitud HTTP; con proveedores reales conviene un worker (fuera de E6/E7).
