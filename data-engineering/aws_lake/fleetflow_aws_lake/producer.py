"""Batched Kinesis producer with retry of partially failed PutRecords calls."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass

MAX_RECORDS_PER_CALL = 500  # Kinesis PutRecords limit


@dataclass
class ProduceResult:
    sent: int
    calls: int
    retried_records: int
    seconds: float

    @property
    def records_per_second(self) -> float:
        return self.sent / self.seconds if self.seconds else 0.0


def encode(event: object) -> tuple[bytes, str]:
    """Payload bytes and partition key (vehicle id keeps one vehicle on one shard, in order)."""
    if isinstance(event, (bytes, str)):
        data = event.encode("utf-8") if isinstance(event, str) else event
        return data, "unparseable"
    key = (event.get("vehicle_id") if isinstance(event, dict) else None) or "unknown-vehicle"
    return json.dumps(event, sort_keys=True).encode("utf-8"), str(key)


def put_events(
    kinesis_client, stream: str, events: list, *, max_attempts: int = 5, backoff_s: float = 0.2
) -> ProduceResult:
    started = time.perf_counter()
    calls = retried = sent = 0
    for offset in range(0, len(events), MAX_RECORDS_PER_CALL):
        pending = [
            {"Data": data, "PartitionKey": key}
            for data, key in (encode(e) for e in events[offset : offset + MAX_RECORDS_PER_CALL])
        ]
        for attempt in range(1, max_attempts + 1):
            calls += 1
            response = kinesis_client.put_records(StreamName=stream, Records=pending)
            failed = [entry for entry, out in zip(pending, response["Records"], strict=True) if "ErrorCode" in out]
            sent += len(pending) - len(failed)
            if not failed:
                break
            if attempt == max_attempts:
                raise RuntimeError(f"{len(failed)} records still failing after {max_attempts} PutRecords attempts")
            retried += len(failed)
            pending = failed
            time.sleep(backoff_s * 2 ** (attempt - 1))
    return ProduceResult(sent=sent, calls=calls, retried_records=retried, seconds=time.perf_counter() - started)
