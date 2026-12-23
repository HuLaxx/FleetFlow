"""Resource names and AWS client construction.

Names come from ``terraform output -json`` of ``infra/terraform/aws-lakehouse``
(``--terraform-outputs``) or from environment variables, so the code never
hard-codes a bucket or stream. ``AWS_ENDPOINT_URL`` points every client at an
emulator (moto server in CI); without it the normal AWS credential chain and
endpoints are used.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import boto3
from botocore.config import Config


@dataclass(frozen=True)
class LakeConfig:
    region: str
    bucket: str
    stream: str
    checkpoint_table: str
    glue_database: str
    endpoint_url: str | None = None

    @classmethod
    def from_env(cls) -> LakeConfig:
        return cls(
            region=os.environ.get("AWS_REGION", os.environ.get("AWS_DEFAULT_REGION", "eu-west-2")),
            bucket=os.environ["FLEETFLOW_LAKE_BUCKET"],
            stream=os.environ["FLEETFLOW_GPS_STREAM"],
            checkpoint_table=os.environ["FLEETFLOW_CHECKPOINT_TABLE"],
            glue_database=os.environ["FLEETFLOW_GLUE_DATABASE"],
            endpoint_url=os.environ.get("AWS_ENDPOINT_URL") or None,
        )

    @classmethod
    def from_terraform_outputs(cls, path: Path, region: str | None = None) -> LakeConfig:
        outputs: dict[str, Any] = json.loads(Path(path).read_text())

        def value(name: str) -> Any:
            if name not in outputs:
                raise KeyError(f"terraform output {name!r} is missing; was enable_stream_ingest=true applied?")
            return outputs[name]["value"]

        stream = value("gps_stream_name")
        table = value("stream_checkpoint_table")
        if not stream or not table:
            raise ValueError("stream outputs are empty: apply the module with enable_stream_ingest=true")
        return cls(
            region=region or value("aws_region"),
            bucket=value("raw_clean_curated_bucket"),
            stream=stream,
            checkpoint_table=table,
            glue_database=value("glue_catalog_database"),
            endpoint_url=os.environ.get("AWS_ENDPOINT_URL") or None,
        )

    def client(self, service: str):
        return boto3.client(
            service,
            region_name=self.region,
            endpoint_url=self.endpoint_url,
            config=Config(retries={"mode": "standard", "max_attempts": 5}),
        )
