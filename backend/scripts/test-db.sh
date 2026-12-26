#!/bin/sh
# Starts a throwaway PostgreSQL 16 with the same roles as production and a throwaway Redis, runs
# the database and queue tests, then removes both containers. Usage: sh scripts/test-db.sh
set -eu
# Use the project's own environment when it exists, whether or not it is activated.
PY=python
for p in .venv/Scripts/python.exe .venv/bin/python; do [ -x "$p" ] && PY=$p; done
NAME=capcheck-testdb
PW=$("$PY" -c "import secrets;print(secrets.token_hex(16))")
# On Windows (Git Bash) Docker needs a C:/ path and no MSYS path rewriting.
INIT="$(cd "$(dirname "$0")/../.." && (pwd -W 2>/dev/null || pwd))/db/init"
export MSYS_NO_PATHCONV=1
docker rm -f "$NAME" >/dev/null 2>&1 || true
docker run -d --name "$NAME" -p 55432:5432 \
  -e POSTGRES_DB=capcheck -e POSTGRES_USER=capcheck_owner -e POSTGRES_PASSWORD="$PW" \
  -e CAPCHECK_APP_PASSWORD="$PW" \
  -v "$INIT:/docker-entrypoint-initdb.d:ro" \
  postgres:16-alpine >/dev/null
docker rm -f "$NAME-redis" >/dev/null 2>&1 || true
docker run -d --name "$NAME-redis" -p 56379:6379 redis:7-alpine >/dev/null
trap 'docker rm -f "$NAME" "$NAME-redis" >/dev/null' EXIT
for _ in $(seq 1 60); do
  if docker logs "$NAME" 2>&1 | grep -q "PostgreSQL init process complete"; then break; fi; sleep 1
done
until docker exec "$NAME" pg_isready -U capcheck_owner -d capcheck >/dev/null 2>&1; do sleep 1; done
export CAPCHECK_TEST_DATABASE_URL="postgresql+psycopg://capcheck_owner:$PW@localhost:55432/capcheck"
export CAPCHECK_TEST_APP_DATABASE_URL="postgresql+psycopg://capcheck_app:$PW@localhost:55432/capcheck"
export CAPCHECK_TEST_REDIS_URL="redis://localhost:56379/0"
"$PY" -m pytest tests/test_db.py tests/test_repo.py tests/test_queue.py "$@"
