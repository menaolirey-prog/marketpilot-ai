# MarketPilot AI

Plataforma SaaS multiempresa de marketing. **Estado: E1 (esqueleto de plataforma).** Solo incluye API de salud, configuración, PostgreSQL, migraciones y herramientas de calidad. No hay autenticación, multiempresa, base de conocimiento ni agentes todavía (E2 en adelante).

Especificación: documentos de Fase 0 (`AUDITORIA_`, `ARQUITECTURA_`, `PLAN_IMPLEMENTACION_MARKETPILOT.md`) en el repositorio de referencia. Este repositorio no contiene código ni prompts de terceros.

## Requisitos (Windows PowerShell)
- Python 3.12, Docker Desktop, Git.
- [uv](https://docs.astral.sh/uv/) para entorno y lockfile (`pip install --user uv`, o su instalador oficial).

## Primera vez
```powershell
# 1. Variables de entorno
Copy-Item .env.example .env
# Genere una contraseña local aleatoria y sustitúyala (2 lugares + URL de pruebas) en .env:
$b = New-Object byte[] 24; [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($b)
-join ($b | ForEach-Object { $_.ToString('x2') })
# Reemplace REPLACE_ME por un valor DISTINTO generado así en: POSTGRES_PASSWORD, MP_APP_PASSWORD
# MP_MIGRATOR_PASSWORD, MP_AUTH_PASSWORD y MP_PROVISIONER_PASSWORD, y use cada contraseña en su URL (mp_app, mp_migrator, administrador).

# 2. Dependencias exactas (desde uv.lock)
uv sync --locked

# 3. Base de datos local (127.0.0.1:POSTGRES_HOST_PORT; use otro puerto si 5432 está ocupado)
docker compose up -d db
docker compose ps        # esperar estado "healthy"

# 4. Roles (idempotente; también sobre bases ya inicializadas) y migraciones
uv run python -m marketpilot.db.bootstrap   # usa MARKETPILOT_ADMIN_DATABASE_URL, MP_*_PASSWORD
uv run alembic upgrade head                 # usa MARKETPILOT_MIGRATION_DATABASE_URL (mp_migrator)
```

## Ejecutar con Docker Compose (db + api + web)
```powershell
docker compose up --build -d   # bootstrap (roles) -> migrate (mp_migrator) -> api (mp_app); api en :8000, web en :5173 (solo 127.0.0.1)
docker compose ps
docker compose down            # detiene; NO usar -v salvo que quiera borrar la base de datos local
```

## Ejecutar la API sin Docker
```powershell
uv run uvicorn marketpilot.main:app_factory --factory --reload
# GET http://127.0.0.1:8000/health   -> {"status":"ok",...}
# GET http://127.0.0.1:8000/ready    -> comprueba PostgreSQL
# http://127.0.0.1:8000/docs         -> solo con MARKETPILOT_ENV != production
```

## Frontend (React + TypeScript)
```powershell
cd frontend
npm ci            # requiere frontend/package-lock.json
npm run dev       # http://127.0.0.1:5173 (proxy /api -> API local)
npm run build
```

## Calidad
```powershell
uv run ruff check .
uv run ruff format --check .
uv run mypy
$files = git ls-files -co --exclude-standard
uv run detect-secrets-hook --baseline .secrets.baseline $files   # escáner de secretos
uv run pip-audit
uv run pytest            # integración (PostgreSQL real): requiere MARKETPILOT_TEST_ADMIN_DATABASE_URL, MP_APP_PASSWORD, MP_MIGRATOR_PASSWORD, MP_AUTH_PASSWORD y MP_PROVISIONER_PASSWORD; si no, se omiten
```
Las pruebas de integración revierten migraciones: solo corren contra una BD cuyo nombre termina en `_test` (la crea `docker/postgres/init`; en volúmenes anteriores, créela con `docker compose exec db createdb -U <POSTGRES_USER> marketpilot_test`).
La API se conecta como `mp_app` (sin superusuario ni BYPASSRLS) y `/ready` responde 503 si detecta un rol privilegiado. Diseño de roles: `docs/adr/0002-roles-postgres-rls.md`.

## Aprovisionar una empresa (CLI administrativa local)
Crea tenant + usuario inicial + membresía `owner` en una sola transacción (rol `mp_provisioner`, nunca la API). La URL va solo en el entorno de la sesión; la CLI no acepta credenciales por argumentos:
```powershell
$env:MARKETPILOT_PROVISIONER_DATABASE_URL = "postgresql+psycopg://mp_provisioner:<MP_PROVISIONER_PASSWORD>@127.0.0.1:55432/<db>"
uv run python -m marketpilot.db.provision --name "Empresa" --slug empresa --owner-issuer https://issuer.example --owner-subject <sub-verificado> --owner-email persona@example.com
Remove-Item Env:MARKETPILOT_PROVISIONER_DATABASE_URL
```
El par `(issuer, subject)` debe haberlo verificado el operador por un canal propio; ver `docs/e2/E2.2b-identidad-aprovisionamiento.md`.

## Autenticación (OIDC) y API v1
La API valida JWT (RS256/ES256) de una lista permitida de emisores; sin emisor configurado el login queda **deshabilitado** (no hay acceso alternativo). Configuración (variables de entorno, ver `.env.example`): `MARKETPILOT_OIDC_ISSUERS` (JSON) y `MARKETPILOT_AUTH_DATABASE_URL` (rol `mp_auth`). Endpoints: `GET /v1/auth/config`, `GET /v1/me`, `GET /v1/workspace`, `GET|POST /v1/members`, `PATCH|DELETE /v1/members/{user_id}` (las de empresa requieren `X-Tenant-Id`). Decisiones: `docs/e2/E2.3-autenticacion-acceso.md`. Para dar de alta usuarios sin empresa: `python -m marketpilot.db.provision --user-only ...`.

## Business Knowledge Base
Perfil empresarial, productos y servicios con evidencia, vigencia y aprobación por una persona distinta del autor (reglas en la base de datos). API `/v1/kb/*` y pantallas "Información empresarial", "Productos y servicios" y "Aprobaciones". Decisiones: `docs/e4-business-knowledge-base.md`. Demostración con datos ficticios: `python -m marketpilot.db.seed_demo --issuer https://<emisor>` (credencial administrativa en `MARKETPILOT_ADMIN_DATABASE_URL`).

## Registro LLM y campañas
Configuración de IA por empresa, presupuestos con cuota atómica, registro de ejecuciones (tokens, costo estimado y real) y campañas con máquina de estados tipada y aprobación humana. API `/v1/llm/*` y `/v1/campaigns/*`; pantallas "Campañas" y "Uso de IA". Decisiones: `docs/e3-e5-llm-campaigns.md`.

## Agentes de estrategia y contenido (E6/E7)
Strategy Agent y Content Agent sobre el orquestador propio, con verificador **determinista** de afirmaciones comerciales que bloquea lo que no respalda la base de conocimiento y vuelve a verificar al aprobar. Nada se publica automáticamente. Por defecto se usa el proveedor **simulado**; Groq y Gemini solo se usan si el operador define `MARKETPILOT_LLM_PROVIDERS` con `enabled` y `free_tier_confirmed` y existe `GROQ_API_KEY`/`GEMINI_API_KEY` en el entorno del servidor (ver `.env.example`; nunca en Git ni en el frontend). Evaluación: `python -m marketpilot.evaluation.run --providers mock`. Decisiones: `docs/e6-e7-agents.md`. <!-- pragma: allowlist secret -->

## Desarrollo vs. producción
- La configuración solo se lee de variables `MARKETPILOT_*`; no hay credenciales por defecto y se rechaza el marcador `REPLACE_ME`.
- `MARKETPILOT_ENV=production` desactiva `/docs` y `/openapi.json`.
- `docker-compose.yml` es solo para desarrollo (puerto enlazado a 127.0.0.1). No hay configuración de despliegue en E1.
- Los secretos de producción deben venir de un gestor de secretos (fuera del alcance de E1).

## Dependencias
Ver `pyproject.toml`; versiones exactas en `uv.lock` (commitear el lockfile).
