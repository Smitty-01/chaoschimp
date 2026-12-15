mock_provider "aws" {}

variables {
  operator_role   = "ExampleOperator"
  operator_cidr   = "192.0.2.42/32"
  ami_id          = "ami-0123456789abcdef0"
  account_id      = "123456789012"
  certificate_arn = "arn:aws:acm:ap-south-1:123456789012:certificate/00000000-0000-0000-0000-000000000000"
}

run "default_sandbox" {
  command = plan
  assert {
    condition     = aws_launch_template.flight.instance_type == "t3.micro" && aws_launch_template.flight.credit_specification[0].cpu_credits == "standard" && length(aws_launch_template.flight.iam_instance_profile) == 0 && length(aws_launch_template.flight.block_device_mappings) == 1
    error_message = "Unexpected instance costs, credentials or storage."
  }
  assert {
    condition     = alltrue([for tag in aws_autoscaling_group.flight.tag : tag.propagate_at_launch]) && length(aws_autoscaling_group.flight.tag) == 4
    error_message = "The four sandbox scope tags must propagate to instances."
  }
  assert {
    condition     = aws_autoscaling_group.flight.min_size == 2 && aws_autoscaling_group.flight.desired_capacity == 2 && aws_autoscaling_group.flight.max_size == 2 && length(aws_subnet.private) == 2 && alltrue([for s in aws_subnet.private : !s.map_public_ip_on_launch])
    error_message = "Capacity must stay at two private replicas."
  }
  assert {
    condition     = length(aws_iam_role.fis) == 0 && length(aws_fis_experiment_template.loss) == 0 && aws_cloudwatch_metric_alarm.capacity.threshold == 1 && aws_cloudwatch_metric_alarm.capacity.treat_missing_data == "breaching"
    error_message = "FIS must be opt-in and missing data must trip the alarm."
  }
  assert {
    condition     = aws_lb_listener.https.port == 443 && aws_vpc_security_group_ingress_rule.operator.cidr_ipv4 == var.operator_cidr && aws_launch_template.flight.metadata_options[0].http_tokens == "required"
    error_message = "Unexpected network or metadata configuration."
  }
}

run "optional_fis" {
  command = plan
  variables {
    enable_fis = true
  }
  assert {
    condition     = one(aws_fis_experiment_template.loss[0].target).selection_mode == "COUNT(1)" && length(one(aws_fis_experiment_template.loss[0].target).resource_tag) == 4 && one(aws_fis_experiment_template.loss[0].action).action_id == "aws:ec2:terminate-instances" && one(aws_fis_experiment_template.loss[0].stop_condition).source == "aws:cloudwatch:alarm"
    error_message = "Only one tagged instance, one action and one stop alarm are allowed."
  }
}

run "reject_world" {
  command = plan
  variables {
    operator_cidr = "0.0.0.0/0"
  }
  expect_failures = [var.operator_cidr]
}

run "reject_foreign_certificate" {
  command = plan
  variables {
    certificate_arn = "arn:aws:acm:ap-south-1:999999999999:certificate/00000000-0000-0000-0000-000000000000"
  }
  expect_failures = [aws_lb_listener.https]
}
