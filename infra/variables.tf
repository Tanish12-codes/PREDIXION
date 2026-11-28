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
