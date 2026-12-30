import os
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parents[1]
# `fleetflow_anomaly` lives here; `streaming` (the shared GPS v1 contract) one level up.
for p in (HERE, HERE.parent):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

REQUIRE_SPARK = os.getenv("FLEETFLOW_REQUIRE_SPARK") == "1"


@pytest.fixture(scope="session")
def spark():
    try:
        import pyarrow  # noqa: F401
        import pyspark  # noqa: F401
    except ImportError as exc:
        if REQUIRE_SPARK:
            pytest.fail(f"FLEETFLOW_REQUIRE_SPARK=1 but Spark is unavailable: {exc}")
        pytest.skip(f"Spark not installed: {exc}")
    os.environ.setdefault("SPARK_LOCAL_HOSTNAME", "localhost")
    from fleetflow_anomaly.stream import spark_session

    session = spark_session("fleetflow-anomaly-tests")
    session.sparkContext.setLogLevel("ERROR")
    yield session
    session.stop()
