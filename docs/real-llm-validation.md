# Validación real de Groq y Gemini (nivel gratuito) — procedimiento

**Estado:** preparado, **no ejecutado**. Ejecutarlo requiere autorización expresa del responsable.
Documentación oficial revisada y reconfirmada el 2026-11-23. Las páginas de Gemini en `ai.google.dev` redirigen ahora a `aistudio.google.com/docs`.

## 1. Disponibilidad gratuita según la documentación

| | Groq | Gemini |
|---|---|---|
| Modelo elegido | `openai/gpt-oss-120b` | `gemini-3.8-flash` (alternativa: `gemini-3.5-flash-lite`) |
| ¿Nivel gratuito documentado? | Existe un plan Free, pero la tabla pública de límites está rotulada como límites base del plan **Developer**; los valores del plan Free no figuran en texto. **No confirmado.** | La página de precios marca `gemini-3.8-flash` y `gemini-3.5-flash-lite` como **"Free of charge"** en el nivel gratuito (ambos "Stable"). **Confirmado en documentación.** |
| Límites | Tabla publicada (rotulada Developer; referencia gratuita citada: **8K TPM**): 30 RPM, 1K RPD, 8K TPM, 200K TPD. Se usa 8K TPM como **tope propio**, no como garantía de la cuenta. La página de modelos indica otros valores (contradicción). Los límites reales de la organización están en Console → Settings → Limits. | No publicados en la documentación: se consultan en AI Studio por proyecto. Informes de usuarios (no oficiales): ~20 RPD para `gemini-3.8-flash`, ~500 RPD para Flash-Lite. Por proyecto, no por clave; RPD se reinicia a medianoche del Pacífico. |
| Gratuito vs pago | El pago sube límites; los topes de gasto solo existen en planes de pago. | Al vincular facturación, **todo** el uso pasa a cobrarse y el proyecto deja de ser gratuito. |
| JSON estructurado | `response_format: json_schema`; el modelo admite modo estricto (exige todos los campos `required` y `additionalProperties: false`) y best-effort. Nuestro adaptador usa **best-effort** (`strict: false`) porque el esquema tiene campos opcionales; la validación definitiva es Pydantic. Un fallo de esquema del proveedor llega como 400 `json_validate_failed` → `estructura_invalida`. | `generateContent` con `generationConfig.responseMimeType = application/json` + `responseJsonSchema`. Google recomienda ahora la Interactions API (`/v1beta/interactions`), pero `generateContent` sigue documentado sin marca de obsoleto. |
| Herramientas | El modelo admite búsqueda web y ejecución de código, pero solo si se piden en `tools`; nuestras solicitudes **no** envían `tools`. | «Grounding with Google Search» no está disponible en el nivel gratuito y se cobra aparte en pago; nuestras solicitudes **no** lo piden. |
| Datos | Por defecto no retiene datos de inferencia; registros hasta 30 días por abuso/soporte (desactivable en Data Controls; retención cero disponible). No usa datos para entrenar (términos anteriores; revisar los vigentes). | **En el nivel gratuito el contenido se usa para mejorar los productos de Google** ("Used to improve our products: Yes"); en pago, no. La Interactions API además guarda las interacciones por defecto (1 día en gratuito). |

**Conclusión:** la existencia del modelo no garantiza acceso gratuito en *nuestra* cuenta. Antes de ejecutar, el operador debe ver en su consola que el modelo aparece en el plan gratuito con cuota > 0.

