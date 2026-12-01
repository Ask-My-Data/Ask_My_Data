from pathlib import Path

import pytest

from askmydata.datasets import DATASETS, generate
from askmydata.datasets.model import Dataset, Table

COMMITTED = Path(__file__).parents[2] / "data"
BUILT = [build() for build in DATASETS]


def files(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def column(table: Table, name: str) -> list[object]:
    index = [column.name for column in table.columns].index(name)
    return [row[index] for row in table.rows]


def test_regenerating_gives_the_committed_files(tmp_path: Path) -> None:
    generate(tmp_path)
    generated, committed = files(tmp_path), files(COMMITTED)
    assert sorted(generated) == sorted(committed)
    for name, content in committed.items():
        assert generated[name] == content, name


def test_there_are_three_distinct_datasets() -> None:
    assert len({dataset.name for dataset in BUILT}) == 3


def test_a_dataset_has_multi_table_relations() -> None:
    assert any(
        key.references_table != table.name
        for dataset in BUILT
        for table in dataset.tables
        for key in table.foreign_keys
    )


@pytest.mark.parametrize("dataset", BUILT, ids=lambda dataset: dataset.name)
def test_rows_match_columns_and_primary_keys_are_unique(dataset: Dataset) -> None:
    for table in dataset.tables:
        assert all(len(row) == len(table.columns) for row in table.rows)
        keys = list(zip(*(column(table, name) for name in table.primary_key), strict=True))
        assert len(keys) == len(set(keys)), table.name


@pytest.mark.parametrize("dataset", BUILT, ids=lambda dataset: dataset.name)
def test_foreign_keys_point_to_existing_rows(dataset: Dataset) -> None:
    tables = {table.name: table for table in dataset.tables}
    for table in dataset.tables:
        for key in table.foreign_keys:
            targets = set(column(tables[key.references_table], key.references_column))
            values = {value for value in column(table, key.column) if value is not None}
            assert values <= targets, f"{table.name}.{key.column}"


@pytest.mark.parametrize("dataset", BUILT, ids=lambda dataset: dataset.name)
def test_referenced_tables_come_first(dataset: Dataset) -> None:
    seen: set[str] = set()
    for table in dataset.tables:
        assert {key.references_table for key in table.foreign_keys} - {table.name} <= seen
        seen.add(table.name)
