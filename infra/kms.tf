data "aws_caller_identity" "current" {}
data "aws_region" "current" {}

locals {
  account_id = data.aws_caller_identity.current.account_id
  region     = data.aws_region.current.name
}

# Customer-managed key for borrower data at rest: RDS, Secrets Manager, SQS.
# One key per lender is the target for multi-tenancy (docs/LANE_B_INFRA.md, D).
resource "aws_kms_key" "data" {
  #checkov:skip=CKV2_AWS_64:default key policy (root + IAM) for now; per-role key policy is next sprint (SECURITY_AUDIT)
  description             = "voiz-pacer borrower data (RDS, secrets, SQS)"
  enable_key_rotation     = true
  deletion_window_in_days = 30
}

resource "aws_kms_alias" "data" {
  name          = "alias/voiz-pacer-data"
  target_key_id = aws_kms_key.data.key_id
}

# Separate key for CloudWatch Logs: the logs service needs its own grant in the
# key policy, and log access (incl. exports to lenders) is audited separately.
resource "aws_kms_key" "logs" {
  description             = "voiz-pacer CloudWatch Logs"
  enable_key_rotation     = true
  deletion_window_in_days = 30

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid       = "AccountAdmin"
        Effect    = "Allow"
        Principal = { AWS = "arn:aws:iam::${local.account_id}:root" }
        Action    = "kms:*"
        Resource  = "*"
      },
      {
        Sid       = "CloudWatchLogs"
        Effect    = "Allow"
        Principal = { Service = "logs.${local.region}.amazonaws.com" }
        Action    = ["kms:Encrypt*", "kms:Decrypt*", "kms:ReEncrypt*", "kms:GenerateDataKey*", "kms:Describe*"]
        Resource  = "*"
        Condition = {
          ArnLike = {
            "kms:EncryptionContext:aws:logs:arn" = [
              "arn:aws:logs:${local.region}:${local.account_id}:log-group:/ecs/voiz-pacer*",
              "arn:aws:logs:${local.region}:${local.account_id}:log-group:/aws/rds/instance/voiz-pacer-db/*",
            ]
          }
        }
      }
    ]
  })
}

resource "aws_kms_alias" "logs" {
  name          = "alias/voiz-pacer-logs"
  target_key_id = aws_kms_key.logs.key_id
}
