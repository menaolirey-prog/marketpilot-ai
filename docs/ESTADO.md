# Estado de MarketPilot AI (para reanudar el desarrollo)

Actualizado: 2026-12-07. Mantener breve: qué funciona, con qué evidencia, qué falta y el siguiente paso.

## Niveles de integración

0 no implementado · 1 implementado localmente · 2 validado con simulador · 3 conectado a API real · 4 verificado con cuenta real · 5 habilitado para producción.

## Módulos

| Módulo | Estado | Evidencia |
| --- | --- | --- |
| Multiempresa, roles, RLS, auditoría | Operativo | `tests/test_iso_rls.py`, `rls_audit.audit_all` en cada prueba de integración |
| Base de conocimiento | Operativo | `tests/test_kb_api.py` |
| Strategy / Content Agent (Groq) | Nivel 4 (CIIA2) | `docs/real-llm-validation.md` |
| Revisión crítica, ganchos, guion de reel, linter de textos por canal | Operativo, determinista | `agents/critic.py`, `agents/caption_lint.py`, `tests/test_closer.py` |
| Tendencias: relevancia (desde la oferta autorizada) separada de la corroboración (sitios) | Nivel 3 | `trends/analysis.py`, `tests/test_trends.py` |
| Creative Studio, dirección de arte, imágenes IA (Cloudflare, por lote autorizado) | Operativo / nivel 4 | `tests/test_art_direction.py`, `api/images.py` |
| Voz Piper + Kokoro, reels con voz y subtítulos | Operativo (motor 5) | `tests/test_voice.py` |
| Reels en segundo plano: cola, progreso, reintentos, recuperación, 1 render a la vez, espera memoria | Operativo | `creative/jobs.py`, `tests/test_reels.py` (CI con FFmpeg) |
| CRM: contactos, embudo, historial, seguimientos, puntuación, objeciones tipificadas, importación CSV | Operativo | `tests/test_crm.py`, `tests/test_analytics.py`, `tests/test_closer.py` |
| Cotizaciones PDF versionadas (cuatro ojos, precios del catálogo autorizado) y agenda interna (.ics, horarios libres) | Operativo | `api/sales.py`, `tests/test_sales.py` |
| Analítica comercial: observado / simulado / no disponible, export CSV | Operativo | `api/analytics.py`, `tests/test_analytics.py` |
| WhatsApp Cloud API: webhook firmado, enrutado por número, simulador, borradores | Nivel 2; envío deshabilitado | `tests/test_whatsapp.py` |
| Publicación Meta (FB/IG) y LinkedIn: adaptadores oficiales, simulador de contrato, OAuth, tokens cifrados, envío en dos fases, modo REAL con confirmación de otra persona | Nivel 2 (simulador); REAL apagado | `publishing/{meta,linkedin,simulator,dispatch}.py`, `tests/test_social.py` |
| Reels en el calendario (video a Instagram Reels y Facebook Reels por el adaptador oficial; solo reels aprobados y no descartados) | Nivel 2 (simulador) | migración `0027_reel_publications`, `tests/test_reels.py` |
| Integraciones y activación (estado real, lista única) | Operativo | `api/integrations.py` |

## Prueba integral (reproducible)

`python scripts/e2e/prueba_integral.py` con la app local: empresa demo «Academia Aurora», IA simulada (coste 0).
Campaña → estrategia → contenido (el verificador bloquea una afirmación no autorizada; corrección humana) →
aprobación por otra persona → pieza visual aprobada → calendario en modo SIMULADOR (adaptador oficial de
Instagram contra el simulador) → consulta por WhatsApp (webhook firmado) → Agente de ventas en borrador →
CRM (objeción detectada) → cotización con cuatro ojos y PDF → cita en horario libre → analítica.
Resultado 2026-12-04: **34/34 pasos**, sin errores de consola. Evidencia en `docs/evidence/prueba-integral/` (no versionada).

## Pruebas aisladas del entorno operativo (2026-12-07)

Las pruebas de integración crean y reconfiguran roles de PostgreSQL, que son comunes a toda la instancia.
Antes se ejecutaban en la misma instancia que `marketpilot_dev` y con las contraseñas del `.env`, y así le
quitaban el LOGIN a `mp_scheduler`. Ahora:
- `tests/pg.py::require_isolated_cluster` aborta la sesión de pruebas, antes de tocar ningún rol, si la instancia
  contiene cualquier base que no sea `postgres` o `*_test` (regresión: `tests/test_isolation.py`).
- Instancia propia: `sh scripts/test-db.sh up` (proyecto `marketpilot-tests`, puerto 54330, datos en tmpfs) y
  `sh scripts/itest.sh <pruebas> -m integration` con credenciales efímeras de prueba (las de CI), nunca las del `.env`.
