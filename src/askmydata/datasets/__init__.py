from collections.abc import Callable
from pathlib import Path

from askmydata.datasets import ecommerce, energy, hr
from askmydata.datasets.model import Dataset
from askmydata.datasets.writer import write_dataset

DATASETS: tuple[Callable[[], Dataset], ...] = (ecommerce.build, hr.build, energy.build)


def generate(root: Path) -> None:
    for build in DATASETS:
        write_dataset(build(), root)
