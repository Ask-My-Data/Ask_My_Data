import math
from dataclasses import dataclass
from datetime import date
from random import Random

from askmydata.datasets.common import days, progress
from askmydata.datasets.model import Column, Dataset, Table, Value

SEED = 6603
OUTAGE_SITE = "WH-03"
OUTAGE_START = date(2025, 2, 10)
OUTAGE_END = date(2025, 2, 21)
LATE_SITE = "ST-04"
LATE_OPENING = date(2024, 9, 1)
SPIKE_SITE = "OF-02"
SPIKE_DAY = date(2024, 11, 5)
SPIKE_FACTOR = 12.0


@dataclass(frozen=True)
class Site:
    code: str
    name: str
    city: str
    kind: str
    base_kwh: float
    mean_temperature: float


SITES = (
    Site("OF-01", "Paris headquarters", "Paris", "office", 950.0, 12.5),
    Site("OF-02", "Lyon office", "Lyon", "office", 620.0, 12.8),
    Site("OF-03", "Lille office", "Lille", "office", 480.0, 11.0),
    Site("OF-04", "Bordeaux office", "Bordeaux", "office", 410.0, 13.8),
    Site("WH-01", "Paris north warehouse", "Paris", "warehouse", 1600.0, 12.5),
    Site("WH-02", "Lyon warehouse", "Lyon", "warehouse", 1350.0, 12.8),
    Site("WH-03", "Marseille warehouse", "Marseille", "warehouse", 1480.0, 15.8),
    Site("WH-04", "Lille warehouse", "Lille", "warehouse", 1220.0, 11.0),
    Site("ST-01", "Paris store", "Paris", "store", 540.0, 12.5),
    Site("ST-02", "Marseille store", "Marseille", "store", 470.0, 15.8),
    Site("ST-03", "Nantes store", "Nantes", "store", 430.0, 12.9),
    Site("ST-04", "Toulouse store", "Toulouse", "store", 450.0, 14.2),
)

WEEKEND_FACTOR = {"office": 0.35, "warehouse": 0.8, "store": 1.15}


def build() -> Dataset:
    rng = Random(SEED)
    rows: list[tuple[Value, ...]] = []
    for day in days():
        for site in SITES:
            if site.code == LATE_SITE and day < LATE_OPENING:
                continue
            temperature = daily_temperature(rng, site, day)
            rows.append(
                (
                    day.isoformat(),
                    site.code,
                    site.name,
                    site.city,
                    site.kind,
                    consumption(rng, site, day, temperature),
                    temperature,
                )
            )
    return Dataset(
        name="energy",
        tables=(
            Table(
                name="readings",
                columns=(
                    Column("reading_date", "DATE"),
                    Column("site_code", "TEXT"),
                    Column("site_name", "TEXT"),
                    Column("city", "TEXT"),
                    Column("site_type", "TEXT"),
                    Column("consumption_kwh", "DOUBLE PRECISION"),
                    Column("temperature_c", "DOUBLE PRECISION"),
                ),
                primary_key=("reading_date", "site_code"),
                rows=rows,
            ),
        ),
    )


def daily_temperature(rng: Random, site: Site, day: date) -> float:
    season = math.cos(2 * math.pi * (day.timetuple().tm_yday - 15) / 365.25)
    return round(site.mean_temperature - 8.5 * season + rng.gauss(0, 2.5), 1)


def consumption(rng: Random, site: Site, day: date, temperature: float) -> float:
    heating = max(0.0, 15.0 - temperature) / 15.0 * 0.6
    cooling = max(0.0, temperature - 22.0) / 10.0 * 0.5
    weekend = WEEKEND_FACTOR[site.kind] if day.weekday() >= 5 else 1.0
    efficiency = 1 - 0.04 * progress(day)
    value = site.base_kwh * (1 + heating + cooling) * weekend * efficiency * rng.gauss(1.0, 0.05)
    if site.code == OUTAGE_SITE and OUTAGE_START <= day <= OUTAGE_END:
        return math.nan
    if site.code == SPIKE_SITE and day == SPIKE_DAY:
        value *= SPIKE_FACTOR
    return round(value, 1)
