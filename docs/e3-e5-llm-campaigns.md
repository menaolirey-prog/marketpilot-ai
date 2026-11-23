# Registro LLM (plan E3) y campañas (plan E5) — decisiones nuevas

Sin agentes ni proveedores reales: todo el flujo usa el proveedor **simulado** (`mock`). Evidencia visual: `docs/evidence/campaigns/`.

## Ajustes respecto al plan aprobado (documentados antes de implementarlos)
1. `GENERATION_FAILED` figura en ARQUITECTURA §7.2 solo desde `GENERANDO_ESTRATEGIA`, pero §7.3 pide que el reaper falle también `GENERANDO_CONTENIDO` y `VALIDANDO_AFIRMACIONES`. Se añadieron esas dos reglas (30 reglas en total).
2. `VALIDATION_PASSED/BLOCKED` requieren el verificador determinista de E7, que no existe. El orquestador usa un validador **que falla cerrado** (`FailClosedValidator`): todo contenido queda en `CONTENIDO_BLOQUEADO` hasta E7. Las pruebas inyectan un validador que pasa para ejercitar `CONTENIDO_EN_REVISION`/`APPROVE_CONTENT`.
3. "Aprobar el artefacto de la versión vista": aún no hay artefactos; el comando exige `expected_version` (la versión de la campaña que se revisó).
4. Mientras no haya un worker con rol propio, el reaper (`CampaignService.reap_stuck`) se ejecuta por tenant; un planificador multiempresa necesitará un rol de trabajo dedicado (pendiente para E6).
5. Se gatea con "requiere revalidación" tanto `APPROVE_CONTENT` (plan T-KB-5) como `APPROVE_STRATEGY` (más estricto).

## E3 — registro e infraestructura LLM (migración 0007)
- **Tablas:** `price_book` (global, inmutable, tarifas por 1.000 tokens cargadas por el operador), `tenant_llm_settings` (solo admin/owner; guarda `secret_ref`, nunca la clave; el modelo debe existir en `price_book`), `usage_budgets` (límites los cambia admin/owner; contadores solo el contexto de sistema), `llm_runs` (inmutable al terminar; sin DELETE).
- **Contexto de sistema:** `Actor.system()` (rol `system`, sin persona) lo construye solo código del servidor; las políticas de la BD limitan lo que puede hacer. Un código con credencial `mp_app` comprometido podría suplantarlo (mismo nivel de confianza que `tenant_id`/actor).
- **Ejecución (`LlmService`):** (1) transacción: configuración del tenant, tarifa, idempotencia, fila `iniciado` y **reserva atómica** de cuota (un `UPDATE` condicional; bajo 24 solicitudes concurrentes y cupo para 7, exactamente 7 salieron a la red); (2) llamada fuera de transacción con timeout, reintentos solo para errores transitorios y cliente nuevo por llamada; (3) cierre: tokens, costo **estimado** (tokens x tarifa) y costo **real** (solo si el proveedor lo informa; si no, `NULL`), liberación de la reserva. Un proceso caído deja la fila `iniciado`; `reconcile_interrupted` la cierra y libera la reserva.
- **Presupuesto:** agotado **o no configurado** = rechazo previo a la red (`budget_rejected` registrado). `hard_stop=false` solo informa.
- **Privacidad/secretos:** no se guarda ni se registra el prompt ni la respuesta (solo SHA-256, tokens y costos); las excepciones del proveedor se reducen a un código constante (T-LLM-5/7 con canario). La API nunca devuelve el puntero del secreto (`has_secret`).
- **Sin estado global:** prueba estática (AST) sobre `llm/` y `campaigns/`; un control demuestra que detecta un global mutable.
- **API:** `GET|PUT /v1/llm/settings`, `GET /v1/llm/models`, `GET|PUT /v1/llm/budget`, `GET /v1/llm/runs|usage`, `POST /v1/llm/probe` (prompt fijo interno: no acepta texto del cliente).

## E5 — campañas (migración 0008)
- **Estados y reglas:** `marketpilot/campaigns/machine.py` es la única fuente en código; `campaign_transition_rules` la replica en la BD y una prueba exige igualdad (30 reglas).
- **El estado solo cambia con un evento válido:** el `INSERT` en `campaign_events` exige una regla (comando, desde, hacia), el rol/actor correspondientes (política) y la versión siguiente (trigger + unicidad `(campaña, row_version)`); el trigger de `campaigns` rechaza cambios de estado sin ese evento. Eventos de solo anexado. Probado: 121 combinaciones estado x comando por la API (99 no listadas → 409) y **3.812 triples** no listados contra la BD (todos denegados).
- **Doble control:** aprobar exige un aprobador distinto del autor del brief y de quien lo envió, para cualquier rol.
- **Idempotencia:** `Idempotency-Key` por campaña (misma clave y comando = repetición sin efecto; otra acción = 409); creación idempotente por clave. **Concurrencia:** bloqueo de fila + `expected_version`; dos aprobaciones o aprobar/cancelar simultáneos dejan exactamente un ganador.
- **KB asociada:** al entrar en estados generativos se guarda una instantánea (`campaign_kb_refs`) de las versiones autorizadas usadas. La vista `campaign_stale_refs` marca la campaña como **requiere revalidación** si una fuente fue revocada, venció (fin de vigencia o revisión), fue sustituida o dejó de estar disponible; bloquea aprobar hasta regenerar con KB vigente. Un lector ve la marca genérica (`unavailable`); quien ve toda la KB ve el motivo exacto.
- **T-INJ-1/2:** ni el texto del brief/feedback ni la salida del LLM (con marcadores de control) provocan transiciones; el feedback se guarda como dato.
- **API:** `GET|POST /v1/campaigns`, `GET|PATCH /v1/campaigns/{id}`, `POST /v1/campaigns/{id}/commands` (solo comandos de persona; los de sistema no están en el contrato).

## Riesgos / pendiente
- La generación es simulada: no hay contenido ni estrategia reales, solo el flujo, los registros y los costos.
- Sin worker multiempresa para el reaper; sin límite de tasa; `kb_refs` se limita a la última instantánea en la UI.
- Un superusuario puede desactivar triggers (control operativo).
- El costo real depende de que el proveedor lo informe; con proveedores reales habrá que reconciliar facturas.
