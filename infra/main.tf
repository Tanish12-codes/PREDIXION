# VOIZ Pacer: production infrastructure (as deployed on 24-Nov-2026)
# ECS Fargate service + SQS dial queue + RDS Postgres + CloudWatch.
# The simulator's in-memory asyncio.Queue stands in for the SQS queue below,
# and the SQLite store stands in for RDS.

# Terraform/provider pins: versions.tf. Variables: variables.tf.

# ---------------------------------------------------------------- queue
resource "aws_sqs_queue" "dial_queue" {
  name                       = "voiz-pacer-dial-queue"
  visibility_timeout_seconds = 60
  message_retention_seconds  = 345600
}

# ---------------------------------------------------------------- database
# Security groups: network.tf. KMS: kms.tf.

# RDS: rds.tf.

# ---------------------------------------------------------------- logs
resource "aws_cloudwatch_log_group" "pacer" {
  name = "/ecs/voiz-pacer"
}

# IAM: iam.tf (separate execution and task roles). Secrets: secrets.tf.

# ---------------------------------------------------------------- ECS
resource "aws_ecs_cluster" "voiz" {
  name = "voiz"

  setting {
    name  = "containerInsights"
    value = "enabled"
  }
}

resource "aws_ecr_repository" "pacer" {
  name                 = "voiz-pacer"
  image_tag_mutability = "IMMUTABLE"

  image_scanning_configuration {
    scan_on_push = true
  }

  encryption_configuration {
    encryption_type = "KMS"
    kms_key         = aws_kms_key.data.arn
  }
}

resource "aws_ecs_task_definition" "pacer" {
  family                   = "voiz-pacer"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = 256
  memory                   = 512
  task_role_arn            = aws_iam_role.task.arn
  execution_role_arn       = aws_iam_role.execution.arn

  container_definitions = jsonencode([{
    name         = "pacer"
    image        = var.image_uri
    essential    = true
    user         = "10001:10001"
    linuxParameters = {
      initProcessEnabled = true
      capabilities       = { drop = ["ALL"] }
    }
    stopTimeout  = 30
    environment = [
      { name = "MAX_CONCURRENCY", value = "40" },
      { name = "RUN_SCHEDULER", value = "true" },
      { name = "DB_HOST", value = aws_db_instance.pacer.address },
      { name = "DB_NAME", value = "pacer" },
      { name = "SQS_QUEUE_URL", value = aws_sqs_queue.dial_queue.url },
    ]
    # Injected by the ECS agent at start via the execution role; never in env/state.
    secrets = [
      { name = "DB_PASSWORD", valueFrom = "${aws_db_instance.pacer.master_user_secret[0].secret_arn}:password::" },
      { name = "VENDOR_API_KEY", valueFrom = aws_secretsmanager_secret.vendor_api_key.arn },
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
        awslogs-region        = var.aws_region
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
    subnets          = var.private_subnet_ids
    assign_public_ip = false
    security_groups  = [aws_security_group.task.id]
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
