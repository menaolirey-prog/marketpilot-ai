# MVP con Groq: estado, garantías y procedimiento de la demostración

Datos 100 % ficticios (Academia Aurora). Nada se publica: todo es borrador con revisión humana obligatoria.
Ninguna prueba automatizada llama a la red; las llamadas reales requieren autorización explícita del operador.

## Qué cambia en este cierre

### Strategy Agent: `json_validate_failed`
- **Causa verificada.** Groq documenta dos modos de Structured Outputs (console.groq.com/docs/structured-outputs,
  consultada 2026-11-23). En `strict: false` ("best-effort") el servidor valida la salida y *puede devolver 400*
  si no cumple el esquema. En `strict: true` usa decodificación restringida y "nunca" devuelve JSON inválido;
  `openai/gpt-oss-120b` está en la lista de modelos con modo estricto.
- **Por qué no se usaba.** El modo estricto exige que *todos* los campos estén en `required` y que cada objeto
  tenga `additionalProperties: false`. Nuestro esquema no lo cumplía (`value_messages[].kb_version_ids` era opcional),
  así que el adaptador enviaba `strict: false`.
- **Corrección.** `llm.providers.strict_schema()` deriva un esquema compatible (todos los campos requeridos,
  `const` → `enum` de un valor). Las restricciones que la documentación no menciona (longitudes, número de
  elementos, mínimos, patrones) se quitan del esquema **enviado** y Pydantic las sigue exigiendo al validar.
  Los prompts (`strategy@4`, `content@3`) indican las longitudes máximas. Para modelos sin modo estricto
  no cambia nada.
- **Diagnóstico seguro.** Si la salida no cumple el esquema, se registra solo `ruta` + `tipo` de Pydantic
  (p. ej. `positioning.differentiators[1]: string_too_long`), nunca el valor.

### Reintento único por `json_validate_failed`
- Solo si el **proveedor** rechaza su salida con ese código. Máximo **dos** solicitudes por generación
  (el orquestador ya permitía un segundo intento si nuestras reglas rechazaban la salida; ambos comparten el mismo
  límite de dos).
- Cada intento es una ejecución E3 distinta: clave de idempotencia propia, fila propia en `llm_runs` y reserva
  propia de presupuesto y de cuota por minuto. El contrato E3 no cambia.
- Antes del reintento se espera al minuto siguiente (≤ 61 s): la cuota por minuto del proveedor se reserva por
  minuto de calendario y dos solicitudes de ~5 000 tokens no caben en 8 000 TPM.
- Si la campaña cambia durante la espera (p. ej. se cancela), el reintento **no** sale a la red.
- Nunca se reintenta ante 401, 403, 429, 5xx, red, presupuesto o cuota; no cambia de proveedor ni de modelo.
- E3 reserva ahora la cuota sobre prompt de sistema + prompt + esquema JSON (antes solo el prompt): la reserva
  ya no subestima lo que el proveedor cuenta como entrada.

### Verificador comercial (det-2)
- Nuevas categorías deterministas: `testimonio`, `acceso`, `beneficio` y más patrones de `resultado`
  ("serás un experto", "oportunidades laborales", "conviértete en"...). Solo pasan si la KB autorizada de
  **esa** empresa contiene el término.
- Las mismas reglas se aplican a los campos de la **estrategia** que afirman algo de la oferta (resumen,
  posicionamiento, diferenciadores, mensajes de valor, papel de cada canal y recomendaciones). Una negación previa
  en la frase ("sin promesas de empleo garantizado") no bloquea. Riesgos, hipótesis, supuestos, KPI y necesidades
  no se revisan: describen dudas o restricciones.
- Rechazo con `afirmacion_no_respaldada` y diagnóstico `ruta` + `categoria` + `termino` (palabra clave de la
  lista, no el texto). Ningún LLM decide la verificación; la aprobación humana sigue siendo obligatoria.
- La web muestra el motivo del rechazo (motivo, campo y categoría) en la campaña fallida.

## Integración web: lo que ya existe y lo que falta

El backend ya ejecuta los agentes con Groq por empresa (E3: configuración por tenant, presupuesto, cuota atómica
por minuto y por día, aislamiento RLS, registro sin prompts ni respuestas) y la web ya tiene las pantallas:
configuración de IA y consumo, campañas, revisión de estrategia con fuentes, doble control de aprobación,
contenido con verificación e historial. No hay una segunda implementación de agentes.

**Bloqueos de configuración del operador (no de código) en el entorno local actual:**
1. **Login deshabilitado:** `MARKETPILOT_OIDC_ISSUERS` está vacío. Sin un emisor OIDC autorizado no hay acceso
   (por diseño, sin acceso alternativo). Hace falta decidir un IdP (p. ej. Keycloak local en Docker o un servicio
   OIDC gestionado) y registrar el cliente SPA.
2. **BD local vacía:** no hay empresas ni usuarios. Tras configurar el emisor:
   `python -m marketpilot.db.seed_demo --issuer https://<emisor>` (crea Academia Aurora ficticia).
   Para aprobar con un usuario distinto hacen falta al menos dos identidades del IdP con roles distintos.
3. **Tarifa del modelo:** `price_book` es global y la carga el operador. Para el plan Free de Groq:
   `INSERT INTO price_book (model, version, currency, unit_price_in, unit_price_out, effective_from)
   VALUES ('openai/gpt-oss-120b', 1, 'USD', 0, 0, now());`
4. **Configuración de IA de la empresa (pantalla "IA"):** proveedor `groq`, modelo `openai/gpt-oss-120b`,
   `max_tokens` 4000 (estrategia real: ~2 200–2 800 de salida), tiempo límite 60 s y **reintentos de transporte 0**
   (con más de 0, E3 reintenta errores reintentables como 429 o 5xx con espera).

## Demostración real (solo con autorización específica)
1. Entrar en http://127.0.0.1:5173, empresa Academia Aurora (ficticia).
2. Crear campaña y enviar el brief: estrategia con Groq (1 solicitud; 2 como máximo si hay `json_validate_failed`).
3. Revisar estrategia y fuentes; aprobar con **otro** usuario.
4. Iniciar contenido: piezas por canal → verificador det-2 → revisión y aprobación humana.
5. Consultar historial (eventos) y consumo (pantalla IA: ejecuciones, tokens, costo estimado 0 USD).
