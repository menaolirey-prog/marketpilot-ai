# Validación real de Groq y Gemini (nivel gratuito) — procedimiento

**Estado:** preparado, **no ejecutado**. Ejecutarlo requiere autorización expresa del responsable.
Documentación oficial revisada el 2026-11-23. Las páginas de Gemini en `ai.google.dev` redirigen ahora a `aistudio.google.com/docs`.

## 1. Disponibilidad gratuita según la documentación

| | Groq | Gemini |
|---|---|---|
| Modelo elegido | `openai/gpt-oss-120b` | `gemini-3.8-flash` (alternativa: `gemini-3.5-flash-lite`) |
| ¿Nivel gratuito documentado? | Existe un plan Free, pero la tabla pública de límites está rotulada como límites base del plan **Developer**; los valores del plan Free no figuran en texto. **No confirmado.** | La página de precios marca `gemini-3.8-flash` y `gemini-3.5-flash-lite` como **"Free of charge"** en el nivel gratuito (ambos "Stable"). **Confirmado en documentación.** |
| Límites | Tabla publicada (Developer): 30 RPM, 1K RPD, 8K TPM, 200K TPD. La página de modelos indica otros valores (contradicción). Los límites reales de la organización están en Console → Settings → Limits. | No publicados en la documentación: se consultan en AI Studio por proyecto. Informes de usuarios (no oficiales): ~20 RPD para `gemini-3.8-flash`, ~500 RPD para Flash-Lite. Por proyecto, no por clave; RPD se reinicia a medianoche del Pacífico. |
| Gratuito vs pago | El pago sube límites; los topes de gasto solo existen en planes de pago. | Al vincular facturación, **todo** el uso pasa a cobrarse y el proyecto deja de ser gratuito. |
| JSON estructurado | `response_format: json_schema`; el modelo admite modo estricto (exige todos los campos `required` y `additionalProperties: false`) y best-effort. Nuestro adaptador usa **best-effort** (`strict: false`) porque el esquema tiene campos opcionales; la validación definitiva es Pydantic. Un fallo de esquema del proveedor llega como 400 `json_validate_failed` → `estructura_invalida`. | `generateContent` con `generationConfig.responseMimeType = application/json` + `responseJsonSchema`. Google recomienda ahora la Interactions API (`/v1beta/interactions`), pero `generateContent` sigue documentado sin marca de obsoleto. |
| Datos | Por defecto no retiene datos de inferencia; registros hasta 30 días por abuso/soporte (desactivable en Data Controls; retención cero disponible). No usa datos para entrenar (términos anteriores; revisar los vigentes). | **En el nivel gratuito el contenido se usa para mejorar los productos de Google** ("Used to improve our products: Yes"); en pago, no. La Interactions API además guarda las interacciones por defecto (1 día en gratuito). |

**Conclusión:** la existencia del modelo no garantiza acceso gratuito en *nuestra* cuenta. Antes de ejecutar, el operador debe ver en su consola que el modelo aparece en el plan gratuito con cuota > 0.

## 2. Ajustes hechos a los adaptadores (sin llamadas reales)
- Gemini: ya no envía `temperature` (desaconsejado en Gemini 3.x); cuenta `thoughtsTokenCount` como salida; `maxOutputTokens` incluye el razonamiento, por eso la prueba usa 8192.
- Errores HTTP clasificados sin propagar el cuerpo: 429 → cuota; 401 / clave inválida → autenticación; 404, `model_not_found`, `model_permission…` → modelo no autorizado; `json_validate_failed` → estructura inválida.
- Groq: `max_completion_tokens` (el parámetro vigente; incluye razonamiento de gpt-oss).

## 3. Cómo configurar las credenciales (sin pegarlas en ninguna conversación)
1. Crear la clave en la consola del proveedor con la cuenta del responsable, **sin registrar medio de pago** ni vincular facturación.
2. Comprobar en la consola los límites del plan gratuito para el modelo elegido.
3. Guardar la clave solo en el `.env` local (ignorado por Git) o en el gestor de secretos, en `GROQ_API_KEY` / `GEMINI_API_KEY`. No escribirla en la terminal visible, en el frontend ni en tickets.
4. Declarar la política en `.env` copiando la línea de ejemplo `MARKETPILOT_LLM_PROVIDERS` de `.env.example` y ajustando, con lo verificado en la consola: `enabled` y `free_tier_confirmed` a `true`, `default_model` (`openai/gpt-oss-120b` / `gemini-3.8-flash`), `verified_source` (pantalla y fecha) y `max_concurrency` a `1`.
   Poner `free_tier_confirmed: true` solo después de verlo en la consola.

## 4. Ejecución (solo con autorización expresa)
```bash
# 1) Modo seco (sin red): comprueba guardas y tamaños.
python -m marketpilot.evaluation.validate_real --dry-run
# 2) Ejecución real, una vez por proveedor (máx. 2 llamadas cada uno: StrategyPlan + ContentBundle).
MARKETPILOT_RUN_EXTERNAL_LLM_TESTS=1 python -m marketpilot.evaluation.validate_real \
  --providers groq,gemini --authorize-real-calls \
  --out docs/evidence/real-llm/resultado.md --json-out docs/evidence/real-llm/resultado.json
```
Límites fijos: sin reintentos, timeout 90 s, 8192 tokens de salida, presupuesto interno de 40 000 tokens por proveedor (≈17 600 en el peor caso), concurrencia 1. Datos: solo el escenario ficticio de Academia Aurora (`evaluation/scenarios.py`). Nunca corre en CI.

## 5. Interpretación de resultados
| Resultado | Significado | Acción |
|---|---|---|
| `disponible_valido` | Respondió, JSON válido (Pydantic + reglas) y, en contenido, el verificador pasa | Revisión humana de calidad |
| `afirmacion_bloqueada` | JSON válido, pero el verificador bloqueó afirmaciones | Esperado si el modelo inventa; revisar hallazgos |
| `estructura_invalida` | JSON roto, incompleto o fuera de esquema | Revisar prompt/esquema; no reintentar en masa |
| `cuota_agotada` | 429 o cuota del proveedor | Parar. **No** pasar a pago, ni otra cuenta, ni otro modelo |
| `modelo_no_autorizado` | El modelo no está disponible para esa clave/plan | Parar; revisar consola |
| `autenticacion` | Clave inválida o sin permisos | Revisar la clave en el `.env` |
| `no_habilitado` / `presupuesto_excedido` | Guardas internas | Ajustar configuración |

El informe incluye tokens reales informados por el proveedor, latencia, hallazgos y una comprobación **básica** del español (heurística); la calidad final la decide una persona.

## 6. Riesgos
- **Privacidad:** Gemini gratuito usa el contenido para mejorar sus productos → solo datos ficticios; nunca CIIA2 ni datos de clientes. Groq conserva registros hasta 30 días salvo que se desactive.
- **Costo:** nulo mientras la cuenta no tenga facturación vinculada. Vincular facturación en Google convierte todo el uso en pago.
- **Cuotas:** pequeñas y cambiantes (sobre todo Gemini Flash); una prueba puede agotar el día.
- **API:** Google orienta a la Interactions API; `generateContent` podría quedar obsoleto más adelante (migración fuera de este alcance).
