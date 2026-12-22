#!/bin/sh
set -u

DENIED='permission denied|must be owner'
READ_ONLY='read-only transaction'

status=0

as_account() {
    docker compose exec -T --env DATABASE="${DATABASE:-}" --env ACCOUNT="${ACCOUNT:-READER}" postgres sh -c \
        'PGPASSWORD=$(printenv "POSTGRES_${ACCOUNT}_PASSWORD") psql --host postgres --username "$(printenv "POSTGRES_${ACCOUNT}_USER")" --dbname "${DATABASE:-$POSTGRES_DB}" -v ON_ERROR_STOP=1 -tA'
}

pass() {
    echo "ok   $1"
}

fail() {
    echo "FAIL $1: $2"
    status=1
}

allowed() {
    if output=$(printf '%s\n' "$2" | as_account 2>&1); then
        pass "$1"
    else
        fail "$1" "$output"
    fi
}

refused() {
    if output=$(printf '%s\n' "$3" | as_account 2>&1); then
        fail "$2" "allowed"
    elif printf '%s' "$output" | grep -qE "$1"; then
        pass "$2: refused"
    else
        fail "$2" "refused for another reason: $output"
    fi
}

read_write() {
    printf 'BEGIN READ WRITE;\n%s;\nROLLBACK;\n' "$1"
}

