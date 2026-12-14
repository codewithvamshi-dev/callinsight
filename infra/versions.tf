terraform {
  required_version = ">= 1.5.0"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 5.60"
    }
    archive = {
      source  = "hashicorp/archive"
      version = "~> 2.4"
    }
    random = {
      source  = "hashicorp/random"
      version = "~> 3.6"
    }
  }

  # State is local by default so that `terraform apply` works with nothing but
  # AWS credentials. For anything shared, move it to S3 + DynamoDB locking:
  #
  # backend "s3" {
  #   bucket         = "my-tfstate-bucket"
  #   key            = "callinsight/terraform.tfstate"
  #   region         = "us-east-1"
  #   dynamodb_table = "my-tfstate-locks"
  #   encrypt        = true
  # }
}

provider "aws" {
  region = var.aws_region

  default_tags {
    tags = {
      Project     = var.project_name
      Environment = var.environment
      ManagedBy   = "terraform"
      Owner       = var.owner_tag
    }
  }
}

data "aws_caller_identity" "current" {}
data "aws_region" "current" {}

locals {
  account_id = data.aws_caller_identity.current.account_id
  region     = data.aws_region.current.name
  name       = "${var.project_name}-${var.environment}"
  data_bucket_name = coalesce(
    var.data_bucket_name_override,
    "${local.name}-data-${data.aws_caller_identity.current.account_id}-${var.aws_region}"
  )
}
