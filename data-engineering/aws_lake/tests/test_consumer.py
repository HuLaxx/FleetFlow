import pytest

from fleetflow_aws_lake import synthetic
from fleetflow_aws_lake.checkpoint import Checkpoint, StaleCheckpoint
from fleetflow_aws_lake.consumer import SimulatedCrash
from fleetflow_aws_lake.producer import encode, put_events


def clean_keys(lake):
    return lake.keys("clean/")


def test_drains_every_shard_and_commits_checkpoints(lake):
    put_events(lake.kinesis, lake.cfg.stream, synthetic.valid_events(0, 400))
    runs = lake.consumer().consume_all()
    assert sum(r.records for r in runs) == 400
    for run in runs:
        assert run.end_checkpoint is not None
        assert lake.checkpoints.get(run.shard_id).sequence_number == run.end_checkpoint
        assert len(run.batch_latency_ms) == run.batches


def test_parallel_drain_matches_sequential_totals(lake):
    put_events(lake.kinesis, lake.cfg.stream, synthetic.valid_events(0, 300))
    runs = lake.consumer().consume_all(parallel=True)
    assert sum(r.records for r in runs) == 300 and len(runs) == 2


def test_crash_between_write_and_commit_is_replayed_without_duplicates(lake):
    put_events(lake.kinesis, lake.cfg.stream, synthetic.valid_events(0, 400))
    shard = lake.consumer().shard_ids()[0]
    crashing = lake.consumer(crash_after_write=lambda s, i: i == 0)
    with pytest.raises(SimulatedCrash):
        crashing.consume_shard(shard)
    assert lake.checkpoints.get(shard) == Checkpoint(None)  # nothing committed
    written = clean_keys(lake)
    run = lake.consumer().consume_shard(shard)
    assert run.replayed_batches == 1
    assert set(written) <= set(clean_keys(lake))  # same keys reused, none orphaned
    assert lake.raw_record_count() == run.records


def test_zombie_with_old_position_cannot_commit(lake):
    put_events(lake.kinesis, lake.cfg.stream, synthetic.valid_events(0, 200))
    shard = lake.consumer().shard_ids()[0]
    lake.consumer().consume_shard(shard)
    committed = lake.checkpoints.get(shard).sequence_number
    with pytest.raises(StaleCheckpoint):
        lake.consumer().consume_shard(shard, checkpoint=Checkpoint(None), max_batches=1)
    assert lake.checkpoints.get(shard).sequence_number == committed


def test_resume_reads_only_new_records(lake):
    put_events(lake.kinesis, lake.cfg.stream, synthetic.valid_events(0, 100))
    assert sum(r.records for r in lake.consumer().consume_all()) == 100
    assert sum(r.batches for r in lake.consumer().consume_all()) == 0
    put_events(lake.kinesis, lake.cfg.stream, synthetic.valid_events(100, 30))
    assert sum(r.records for r in lake.consumer().consume_all()) == 30


def test_max_batches_limits_work(lake):
    put_events(lake.kinesis, lake.cfg.stream, synthetic.valid_events(0, 400))
    shard = lake.consumer().shard_ids()[0]
    run = lake.consumer().consume_shard(shard, max_batches=1)
    assert run.batches == 1 and run.records <= lake.batch_size


def test_producer_encodes_partition_keys():
    data, key = encode({"vehicle_id": "v-1", "a": 1})
    assert key == "v-1" and data == b'{"a": 1, "vehicle_id": "v-1"}'
    assert encode("broken")[1] == "unparseable"
    assert encode(b"bytes") == (b"bytes", "unparseable")
    assert encode({"no": "vehicle"})[1] == "unknown-vehicle"


class FlakyKinesis:
    """Fails the first record of the first call, like a throttled PutRecords."""

    def __init__(self):
        self.calls = []

    def put_records(self, StreamName, Records):  # noqa: N803 - boto3 signature
        self.calls.append(len(Records))
        if len(self.calls) == 1:
            return {"Records": [{"ErrorCode": "ProvisionedThroughputExceededException"}] + [{}] * (len(Records) - 1)}
        return {"Records": [{}] * len(Records)}


class AlwaysFailing:
    def put_records(self, StreamName, Records):  # noqa: N803
        return {"Records": [{"ErrorCode": "InternalFailure"}] * len(Records)}


def test_producer_retries_only_failed_records():
    flaky = FlakyKinesis()
    result = put_events(flaky, "s", synthetic.valid_events(0, 600), backoff_s=0)
    assert result.sent == 600 and result.retried_records == 1
    assert flaky.calls == [500, 1, 100]
    assert result.records_per_second > 0


def test_producer_gives_up_after_max_attempts():
    with pytest.raises(RuntimeError, match="still failing"):
        put_events(AlwaysFailing(), "s", synthetic.valid_events(0, 3), max_attempts=2, backoff_s=0)