## 2. Ajustes hechos a los adaptadores (sin llamadas reales)
- Gemini: ya no envía `temperature` (desaconsejado en Gemini 3.x); cuenta `thoughtsTokenCount` como salida; `maxOutputTokens` incluye el razonamiento.
- Errores HTTP clasificados sin propagar el cuerpo: 429 → cuota; 401 / clave inválida → autenticación; 404, `model_not_found`, `model_permission…` → modelo no autorizado; `json_validate_failed` → estructura inválida; 5xx → `UNAVAILABLE`. Se registra el código HTTP exacto (p. ej. 503) como entero; nunca el cuerpo, las cabeceras, el prompt ni la clave. Un timeout al conectar se clasifica como `TIMEOUT`.
- Código tipificado del proveedor: del cuerpo de error solo se extrae un valor de una **lista explícita** (`PROVIDER_ERROR_CODES` en `llm/http.py`): en Groq `error.code` (`model_permission_blocked_org`, `model_permission_blocked_project`, `model_terms_required`, …) o `error.type` (`permissions_error`, …); en Gemini `error.status` (`UNAVAILABLE`, `PERMISSION_DENIED`, …). Si no hay ninguno se usa una etiqueta fija (`respuesta_no_json`, `respuesta_vacia`, `json_sin_error`, `codigo_no_reconocido`). Aparece en el detalle, p. ej. `AUTH (HTTP 403, permissions_error)`, y en `provider_code` del JSON. Un 403 `respuesta_no_json` suele indicar un bloqueo de red o región, no de la cuenta.
- Metadatos HTTP del error (sección «Metadatos HTTP del error» del informe y `http_meta` del JSON), solo con listas permitidas o booleanos: `Content-Type` (json, problem+json, html, texto u `otro`), `Server` (`cloudflare` u `otro`), presencia de `cf-ray` (sin su valor), `x-request-id` (valor solo si tiene el formato `req_…`, útil para el soporte de Groq), nombres de campos JSON de primer nivel permitidos (sin valores) y código numérico de Cloudflare (1000–1999). El cliente se identifica como `User-Agent: MarketPilot/<versión>` en lugar del genérico `Python-urllib`.
- Estimación de entrada: incluye el esquema JSON enviado al proveedor (`response_format` / `responseJsonSchema`) y un margen de 1,15 por la plantilla de chat; antes solo contaba el prompt (~617 estimados frente a 1 823 reales en Groq). Tope de entrada: 3 000 tokens (ampliado desde 2 500 en la Fase 15c: tres ángulos y tendencias en la estrategia).
- Cifras de la estrategia (`agents/figures.py`, determinista): A `verificada` (KB o brief; las partes de una fecha y los comentarios de revisión no autorizan cifras), B `derivada` como propuesta (importes de `budget_allocation` y su % del presupuesto citado con «presupuesto» y el canal), C `no_comercial` (enumeraciones de estructura, UUID, fechas/horas de publicación en frases sin términos comerciales) y D `bloqueada` (todo lo demás; ante la duda, se bloquea). Correspondencia valor-unidad: una cifra autorizada solo vale con la unidad con que aparece en la fuente («111.11 USD», «8 semanas»); con otra unidad («111.11 alumnos») se bloquea como `unidad_no_respaldada` (sin unidad, como antes; si la fuente la cita sin unidad, cualquier unidad se bloquea). Si se rechaza, el detalle muestra `ruta: cifra (código)` por cifra bloqueada (máx. 10) y el JSON añade la categoría; nunca el texto. Prompt `strategy@3`.
- Contexto de Content Agent (`content@2`): la estrategia COMPLETA sigue en la BD; al redactor solo llega un resumen estructurado (resumen, hechos verificados con su `kb_version_id`, segmentos y necesidades, posicionamiento, mensajes de valor con sus fuentes, papel de cada canal y riesgos como restricciones). Se omiten hipótesis, supuestos, reparto del presupuesto, KPI, recomendaciones, información faltante y justificaciones. Con la estrategia real del intento 5 la entrada estimada (con esquema y margen) baja de ~2509 a ~1758 tokens: cabe en el tope de 2500 sin ampliarlo. El verificador no cambia (usa la KB, no la estrategia).
- Groq: `max_completion_tokens` (el parámetro vigente; incluye razonamiento de gpt-oss).

## 3. Configuración (sin pegar claves en ninguna conversación ni en la terminal visible)

