mock_provider "aws" {}

variables {
  account_id        = "123456789012"
  base_ami          = "ami-0123456789abcdef0"
  subnet_id         = "subnet-0123456789abcdef0"
  security_group_id = "sg-0123456789abcdef0"
  bucket            = "example-test-bucket"
  bundle_sha256     = filesha256("/bundle/flight.tar.gz")
}

run "private_builder" {
  command = plan
  assert {
    condition     = aws_instance.builder.instance_type == "t3.micro" && !aws_instance.builder.associate_public_ip_address && aws_instance.builder.metadata_options[0].http_tokens == "required" && aws_instance.builder.credit_specification[0].cpu_credits == "standard" && aws_instance.builder.instance_initiated_shutdown_behavior == "stop"
    error_message = "Builder must be private with IMDSv2 and bounded CPU credits."
  }
  assert {
    condition     = aws_instance.builder.root_block_device[0].encrypted && aws_instance.builder.root_block_device[0].volume_size == 8 && aws_instance.builder.root_block_device[0].delete_on_termination && aws_instance.builder.tags.BuildScope == var.subnet_id && !contains(keys(aws_instance.builder.tags), "ChaosEligible")
    error_message = "Unexpected storage or scope."
  }
}

run "reject_tampered_bundle" {
  command = plan
  variables {
    bundle_sha256 = "0000000000000000000000000000000000000000000000000000000000000000"
  }
  expect_failures = [aws_s3_object.bundle]
}

run "reject_bucket_path" {
  command = plan
  variables {
    bucket = "other.example/path"
  }
  expect_failures = [var.bucket]
}
