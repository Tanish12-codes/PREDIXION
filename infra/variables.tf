variable "aws_region" {
  type    = string
  default = "ap-south-1"

  validation {
    condition     = contains(["ap-south-1", "ap-south-2"], var.aws_region)
    error_message = "Borrower data must stay in India: ap-south-1 or ap-south-2 only."
  }
}

variable "dr_region" {
  type    = string
  default = "ap-south-2"
}

variable "environment" {
  type    = string
  default = "prod"
}

variable "vpc_id" { type = string }

# Tasks and the database run in private subnets only (egress via NAT / VPC endpoints).
variable "private_subnet_ids" { type = list(string) }

# Image must be pinned by digest (preferred) or an immutable release tag.
# ":latest" meant nobody could say which code ran on 24-Nov.
variable "image_uri" {
  type        = string
  description = "e.g. <acct>.dkr.ecr.ap-south-1.amazonaws.com/voiz-pacer@sha256:<digest>"

  validation {
    condition     = !endswith(var.image_uri, ":latest") && (can(regex("@sha256:[0-9a-f]{64}$", var.image_uri)) || can(regex(":v[0-9]+[.][0-9]+[.][0-9]+$", var.image_uri)))
    error_message = "image_uri must be pinned by @sha256 digest or a vX.Y.Z tag, never :latest."
  }
}

# Where the paging alarms go (C5). e.g. [{ protocol = "https", endpoint = "<on-call webhook>" }]
variable "pager_endpoints" {
  type = list(object({
    protocol = string
    endpoint = string
  }))
  default = []

  validation {
    condition     = alltrue([for e in var.pager_endpoints : contains(["https", "email"], e.protocol)])
    error_message = "pager endpoints must be https (on-call tool) or email."
  }
}