refused_datasets() {
    for csv in data/*/*.csv; do
        dataset=$(basename "$(dirname "$csv")")
        table=$(basename "$csv" .csv)
        refused "$DENIED" "${1}read $dataset.$table" "SELECT 1 FROM \"$dataset\".\"$table\" LIMIT 1"
    done
}

refused_other_databases() {
    for database in postgres template1; do
        DATABASE=$database refused "$DENIED" "${1}connect to the $database database" "SELECT 1"
    done
    unset DATABASE
}

limited() {
    refused "$DENIED" "${1}lift the temporary file limit" "SET temp_file_limit = -1"
    allowed "${1}temporary files are limited" \
        "SELECT 1 / (current_setting('temp_file_limit') <> '-1')::int"
    allowed "${1}connections are limited" \
        "SELECT 1 / (rolconnlimit > 0)::int FROM pg_roles WHERE rolname = current_user"
}

for csv in data/*/*.csv; do
    dataset=$(basename "$(dirname "$csv")")
    table=$(basename "$csv" .csv)
    allowed "read $dataset.$table" "SELECT 1 FROM \"$dataset\".\"$table\" LIMIT 1"
done

refused "$READ_ONLY" "insert in the default transaction" \
    "INSERT INTO hr.departments SELECT * FROM hr.departments LIMIT 0"

refused "$DENIED" "insert" "$(read_write 'INSERT INTO hr.departments SELECT * FROM hr.departments LIMIT 0')"
refused "$DENIED" "update" "$(read_write 'UPDATE hr.departments SET name = name WHERE false')"
refused "$DENIED" "delete" "$(read_write 'DELETE FROM hr.departments WHERE false')"
refused "$DENIED" "truncate" "$(read_write 'TRUNCATE hr.departments')"
refused "$DENIED" "drop a table" "$(read_write 'DROP TABLE hr.departments')"
refused "$DENIED" "alter a table" "$(read_write 'ALTER TABLE hr.departments ADD COLUMN extra integer')"
refused "$DENIED" "create a table in a dataset" "$(read_write 'CREATE TABLE hr.extra (id integer)')"
refused "$DENIED" "create a table in public" "$(read_write 'CREATE TABLE public.extra (id integer)')"
refused "$DENIED" "create a temporary table" "$(read_write 'CREATE TEMPORARY TABLE extra (id integer)')"
refused "$DENIED" "create a schema" "$(read_write 'CREATE SCHEMA extra')"
refused "$DENIED" "create an extension" "$(read_write 'CREATE EXTENSION dblink')"
refused "$DENIED" "run a server command" "$(read_write "COPY (SELECT 1) TO PROGRAM 'id'")"
refused "$DENIED" "write a server file" "$(read_write "COPY (SELECT 1) TO '/tmp/extra'")"
refused "$DENIED" "read a server file" "SELECT pg_read_file('/etc/passwd')"
refused "$DENIED" "list a server folder" "SELECT pg_ls_dir('/')"
refused "$DENIED" "import a server file" "$(read_write "SELECT lo_import('/etc/passwd')")"
refused "$DENIED" "create a large object" "$(read_write "SELECT lo_from_bytea(0, 'x'::bytea)")"
refused "$DENIED" "become a file reader" "SET ROLE pg_read_server_files"
refused "$DENIED" "become a command runner" "SET ROLE pg_execute_server_program"
refused "$DENIED" "read the retrieval index" "SELECT 1 FROM rag.schema_items"
refused "$DENIED" "read the business index" "SELECT 1 FROM rag.business_chunks"
limited ""
refused_other_databases ""

export ACCOUNT=INDEXER
allowed "indexer: create a table in rag" "$(read_write 'CREATE TABLE rag.extra (id integer)')"
refused_datasets "indexer: "
refused "$DENIED" "indexer: create a table in public" "$(read_write 'CREATE TABLE public.extra (id integer)')"
refused "$DENIED" "indexer: create a temporary table" "$(read_write 'CREATE TEMPORARY TABLE extra (id integer)')"
refused "$DENIED" "indexer: create a schema" "$(read_write 'CREATE SCHEMA extra')"
refused "$DENIED" "indexer: create an extension" "$(read_write 'CREATE EXTENSION dblink')"
refused "$DENIED" "indexer: run a server command" "$(read_write "COPY (SELECT 1) TO PROGRAM 'id'")"
refused "$DENIED" "indexer: read a server file" "SELECT pg_read_file('/etc/passwd')"
refused "$DENIED" "indexer: create a large object" "$(read_write "SELECT lo_from_bytea(0, 'x'::bytea)")"
refused_other_databases "indexer: "
allowed "indexer: create a table for the searcher checks" \
    "DROP TABLE IF EXISTS rag.searcher_check; CREATE TABLE rag.searcher_check AS SELECT 1 AS id"

export ACCOUNT=SEARCHER
allowed "searcher: read the retrieval index" "SELECT id FROM rag.searcher_check"
refused "$READ_ONLY" "searcher: write in the default transaction" "INSERT INTO rag.searcher_check VALUES (2)"
refused "$DENIED" "searcher: write to the retrieval index" "$(read_write 'INSERT INTO rag.searcher_check VALUES (2)')"
refused "$DENIED" "searcher: delete from the retrieval index" "$(read_write 'DELETE FROM rag.searcher_check')"
refused "$DENIED" "searcher: create a table in rag" "$(read_write 'CREATE TABLE rag.extra (id integer)')"
refused_datasets "searcher: "
refused "$DENIED" "searcher: create a temporary table" "$(read_write 'CREATE TEMPORARY TABLE extra (id integer)')"
refused "$DENIED" "searcher: read a server file" "SELECT pg_read_file('/etc/passwd')"
refused_other_databases "searcher: "
limited "searcher: "
allowed "searcher: queries are time-limited" \
    "SELECT 1 / (current_setting('statement_timeout') <> '0')::int"

export ACCOUNT=INDEXER
allowed "indexer: drop the table of the searcher checks" "DROP TABLE rag.searcher_check"
unset ACCOUNT

if docker compose exec -T postgres sh -c '
    for a in POSTGRES_PASSWORD POSTGRES_READER_PASSWORD POSTGRES_INDEXER_PASSWORD POSTGRES_SEARCHER_PASSWORD; do
        for b in POSTGRES_PASSWORD POSTGRES_READER_PASSWORD POSTGRES_INDEXER_PASSWORD POSTGRES_SEARCHER_PASSWORD; do
            [ "$a" = "$b" ] && continue
            case "$(printenv "$a")" in *"$(printenv "$b")"*) exit 0 ;; esac
        done
    done
    exit 1'; then
    fail "passwords" "one account password contains another"
else
    pass "passwords: all different"
fi

if ! backend_env=$(docker compose run --rm --no-deps --entrypoint env backend) || [ -z "$backend_env" ]; then
    fail "backend environment" "cannot be read"
else
    for account in POSTGRES POSTGRES_INDEXER; do
        password=$(docker compose exec -T postgres printenv "${account}_PASSWORD")
        if printf '%s' "$backend_env" | grep -qF "$password"; then
            fail "backend environment" "contains the $account password"
        else
            pass "backend environment: no $account password"
        fi
    done
fi

exit $status
