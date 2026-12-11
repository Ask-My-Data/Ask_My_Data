#!/bin/sh
set -eu

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
    -v searcher="$POSTGRES_SEARCHER_USER" -v indexer="$POSTGRES_INDEXER_USER" \
    -v database="$POSTGRES_DB" <<'SQL'
\getenv password POSTGRES_SEARCHER_PASSWORD
CREATE ROLE :"searcher" LOGIN PASSWORD :'password'
    NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS
    CONNECTION LIMIT 20;
ALTER ROLE :"searcher" SET default_transaction_read_only = on;
ALTER ROLE :"searcher" SET temp_file_limit = '1GB';
ALTER ROLE :"searcher" SET statement_timeout = '5s';
GRANT CONNECT ON DATABASE :"database" TO :"searcher";
GRANT USAGE ON SCHEMA rag TO :"searcher";
ALTER DEFAULT PRIVILEGES FOR ROLE :"indexer" IN SCHEMA rag GRANT SELECT ON TABLES TO :"searcher";
SQL
