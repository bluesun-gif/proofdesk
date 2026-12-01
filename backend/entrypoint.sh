#!/usr/bin/env sh
set -e

if [ "${PROOFDESK_RUN_MIGRATIONS:-true}" = "true" ] && [ "$1" = "uvicorn" ]; then
  echo "[proofdesk] Running Alembic migrations..."
  alembic upgrade head
fi

exec "$@"