### Gemini (`gemini-3.8-flash`)
1. **Crear la clave:** Google AI Studio → https://aistudio.google.com/apikey («Create API key»). La clave queda asociada a un proyecto de Google Cloud; un proyecto importado puede requerir verificación para usar el nivel gratuito.
2. **Comprobar que no hay facturación:** https://aistudio.google.com/projects → columna «Billing Tier» debe indicar **Free**; https://aistudio.google.com/billing no debe mostrar una cuenta de facturación vinculada. En https://aistudio.google.com/api-keys no debe aparecer «Paid» en «Plan». No vincular facturación: hacerlo convierte todo el uso del proyecto en pago (prepago mínimo de 5 USD).
3. **Límites del modelo:** https://aistudio.google.com/usage (cuota y límites del proyecto) y https://aistudio.google.com/rate-limit. Confirmar que `gemini-3.8-flash` aparece con cuota gratuita > 0.

### Groq (`openai/gpt-oss-120b`)
1. **Crear la clave:** https://console.groq.com/keys («Create API Key»).
2. **Comprobar el plan sin pago:** https://console.groq.com/settings/billing → plan **Free**, sin método de pago registrado.
3. **Límites del modelo:** https://console.groq.com/settings/limits → fila `openai/gpt-oss-120b` (RPM, RPD, TPM, TPD) de tu organización. Si el modelo no figura en el plan gratuito, **no** ejecutar con Groq.
4. Opcional (privacidad): https://console.groq.com/settings/data-controls → desactivar retención de registros / activar retención cero.

### Guardar las claves en `.env` (local, ignorado por Git)
1. Abrir `.env` en el editor (no con `echo` en la terminal) y añadir:
   `GROQ_API_KEY=` y `GEMINI_API_KEY=` seguidos de la clave, sin comillas ni espacios.
2. Copiar la línea de ejemplo `MARKETPILOT_LLM_PROVIDERS` de `.env.example` y poner, para cada proveedor verificado: `enabled` y `free_tier_confirmed` en `true`, `default_model` exactamente `openai/gpt-oss-120b` / `gemini-3.8-flash` (la prueba se niega a usar otro modelo), `verified_source` (pantalla y fecha), `max_concurrency` en `1` y, si la consola muestra límites más estrictos, `tokens_per_minute` / `requests_per_day` (se aplica el más estricto). Poner `free_tier_confirmed: true` solo después de verlo en la consola.
3. Configuraciones independientes: puede habilitarse un proveedor y dejar el otro en `false`.

### Comprobar que las claves no están en Git ni en registros (sin mostrarlas)
```bash
git check-ignore -v .env                       # debe indicar la regla de .gitignore
git ls-files | grep -E '(^|/)\.env$'           # debe salir vacío
git ls-files -z | xargs -0 uv run detect-secrets-hook --baseline .secrets.baseline   # sin hallazgos
# Cuenta (no imprime) apariciones del valor exacto de cada clave en el repositorio y en los registros:
for v in GROQ_API_KEY GEMINI_API_KEY; do k=$(grep "^$v=" .env | cut -d= -f2-); [ -n "$k" ] &&   echo "$v en repo: $(git grep -cF "$k" | wc -l)  en logs: $(docker compose logs api 2>/dev/null | grep -cF "$k")"; done; unset k
```
Todas las cuentas deben ser 0. Las claves nunca llegan al frontend: solo el backend las lee de su entorno.

## 4. Ejecución (solo con autorización expresa)
```bash
# 1) Modo seco (sin red ni claves): perfiles, tamaños y si cada solicitud cabe en el tope por minuto.
uv run python -m marketpilot.evaluation.validate_real --dry-run
# 2) Ejecución real, en secuencia (máx. 2 llamadas por proveedor: StrategyPlan + ContentBundle).
MARKETPILOT_RUN_EXTERNAL_LLM_TESTS=1 uv run python -m marketpilot.evaluation.validate_real   --providers groq,gemini --authorize-real-calls   --out docs/evidence/real-llm/resultado.md --json-out docs/evidence/real-llm/resultado.json
```

