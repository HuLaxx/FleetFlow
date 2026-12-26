"""Script entry point (Databricks ``spark_python_task`` or plain ``python``).

Puts ``fleetflow_delta`` and the shared ``streaming`` contract on ``sys.path``, then
runs the CLI with this script's arguments, for example ``gold --root /Volumes/...``.
"""
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]

from fleetflow_delta.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