- Ya no hace falta re-ejecutar `bootstrap` tras las pruebas.

- Corregida la bajada de `0023_whatsapp` cuando existen conversaciones de WhatsApp (guardia y vínculo del CRM).

## Hallazgos del despliegue local (corregidos o pendientes)

- `mp_scheduler` no podía iniciar sesión: el despliegue con capas finas no ejecutaba `bootstrap` y las pruebas locales le quitaban el LOGIN (corregido: ver la sección anterior).
  Sin ese rol no corren la cola de publicaciones, la de reels ni el enrutado de WhatsApp. Ejecutar
  `docker compose run --rm --no-deps bootstrap` tras cada migración (idempotente, usa las contraseñas del `.env`).
- Presupuesto de IA mensual: no se renueva solo. En diciembre no había presupuesto en ninguna empresa
  (`BUDGET_NOT_CONFIGURED`). Aurora (simulada) ya lo tiene; **CIIA2 lo debe fijar su responsable** en Configuración → IA.
- Un nombre de campaña con hora («17:10») hace que el verificador bloquee la estrategia si la repite. Caso límite, no corregido.

## Lista única para activar redes y WhatsApp (sin esto, solo simulador)

Ver la sección «Integraciones» de la app; resumen:

1. **Meta (Facebook + Instagram)**: app en Meta for Developers (tipo Business), verificación del negocio,
   revisión de la app con `pages_show_list`, `pages_manage_posts`, `pages_read_engagement`, `instagram_basic`,
   `instagram_content_publish`, `business_management`; Página de Facebook con Instagram profesional vinculado;
   persona administradora que autorice por OAuth. Servidor: `MARKETPILOT_META_APP_ID`, `MARKETPILOT_META_APP_SECRET`.
2. **LinkedIn**: app en LinkedIn Developers verificada por la página de empresa; producto «Share on LinkedIn»
   (perfil) y, para la página, **Community Management API** (requiere aprobación de LinkedIn). Servidor:
   `MARKETPILOT_LINKEDIN_CLIENT_ID`, `MARKETPILOT_LINKEDIN_CLIENT_SECRET`.
3. **WhatsApp Business Cloud API**: cuenta de WhatsApp Business (WABA) en el mismo Business Manager, número
   dedicado verificado, Phone Number ID y WABA ID, webhook suscrito; servidor:
   `MARKETPILOT_WHATSAPP_APP_SECRET`, `MARKETPILOT_WHATSAPP_VERIFY_TOKEN`. Para responder fuera de 24 h: plantillas aprobadas.
4. **Infraestructura**: dominio con HTTPS público (`MARKETPILOT_OAUTH_REDIRECT_BASE`, URL del webhook);
   alojamiento HTTPS público de imágenes para Instagram (`MARKETPILOT_PUBLIC_MEDIA_BASE_URL`); clave de cifrado
   de tokens de 32 bytes (`MARKETPILOT_SECRET_SOCIAL_TOKEN_KEY`); interruptor `MARKETPILOT_SOCIAL_REAL_PUBLISHING=true` solo cuando se decida.
5. **Datos comerciales**: precios, condiciones y vigencias de cada servicio de CIIA2 en la base de conocimiento
   (las cotizaciones solo usan precios autorizados); horario de atención; política de consentimiento; respuestas
   autorizadas a objeciones frecuentes.
6. **Costos**: APIs de Meta y LinkedIn sin costo por publicar; WhatsApp: conversaciones de servicio sin costo, plantillas
   de marketing/utilidad con tarifa de Meta por país; dominio, HTTPS y alojamiento (posible costo); Groq y Cloudflare en planes gratuitos actuales.

## Siguiente incremento

1. Integrar la pila de PR #58–#65 en `main`, en orden (#63 aislamiento de pruebas; #64 reels en el calendario).
   Al desplegar 0027: respaldo, capas finas, `migrate`, `bootstrap`, recrear api y dex, reiniciar web.
2. Fotos IA distintas por escena: el motor ya reparte varias fotos aprobadas por escena (`extra_photo_ids`); falta un lote de Cloudflare autorizado.
3. Biblioteca de música con licencia; carga de locución autorizada.

## Cómo reanudar

- Código en `marketpilot-p0`; cada incremento es una rama + PR con CI.
- Despliegue local sin reconstruir: capas finas sobre `marketpilot-api`/`marketpilot-migrate`, `migrate`, **`bootstrap`**, recrear api y dex, reiniciar web.
- Respaldo de la base antes de cada migración en `../backups/`.
