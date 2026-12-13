#!/bin/sh
set -eu

# Apply schema changes before accepting traffic. This is safe to repeat because
# Alembic records applied revisions in the database.
alembic upgrade head

# Keep one worker: repository and inference locks are process-local today.
APP_PORT="${PORT:-${BACKEND_PORT:-8000}}"
export BACKEND_PORT="$APP_PORT"
exec uvicorn app.main:app \
  --host "${BACKEND_HOST:-0.0.0.0}" \
  --port "$APP_PORT" \
  --workers 1
