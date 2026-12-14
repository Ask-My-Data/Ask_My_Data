import asyncio
import tempfile
from collections.abc import Mapping
from pathlib import Path

import pytest

from askmydata.connectors import ConnectorError, CsvConnector, Schema, Table

DATA = Path("data")
CUSTOMERS = "id,name\n1,Ada\n2,Alan\n"
ORDERS = "id,customer_id,note\n10,1,\n11,2,late\n12,,\n"
SCHEMA = """
CREATE SCHEMA shop;
CREATE TABLE shop.customers (id INTEGER NOT NULL, name TEXT, PRIMARY KEY (id));
CREATE TABLE shop.orders (
    id INTEGER PRIMARY KEY,
    customer_id INTEGER REFERENCES shop.customers (id),
    note TEXT NULL
);
COPY shop.orders FROM '/data/shop/orders.csv' WITH (FORMAT csv, HEADER true);
"""


@pytest.fixture(autouse=True)
def workdirs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    directory = tmp_path / "tmp"
    directory.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(directory))
    return directory


def schema_of(root: Path) -> dict[str, Table]:
    async def scenario() -> Schema:
        connector = await CsvConnector.open(root)
        try:
            return await connector.schema()
        finally:
            await connector.aclose()

    return {table.name: table for table in asyncio.run(scenario()).tables}


def shop(tmp_path: Path, schema: str | None = SCHEMA, **files: str) -> Path:
    root = tmp_path / "data"
    contents: Mapping[str, str] = {
        "shop/customers.csv": CUSTOMERS,
        "shop/orders.csv": ORDERS,
        **({"shop/schema.sql": schema} if schema is not None else {}),
        **files,
    }
    for name, content in contents.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(content)
    return root


def keys(table: Table) -> tuple[tuple[str, ...], list[tuple[str, str, str]], list[str]]:
    return (
        table.primary_key,
        [(k.column, k.references_table, k.references_column) for k in table.foreign_keys],
        [column.name for column in table.columns if not column.nullable],
    )


def test_keys_and_required_columns_come_from_the_schema_file(tmp_path: Path) -> None:
    tables = schema_of(shop(tmp_path))

    assert keys(tables["shop.customers"]) == (("id",), [], ["id"])
    assert keys(tables["shop.orders"]) == (
        ("id",),
        [("customer_id", "shop.customers", "id")],
        ["id"],
    )


def test_without_a_schema_file_there_are_no_keys(tmp_path: Path) -> None:
    tables = schema_of(shop(tmp_path, schema=None))

    assert all(keys(table) == ((), [], []) for table in tables.values())


def test_the_multi_table_dataset_has_the_keys_of_its_schema_files() -> None:
    tables = schema_of(DATA)

    assert keys(tables["ecommerce.order_items"])[:2] == (
        ("order_item_id",),
        [
            ("order_id", "ecommerce.orders", "order_id"),
            ("product_id", "ecommerce.products", "product_id"),
        ],
    )
    assert tables["energy.readings"].primary_key == ("reading_date", "site_code")
    assert keys(tables["hr.employees"])[1] == [
        ("department_id", "hr.departments", "department_id"),
        ("manager_id", "hr.employees", "employee_id"),
    ]
    assert [c.name for c in tables["ecommerce.customers"].columns if c.nullable] == ["city"]


def test_names_follow_postgresql_case_rules(tmp_path: Path) -> None:
    schema = 'CREATE TABLE Shop.Customers (ID INTEGER, "Name" TEXT NOT NULL, PRIMARY KEY (Id));'
    root = shop(tmp_path, schema=schema, **{"shop/customers.csv": "id,Name\n1,Ada\n"})

    assert keys(schema_of(root)["shop.customers"]) == (("id",), [], ["id", "Name"])


def test_a_foreign_key_can_reference_another_schema(tmp_path: Path) -> None:
    schema = (
        "CREATE TABLE shop.orders (id INTEGER, customer_id INTEGER,"
        " CONSTRAINT buyer FOREIGN KEY (customer_id) REFERENCES crm.people (id));"
    )
    root = shop(tmp_path, schema=schema, **{"crm/people.csv": "id\n1\n2\n"})

    assert keys(schema_of(root)["shop.orders"])[1] == [("customer_id", "crm.people", "id")]


