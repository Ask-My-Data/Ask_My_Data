#!/bin/sh
set -eu

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
    -v reader="$POSTGRES_READER_USER" -v database="$POSTGRES_DB" <<'SQL'
\getenv password POSTGRES_READER_PASSWORD
CREATE ROLE :"reader" LOGIN PASSWORD :'password'
    NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS
    CONNECTION LIMIT 20;
ALTER ROLE :"reader" SET default_transaction_read_only = on;
ALTER ROLE :"reader" SET temp_file_limit = '1GB';

REVOKE CONNECT, TEMPORARY ON DATABASE :"database", postgres, template1 FROM PUBLIC;
GRANT CONNECT ON DATABASE :"database" TO :"reader";

SELECT format('REVOKE EXECUTE ON FUNCTION %s FROM PUBLIC', oid::regprocedure)
FROM pg_proc
WHERE pronamespace = 'pg_catalog'::regnamespace
  AND (proname LIKE 'lo\_%' OR proname IN ('loread', 'lowrite'))
\gexec
SQL

for schema in /data/*/schema.sql; do
    dataset=$(basename "$(dirname "$schema")")
    echo "Granting read access on $dataset to $POSTGRES_READER_USER"
    psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
        -v reader="$POSTGRES_READER_USER" -v dataset="$dataset" <<'SQL'
GRANT USAGE ON SCHEMA :"dataset" TO :"reader";
GRANT SELECT ON ALL TABLES IN SCHEMA :"dataset" TO :"reader";
SQL
done
