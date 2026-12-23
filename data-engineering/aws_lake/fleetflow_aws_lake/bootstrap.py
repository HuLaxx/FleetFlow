"""Create the lake resources with boto3, for unit tests and Terraform-free local runs.

CI creates the same resources with ``infra/terraform/aws-lakehouse``
(``enable_stream_ingest = true``) instead; this helper only exists so the
tests can run against moto in-process without a Terraform binary.
"""

from __future__ import annotations

import time

from botocore.exceptions import ClientError

from .config import LakeConfig


def ensure_resources(cfg: LakeConfig, *, shards: int = 2) -> None:
    s3 = cfg.client("s3")
    try:
        s3.create_bucket(Bucket=cfg.bucket, CreateBucketConfiguration={"LocationConstraint": cfg.region})
    except ClientError as exc:
        if exc.response["Error"]["Code"] not in {"BucketAlreadyOwnedByYou", "BucketAlreadyExists"}:
            raise
    kinesis = cfg.client("kinesis")
    try:
        kinesis.create_stream(StreamName=cfg.stream, ShardCount=shards)
    except ClientError as exc:
        if exc.response["Error"]["Code"] != "ResourceInUseException":
            raise
    for _ in range(50):
        if (
            kinesis.describe_stream_summary(StreamName=cfg.stream)["StreamDescriptionSummary"]["StreamStatus"]
            == "ACTIVE"
        ):
            break
        time.sleep(0.1)
    ddb = cfg.client("dynamodb")
    try:
        ddb.create_table(
            TableName=cfg.checkpoint_table,
            BillingMode="PAY_PER_REQUEST",
            KeySchema=[
                {"AttributeName": "stream_name", "KeyType": "HASH"},
                {"AttributeName": "shard_id", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "stream_name", "AttributeType": "S"},
                {"AttributeName": "shard_id", "AttributeType": "S"},
            ],
        )
    except ClientError as exc:
        if exc.response["Error"]["Code"] != "ResourceInUseException":
            raise
    glue = cfg.client("glue")
    try:
        glue.create_database(DatabaseInput={"Name": cfg.glue_database})
    except ClientError as exc:
        if exc.response["Error"]["Code"] != "AlreadyExistsException":
            raise
