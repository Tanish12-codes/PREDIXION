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
  visibility_timeout_seconds = 60    # still the 24-Nov value; fixed in the duplicate-calls change
  message_retention_seconds  = 43200 # 12 h: never carry yesterday's dials into today
  receive_wait_time_seconds  = 20    # long polling: fewer empty receives (cost)

  kms_master_key_id                 = aws_kms_key.data.arn
  kms_data_key_reuse_period_seconds = 300

  redrive_policy = jsonencode({
    deadLetterTargetArn = aws_sqs_queue.dial_dlq.arn
    maxReceiveCount     = 3
  })
}

resource "aws_sqs_queue_redrive_allow_policy" "dial_dlq" {
  queue_url = aws_sqs_queue.dial_dlq.id
  redrive_allow_policy = jsonencode({
    redrivePermission = "byQueue"
    sourceQueueArns   = [aws_sqs_queue.dial_queue.arn]
  })
}
