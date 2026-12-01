from collections.abc import Iterator
from datetime import date, timedelta
from random import Random

START = date(2024, 1, 1)
END = date(2025, 12, 31)

FIRST_NAMES = (
    "Alice", "Hugo", "Emma", "Lucas", "Chloe", "Louis", "Lea", "Nathan", "Manon", "Jules",
    "Camille", "Gabriel", "Sarah", "Arthur", "Ines", "Adam", "Julie", "Theo", "Laura", "Paul",
    "Nora", "Victor", "Zoe", "Samuel", "Lina", "Maxime", "Clara", "Yanis", "Eva", "Antoine",
)  # fmt: skip

LAST_NAMES = (
    "Martin", "Bernard", "Dubois", "Thomas", "Robert", "Richard", "Petit", "Durand", "Leroy",
    "Moreau", "Simon", "Laurent", "Lefebvre", "Michel", "Garcia", "David", "Bertrand", "Roux",
    "Vincent", "Fournier", "Morel", "Girard", "Andre", "Mercier", "Dupont", "Lambert", "Bonnet",
)  # fmt: skip


def days(start: date = START, end: date = END) -> Iterator[date]:
    current = start
    while current <= end:
        yield current
        current += timedelta(days=1)


def progress(day: date) -> float:
    return (day - START).days / (END - START).days


def draw_count(rng: Random, mean: float) -> int:
    count = int(mean)
    return count + 1 if rng.random() < mean - count else count


def full_name(rng: Random) -> tuple[str, str]:
    return rng.choice(FIRST_NAMES), rng.choice(LAST_NAMES)
