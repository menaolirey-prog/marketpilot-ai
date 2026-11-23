# Business Knowledge Base (plan E4) — decisiones nuevas

Numeración: el plan aprobado llama **E4** a esta entrega (E3 es el registro LLM, pendiente); la rama se llama `feature/e3-business-knowledge-base` por instrucción. Reglas de ARQUITECTURA §8; aquí solo lo que se decidió al implementarlas. Evidencia visual: `docs/evidence/kb/`.

## Modelo (migración 0006)
`kb_entries` (identidad lógica: perfil, producto o servicio), `kb_entry_versions`, `kb_evidence`, `kb_events`, y la vista `kb_authorized` (`security_invoker`). El perfil empresarial es un registro `business_profile` con clave fija `profile`. Precio y moneda son columnas tipadas; el resto de campos del perfil/producto viven en `content` (jsonb) validado por la API.

## Reglas aplicadas en la base de datos (la API solo da mensajes claros)
- Estados almacenados DEMO/PENDIENTE/APROBADO. VENCIDO es derivado: fin de vigencia pasado, o revisión vencida en tipos críticos (con precio o fechas clave). Lo calculan `kb_authorized` y la API.
- **Borrador vs. en revisión:** ambos son PENDIENTE; `submitted_at` los distingue. Un borrador se edita en sitio; una versión enviada queda congelada (se decide o se rechaza → vuelve a borrador con nota).
- **Aprobar** exige: evidencia verificable (documento; URL con fecha de captura y SHA-256; o declaración firmada con responsable; una nota libre no cuenta), `valid_from`, y en críticos `valid_until` + `review_due_at`. El aprobador no puede ser autor, último editor ni quien envió (restricción CHECK + trigger; rige también para owner). `agent_suggested` no se aprueba.
- **Editar lo aprobado** nunca lo modifica: nace la versión N+1 PENDIENTE (sin copiar evidencia: precio o texto nuevo exigen evidencia nueva). Índice único parcial: una sola versión abierta por registro (serializa ediciones concurrentes → 409).
- **Sustitución:** al aprobar la versión N, las anteriores quedan `superseded_at` para siempre. Revocar la última no resucita versiones antiguas (p. ej. un precio viejo); la revocación exige nota y la versión vuelve a borrador.
- **Historial:** sin DELETE ni TRUNCATE; `kb_events` generado por trigger (0 cambios de estado sin evento) y de solo anexado; la evidencia solo se añade/quita en borradores y nunca se edita. La API además escribe `audit_log` (`kb.*`).
- **DEMO:** solo en tenants `is_demo`, y solo por semilla del operador (`python -m marketpilot.db.seed_demo --issuer …`, credencial administrativa, datos inventados); `mp_app` no puede crear DEMO ni APROBADO. Editar un DEMO crea una versión PENDIENTE y el DEMO sigue vigente hasta aprobarse.
- **Aprobar contra lo revisado:** aprobar/enviar/rechazar llevan la `rev` que se vio; si el contenido cambió → 409 `stale_revision`.

## Acceso (RLS + actor verificado, reutiliza 0005)
Lectores: solo APROBADO/DEMO (sin borradores, evidencias ni eventos). Editor/approver/admin/owner leen borradores. Escribe contenido: editor, approver, admin, owner (`kb_write`). Decide (aprobar/rechazar/revocar): approver y owner (`kb_approve`; admin no). Cada escritura exige tenant + actor verificados contra `memberships` por la base de datos.

## API (`/v1/kb`, siempre con `X-Tenant-Id`)
`GET|PUT /profile` · `GET|POST /entries` · `GET /entries/{id}` · `PUT /entries/{id}/draft` · `GET /entries/{id}/history` · `POST|DELETE …/versions/{v}/evidence` · `POST …/versions/{v}/submit|approve|reject|revoke` · `GET /approvals` · `GET /authorized` (APROBADO vigente y DEMO en tenants demo, filtrado en SQL, todos los roles).

## Riesgos / pendiente
- Vigencia por versión (no por afirmación individual); si se necesitan afirmaciones sueltas con su propia vigencia hará falta un modelo de `claims` (E7).
- `kb_events` puede falsificarse por código de la API comprometido (mismo nivel de confianza que el resto del actor); el trigger los genera siempre y la política exige actor verificado.
- Sin límite de tasa ni búsqueda/paginación en el catálogo; sin importación ni adjuntos (la evidencia es una referencia, no almacena archivos).
- Un superusuario puede desactivar triggers (control operativo, como en E2.2).
- Pendiente para agentes: T-KB-5 (artefactos dependientes "requieren revalidación" al revocar) llega con E5/E7, cuando existan artefactos.
