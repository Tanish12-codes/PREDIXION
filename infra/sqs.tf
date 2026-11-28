# Dial queue. Was: no SSE, no DLQ, 4-day retention.
# A dial item is only meaningful on the day it was scheduled; the DB (not the
# queue) is the source of truth, so the scheduler re-enqueues anything lost.
resource "aws_sqs_queue" "dial_dlq" {
  name                      = "voiz-pacer-dial-dlq"
  message_retention_seconds = 1209600 # 14 days, for investigation
  kms_master_key_id         = aws_kms_key.data.arn
}

resource "aws_sqs_queue" "dial_queue" {
  name                       = "voiz-pacer-dial-queue"
  # Was 60 s while a call can last 600 s (config.dial_timeout_s): the message
  # became visible mid-call, another task received it and dialed the borrower
  # again. 900 s = 600 s max call + 300 s for claim/DB writes/retry backoff.
  # The real guard against double dials is Lane A's atomic DB claim/lease; this
  # only stops SQS from manufacturing the duplicates. Chosen over a
  # ChangeMessageVisibility heartbeat: no extra code path that can fail
  # silently. Cost: a crashed task's item waits up to 15 min to reappear,
  # which lease expiry covers anyway. If max call length grows past ~10 min,
  # switch to the heartbeat (the task role already allows it).
  visibility_timeout_seconds = 900
  message_retention_seconds  = 43200 # 12 h: never carry yesterday's dials into today
  receive_wait_time_seconds  = 20    # long polling: fewer empty receives (cost)

  kms_master_key_id                 = aws_kms_key.data.arn
  kms_data_key_reuse_period_seconds = 300

  redrive_policy = jsonencode({
    deadLetterTargetArn = aws_sqs_queue.dial_dlq.arn
    maxReceiveCount     = 3
  })
}

# Security audit: refuse any non-TLS access to the queues (borrower ids in transit).
resource "aws_sqs_queue_policy" "tls_only" {
  for_each  = { dial = aws_sqs_queue.dial_queue, dlq = aws_sqs_queue.dial_dlq }
  queue_url = each.value.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Sid       = "DenyInsecureTransport"
      Effect    = "Deny"
      Principal = "*"
      Action    = "sqs:*"
      Resource  = each.value.arn
      Condition = { Bool = { "aws:SecureTransport" = "false" } }
    }]
  })
}

resource "aws_sqs_queue_redrive_allow_policy" "dial_dlq" {
  queue_url = aws_sqs_queue.dial_dlq.id
  redrive_allow_policy = jsonencode({
    redrivePermission = "byQueue"
    sourceQueueArns   = [aws_sqs_queue.dial_queue.arn]
  })
}