@pytest.mark.parametrize(
    ("schema", "problem"),
    [
        ("CREATE TABLE shop.missing (id INTEGER);", "declares shop.missing, which has no CSV"),
        ("CREATE TABLE other.customers (id INTEGER);", "outside the shop schema"),
        ("CREATE TABLE db.shop.customers (id INTEGER);", "outside the CSV source"),
        ("CREATE TABLE shop.customers (nope INTEGER);", "shop.customers.nope, which is not in"),
        ("CREATE TABLE shop.customers (id INTEGER, PRIMARY KEY (nope));", "is not in the CSV"),
        (
            "CREATE TABLE shop.customers (id INTEGER PRIMARY KEY, PRIMARY KEY (id));",
            "two primary keys",
        ),
        (
            "CREATE TABLE shop.customers (id INTEGER); CREATE TABLE shop.customers (id INTEGER);",
            "declares shop.customers twice",
        ),
        (
            "CREATE TABLE shop.orders (customer_id INTEGER REFERENCES shop.customers);",
            "must name the column it references",
        ),
        (
            "CREATE TABLE shop.orders (customer_id INTEGER REFERENCES shop.people (id));",
            "references shop.people, with no CSV file",
        ),
        (
            "CREATE TABLE shop.orders (customer_id INTEGER REFERENCES shop.customers (nope));",
            "shop.customers has no column nope",
        ),
        (
            "CREATE TABLE shop.orders (id INTEGER, customer_id INTEGER,"
            " FOREIGN KEY (id, customer_id) REFERENCES shop.customers (id, name));",
            "must link one column to one column",
        ),
        (
            "CREATE TABLE shop.orders (customer_id INTEGER REFERENCES shop.customers (id, name));",
            "must link one column to one column",
        ),
        ("CREATE TABLE shop.customers (", "shop/schema.sql is not valid SQL"),
        (
            "CREATE TABLE shop.customers (id INTEGER CHECK ("
            + "(" * 1000
            + "1"
            + ")" * 1000
            + "));",
            "shop/schema.sql is not valid SQL",
        ),
        ("-- " + "x" * 1_000_000, "shop/schema.sql is larger than 1000000 bytes"),
    ],
)
def test_a_wrong_schema_file_is_refused(tmp_path: Path, schema: str, problem: str) -> None:
    with pytest.raises(ConnectorError, match=problem) as error:
        schema_of(shop(tmp_path, schema=schema))

    assert str(error.value).startswith("shop/schema.sql ")


@pytest.mark.parametrize(
    ("files", "problem"),
    [
        ({"shop/customers.csv": "id,name\n1,Ada\n,Alan\n"}, "shop.customers.id is declared NOT"),
        (
            {"shop/customers.csv": "id,name\n1,Ada\n1,Alan\n"},
            "the primary key of shop.customers has duplicate values",
        ),
        (
            {"shop/orders.csv": "id,customer_id,note\n10,3,\n"},
            "shop.orders.customer_id has values missing from shop.customers.id",
        ),
        (
            {"shop/orders.csv": "id,customer_id,note\n10,secret,\n"},
            "shop.orders.customer_id cannot be compared with shop.customers.id: their types differ",
        ),
    ],
)
def test_data_that_breaks_the_schema_file_is_refused(
    tmp_path: Path, workdirs: Path, files: dict[str, str], problem: str
) -> None:
    with pytest.raises(ConnectorError, match=f"does not match the schema file: {problem}") as error:
        schema_of(shop(tmp_path, **files))

    assert "secret" not in str(error.value)
    assert list(workdirs.iterdir()) == []


def test_a_schema_file_that_is_a_link_is_refused(tmp_path: Path) -> None:
    root = shop(tmp_path, schema=None)
    (tmp_path / "elsewhere.sql").write_text(SCHEMA)
    (root / "shop" / "schema.sql").symlink_to(tmp_path / "elsewhere.sql")

    with pytest.raises(ConnectorError, match="Not a regular file: shop/schema.sql"):
        schema_of(root)


def test_the_schema_file_is_never_run(tmp_path: Path) -> None:
    schema = SCHEMA + "CREATE TABLE shop.extra AS SELECT 1; DROP TABLE shop.customers;"

    tables = schema_of(shop(tmp_path, schema=schema))

    assert sorted(tables) == ["shop.customers", "shop.orders"]
