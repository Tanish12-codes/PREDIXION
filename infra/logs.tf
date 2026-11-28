# Was: no retention (Finance's growing bill), no KMS, and raw logs with
# borrower names/mobiles/amounts exported to the lender (DPO, 25-Nov).
# Lane A masks PII in code (logging_utils); this is defence in depth.
resource "aws_cloudwatch_log_group" "pacer" {
  #checkov:skip=CKV_AWS_338:30-day retention is deliberate DPDP minimisation; audit trail lives in RDS (SECURITY_AUDIT)
  name              = "/ecs/voiz-pacer"
  retention_in_days = 30 # operational logs; audit evidence lives in RDS call_attempts
  kms_key_id        = aws_kms_key.logs.arn
}

# Any 10-digit Indian mobile (6-9 prefix) in a log line is a PII leak:
# counts feed the "PII in logs" alarm (C5), which pages immediately.
resource "aws_cloudwatch_log_metric_filter" "pii_phone" {
  name           = "voiz-pacer-pii-phone"
  log_group_name = aws_cloudwatch_log_group.pacer.name
  # Written out instead of [0-9]{9}: CloudWatch filter regex supports only a
  # subset of syntax, so avoid relying on {n} quantifiers. Masked numbers
  # (XXXXXX8159) have 4 digits and never match.
  pattern = "%[6-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]%"

  metric_transformation {
    name          = "PiiPhoneInLogs"
    namespace     = "VoizPacer"
    value         = "1"
    default_value = "0"
  }
}

# Log access for humans: read-only, this group only. Lender exports go through
# a reviewed, masked extract, never raw log-group access.
data "aws_iam_policy_document" "log_reader" {
  statement {
    actions = [
      "logs:GetLogEvents",
      "logs:FilterLogEvents",
      "logs:StartQuery",
      "logs:GetQueryResults",
      "logs:DescribeLogStreams",
    ]
    resources = ["${aws_cloudwatch_log_group.pacer.arn}:*"]
  }
  statement {
    actions   = ["kms:Decrypt"]
    resources = [aws_kms_key.logs.arn]
  }
}

resource "aws_iam_policy" "log_reader" {
  name   = "voiz-pacer-log-reader"
  policy = data.aws_iam_policy_document.log_reader.json
}
