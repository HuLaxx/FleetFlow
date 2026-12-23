# Emulator-only provider override. CI copies this file into the module root as
# emulator_override.tf, so Terraform merges it into the "aws" provider block and
# every API call goes to a local moto server instead of AWS. It is NOT loaded by
# default: the module root contains no override file.
#
# Static "test" credentials are moto's convention, not secrets. Account
# 123456789012 is moto's fixed account id and satisfies allowed_account_ids.
provider "aws" {
  access_key                  = "test"
  secret_key                  = "test"
  skip_credentials_validation = true
  skip_metadata_api_check     = true
  skip_region_validation      = true
  s3_use_path_style           = true

  endpoints {
    athena   = "http://127.0.0.1:5000"
    dynamodb = "http://127.0.0.1:5000"
    glue     = "http://127.0.0.1:5000"
    iam      = "http://127.0.0.1:5000"
    kinesis  = "http://127.0.0.1:5000"
    kms      = "http://127.0.0.1:5000"
    logs     = "http://127.0.0.1:5000"
    s3       = "http://127.0.0.1:5000"
    sts      = "http://127.0.0.1:5000"
  }
}
