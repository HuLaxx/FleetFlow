"""Kinesis shard consumer: read -> classify -> idempotent S3 write -> checkpoint.

Delivery semantics: at-least-once reads with an idempotent sink. The order is
always *write objects, then commit the checkpoint*. If the process dies between
the two, the next run starts from the old checkpoint, reads the same first
record and overwrites the same keys (see ``sink.py``). The curated layer also
de-duplicates on ``event_id``, so a producer retry that sends an event twice
does not double-count either.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timezone

from .checkpoint import Checkpoint, CheckpointStore
from .events import classify
from .sink import BatchResult, LakeSink, RecordIn


class SimulatedCrash(RuntimeError):
    """Raised by the fault-injection hook after a batch is written but before it is committed."""


@dataclass
class ShardRun:
    shard_id: str
    start_checkpoint: str | None
    end_checkpoint: str | None = None
    batches: int = 0
    records: int = 0
    clean_rows: int = 0
    quarantined: int = 0
    duplicates_in_batch: int = 0
    replayed_batches: int = 0
    orphans_deleted: int = 0
    event_dates: set[str] = field(default_factory=set)
    batch_latency_ms: list[float] = field(default_factory=list)
    ingest_lag_ms: list[float] = field(default_factory=list)

    def add(self, result: BatchResult, latency_ms: float, lag_ms: float) -> None:
        self.batches += 1
        self.records += result.records
        self.clean_rows += result.clean_rows
        self.quarantined += result.quarantined
        self.duplicates_in_batch += result.duplicates_in_batch
        self.replayed_batches += int(result.replaced_previous_attempt)
        self.orphans_deleted += len(result.orphans_deleted)
        self.event_dates.update(result.event_dates)
        self.batch_latency_ms.append(latency_ms)
        self.ingest_lag_ms.append(lag_ms)


CrashHook = Callable[[str, int], bool]


class ShardConsumer:
    def __init__(
        self,
        kinesis_client,
        sink: LakeSink,
        checkpoints: CheckpointStore,
        stream: str,
        *,
        batch_size: int = 500,
        max_empty_polls: int = 3,
        poll_interval_s: float = 0.0,
        owner: str | None = None,
        crash_after_write: CrashHook | None = None,
    ):
        self._kinesis = kinesis_client
        self._sink = sink
        self._checkpoints = checkpoints
        self._stream = stream
        self._batch_size = batch_size
        self._max_empty_polls = max_empty_polls
        self._poll_interval_s = poll_interval_s
        self.owner = owner or f"consumer-{uuid.uuid4().hex[:8]}"
        self._crash_after_write = crash_after_write

    def shard_ids(self) -> list[str]:
        shards, token = [], None
        while True:
            kwargs = {"NextToken": token} if token else {"StreamName": self._stream}
            page = self._kinesis.list_shards(**kwargs)
            shards += [s["ShardId"] for s in page["Shards"]]
            token = page.get("NextToken")
            if not token:
                return sorted(shards)

    def _iterator(self, shard_id: str, checkpoint: Checkpoint) -> str:
        if checkpoint.sequence_number is None:
            kwargs = {"ShardIteratorType": "TRIM_HORIZON"}
        else:
            kwargs = {
                "ShardIteratorType": "AFTER_SEQUENCE_NUMBER",
                "StartingSequenceNumber": checkpoint.sequence_number,
            }
        return self._kinesis.get_shard_iterator(StreamName=self._stream, ShardId=shard_id, **kwargs)["ShardIterator"]

    def consume_shard(
        self, shard_id: str, *, max_batches: int | None = None, checkpoint: Checkpoint | None = None
    ) -> ShardRun:
        """Drain a shard up to its tip (or ``max_batches``).

        ``checkpoint`` overrides the stored one; it exists to reproduce a zombie
        consumer that still believes in an old position.
        """
        current = checkpoint if checkpoint is not None else self._checkpoints.get(shard_id)
        run = ShardRun(shard_id, current.sequence_number, current.sequence_number)
        iterator = self._iterator(shard_id, current)
        empty_polls = 0
        while iterator and (max_batches is None or run.batches < max_batches):
            started = time.perf_counter()
            response = self._kinesis.get_records(ShardIterator=iterator, Limit=self._batch_size)
            iterator = response.get("NextShardIterator")
            records = response.get("Records", [])
            if not records:
                empty_polls += 1
                if response.get("MillisBehindLatest", 0) == 0 or empty_polls >= self._max_empty_polls:
                    break
                time.sleep(self._poll_interval_s)
                continue
            empty_polls = 0
            batch = [RecordIn(r["SequenceNumber"], r["Data"], r["ApproximateArrivalTimestamp"]) for r in records]
            classified = [classify(r.data, shard_id, r.sequence_number, r.arrival_time) for r in batch]
            result = self._sink.write_batch(shard_id, batch, classified)
            if self._crash_after_write and self._crash_after_write(shard_id, run.batches):
                raise SimulatedCrash(f"{shard_id}: crashed after writing batch {result.first_sequence}")
            current = self._checkpoints.commit(shard_id, current, result.last_sequence, self.owner)
            committed = datetime.now(timezone.utc)
            oldest_arrival = min(r.arrival_time for r in batch).astimezone(timezone.utc)
            run.add(
                result,
                latency_ms=(time.perf_counter() - started) * 1000,
                lag_ms=max(0.0, (committed - oldest_arrival).total_seconds() * 1000),
            )
            run.end_checkpoint = current.sequence_number
        return run

    def consume_all(self, *, max_batches_per_shard: int | None = None, parallel: bool = False) -> list[ShardRun]:
        """Drain every shard; ``parallel`` runs one worker thread per shard (boto3 clients are thread-safe)."""
        shards = self.shard_ids()
        if not parallel or len(shards) < 2:
            return [self.consume_shard(s, max_batches=max_batches_per_shard) for s in shards]
        with ThreadPoolExecutor(max_workers=len(shards), thread_name_prefix="shard") as pool:
            futures = [pool.submit(self.consume_shard, s, max_batches=max_batches_per_shard) for s in shards]
            return [f.result() for f in futures]
