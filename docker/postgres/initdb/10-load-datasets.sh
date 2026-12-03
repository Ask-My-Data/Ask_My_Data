#!/bin/sh
set -eu

for schema in /data/*/schema.sql; do
    echo "Loading $schema"
    psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" --file "$schema"
done
