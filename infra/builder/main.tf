variable "account_id" {
  type = string
  validation {
    condition     = can(regex("^[0-9]{12}$", var.account_id))
    error_message = "Provide the reviewed sandbox account."
  }
}
variable "base_ami" {
  type = string
  validation {
    condition     = can(regex("^ami-[0-9a-f]{17}$", var.base_ami))
    error_message = "Pin a Canonical Ubuntu 24.04 image."
  }
}
variable "subnet_id" {
  type = string
  validation {
    condition     = can(regex("^subnet-[0-9a-f]{17}$", var.subnet_id))
    error_message = "Use the staging subnet ID."
  }
}
variable "security_group_id" {
  type = string
  validation {
    condition     = can(regex("^sg-[0-9a-f]{17}$", var.security_group_id))
    error_message = "Use the staging security group ID."
  }
}
variable "bucket" {
  type = string
  validation {
    condition     = can(regex("^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$", var.bucket))
    error_message = "Use the staging bucket name without a URL or path."
  }
}
variable "bundle_sha256" {
  type = string
  validation {
    condition     = can(regex("^[0-9a-f]{64}$", var.bundle_sha256))
    error_message = "Pin the reviewed lowercase SHA-256 digest."
  }
}
locals {
  bundle = "/bundle/flight.tar.gz"
  tags = {
    Project      = "ResilienceLab"
    Purpose      = "ImageBuilder"
    BuildScope   = var.subnet_id
    BundleSHA256 = var.bundle_sha256
  }
}

data "aws_ami" "ubuntu" {
  owners = ["099720109477"]
  filter {
    name   = "image-id"
    values = [var.base_ami]
  }
  filter {
    name   = "name"
    values = ["ubuntu/images/hvm-ssd-gp3/ubuntu-noble-24.04-amd64-server-*"]
  }
  filter {
    name   = "architecture"
    values = ["x86_64"]
  }
  filter {
    name   = "state"
    values = ["available"]
  }
}

resource "aws_s3_object" "bundle" {
  bucket                 = var.bucket
  key                    = "flight.tar.gz"
  source                 = local.bundle
  source_hash            = filesha256(local.bundle)
  server_side_encryption = "AES256"
  lifecycle {
    precondition {
      condition     = filesha256(local.bundle) == var.bundle_sha256
      error_message = "Bundle checksum mismatch. Review the rebuilt archive before planning."
    }
  }
}

resource "aws_instance" "builder" {
  ami                                  = data.aws_ami.ubuntu.id
  instance_type                        = "t3.micro"
  subnet_id                            = var.subnet_id
  vpc_security_group_ids               = [var.security_group_id]
  associate_public_ip_address          = false
  instance_initiated_shutdown_behavior = "stop"
  user_data_replace_on_change          = true
  user_data                            = templatefile("${path.module}/bootstrap.py.tftpl", { bucket = var.bucket, sha = var.bundle_sha256 })
  metadata_options {
    http_endpoint               = "enabled"
    http_tokens                 = "required"
    http_put_response_hop_limit = 1
  }
  credit_specification {
    cpu_credits = "standard"
  }
  root_block_device {
    volume_size           = 8
    volume_type           = "gp3"
    encrypted             = true
    delete_on_termination = true
  }
  tags        = local.tags
  volume_tags = local.tags
  depends_on  = [aws_s3_object.bundle]
}

output "builder_id" {
  value = aws_instance.builder.id
}
