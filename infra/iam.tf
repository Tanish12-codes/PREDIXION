data "aws_iam_policy_document" "ecs_tasks_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["ecs-tasks.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [local.account_id]
    }
  }
}

# ---- Execution role: used by the ECS agent to pull the image, write logs and
# inject secrets. The application code never holds these permissions.
resource "aws_iam_role" "execution" {
  name               = "voiz-pacer-execution"
  assume_role_policy = data.aws_iam_policy_document.ecs_tasks_assume.json
}

resource "aws_iam_role_policy_attachment" "execution_managed" {
  role       = aws_iam_role.execution.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AmazonECSTaskExecutionRolePolicy"
}

data "aws_iam_policy_document" "execution_secrets" {
  statement {
    sid     = "ReadPacerSecrets"
    actions = ["secretsmanager:GetSecretValue"]
    resources = [
      aws_secretsmanager_secret.vendor_api_key.arn,
      aws_db_instance.pacer.master_user_secret[0].secret_arn,
    ]
  }
  statement {
    sid       = "DecryptPacerSecrets"
    actions   = ["kms:Decrypt"]
    resources = [aws_kms_key.data.arn]
  }
}

resource "aws_iam_role_policy" "execution_secrets" {
  name   = "read-pacer-secrets"
  role   = aws_iam_role.execution.id
  policy = data.aws_iam_policy_document.execution_secrets.json
}

# ---- Task role: what the pacer process itself may do. Was Action="*" on "*".
resource "aws_iam_role" "task" {
  name               = "voiz-pacer-task"
  assume_role_policy = data.aws_iam_policy_document.ecs_tasks_assume.json
}

data "aws_iam_policy_document" "task" {
  statement {
    sid = "DialQueue"
    actions = [
      "sqs:ReceiveMessage",
      "sqs:DeleteMessage",
      "sqs:ChangeMessageVisibility",
      "sqs:SendMessage",
      "sqs:GetQueueAttributes",
    ]
    resources = [aws_sqs_queue.dial_queue.arn]
  }
  statement {
    sid       = "QueueKey"
    actions   = ["kms:Decrypt", "kms:GenerateDataKey"]
    resources = [aws_kms_key.data.arn]
  }
  statement {
    sid       = "RdsIamAuth"
    actions   = ["rds-db:connect"]
    resources = ["arn:aws:rds-db:${local.region}:${local.account_id}:dbuser:${aws_db_instance.pacer.resource_id}/pacer_app"]
  }
  # Scale-in protection while calls are in flight (C3). Only tasks in our cluster.
  statement {
    sid       = "TaskProtection"
    actions   = ["ecs:UpdateTaskProtection", "ecs:GetTaskProtection"]
    resources = ["arn:aws:ecs:${local.region}:${local.account_id}:task/voiz/*"]
  }
  # Custom metrics (dials, 429s, in_flight, out-of-window) for alarms (C5).
  statement {
    sid       = "PacerMetrics"
    actions   = ["cloudwatch:PutMetricData"]
    resources = ["*"]
    condition {
      test     = "StringEquals"
      variable = "cloudwatch:namespace"
      values   = ["VoizPacer"]
    }
  }
}

resource "aws_iam_role_policy" "task" {
  name   = "voiz-pacer-task"
  role   = aws_iam_role.task.id
  policy = data.aws_iam_policy_document.task.json
}
