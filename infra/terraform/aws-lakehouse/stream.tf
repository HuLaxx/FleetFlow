# Opt-in GPS stream ingestion (enable_stream_ingest = false by default).
#
#   producer --PutRecords--> Kinesis gps-location --GetRecords--> consumer
#     consumer writes raw/, clean/, quarantine/ objects with deterministic keys,
#     then commits its shard checkpoint in DynamoDB with a conditional write.
#
# Code: data-engineering/aws_lake. CI applies this module to a moto server
# emulator; nothing here has been applied to a real AWS account.

resource "aws_kinesis_stream" "gps" {
  count            = var.enable_stream_ingest ? 1 : 0
  name             = "${var.resource_prefix}-gps-location"
  shard_count      = var.gps_stream_shards
  retention_period = 24
  encryption_type  = "KMS"
  kms_key_id       = "alias/aws/kinesis"

  stream_mode_details {
    stream_mode = "PROVISIONED"
  }
}

resource "aws_dynamodb_table" "stream_checkpoints" {
  count        = var.enable_stream_ingest ? 1 : 0
  name         = "${var.resource_prefix}-stream-checkpoints"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "stream_name"
  range_key    = "shard_id"

  attribute {
    name = "stream_name"
    type = "S"
  }

  attribute {
    name = "shard_id"
    type = "S"
  }

  server_side_encryption {
    enabled = true
  }
}

# Least privilege for the consumer: read one stream, read/write one checkpoint
# table, write only the lake prefixes it owns, and register partitions in the
# FleetFlow catalog database. No s3:* or wildcard resources.
data "aws_iam_policy_document" "stream_ingest" {
  count = var.enable_stream_ingest ? 1 : 0

  statement {
    sid = "ReadGpsStream"
    actions = [
      "kinesis:DescribeStreamSummary",
      "kinesis:GetRecords",
      "kinesis:GetShardIterator",
      "kinesis:ListShards",
    ]
    resources = [aws_kinesis_stream.gps[0].arn]
  }

  statement {
    sid       = "DecryptStream"
    actions   = ["kms:Decrypt"]
    resources = ["arn:aws:kms:${var.aws_region}:${var.aws_account_id}:alias/aws/kinesis"]
  }

  statement {
    sid       = "ShardCheckpoints"
    actions   = ["dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:Query"]
    resources = [aws_dynamodb_table.stream_checkpoints[0].arn]
  }

  statement {
    sid     = "WriteOwnedLakePrefixes"
    actions = ["s3:GetObject", "s3:PutObject", "s3:DeleteObject"]
    resources = [
      "${aws_s3_bucket.lake.arn}/raw/gps_location/*",
      "${aws_s3_bucket.lake.arn}/clean/gps_location/*",
      "${aws_s3_bucket.lake.arn}/quarantine/gps_location/*",
      "${aws_s3_bucket.lake.arn}/curated/gps_vehicle_hourly/*",
      "${aws_s3_bucket.lake.arn}/_manifests/gps_location/*",
    ]
  }

  statement {
    sid       = "ListLake"
    actions   = ["s3:ListBucket"]
    resources = [aws_s3_bucket.lake.arn]
  }

  statement {
    sid = "RegisterPartitions"
    actions = [
      "glue:GetTable",
      "glue:CreateTable",
      "glue:UpdateTable",
      "glue:GetPartitions",
      "glue:BatchCreatePartition",
    ]
    resources = [
      "arn:aws:glue:${var.aws_region}:${var.aws_account_id}:catalog",
      aws_glue_catalog_database.analytics.arn,
      "arn:aws:glue:${var.aws_region}:${var.aws_account_id}:table/${aws_glue_catalog_database.analytics.name}/gps_*",
    ]
  }
}

resource "aws_iam_policy" "stream_ingest" {
  count       = var.enable_stream_ingest ? 1 : 0
  name        = "${var.resource_prefix}-stream-ingest"
  description = "FleetFlow GPS consumer: one stream, one checkpoint table, owned lake prefixes, catalog partitions"
  policy      = data.aws_iam_policy_document.stream_ingest[0].json
}
