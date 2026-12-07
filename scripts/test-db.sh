#!/bin/sh
# Arranca o detiene la instancia PostgreSQL de pruebas (separada de la operativa).
set -eu
cd "$(dirname "$0")/.."
case "${1:-up}" in
  up) docker compose -f docker-compose.test.yml up -d --wait testdb ;;
  down) docker compose -f docker-compose.test.yml down ;;
  *) echo "uso: $0 up|down" >&2; exit 2 ;;
esac
