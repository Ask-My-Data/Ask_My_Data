import os
import shutil
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

import duckdb
import pytest

from askmydata.connectors import ConnectorLimits
from askmydata.connectors.base import DEFAULT_LIMITS
from askmydata.connectors.restricted_duckdb import connect_read_only, connect_writable

ORDERS_CSV = "order_id,amount\n1,10\n2,20\n"


@dataclass(frozen=True)
class Files:
    root: Path

    @property
    def data(self) -> Path:
        return self.root / "data"

    @property
    def orders(self) -> Path:
        return self.data / "orders.csv"

    @property
    def other(self) -> Path:
        return self.data / "other.csv"

    @property
    def secret(self) -> Path:
        return self.root / "secret.csv"

    @property
    def database(self) -> Path:
        return self.root / "sources.duckdb"


@pytest.fixture(scope="module")
def template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    files = Files(tmp_path_factory.mktemp("template"))
    files.data.mkdir()
    files.orders.write_text(ORDERS_CSV)
    files.other.write_text("x\n1\n")
    files.secret.write_text("password\nhunter2\n")
    with pytest.MonkeyPatch.context() as patch, duckdb.connect(str(files.database)) as setup:
        patch.chdir(files.root)
        setup.execute("CREATE VIEW orders AS SELECT * FROM read_csv('data/orders.csv')")
    return files.root


@pytest.fixture
def files(template: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Files:
    root = tmp_path / "root"
    shutil.copytree(template, root)
    monkeypatch.chdir(root)
    return Files(root)


@pytest.fixture
def connection(files: Files) -> Iterator[duckdb.DuckDBPyConnection]:
    connection = connect_read_only(files.database, [files.orders], DEFAULT_LIMITS)
    yield connection
    connection.close()


def refused(connection: duckdb.DuckDBPyConnection, sql: str) -> str:
    with pytest.raises(duckdb.Error) as error:
        connection.execute(sql).fetchall()
    return str(error.value)


def test_views_and_allowed_files_can_be_read(
    connection: duckdb.DuckDBPyConnection, files: Files
) -> None:
    assert connection.execute("SELECT sum(amount) FROM orders").fetchall() == [(30,)]
    assert connection.execute(
        "SELECT count(*) FROM read_csv(?)", [str(files.orders)]
    ).fetchall() == [(2,)]


def test_relative_paths_are_made_absolute(files: Files) -> None:
    with connect_read_only(files.database, [Path("data/orders.csv")], DEFAULT_LIMITS) as connection:
        assert connection.execute("SELECT count(*) FROM orders").fetchall() == [(2,)]


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM read_csv('{other}')",
        "SELECT * FROM read_csv('{secret}')",
        "SELECT * FROM read_csv('{data}/../secret.csv')",
        "SELECT * FROM read_text('/etc/passwd')",
        "SELECT * FROM read_blob('{secret}')",
        "SELECT * FROM glob('{data}/*')",
    ],
)
def test_other_files_cannot_be_read(
    connection: duckdb.DuckDBPyConnection, files: Files, sql: str
) -> None:
    query = sql.format(other=files.other, secret=files.secret, data=files.data)

    assert "Permission Error" in refused(connection, query)


@pytest.mark.parametrize(
    "sql",
    [
        "COPY (SELECT 1 AS order_id, 1 AS amount) TO '{orders}'",
        "COPY (SELECT 1) TO '{data}/new.csv'",
        "EXPORT DATABASE '{data}/export'",
    ],
)
def test_files_cannot_be_written(
    connection: duckdb.DuckDBPyConnection, files: Files, sql: str
) -> None:
    assert "Permission Error" in refused(
        connection, sql.format(orders=files.orders, data=files.data)
    )

    assert files.orders.read_text() == ORDERS_CSV
    assert sorted(path.name for path in files.data.iterdir()) == ["orders.csv", "other.csv"]


