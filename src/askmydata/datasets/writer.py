import csv
import math
from pathlib import Path

from askmydata.datasets.model import Dataset, Table, Value

CONTAINER_DATA_DIR = "/data"


def write_dataset(dataset: Dataset, root: Path) -> None:
    folder = root / dataset.name
    folder.mkdir(parents=True, exist_ok=True)
    for table in dataset.tables:
        write_csv(table, folder / f"{table.name}.csv")
    (folder / "schema.sql").write_text(schema_sql(dataset), encoding="utf-8")


def write_csv(table: Table, path: Path) -> None:
    with path.open("w", encoding="utf-8", newline="") as file:
        writer = csv.writer(file, lineterminator="\n")
        writer.writerow(column.name for column in table.columns)
        for row in table.rows:
            writer.writerow(format_value(value) for value in row)


def format_value(value: Value) -> str:
    if value is None:
        return ""
    if isinstance(value, float):
        return "NaN" if math.isnan(value) else repr(value)
    return str(value)


def schema_sql(dataset: Dataset) -> str:
    statements = [f"CREATE SCHEMA {dataset.name};"]
    statements.extend(create_table(dataset.name, table) for table in dataset.tables)
    statements.extend(copy_table(dataset.name, table) for table in dataset.tables)
    return "\n\n".join(statements) + "\n"


def create_table(schema: str, table: Table) -> str:
    lines = [
        f"    {column.name} {column.sql_type}{'' if column.nullable else ' NOT NULL'}"
        for column in table.columns
    ]
    lines.append(f"    PRIMARY KEY ({', '.join(table.primary_key)})")
    lines.extend(
        f"    FOREIGN KEY ({key.column}) REFERENCES {schema}.{key.table} ({key.references})"
        for key in table.foreign_keys
    )
    body = ",\n".join(lines)
    return f"CREATE TABLE {schema}.{table.name} (\n{body}\n);"


def copy_table(schema: str, table: Table) -> str:
    path = f"{CONTAINER_DATA_DIR}/{schema}/{table.name}.csv"
    return f"COPY {schema}.{table.name} FROM '{path}' WITH (FORMAT csv, HEADER true);"
