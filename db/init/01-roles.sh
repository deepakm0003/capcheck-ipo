#!/bin/sh
# Creates the least-privilege application role. The schema is owned by capcheck_owner
# (used only for migrations); the app connects as capcheck_app, which may INSERT and
# SELECT evidence and audit rows but never UPDATE, DELETE or TRUNCATE them.
set -eu

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" <<SQL
CREATE ROLE capcheck_app LOGIN PASSWORD '${CAPCHECK_APP_PASSWORD}';
GRANT CONNECT ON DATABASE ${POSTGRES_DB} TO capcheck_app;
GRANT USAGE ON SCHEMA public TO capcheck_app;
ALTER DEFAULT PRIVILEGES FOR ROLE ${POSTGRES_USER} IN SCHEMA public
    GRANT SELECT, INSERT ON TABLES TO capcheck_app;
ALTER DEFAULT PRIVILEGES FOR ROLE ${POSTGRES_USER} IN SCHEMA public
    GRANT USAGE, SELECT ON SEQUENCES TO capcheck_app;
SQL
