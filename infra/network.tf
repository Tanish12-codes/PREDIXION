# Task SG: no ingress (the pacer only dials out). Egress HTTPS for AWS APIs /
# vendor API, and Postgres to the DB SG only.
resource "aws_security_group" "task" {
  name        = "voiz-pacer-task"
  description = "voiz-pacer ECS tasks"
  vpc_id      = var.vpc_id
}

resource "aws_vpc_security_group_egress_rule" "task_https" {
  security_group_id = aws_security_group.task.id
  description       = "HTTPS to AWS APIs and telephony vendor"
  ip_protocol       = "tcp"
  from_port         = 443
  to_port           = 443
  cidr_ipv4         = "0.0.0.0/0"
}

resource "aws_vpc_security_group_egress_rule" "task_db" {
  security_group_id            = aws_security_group.task.id
  description                  = "Postgres to RDS"
  ip_protocol                  = "tcp"
  from_port                    = 5432
  to_port                      = 5432
  referenced_security_group_id = aws_security_group.db.id
}

# DB SG: was 0.0.0.0/0 on 5432 (the VAPT vendor reached it from the internet).
# Now ingress only from the task SG; no egress needed.
resource "aws_security_group" "db" {
  name        = "voiz-pacer-db"
  description = "voiz-pacer RDS, reachable only from pacer tasks"
  vpc_id      = var.vpc_id
}

resource "aws_vpc_security_group_ingress_rule" "db_from_task" {
  security_group_id            = aws_security_group.db.id
  description                  = "Postgres from pacer tasks"
  ip_protocol                  = "tcp"
  from_port                    = 5432
  to_port                      = 5432
  referenced_security_group_id = aws_security_group.task.id
}
