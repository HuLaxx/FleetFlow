"""Per-shard Kinesis checkpoints in DynamoDB with compare-and-set commits.

A commit only succeeds if the stored sequence number is still the one the
consumer started its batch from. A second (zombie) consumer working from an
older checkpoint is therefore fenced: its commit raises ``StaleCheckpoint`` and
it cannot move the shard's position backwards or skip records.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

from botocore.exceptions import ClientError


class StaleCheckpoint(RuntimeError):
    """The checkpoint moved since this consumer read it."""


@dataclass(frozen=True)
class Checkpoint:
    sequence_number: str | None
    owner: str | None = None
    batches: int = 0


class CheckpointStore:
    def __init__(self, dynamodb_client, table: str, stream: str):
        self._ddb = dynamodb_client
        self._table = table
        self._stream = stream

    def get(self, shard_id: str) -> Checkpoint:
        item = self._ddb.get_item(
            TableName=self._table,
            Key={"stream_name": {"S": self._stream}, "shard_id": {"S": shard_id}},
            ConsistentRead=True,
        ).get("Item")
        if not item:
            return Checkpoint(None)
        return Checkpoint(
            sequence_number=item["sequence_number"]["S"],
            owner=item.get("owner", {}).get("S"),
            batches=int(item.get("batches", {}).get("N", "0")),
        )

    def commit(self, shard_id: str, previous: Checkpoint, sequence_number: str, owner: str) -> Checkpoint:
        item = {
            "stream_name": {"S": self._stream},
            "shard_id": {"S": shard_id},
            "sequence_number": {"S": sequence_number},
            "owner": {"S": owner},
            "batches": {"N": str(previous.batches + 1)},
            "updated_at": {"S": datetime.now(timezone.utc).isoformat()},
        }
        if previous.sequence_number is None:
            condition = {"ConditionExpression": "attribute_not_exists(shard_id)"}
        else:
            condition = {
                "ConditionExpression": "sequence_number = :prev",
                "ExpressionAttributeValues": {":prev": {"S": previous.sequence_number}},
            }
        try:
            self._ddb.put_item(TableName=self._table, Item=item, **condition)
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                raise StaleCheckpoint(
                    f"shard {shard_id}: checkpoint is no longer {previous.sequence_number!r}"
                ) from exc
            raise
        return Checkpoint(sequence_number, owner, previous.batches + 1)
