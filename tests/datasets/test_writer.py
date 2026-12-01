import math
from pathlib import Path

from askmydata.datasets.model import Column, Dataset, ForeignKey, Table
from askmydata.datasets.writer import format_value, write_dataset

DATASET = Dataset(
    name="shop",
    tables=(
        Table(
            name="customers",
            columns=(Column("customer_id", "INTEGER"), Column("city", "TEXT", nullable=True)),
            primary_key=("customer_id",),
            rows=[(1, "Paris, France"), (2, None)],
        ),
        Table(
            name="orders",
            columns=(Column("order_id", "INTEGER"), Column("customer_id", "INTEGER")),
            primary_key=("order_id",),
            rows=[(10, 1)],
            foreign_keys=(ForeignKey("customer_id", "customers", "customer_id"),),
        ),
    ),
)


def test_formats_values_for_postgres_and_duckdb() -> None:
    assert [format_value(value) for value in (None, math.nan, 12.5, 3, "a")] == [
        "",
        "NaN",
        "12.5",
        "3",
        "a",
    ]


def test_writes_csv_with_header_quoting_and_empty_nulls(tmp_path: Path) -> None:
    write_dataset(DATASET, tmp_path)
    assert (tmp_path / "shop" / "customers.csv").read_text() == (
        'customer_id,city\n1,"Paris, France"\n2,\n'
    )


def test_writes_schema_with_keys_and_copy(tmp_path: Path) -> None:
    write_dataset(DATASET, tmp_path)
    assert (tmp_path / "shop" / "schema.sql").read_text() == (
        "CREATE SCHEMA shop;\n\n"
        "CREATE TABLE shop.customers (\n"
        "    customer_id INTEGER NOT NULL,\n"
        "    city TEXT,\n"
        "    PRIMARY KEY (customer_id)\n"
        ");\n\n"
        "CREATE TABLE shop.orders (\n"
        "    order_id INTEGER NOT NULL,\n"
        "    customer_id INTEGER NOT NULL,\n"
        "    PRIMARY KEY (order_id),\n"
        "    FOREIGN KEY (customer_id) REFERENCES shop.customers (customer_id)\n"
        ");\n\n"
        "COPY shop.customers FROM '/data/shop/customers.csv' WITH (FORMAT csv, HEADER true);\n\n"
        "COPY shop.orders FROM '/data/shop/orders.csv' WITH (FORMAT csv, HEADER true);\n"
    )
