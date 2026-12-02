#!/bin/sh
set -eu

status=0
for csv in data/*/*.csv; do
    dataset=$(basename "$(dirname "$csv")")
    table=$(basename "$csv" .csv)
    expected=$(python3 -c 'import csv, sys; print(sum(1 for _ in csv.reader(open(sys.argv[1]))) - 1)' "$csv")
    actual=$(echo 'SELECT count(*) FROM :"dataset".:"table"' | docker compose exec -T \
        --env DATASET="$dataset" --env TABLE="$table" postgres sh -c \
        'psql -tA --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" -v dataset="$DATASET" -v table="$TABLE"')
    if [ "$expected" = "$actual" ]; then
        echo "ok   $dataset.$table: $actual rows"
    else
        echo "FAIL $dataset.$table: expected $expected rows, got $actual"
        status=1
    fi
done
exit $status
