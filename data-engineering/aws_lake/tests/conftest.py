import pytest
from moto import mock_aws

from fleetflow_aws_lake.bootstrap import ensure_resources
from fleetflow_aws_lake.config import LakeConfig
from fleetflow_aws_lake.scenario import Lake


@pytest.fixture(autouse=True)
def _fake_credentials(monkeypatch):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "eu-west-2")
    monkeypatch.delenv("AWS_ENDPOINT_URL", raising=False)
    monkeypatch.delenv("AWS_PROFILE", raising=False)


@pytest.fixture
def cfg():
    return LakeConfig(
        region="eu-west-2",
        bucket="fleetflow-test-lake",
        stream="fleetflow-test-gps",
        checkpoint_table="fleetflow-test-checkpoints",
        glue_database="fleetflow_test_analytics",
    )


@pytest.fixture
def lake(cfg):
    with mock_aws():
        ensure_resources(cfg, shards=2)
        yield Lake(cfg, batch_size=50)
