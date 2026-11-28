# Five alarms that would each have paged within 10 minutes on 24-Nov.
# Rationale, thresholds and the incident timeline they map to: docs/LANE_B_INFRA.md C5.

resource "aws_sns_topic" "page" {
  name              = "voiz-pacer-page"
  kms_master_key_id = aws_kms_key.data.arn
}

# Security audit: the topic had no subscriber, so every alarm paged nobody.
# Endpoints (on-call tool HTTPS webhook, or email) come from a variable, never
# hard-coded. An empty list is allowed (CI/validate) but means alarms page nobody:
# the prod tfvars must set it.
resource "aws_sns_topic_subscription" "page" {
  for_each  = { for e in var.pager_endpoints : e.endpoint => e }
  topic_arn = aws_sns_topic.page.arn
  protocol  = each.value.protocol
  endpoint  = each.value.endpoint
}

# ---- log-derived metrics (work with today's log lines, no code change)
resource "aws_cloudwatch_log_metric_filter" "dials" {
  name           = "voiz-pacer-dials"
  log_group_name = aws_cloudwatch_log_group.pacer.name
  pattern        = "\"dialing borrower=\""
  metric_transformation {
    name          = "Dials"
    namespace     = "VoizPacer"
    value         = "1"
    default_value = "0"
  }
}

# Needs one log line per vendor 429 from the dispatcher (interface request to Lane A).
resource "aws_cloudwatch_log_metric_filter" "vendor_429" {
  name           = "voiz-pacer-vendor-429"
  log_group_name = aws_cloudwatch_log_group.pacer.name
  pattern        = "\"vendor 429\""
  metric_transformation {
    name          = "Vendor429"
    namespace     = "VoizPacer"
    value         = "1"
    default_value = "0"
  }
}

# A1. Any dial outside 08:00-19:00 IST. Pages immediately (RBI FPC breach).
# Same Dials metric; actions are enabled only outside the window by the two
# schedules below, so this is independent of the code-side gate that failed.
resource "aws_cloudwatch_metric_alarm" "out_of_window_dial" {
  alarm_name          = "voiz-pacer-out-of-window-dial"
  namespace           = "VoizPacer"
  metric_name         = "Dials"
  statistic           = "Sum"
  period              = 60
  evaluation_periods  = 1
  threshold           = 0
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.page.arn]

  lifecycle {
    ignore_changes = [actions_enabled] # toggled by the schedules
  }
}

resource "aws_iam_role" "alarm_toggle" {
  name = "voiz-pacer-alarm-toggle"
  assume_role_policy = jsonencode({
    Version   = "2012-10-17"
    Statement = [{ Effect = "Allow", Principal = { Service = "scheduler.amazonaws.com" }, Action = "sts:AssumeRole" }]
  })
}

resource "aws_iam_role_policy" "alarm_toggle" {
  name = "toggle-out-of-window-alarm"
  role = aws_iam_role.alarm_toggle.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = ["cloudwatch:EnableAlarmActions", "cloudwatch:DisableAlarmActions"]
      Resource = aws_cloudwatch_metric_alarm.out_of_window_dial.arn
    }]
  })
}

resource "aws_scheduler_schedule" "arm_out_of_window" {
  #checkov:skip=CKV_AWS_297:payload is an alarm name and action flag, no borrower data (SECURITY_AUDIT)
  name                         = "voiz-pacer-arm-out-of-window"
  schedule_expression          = "cron(0 19 * * ? *)"
  schedule_expression_timezone = "Asia/Kolkata"

  flexible_time_window {
    mode = "OFF"
  }

  target {
    arn      = "arn:aws:scheduler:::aws-sdk:cloudwatch:enableAlarmActions"
    role_arn = aws_iam_role.alarm_toggle.arn
    input    = jsonencode({ AlarmNames = [aws_cloudwatch_metric_alarm.out_of_window_dial.alarm_name] })
  }
}

resource "aws_scheduler_schedule" "disarm_out_of_window" {
  #checkov:skip=CKV_AWS_297:payload is an alarm name and action flag, no borrower data (SECURITY_AUDIT)
  name                         = "voiz-pacer-disarm-out-of-window"
  schedule_expression          = "cron(0 8 * * ? *)"
  schedule_expression_timezone = "Asia/Kolkata"

  flexible_time_window {
    mode = "OFF"
  }

  target {
    arn      = "arn:aws:scheduler:::aws-sdk:cloudwatch:disableAlarmActions"
    role_arn = aws_iam_role.alarm_toggle.arn
    input    = jsonencode({ AlarmNames = [aws_cloudwatch_metric_alarm.out_of_window_dial.alarm_name] })
  }
}

# A2. Borrower PII in logs. Pages immediately (DPDP).
resource "aws_cloudwatch_metric_alarm" "pii_in_logs" {
  alarm_name          = "voiz-pacer-pii-in-logs"
  namespace           = "VoizPacer"
  metric_name         = "PiiPhoneInLogs"
  statistic           = "Sum"
  period              = 60
  evaluation_periods  = 1
  threshold           = 0
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.page.arn]
}

# A3. Backlog but not dialing: the "queue full, nothing stuck" symptom (slot leak).
# Fires when the queue holds > 50 items and fewer than 25 dials happened in 5 min,
# for 2 consecutive periods (10 min). Healthy post-fix rate is ~17 starts/min (C4).
resource "aws_cloudwatch_metric_alarm" "stalled_with_backlog" {
  alarm_name          = "voiz-pacer-stalled-with-backlog"
  evaluation_periods  = 2
  threshold           = 0
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.page.arn]

  metric_query {
    id          = "stalled"
    expression  = "IF(backlog > 50 AND dials < 25, 1, 0)"
    return_data = true
  }

  metric_query {
    id = "backlog"
    metric {
      namespace   = "AWS/SQS"
      metric_name = "ApproximateNumberOfMessagesVisible"
      dimensions  = { QueueName = aws_sqs_queue.dial_queue.name }
      period      = 300
      stat        = "Maximum"
    }
  }

  metric_query {
    id = "dials"
    metric {
      namespace   = "VoizPacer"
      metric_name = "Dials"
      period      = 300
      stat        = "Sum"
    }
  }
}

# A4. Vendor 429 storm: > 20 rejected starts in 5 min, 2 periods.
resource "aws_cloudwatch_metric_alarm" "vendor_429" {
  alarm_name          = "voiz-pacer-vendor-429-storm"
  namespace           = "VoizPacer"
  metric_name         = "Vendor429"
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 2
  threshold           = 20
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.page.arn]
}

# A5. Oldest dial item older than one visibility cycle (15 min): items are not
# consumed, or redelivered in a loop.
resource "aws_cloudwatch_metric_alarm" "queue_age" {
  alarm_name          = "voiz-pacer-queue-oldest-age"
  namespace           = "AWS/SQS"
  metric_name         = "ApproximateAgeOfOldestMessage"
  dimensions          = { QueueName = aws_sqs_queue.dial_queue.name }
  statistic           = "Maximum"
  period              = 300
  evaluation_periods  = 2
  threshold           = 900
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.page.arn]
}

# Ticket, not page: anything landing in the DLQ.
resource "aws_cloudwatch_metric_alarm" "dlq" {
  alarm_name          = "voiz-pacer-dlq-not-empty"
  namespace           = "AWS/SQS"
  metric_name         = "ApproximateNumberOfMessagesVisible"
  dimensions          = { QueueName = aws_sqs_queue.dial_dlq.name }
  statistic           = "Maximum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 0
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
}
