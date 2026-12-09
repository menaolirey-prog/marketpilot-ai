#!/bin/sh
# Ejecuta pytest contra la instancia de PRUEBAS (scripts/test-db.sh up), nunca contra la operativa.
# Credenciales efímeras de prueba (las mismas que CI); no se leen del .env operativo.
set -eu
cd "$(dirname "$0")/.."
export PYTHONPATH=src
export MARKETPILOT_TEST_ADMIN_DATABASE_URL="postgresql+psycopg://ci:ci-only-ephemeral@127.0.0.1:54330/marketpilot_test" # pragma: allowlist secret
export MP_APP_PASSWORD=ci-app-ephemeral-0123456789 # pragma: allowlist secret
export MP_MIGRATOR_PASSWORD=ci-migrator-ephemeral-0123456789 # pragma: allowlist secret
export MP_AUTH_PASSWORD=ci-auth-ephemeral-0123456789 # pragma: allowlist secret
export MP_PROVISIONER_PASSWORD=ci-provisioner-ephemeral-0123456789 # pragma: allowlist secret
unset GROQ_API_KEY GEMINI_API_KEY MARKETPILOT_RUN_EXTERNAL_LLM_TESTS CLOUDFLARE_API_TOKEN CLOUDFLARE_ACCOUNT_ID
PY="${PYTHON:-python}"
exec "$PY" -m pytest "$@"
