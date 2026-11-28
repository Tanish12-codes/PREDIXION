# Remote state (security audit). Without a backend, state lands on whoever ran
# `terraform apply`: unencrypted, unlocked, and holding resource ARNs, endpoints
# and (for any non-managed secret) values. Partial config: bucket/table names are
# supplied per environment with -backend-config, never committed.
#   terraform init -backend-config=env/prod.s3.tfbackend
# The bucket lives in ap-south-1 with SSE-KMS, versioning, public access blocked
# and a lock table; it is created once by a bootstrap stack, not by this one.
terraform {
  backend "s3" {
    region  = "ap-south-1"
    encrypt = true
    key     = "voiz-pacer/terraform.tfstate"
  }
}
