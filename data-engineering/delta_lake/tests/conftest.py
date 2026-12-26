import os
import shutil
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve()
sys.path.insert(0, str(HERE.parents[1]))  # fleetflow_delta
sys.path.insert(0, str(HERE.parents[2]))  # streaming (shared GPS v1 contract)

# CI sets this so a missing JVM or Delta jar fails the run instead of skipping tests.
REQUIRE_SPARK = os.getenv("FLEETFLOW_REQUIRE_SPARK") == "1"


def _spark_available() -> str | None:
    try:
        import delta  # noqa: F401
        import pyspark  # noqa: F401
    except ImportError as exc:
        return f"pyspark/delta-spark not installed ({exc.name})"
    if shutil.which("java") is None and not os.getenv("JAVA_HOME"):
        return "no Java runtime"
    return None


@pytest.fixture(scope="session")
def spark():
    reason = _spark_available()
    if reason:
        if REQUIRE_SPARK:
            pytest.fail(f"FLEETFLOW_REQUIRE_SPARK=1 but {reason}")
        pytest.skip(reason)
    from fleetflow_delta.lake import spark_session

    session = spark_session("fleetflow-delta-tests")
    yield session
    session.stop()
