# Estado de MarketPilot AI (para reanudar el desarrollo)

Actualizado: 2026-12-04. Mantener breve: qué funciona, con qué evidencia, qué falta y el siguiente paso.

## Niveles de integración

1 implementado localmente · 2 validado con simulador · 3 conectado a API real · 4 verificado con cuenta real · 5 habilitado para producción.

## Módulos

| Módulo | Estado | Evidencia |
| --- | --- | --- |
| Multiempresa, roles, RLS, auditoría | Operativo | `tests/test_iso_rls.py`, `rls_audit.audit_all` en cada prueba de integración |
| Base de conocimiento | Operativo | `tests/test_kb_api.py` |
| Strategy / Content Agent (Groq) | Nivel 4 (CIIA2) | `docs/real-llm-validation.md` |
| Revisión crítica (5 lectores), ganchos, guion de reel | Operativo, determinista | `agents/critic.py`, `tests/test_trends.py` |
| Creative Studio, dirección de arte, biblioteca visual | Operativo | `tests/test_art_direction.py`, `tests/test_visual_library.py` |
| Imágenes IA (Cloudflare Workers AI) | Nivel 4, cada lote requiere autorización | `api/images.py` |
| Voz: Piper (3 voces) y Kokoro-82M (3 voces) | Operativo | muestras en `Desktop/ciia2_piezas/voces` |
| Reels: movimiento, voz por frases completas, subtítulos, guion verificado, descartar | Operativo (motor 5) | `tests/test_voice.py`, `tests/test_reels.py` |
| Música con licencia | Mezcla probada con audio sintético; falta biblioteca | `motion.mix_command` |
| Tendencias RSS/Atom (anti-SSRF), oportunidades, borradores | Nivel 3 (fuentes públicas reales) | `tests/test_trends.py`; 8 fuentes en CIIA2 |
| CRM: contactos sin duplicados, embudo, historial, seguimientos, puntuación explicable | Operativo | `tests/test_crm.py` |
| WhatsApp Cloud API: webhook firmado (falla cerrado), enrutado por número, dedup, simulador contractual, borradores con IA, enlace al CRM | Nivel 2 (simulador); envío deshabilitado | `tests/test_whatsapp.py` |
| Calendario y publicación | DEMO (sin cuentas reales) | `tests/test_publications.py` |
| Analítica comercial | Pendiente | — |
| Integraciones y activación (estado real, niveles 0–5, lista única de requisitos) | Operativo | `api/integrations.py` |

## Bloqueos externos (no son defectos de código)

- Publicación real IG/FB/LinkedIn, WhatsApp Cloud API: requieren cuentas, app de Meta y permisos.
- Sales Agent de la empresa demo «Academia Aurora»: `BUDGET_NOT_CONFIGURED` (falta presupuesto de IA).
- CIIA2 usa Groq real: no ejecutar conversaciones de prueba allí sin autorización.

## Límites conocidos

- Reel con voz: 3–7 min de cálculo en este equipo; la petición es síncrona (pendiente: tarea en segundo plano).
- Los reels aún no usan fotografías distintas por escena si la campaña no tiene fotos aprobadas.
- Tendencias: la confianza cuenta sitios distintos; no mide interés del cliente.

## Siguiente incremento

1. Analítica comercial: embudo, conversión entre etapas, valor del pipeline, seguimientos, interacciones WhatsApp; observado vs simulado.
2. Cotizaciones en PDF versionadas ligadas a oportunidades; agenda interna.
3. Biblioteca de música con licencia; reels en segundo plano (hoy síncronos, 3–7 min).
4. Fotografías IA distintas por escena en reels (requiere autorización de lote de Cloudflare).
5. Adaptadores de publicación Meta/LinkedIn con OAuth (requieren app y permisos).

## Cómo reanudar

- Código en `marketpilot-p0` (worktree de `main`); cada incremento es una rama + PR con CI.
- Despliegue local sin reconstruir: capas finas sobre `marketpilot-api`/`marketpilot-migrate` (ver PRs recientes).
- Respaldo de la base antes de cada migración en `../backups/`.
