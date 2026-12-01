from dataclasses import dataclass, field

Value = str | int | float | None


@dataclass(frozen=True)
class Column:
    name: str
    sql_type: str
    nullable: bool = False


@dataclass(frozen=True)
class ForeignKey:
    column: str
    table: str
    references: str


@dataclass(frozen=True)
class Table:
    name: str
    columns: tuple[Column, ...]
    primary_key: tuple[str, ...]
    rows: list[tuple[Value, ...]]
    foreign_keys: tuple[ForeignKey, ...] = field(default=())


@dataclass(frozen=True)
class Dataset:
    name: str
    tables: tuple[Table, ...]
