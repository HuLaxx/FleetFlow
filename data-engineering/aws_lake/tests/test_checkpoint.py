import pytest

from fleetflow_aws_lake.checkpoint import Checkpoint, CheckpointStore, StaleCheckpoint


def test_first_commit_then_compare_and_set(lake):
    store = CheckpointStore(lake.ddb, lake.cfg.checkpoint_table, lake.cfg.stream)
    empty = store.get("shard-a")
    assert empty == Checkpoint(None)
    first = store.commit("shard-a", empty, "100", "worker-1")
    assert store.get("shard-a") == Checkpoint("100", "worker-1", 1)
    second = store.commit("shard-a", first, "200", "worker-1")
    assert second.batches == 2 and store.get("shard-a").sequence_number == "200"


def test_stale_commits_are_fenced(lake):
    store = CheckpointStore(lake.ddb, lake.cfg.checkpoint_table, lake.cfg.stream)
    start = store.get("shard-b")
    store.commit("shard-b", start, "100", "live")
    with pytest.raises(StaleCheckpoint):
        store.commit("shard-b", start, "150", "zombie")  # believes the shard is still unstarted
    with pytest.raises(StaleCheckpoint):
        store.commit("shard-b", Checkpoint("50"), "150", "zombie")
    assert store.get("shard-b").sequence_number == "100"


def test_shards_are_independent(lake):
    store = CheckpointStore(lake.ddb, lake.cfg.checkpoint_table, lake.cfg.stream)
    store.commit("shard-1", Checkpoint(None), "1", "w")
    store.commit("shard-2", Checkpoint(None), "9", "w")
    assert store.get("shard-1").sequence_number == "1"
    assert store.get("shard-2").sequence_number == "9"


def test_other_dynamodb_errors_propagate(lake):
    store = CheckpointStore(lake.ddb, "no-such-table", lake.cfg.stream)
    with pytest.raises(Exception) as info:
        store.commit("s", Checkpoint(None), "1", "w")
    assert not isinstance(info.value, StaleCheckpoint)
