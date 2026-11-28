terraform {
  required_version = ">= 1.6.0, < 2.0.0"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 5.60"
    }
  }
}

# Primary region: Mumbai. Borrower PII (names, mobiles, amounts) must stay in
# India (DPDP Act 2023; RBI data-localisation expectations for regulated
# entities' outsourced processing). us-east-1 was a residency breach.
provider "aws" {
  region = var.aws_region

  default_tags {
    tags = {
      service     = "voiz-pacer"
      environment = var.environment
      data_class  = "borrower-pii"
    }
  }
}

# DR region: Hyderabad (in-country). Used for cross-region snapshot copy and
# a pilot-light stack; see docs/LANE_B_INFRA.md.
provider "aws" {
  alias  = "dr"
  region = var.dr_region
}
