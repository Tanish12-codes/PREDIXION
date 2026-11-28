resource "aws_db_subnet_group" "pacer" {
  name       = "voiz-pacer-db"
  subnet_ids = var.private_subnet_ids
}

resource "aws_db_instance" "pacer" {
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
}

# DR: automated backups replicated in-country to Hyderabad.
resource "aws_kms_key" "data_dr" {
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
