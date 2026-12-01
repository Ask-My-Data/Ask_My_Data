from dataclasses import dataclass

Value = str | int | float | None


@dataclass(frozen=True)
class Column:
    name: str
    data_type: str
    nullable: bool = False


@dataclass(frozen=True)
class ForeignKey:
    column: str
    references_table: str
    references_column: str


@dataclass(frozen=True)
class Table:
    name: str
    columns: tuple[Column, ...]
    primary_key: tuple[str, ...]
    rows: list[tuple[Value, ...]]
    foreign_keys: tuple[ForeignKey, ...] = ()


@dataclass(frozen=True)
class Dataset:
    name: str
    tables: tuple[Table, ...]