| Perfil | Modelo | Entrada máx. | Salida máx. (incl. razonamiento) | Timeout | Tope por minuto |
|---|---|---|---|---|---|
| groq | `openai/gpt-oss-120b` | 3 000 | 3 500 | 60 s | 8 000 tokens (o el de la política si es menor) |
| gemini | `gemini-3.8-flash` | 3 000 | 6 000 | 90 s | el de la política (límites solo en AI Studio) |

- **Secuencial**, una solicitud cada vez; si la siguiente no cabe en el tope por minuto, se **espera** a que se libere la ventana (en Groq, la segunda llamada espera ~60 s).
- **Sin reintentos** automáticos; **un 429 detiene toda la prueba** (también el proveedor pendiente).
- **El contenido depende de la estrategia:** si la llamada de estrategia falla por cualquier motivo (HTTP 5xx, timeout, red, JSON inválido o incompleto, reglas, topes), el proveedor se detiene y `content` queda `omitido` con el motivo, sin consumir otra solicitud de la cuota.
- **Sin fallback:** nunca otro modelo, otro proveedor ni plan de pago; si la política indica otro modelo, no se llama.
- **Sin herramientas** (`tools`, búsqueda, ejecución de código).
- Presupuesto interno: 20 000 tokens por proveedor; registro de tokens reales, latencia y esperas.
- Verificador determinista obligatorio sobre el contenido; datos solo ficticios (Academia Aurora). Nunca corre en CI.
- Sin claves, todo funciona en modo seco (probado).

## 5. Interpretación de resultados
| Resultado | Significado | Acción |
|---|---|---|
| `disponible_valido` | Respondió, JSON válido (Pydantic + reglas) y, en contenido, el verificador pasa | Revisión humana de calidad |
| `afirmacion_bloqueada` | JSON válido, pero el verificador bloqueó afirmaciones | Esperado si el modelo inventa; revisar hallazgos |
| `estructura_invalida` | JSON roto, incompleto o fuera de esquema | Revisar prompt/esquema; no reintentar en masa |
| `cuota_agotada` | 429 o cuota del proveedor | Parar. **No** pasar a pago, ni otra cuenta, ni otro modelo |
| `modelo_no_autorizado` | El modelo no está disponible para esa clave/plan | Parar; revisar consola |
| `autenticacion` | Clave inválida o sin permisos | Revisar la clave en el `.env` |
| `no_habilitado` / `presupuesto_excedido` | Guardas internas (modelo distinto del perfil, tope de entrada/salida o por minuto) | Ajustar configuración |
| `omitido` | El contenido no se pidió porque no hubo un StrategyPlan válido; el motivo y el código HTTP (si lo hubo) están en la fila de `strategy` | Revisar la causa de la estrategia; no reintentar en masa |

El informe incluye tokens reales informados por el proveedor, latencia, hallazgos y una comprobación **básica** del español (heurística); la calidad final la decide una persona.

## 6. Riesgos
- **Privacidad:** Gemini gratuito usa el contenido para mejorar sus productos → solo datos ficticios; nunca CIIA2 ni datos de clientes. Groq conserva registros hasta 30 días salvo que se desactive.
- **Costo:** nulo mientras la cuenta no tenga facturación vinculada. Vincular facturación en Google convierte todo el uso en pago.
- **Cuotas:** pequeñas y cambiantes (sobre todo Gemini Flash); una prueba puede agotar el día.
- **API:** Google orienta a la Interactions API; `generateContent` podría quedar obsoleto más adelante (migración fuera de este alcance).
- Cierre MVP (ver `docs/mvp-groq-demo.md`): Groq en modo estricto con esquema compatible; un único reintento de la estrategia solo ante HTTP 400 `json_validate_failed` (cada solicitud reserva su propia ventana TPM; máximo 3 solicitudes por proveedor: estrategia, reintento y contenido); diagnóstico de esquema por ruta y tipo; afirmaciones textuales sin respaldo (`afirmacion_no_respaldada`, verificador det-2).
