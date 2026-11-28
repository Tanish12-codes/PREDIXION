# Vendor API key. Terraform creates the container only; the value is set
# out-of-band (console/CLI by the on-call with break-glass access) so it never
# appears in state, code or CI logs. The old live key sat in
# plain text in the task definition and .env and must be treated as leaked
# and rotated with the vendor.
resource "aws_secretsmanager_secret" "vendor_api_key" {
  #checkov:skip=CKV2_AWS_57:vendor key rotates only in the vendor console; manual rotation is runbook step 0.1 (SECURITY_AUDIT)
  name                    = "voiz-pacer/vendor-api-key"
  kms_key_id              = aws_kms_key.data.arn
  recovery_window_in_days = 30
}
