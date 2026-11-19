# ADR-0002 — Roles de PostgreSQL, RLS y pruebas T-ISO-5/6/7

**Estado:** DISEÑO PARA E2 (nada de esto está implementado ni aplicado). Referencia: `ARQUITECTURA_MARKETPILOT.md` §5 y §13.1.

## Hallazgo sobre E1 (riesgo que E2 debe corregir)
Hoy la aplicación se conecta con el usuario de `POSTGRES_USER`, que el contenedor crea como **superusuario**. Un superusuario **ignora RLS**. En cuanto E2 active RLS, la API **no** debe usar ese usuario. Además `migrate` y `api` comparten credenciales.

## Roles

| Rol | Login | Atributos | Función |
|---|:-:|---|---|
| `mp_owner` | no | `NOLOGIN`, dueño de esquema y tablas | Evita que quien consulta sea dueño (los dueños saltan RLS salvo `FORCE`) |
| `mp_migrator` | sí | `NOSUPERUSER NOBYPASSRLS`, miembro de `mp_owner` | Ejecuta Alembic (DDL). Credencial solo del paso de migración |
| `mp_app` | sí | `NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS NOINHERIT` | Rol de la API: solo DML necesario |
| `mp_admin_ro` (opcional, post-MVP) | sí | solo lectura, con auditoría | Soporte; sin acceso a tablas de secretos |

Bosquejo (ilustrativo, se escribirá como migración/bootstrap en E2):
```sql
CREATE ROLE mp_owner NOLOGIN;
CREATE ROLE mp_migrator LOGIN NOSUPERUSER NOBYPASSRLS IN ROLE mp_owner PASSWORD :'...';
CREATE ROLE mp_app      LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS PASSWORD :'...';
REVOKE ALL ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO mp_app;
ALTER DEFAULT PRIVILEGES FOR ROLE mp_owner IN SCHEMA public
  GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO mp_app;        -- no TRUNCATE/DDL
REVOKE UPDATE, DELETE ON audit_log, campaign_events, kb_events FROM mp_app;  -- append-only

-- por tabla de tenant
ALTER TABLE x OWNER TO mp_owner;
ALTER TABLE x ENABLE ROW LEVEL SECURITY;
ALTER TABLE x FORCE  ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON x
  USING (tenant_id = app_current_tenant()) WITH CHECK (tenant_id = app_current_tenant());
```
`app_current_tenant()` = `NULLIF(current_setting('app.tenant_id', true), '')::uuid` → devuelve NULL si no está definido ⇒ 0 filas (falla cerrada). Se fija por solicitud con `SELECT set_config('app.tenant_id', :t, true)` dentro de la transacción (equivale a `SET LOCAL`, aceptando parámetros enlazados).

Decisiones:
- **Dos credenciales** (migrator y app) en secretos distintos; la API nunca recibe la del migrator.
- Si una tabla debe leerse sin tenant (p. ej. resolución de membresías al autenticar), se hace con funciones `SECURITY DEFINER` mínimas y revisadas, nunca otorgando `BYPASSRLS`.
- La conexión directa de desarrolladores a producción queda fuera del MVP.

## T-ISO-5 — inventario de RLS (prueba de catálogo, en CI)
Falla si alguna tabla con columna `tenant_id` no cumple todo:
```sql
SELECT c.relname,
       c.relrowsecurity AS rls, c.relforcerowsecurity AS forced,
       EXISTS (SELECT 1 FROM pg_policy p WHERE p.polrelid = c.oid) AS has_policy
FROM pg_class c
JOIN pg_namespace n ON n.oid = c.relnamespace AND n.nspname = 'public'
JOIN pg_attribute a ON a.attrelid = c.oid AND a.attname = 'tenant_id' AND NOT a.attisdropped
WHERE c.relkind = 'r';
```
Pasa si todas las filas tienen `rls AND forced AND has_policy`. Prueba complementaria: una lista **explícita** de tablas globales permitidas sin `tenant_id` (`users`, `prompt_templates`, `price_book`, `alembic_version`); cualquier tabla nueva fuera de esa lista **y** sin `tenant_id` también falla (evita olvidos).
**Mutación de control:** en una BD temporal se crea una tabla con `tenant_id` sin RLS y se comprueba que la prueba **falla**.

## T-ISO-6 — atributos del rol de la aplicación
Conectado como `mp_app`: `rolsuper = false`, `rolbypassrls = false`, y ninguna tabla de tenant tiene `relowner = mp_app`. Intento de `CREATE TABLE`, `TRUNCATE` y `ALTER` debe fallar.

## T-ISO-7 — concurrencia sobre un pool compartido
Objetivo: detectar fugas por contexto de tenant que sobrevive entre conexiones del pool (`SET` sin `LOCAL`, transacciones sin cerrar, errores que dejan la sesión sucia).
Diseño:
1. Pool de **tamaño pequeño** (p. ej. 2–4) para forzar reutilización de conexiones; 2 tenants (A, B) con filas con marcas distinguibles.
2. 50+ solicitudes concurrentes (hilos/`httpx` contra la app) **alternando A y B**, cada una lee y escribe, y verifica que **todo** lo devuelto pertenece a su tenant.
3. Incluir solicitudes que **fallan a mitad de transacción** (excepción forzada) y solicitudes **sin tenant** (deben ver 0 filas).
4. Tras cada ráfaga, abrir una conexión nueva del pool sin establecer tenant: debe ver 0 filas.
**Mutación de control (obligatoria):** una variante de prueba con `SET` (no `LOCAL`) debe **provocar al menos una fuga detectada**; si no la detecta, la prueba no sirve y se corrige.
Criterio: 0 respuestas con datos del otro tenant en N ≥ 50 solicitudes y la mutación de control detectada.

## Infraestructura de pruebas en E2
- El bootstrap de roles se aplica en la BD de pruebas por una migración o script de init **separado del esquema** (la contraseña viene del entorno).
- `docker/postgres/init` pasa de crear solo `marketpilot_test` a crear también los roles (sin contraseñas fijas en el repo).
- Compose/CI ejecutan `migrate` con `mp_migrator` y `api` con `mp_app`.
