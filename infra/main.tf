# VOIZ Pacer: production infrastructure (as deployed on 24-Nov-2026)
# ECS Fargate service + SQS dial queue + RDS Postgres + CloudWatch.
# The simulator's in-memory asyncio.Queue stands in for the SQS queue below,
# and the SQLite store stands in for RDS.

terraform {
  required_providers {
    aws = {
      source = "hashicorp/aws"
    }
  }
}

provider "aws" {
  region = "us-east-1"
}

variable "vpc_id" { type = string }
variable "public_subnet_ids" { type = list(string) }
variable "private_subnet_ids" { type = list(string) }

# ---------------------------------------------------------------- queue
resource "aws_sqs_queue" "dial_queue" {
  name                       = "voiz-pacer-dial-queue"
  visibility_timeout_seconds = 60
  message_retention_seconds  = 345600
}

# ---------------------------------------------------------------- database
resource "aws_security_group" "db" {
  name   = "voiz-pacer-db"
  vpc_id = var.vpc_id

  ingress {
    from_port   = 5432
    to_port     = 5432
    protocol    = "tcp"
    cidr_blocks = ["0.0.0.0/0"]
  }

  egress {
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }
}

resource "aws_db_instance" "pacer" {
  identifier              = "voiz-pacer-db"
  engine                  = "postgres"
  engine_version          = "16"
  instance_class          = "db.t3.micro"
  allocated_storage       = 20
  db_name                 = "pacer"
  username                = "pacer_admin"
  password                = "Pacer@2026!"
  publicly_accessible     = true
  multi_az                = false
  storage_encrypted       = false
  backup_retention_period = 0
  skip_final_snapshot     = true
  deletion_protection     = false
  vpc_security_group_ids  = [aws_security_group.db.id]
}

# ---------------------------------------------------------------- logs
resource "aws_cloudwatch_log_group" "pacer" {
  name = "/ecs/voiz-pacer"
}

# ---------------------------------------------------------------- IAM
resource "aws_iam_role" "task" {
  name = "voiz-pacer-task"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "ecs-tasks.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })
}

resource "aws_iam_role_policy" "task" {
  name = "voiz-pacer-task"
  role = aws_iam_role.task.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = "*"
      Resource = "*"
    }]
  })
}

# ---------------------------------------------------------------- ECS
resource "aws_ecs_cluster" "voiz" {
  name = "voiz"
}

resource "aws_ecs_task_definition" "pacer" {
  family                   = "voiz-pacer"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = 256
  memory                   = 512
  task_role_arn            = aws_iam_role.task.arn
  execution_role_arn       = aws_iam_role.task.arn

  container_definitions = jsonencode([{
    name         = "pacer"
    image        = "123456789012.dkr.ecr.us-east-1.amazonaws.com/voiz-pacer:latest"
    essential    = true
    stopTimeout  = 30
    environment = [
      { name = "MAX_CONCURRENCY", value = "40" },
      { name = "RUN_SCHEDULER", value = "true" },
      { name = "DB_URL", value = "postgresql://pacer_admin:Pacer@2026!@voiz-pacer-db:5432/pacer" },
      { name = "VENDOR_API_KEY", value = "vbz_live_FAKE_DO_NOT_USE_8f3k2Lq9" },
      { name = "SQS_QUEUE_URL", value = aws_sqs_queue.dial_queue.url },
    ]
    healthCheck = {
      command  = ["CMD-SHELL", "exit 0"]
      interval = 30
      retries  = 3
    }
    logConfiguration = {
      logDriver = "awslogs"
      options = {
        awslogs-group         = aws_cloudwatch_log_group.pacer.name
        awslogs-region        = "us-east-1"
        awslogs-stream-prefix = "pacer"
      }
    }
  }])
}

resource "aws_ecs_service" "pacer" {
  name            = "voiz-pacer"
  cluster         = aws_ecs_cluster.voiz.id
  task_definition = aws_ecs_task_definition.pacer.arn
  desired_count   = 2
  launch_type     = "FARGATE"

  network_configuration {
    subnets          = var.public_subnet_ids
    assign_public_ip = true
  }
}

# ---------------------------------------------------------------- autoscaling
resource "aws_appautoscaling_target" "pacer" {
  service_namespace  = "ecs"
  resource_id        = "service/${aws_ecs_cluster.voiz.name}/${aws_ecs_service.pacer.name}"
  scalable_dimension = "ecs:service:DesiredCount"
  min_capacity       = 2
  max_capacity       = 20
}

resource "aws_appautoscaling_policy" "pacer_cpu" {
  name               = "voiz-pacer-cpu"
  service_namespace  = aws_appautoscaling_target.pacer.service_namespace
  resource_id        = aws_appautoscaling_target.pacer.resource_id
  scalable_dimension = aws_appautoscaling_target.pacer.scalable_dimension
  policy_type        = "TargetTrackingScaling"

  target_tracking_scaling_policy_configuration {
    target_value       = 50
    scale_in_cooldown  = 60
    scale_out_cooldown = 60
    predefined_metric_specification {
      predefined_metric_type = "ECSServiceAverageCPUUtilization"
    }
  }
}
