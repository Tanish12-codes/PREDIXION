# ---------------------------------------------------------------- cluster + image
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

# ---------------------------------------------------------------- capacity model
# The trunk has 40 licensed channels and 30 call starts/min (pacer/telephony.py).
# That budget belongs to the SERVICE, not to each task. On 24-Nov every task read
# MAX_CONCURRENCY=40 and CPU autoscaling went 2 -> 6 tasks: 240 "channels" against
# 40 real ones, i.e. a 429 storm. The pacer now enforces the budget trunk-wide
# through the shared store (REPORT D5), so each dialer is given the whole figure.
locals {
  trunk_channels = 40
  dialer_tasks   = 2
  # The pacer now enforces channels and starts as ONE trunk-wide budget held in
  # the DB (channel count derived from call leases; shared start log), so every
  # dialer is given the WHOLE trunk figure, not a share. No static split: a dead
  # dialer no longer halves capacity, and a deploy's old+new tasks cannot
  # oversubscribe the trunk (was 2x during rollouts with maximum_percent=200).
  trunk_starts_per_min = 28 # 2 below the vendor's 30: clock-skew headroom

  # Requirements the business may change: one line each, validated at task start
  # by pacer/main.py config_from_env (a bad value fails the deploy, the circuit
  # breaker rolls back, no call is placed under a wrong rule).
  # Window is IST (RBI FPC), end exclusive. DIAL_TIMEOUT_S is the hard cap on one
  # call. LAST_START_BUFFER_S=600 means the whole call must fit in the window;
  # 0 means only the start time must (the 18:58 -> 19:04 question).
  calling_rules = [
    { name = "WINDOW_START", value = "08:00" },
    { name = "WINDOW_END", value = "19:00" },
    { name = "DIAL_TIMEOUT_S", value = "600" },
    { name = "LAST_START_BUFFER_S", value = "600" },
  ]

  # Deployment-shape guard (pacer/main.py check_topology). This stack is the
  # shared-store shape (2 dialers + 1 scheduler), which is only safe once the
  # store is RDS/SQS-backed. Until those adapters exist the tasks refuse to start
  # instead of running as disconnected in-memory pacers that look healthy.
  topology_env = [
    { name = "STORE_BACKEND", value = "rds" },
    { name = "DIALER_TASKS", value = tostring(local.dialer_tasks) },
  ]

  base_env = [
    { name = "DB_HOST", value = aws_db_instance.pacer.address },
    { name = "DB_NAME", value = "pacer" },
    { name = "SQS_QUEUE_URL", value = aws_sqs_queue.dial_queue.url },
  ]
  secrets = [
    { name = "DB_PASSWORD", valueFrom = "${aws_db_instance.pacer.master_user_secret[0].secret_arn}:password::" },
    { name = "VENDOR_API_KEY", valueFrom = aws_secretsmanager_secret.vendor_api_key.arn },
  ]
}

# One task definition per role so the scheduler can never be multiplied by
# scaling the dialers (24-Nov: RUN_SCHEDULER=true on all 6 tasks).
locals {
  roles = {
    dialer    = { run_scheduler = "false", max_concurrency = tostring(local.trunk_channels), starts = tostring(local.trunk_starts_per_min) }
    scheduler = { run_scheduler = "true", max_concurrency = "0", starts = "0" }
  }
}

resource "aws_ecs_task_definition" "pacer" {
  for_each = local.roles

  family                   = "voiz-pacer-${each.key}"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = 256
  memory                   = 512
  task_role_arn            = aws_iam_role.task.arn
  execution_role_arn       = aws_iam_role.execution.arn

  runtime_platform {
    operating_system_family = "LINUX"
    cpu_architecture        = "ARM64"
  }

  container_definitions = jsonencode([{
    name      = "pacer"
    image     = var.image_uri
    essential = true
    user      = "10001:10001"
    linuxParameters = {
      initProcessEnabled = true
      capabilities       = { drop = ["ALL"] }
    }
    # Fargate maximum. main.py drains for DRAIN_TIMEOUT_S=110 and exits before
    # SIGKILL. Calls up to 600 s cannot fit, so dialers hold task scale-in
    # protection while calls are live (pacer/shutdown.py): ECS then only stops
    # idle tasks for scale-in/deploys. Hard kills (AZ loss, OOM) still happen;
    # Lane A's lease expiry returns those borrowers to pending.
    stopTimeout = 120
    environment = concat(local.base_env, local.calling_rules, local.topology_env, [
      { name = "RUN_SCHEDULER", value = each.value.run_scheduler },
      { name = "MAX_CONCURRENCY", value = each.value.max_concurrency },
      { name = "VENDOR_START_LIMIT", value = each.value.starts },
    ])
    secrets = local.secrets
    # Was "exit 0": green all day while no slot was free.
    healthCheck = {
      command     = ["CMD", "python", "-m", "pacer.health"]
      interval    = 30
      timeout     = 5
      retries     = 3
      startPeriod = 60
    }
    logConfiguration = {
      logDriver = "awslogs"
      options = {
        awslogs-group         = aws_cloudwatch_log_group.pacer.name
        awslogs-region        = var.aws_region
        awslogs-stream-prefix = each.key
      }
    }
  }])
}

# ---------------------------------------------------------------- services
# Dialers: FIXED count. No CPU autoscaling: CPU is not the bottleneck (the trunk
# is), and adding tasks only added channels the trunk does not have. Scale by
# changing trunk_channels/dialer_tasks deliberately, outside the calling window.
resource "aws_ecs_service" "dialer" {
  name            = "voiz-pacer-dialer"
  cluster         = aws_ecs_cluster.voiz.id
  task_definition = aws_ecs_task_definition.pacer["dialer"].arn
  desired_count   = local.dialer_tasks
  launch_type     = "FARGATE"

  # Never drop below the full dialer count during a deploy; new tasks start
  # first, old ones are replaced only once idle (task protection) and drained.
  deployment_minimum_healthy_percent = 100
  deployment_maximum_percent         = 200
  deployment_circuit_breaker {
    enable   = true
    rollback = true
  }

  network_configuration {
    subnets          = var.private_subnet_ids
    assign_public_ip = false
    security_groups  = [aws_security_group.task.id]
  }
}

# Exactly one scheduler. Lane A's atomic claim makes a duplicate harmless, but
# there is no reason to run two.
resource "aws_ecs_service" "scheduler" {
  name            = "voiz-pacer-scheduler"
  cluster         = aws_ecs_cluster.voiz.id
  task_definition = aws_ecs_task_definition.pacer["scheduler"].arn
  desired_count   = 1
  launch_type     = "FARGATE"

  # Stop the old scheduler before starting the new one: never two at once.
  deployment_minimum_healthy_percent = 0
  deployment_maximum_percent         = 100
  deployment_circuit_breaker {
    enable   = true
    rollback = true
  }

  network_configuration {
    subnets          = var.private_subnet_ids
    assign_public_ip = false
    security_groups  = [aws_security_group.task.id]
  }
}

# Removed: aws_appautoscaling_target/policy "pacer" (CPU target 50 %, 2..20 tasks,
# 60 s scale-in cooldown). See docs/LANE_B_INFRA.md C1/C4.
