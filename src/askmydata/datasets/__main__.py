import sys
from pathlib import Path

from askmydata.datasets import generate

generate(Path(sys.argv[1]) if len(sys.argv) > 1 else Path("data"))
