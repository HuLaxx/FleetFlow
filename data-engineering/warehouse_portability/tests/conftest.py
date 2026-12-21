import sys
from pathlib import Path

# Tests import the package as `warehouse_portability`, like the CI (PYTHONPATH=data-engineering).
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
