# AWS lake path: Kinesis -> S3 -> Glue -> curated (emulator-verified)

GPS events (the same `GPSLocationEvent v1` contract the Kafka/Spark path uses)
flow through AWS-native services:

```text
producer --PutRecords (500/call, retries failed entries)--> Kinesis gps-location (2 shards, KMS)
   |
   v  one consumer per shard: GetRecords -> validate -> write S3 objects -> commit checkpoint
S3 lake (Terraform: SSE-S3, versioned, public access blocked, TLS-only policy, expiry rules)
   raw/gps_location/shard=<id>/<first_seq>.jsonl.gz              exact payloads
   clean/gps_location/event_date=<d>/<id>-<first_seq>.parquet    valid rows (zstd Parquet)
   quarantine/gps_location/shard=<id>/<first_seq>.jsonl          rejects with a reason
   _manifests/gps_location/shard=<id>/<first_seq>.json           keys written by the batch
   curated/gps_vehicle_hourly/event_date=<d>/part-00000.parquet  hourly per-vehicle aggregates
DynamoDB checkpoints (stream_name, shard_id) -> last committed sequence number
Glue Data Catalog: gps_location_clean, gps_vehicle_hourly (explicit schemas, no crawler)
```

## Delivery guarantees, and how each is tested

| Guarantee | Mechanism | Test |
| --- | --- | --- |
| No loss on crash | write objects first, commit the checkpoint after | `test_crash_between_write_and_commit_is_replayed_without_duplicates`; scenario check "fault injected between S3 write and checkpoint" |
| No duplicate objects on replay | keys come from the batch's first sequence number, fixed by the committed checkpoint, so a replay overwrites the same keys | `test_replay_overwrites_identical_bytes`; scenario "raw layer holds every produced record exactly once" |
| No orphans when a replay is shorter | the batch manifest lists the previous attempt's keys; keys the replay no longer produces are deleted | `test_shorter_replay_deletes_orphaned_partition_objects` |
| A zombie consumer cannot move the position | DynamoDB `PutItem` with `ConditionExpression` (compare-and-set on the sequence number) | `test_stale_commits_are_fenced`, `test_zombie_with_old_position_cannot_commit` |
| Producer retries do not double-count | duplicates dropped within a batch at write time and across batches on `event_id` in the curated layer | `test_curated_hourly_dedupes_across_batches`; scenario "every producer duplicate removed exactly once" |
| Late data | lands in its own `event_date` partition; that partition's curated aggregate is rebuilt in full | scenario "late events land in their own event_date partition" |
| Idempotent catalog and curated layer | partitions created only if missing; curated partitions rebuilt deterministically (single-threaded DuckDB) | `test_partition_registration_is_idempotent_and_batched`; scenario "curated rebuild is byte-identical" |

The semantics are at-least-once reads with an idempotent sink and an
`event_id` de-duplication downstream ("effectively once"), not Kinesis
transactions, which do not exist. A fenced zombie can still have written one
stray batch object before its commit is refused; the curated layer's
`event_id` de-duplication removes those rows.

## Run it

```bash
pip install -r data-engineering/aws_lake/requirements-ci.txt -e data-engineering/aws_lake

# Unit tests: moto in-process, no network, no Terraform (47 tests)
cd data-engineering/aws_lake && python -m pytest --cov=fleetflow_aws_lake

# Against a local moto server, with resources created by Terraform as in CI
moto_server -H 127.0.0.1 -p 5000 &
export AWS_ENDPOINT_URL=http://127.0.0.1:5000 AWS_ACCESS_KEY_ID=test AWS_SECRET_ACCESS_KEY=test AWS_REGION=eu-west-2
cd infra/terraform/aws-lakehouse && cp ci/emulator_override.tf . && terraform init
terraform apply -var aws_account_id=123456789012 -var owner_approved=true -var enable_stream_ingest=true
terraform output -json > /tmp/tf.json && rm emulator_override.tf
python -m fleetflow_aws_lake --terraform-outputs /tmp/tf.json scenario
python -m fleetflow_aws_lake --terraform-outputs /tmp/tf.json bench --events 20000
```

Without Terraform, `python -m fleetflow_aws_lake bootstrap` creates the same
resources with boto3 (it refuses to run unless `AWS_ENDPOINT_URL` points at an
emulator) using the `FLEETFLOW_*` variables listed in `config.py`.

## CI

`.github/workflows/aws-lake-emulator.yml` runs the unit tests with coverage,
applies the Terraform module to a moto server, re-plans to check the applied
state converges, reads every resource back with boto3 to assert its security
settings, runs the scenario and a 20,000-event benchmark, and posts the results
on the pull request (with log tails when a job fails).

## Honest limits

- **Emulator, not AWS.** moto implements the API shapes; it does not enforce IAM
  identity policies, Kinesis shard throughput limits (1 MB/s or 1,000 records/s
  write and 2 MB/s read per shard) or KMS cryptography. Benchmark numbers
  measure this code plus the emulator on a GitHub runner and are not AWS
  performance.
- **TLS-only bucket policy.** Terraform applies it and CI reads it back, but
  moto 5.2.7 evaluates bucket policies without request context
  (`aws:SecureTransport` is never set), so its conditional `Deny` returns 403
  for every object call, even over HTTPS. CI therefore removes the policy after
  the read-back and before the pipeline runs. On real S3 the condition is
  evaluated and HTTPS calls (boto3's default) are allowed.
- **Athena is not executed.** The workgroup is created and read back, but moto
  does not run SQL. `sql/vehicle_hourly.sql` is kept to functions common to
  DuckDB and Athena (Trino) and is run with DuckDB; it has not been run on Athena.
- **No real AWS apply.** The module still defaults to `owner_approved = false`
  and `enable_stream_ingest = false`. A provisioned Kinesis shard is billed per
  hour on AWS; nothing here has been deployed to an AWS account.
- One consumer thread per shard, no lease rebalancing (KCL-style leases would be
  needed for several consumer processes); resharding is not handled.
