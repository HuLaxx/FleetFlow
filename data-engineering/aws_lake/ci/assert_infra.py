"""Read back what `terraform apply` created in the emulator and assert the security posture.

Usage: python assert_infra.py tf-outputs.json report.json
Runs against AWS_ENDPOINT_URL (moto server in CI). Exit code 1 if any check fails.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import boto3


def main(outputs_path: str, report_path: str) -> int:
    out = {k: v["value"] for k, v in json.loads(Path(outputs_path).read_text()).items()}
    region = out["aws_region"]
    kw = {"region_name": region, "endpoint_url": os.environ["AWS_ENDPOINT_URL"]}
    s3, glue, athena = boto3.client("s3", **kw), boto3.client("glue", **kw), boto3.client("athena", **kw)
    kinesis, ddb, iam = boto3.client("kinesis", **kw), boto3.client("dynamodb", **kw), boto3.client("iam", **kw)
    checks: list[dict] = []

    def check(name: str, ok: bool, detail: object) -> None:
        checks.append({"name": name, "passed": bool(ok), "detail": str(detail)})

    lake = out["raw_clean_curated_bucket"]
    enc = s3.get_bucket_encryption(Bucket=lake)["ServerSideEncryptionConfiguration"]["Rules"][0]
    algo = enc["ApplyServerSideEncryptionByDefault"]["SSEAlgorithm"]
    check("lake bucket encrypted (SSE-S3)", algo == "AES256", algo)
    pab = s3.get_public_access_block(Bucket=lake)["PublicAccessBlockConfiguration"]
    check("lake bucket blocks all public access", all(pab.values()) and len(pab) == 4, pab)
    versioning = s3.get_bucket_versioning(Bucket=lake).get("Status")
    check("lake bucket versioned", versioning == "Enabled", versioning)
    rules = {r["ID"]: r for r in s3.get_bucket_lifecycle_configuration(Bucket=lake)["Rules"]}
    check(
        "raw/clean/curated expiry rules",
        set(rules) == {"raw-gps-expiry", "clean-gps-expiry", "curated-gps-expiry"},
        {k: v.get("Expiration", {}).get("Days") for k, v in rules.items()},
    )
    policy = json.loads(s3.get_bucket_policy(Bucket=lake)["Policy"])
    sids = [s.get("Sid") for s in policy["Statement"]]
    check("lake bucket policy denies non-TLS access", "DenyInsecureTransport" in sids, sids)
    owner = s3.get_bucket_ownership_controls(Bucket=lake)["OwnershipControls"]["Rules"][0]["ObjectOwnership"]
    check("ACLs disabled (BucketOwnerEnforced)", owner == "BucketOwnerEnforced", owner)

    results = out["athena_results_bucket"]
    rr = s3.get_bucket_lifecycle_configuration(Bucket=results)["Rules"]
    check("query results expire after 7 days", rr[0]["Expiration"]["Days"] == 7, rr[0]["ID"])

    db = glue.get_database(Name=out["glue_catalog_database"])["Database"]["Name"]
    check("Glue catalog database exists", db == out["glue_catalog_database"], db)
    wg = athena.get_work_group(WorkGroup=out["athena_workgroup"])["WorkGroup"]
    check("Athena workgroup exists", wg["Name"] == out["athena_workgroup"], wg.get("State"))

    stream = kinesis.describe_stream_summary(StreamName=out["gps_stream_name"])["StreamDescriptionSummary"]
    check(
        "Kinesis stream active, KMS-encrypted, 24h retention",
        stream["StreamStatus"] == "ACTIVE"
        and stream.get("EncryptionType") == "KMS"
        and stream["RetentionPeriodHours"] == 24,
        {k: stream.get(k) for k in ("StreamStatus", "EncryptionType", "RetentionPeriodHours", "OpenShardCount")},
    )
    table = ddb.describe_table(TableName=out["stream_checkpoint_table"])["Table"]
    keys = [(k["AttributeName"], k["KeyType"]) for k in table["KeySchema"]]
    check(
        "checkpoint table keyed by (stream_name, shard_id), on-demand",
        keys == [("stream_name", "HASH"), ("shard_id", "RANGE")]
        and table.get("BillingModeSummary", {}).get("BillingMode") == "PAY_PER_REQUEST",
        keys,
    )

    arn = out["stream_ingest_policy_arn"]
    version = iam.get_policy(PolicyArn=arn)["Policy"]["DefaultVersionId"]
    doc = iam.get_policy_version(PolicyArn=arn, VersionId=version)["PolicyVersion"]["Document"]
    doc = json.loads(doc) if isinstance(doc, str) else doc
    statements = doc["Statement"]
    actions = [a for s in statements for a in ([s["Action"]] if isinstance(s["Action"], str) else s["Action"])]
    resources = [r for s in statements for r in ([s["Resource"]] if isinstance(s["Resource"], str) else s["Resource"])]
    wildcard_actions = [a for a in actions if a == "*" or a.endswith(":*")]
    check("consumer policy has no wildcard actions", not wildcard_actions, f"{len(actions)} actions")
    check("consumer policy has no '*' resource", "*" not in resources, f"{len(resources)} resources")

    passed = all(c["passed"] for c in checks)
    Path(report_path).write_text(json.dumps({"passed": passed, "checks": checks}, indent=2) + "\n")
    for c in checks:
        print(f"{'PASS' if c['passed'] else 'FAIL'}  {c['name']}  ({c['detail']})")
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main(*sys.argv[1:3]))
