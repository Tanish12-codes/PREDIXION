resource "aws_db_subnet_group" "pacer" {
  name       = "voiz-pacer-db"
  subnet_ids = var.private_subnet_ids
}

resource "aws_db_instance" "pacer" {
  #checkov:skip=CKV_AWS_118:enhanced monitoring needs a monitoring role; next sprint (SECURITY_AUDIT)
  identifier     = "voiz-pacer-db"
  engine         = "postgres"
  engine_version = "16"
  # t3.micro is burstable and has no headroom for the claim/lease UPDATEs on
  # every dial; m7g.large is the assumption used in the cost model (C6).
  instance_class        = "db.m7g.large"
  allocated_storage     = 50
  max_allocated_storage = 200
  storage_type          = "gp3"
  db_name               = "pacer"
  username              = "pacer_admin"

  # Password was hard-coded here and in the task env (see baseline d14300a).
  # RDS now generates and rotates it in Secrets Manager, encrypted with our key.
  manage_master_user_password   = true
  master_user_secret_kms_key_id = aws_kms_key.data.arn

  db_subnet_group_name   = aws_db_subnet_group.pacer.name
  parameter_group_name   = aws_db_parameter_group.pacer.name
  vpc_security_group_ids = [aws_security_group.db.id]
  publicly_accessible    = false
  multi_az               = true

  storage_encrypted = true
  kms_key_id        = aws_kms_key.data.arn

  backup_retention_period   = 14
  copy_tags_to_snapshot     = true
  deletion_protection       = true
  skip_final_snapshot       = false
  final_snapshot_identifier = "voiz-pacer-db-final"

  iam_database_authentication_enabled = true
  auto_minor_version_upgrade          = true
  performance_insights_enabled        = true
  performance_insights_kms_key_id     = aws_kms_key.data.arn
  enabled_cloudwatch_logs_exports     = ["postgresql"]
  depends_on                          = [aws_cloudwatch_log_group.rds]
}

# DR: automated backups replicated in-country to Hyderabad.
resource "aws_kms_key" "data_dr" {
  #checkov:skip=CKV2_AWS_64:DR backup key, default policy for now; next sprint (SECURITY_AUDIT)
  provider            = aws.dr
  description         = "voiz-pacer DR backups"
  enable_key_rotation = true
}

resource "aws_db_instance_automated_backups_replication" "pacer_dr" {
  provider               = aws.dr
  source_db_instance_arn = aws_db_instance.pacer.arn
  kms_key_id             = aws_kms_key.data_dr.arn
  retention_period       = 7
}

# Security audit: enabled_cloudwatch_logs_exports makes RDS auto-create this group
# with NO retention and NO KMS. Postgres error lines can include the failing SQL,
# i.e. borrower rows: the 24-Nov log problem one layer down. Owning the group
# here (created before the instance) applies retention and the logs key.
resource "aws_cloudwatch_log_group" "rds" {
  #checkov:skip=CKV_AWS_338:30-day retention is deliberate DPDP minimisation (SECURITY_AUDIT)
  name              = "/aws/rds/instance/voiz-pacer-db/postgresql"
  retention_in_days = 30
  kms_key_id        = aws_kms_key.logs.arn
}

# Make TLS-only explicit instead of relying on the engine default, and keep
# statement text out of logs.
resource "aws_db_parameter_group" "pacer" {
  name   = "voiz-pacer-pg16"
  family = "postgres16"

  parameter {
    name  = "rds.force_ssl"
    value = "1"
  }
  parameter {
    name  = "log_statement"
    value = "none"
  }
  parameter {
    name  = "log_min_error_statement"
    value = "panic" # do not echo the failing SQL (may carry PII) on ordinary errors
  }
}
