# Estado de MarketPilot AI (para reanudar el desarrollo)

Actualizado: 2026-12-04. Mantener breve: qué funciona, con qué evidencia, qué falta y el siguiente paso.

## Niveles de integración

1 implementado localmente · 2 validado con simulador · 3 conectado a API real · 4 verificado con cuenta real · 5 habilitado para producción.

## Módulos

| Módulo | Estado | Evidencia |
| --- | --- | --- |
| Multiempresa, roles, RLS, auditoría | Operativo | `tests/test_rls*.py`, `rls_audit.audit_all` en cada prueba de integración |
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
| Bandeja WhatsApp | Solo sandbox sintético; falta pasarela Cloud API | `api/agents.py` |
| Calendario y publicación | DEMO (sin cuentas reales) | `tests/test_publications.py` |
| Analítica comercial | Pendiente | — |
| Integraciones y activación | Pendiente | — |

## Bloqueos externos (no son defectos de código)

- Publicación real IG/FB/LinkedIn, WhatsApp Cloud API: requieren cuentas, app de Meta y permisos.
- Sales Agent de la empresa demo «Academia Aurora»: `BUDGET_NOT_CONFIGURED` (falta presupuesto de IA).
- CIIA2 usa Groq real: no ejecutar conversaciones de prueba allí sin autorización.

## Límites conocidos

- Reel con voz: 3–7 min de cálculo en este equipo; la petición es síncrona (pendiente: tarea en segundo plano).
- Los reels aún no usan fotografías distintas por escena si la campaña no tiene fotos aprobadas.
- Tendencias: la confianza cuenta sitios distintos; no mide interés del cliente.

## Siguiente incremento

1. Pasarela WhatsApp Cloud API: webhook con firma `X-Hub-Signature-256`, deduplicación, modo borrador, simulador contractual.
2. Pantalla «Integraciones y activación» con estado real de cada conector.
3. Analítica comercial (embudo, conversión, seguimientos, campañas) con datos observados vs simulados.
4. Biblioteca de música con licencia; reels en segundo plano.

## Cómo reanudar

- Código en `marketpilot-p0` (worktree de `main`); cada incremento es una rama + PR con CI.
- Despliegue local sin reconstruir: capas finas sobre `marketpilot-api`/`marketpilot-migrate` (ver PRs recientes).
- Respaldo de la base antes de cada migración en `../backups/`.
