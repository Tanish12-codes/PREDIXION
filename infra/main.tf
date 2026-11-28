# VOIZ Pacer: production infrastructure.
# ECS Fargate (dialer + scheduler services) + SQS dial queue + RDS Postgres + CloudWatch.
# The simulator's in-memory asyncio.Queue stands in for SQS and the SQLite store for RDS.
#
#   versions.tf   Terraform/provider pins, ap-south-1 + ap-south-2 (DR)
#   backend.tf    remote state (S3, encrypted, partial config)
#   variables.tf  inputs (region locked to India, pinned image)
#   kms.tf        customer-managed keys
#   network.tf    task and DB security groups
#   rds.tf        Postgres (private, encrypted, multi-AZ, DR backups)
#   secrets.tf    vendor API key container
#   iam.tf        execution role vs task role
#   sqs.tf        dial queue + DLQ
#   logs.tf       log group, retention, PII metric filter
#   ecs.tf        cluster, ECR, task definitions, services
#   alarms.tf     5 paging alarms + DLQ ticket alarm
#
# The as-deployed 24-Nov version is in commit d14300a.