@pytest.mark.parametrize(
    "sql",
    [
        "COPY (SELECT 1) TO '{spill}/x.csv'",
        "EXPORT DATABASE '{spill}/export'",
    ],
)
def test_spill_directory_cannot_be_written(files: Files, sql: str) -> None:
    spill = files.root / "sources.duckdb.tmp"
    spill.mkdir()

    with connect_read_only(files.database, [files.orders], DEFAULT_LIMITS) as connection:
        assert "Permission Error" in refused(connection, sql.format(spill=spill))

    assert list(spill.iterdir()) == []


def test_symlinks_are_refused(files: Files) -> None:
    link = files.data / "link.csv"
    link.symlink_to(files.secret)

    with pytest.raises(ValueError, match="Not a regular file"):
        connect_read_only(files.database, [link], DEFAULT_LIMITS)


@pytest.mark.parametrize("name", ["missing.csv", ""])
def test_missing_files_and_directories_are_refused(files: Files, name: str) -> None:
    with pytest.raises(ValueError, match="Not a regular file"):
        connect_read_only(files.database, [files.data / name], DEFAULT_LIMITS)


@pytest.mark.parametrize(
    "sql",
    [
        "CREATE TABLE extra (id INTEGER)",
        "CREATE VIEW extra AS SELECT 1",
        "DROP VIEW orders",
    ],
)
def test_database_is_read_only(connection: duckdb.DuckDBPyConnection, sql: str) -> None:
    assert "read-only mode" in refused(connection, sql)


def test_other_databases_cannot_be_attached(
    connection: duckdb.DuckDBPyConnection, files: Files
) -> None:
    assert "Permission Error" in refused(connection, f"ATTACH '{files.data}/other.duckdb' AS other")


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM read_csv('https://example.com/data.csv')",
        "INSTALL httpfs",
        "LOAD httpfs",
    ],
)
def test_network_and_extensions_are_disabled(
    connection: duckdb.DuckDBPyConnection, sql: str
) -> None:
    assert "Permission Error" in refused(connection, sql)


@pytest.mark.parametrize(
    "sql",
    [
        "SET enable_external_access = true",
        "SET allowed_paths = ['/']",
        "SET allowed_directories = ['/']",
        "SET temp_directory = '/tmp'",
        "SET lock_configuration = false",
        "SET autoinstall_known_extensions = true",
        "RESET enable_external_access",
        "SET memory_limit = '64GB'",
        "SET threads = 64",
        "SET TimeZone = 'Europe/Paris'",
    ],
)
def test_settings_are_locked(connection: duckdb.DuckDBPyConnection, sql: str) -> None:
    assert "configuration has been locked" in refused(connection, sql)


@pytest.mark.parametrize("connect", [connect_read_only, connect_writable])
def test_memory_and_threads_are_limited_on_both_connections(
    files: Files, connect: Callable[..., duckdb.DuckDBPyConnection]
) -> None:
    limits = ConnectorLimits(duckdb_memory_mb=100, duckdb_threads=3)

    with connect(files.database, [], limits) as connection:
        settings = connection.execute(
            "SELECT current_setting('memory_limit'), current_setting('threads')"
        ).fetchone()

    assert settings == ("95.3 MiB", 3)


@pytest.fixture
def host_in_new_york() -> Iterator[None]:
    """DuckDB takes the host's time zone (`TZ`) when a connection opens.

    `time.tzset` changes it for the whole process: tests running in threads would see it.
    """
    before = os.environ.get("TZ")
    os.environ["TZ"] = "America/New_York"
    time.tzset()
    try:
        with duckdb.connect() as probe:
            assert probe.execute("SELECT current_setting('TimeZone')").fetchone() != ("UTC",)
        yield
    finally:
        if before is None:
            del os.environ["TZ"]
        else:
            os.environ["TZ"] = before
        time.tzset()


@pytest.mark.usefixtures("host_in_new_york")
@pytest.mark.parametrize("connect", [connect_read_only, connect_writable])
def test_both_connections_use_utc_whatever_the_host_time_zone(
    files: Files, connect: Callable[..., duckdb.DuckDBPyConnection]
) -> None:
    with connect(files.database, [], DEFAULT_LIMITS) as connection:
        zone = connection.execute("SELECT current_setting('TimeZone')").fetchone()

    assert zone == ("UTC",)
