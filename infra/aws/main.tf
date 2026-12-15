variable "account_id" {
  type = string
  validation {
    condition     = can(regex("^[0-9]{12}$", var.account_id))
    error_message = "Supply the dedicated 12-digit sandbox account."
  }
}

variable "operator_cidr" {
  type = string
  validation {
    condition     = can(cidrnetmask(var.operator_cidr)) && endswith(var.operator_cidr, "/32") && var.operator_cidr != "0.0.0.0/32"
    error_message = "Only a single operator IPv4 /32 is allowed."
  }
}

variable "certificate_arn" {
  type = string
  validation {
    condition     = can(regex("^arn:aws:acm:ap-south-1:[0-9]{12}:certificate/[0-9a-f-]{36}$", var.certificate_arn))
    error_message = "Supply an existing ACM certificate ARN for Mumbai."
  }
}

variable "ami_id" {
  type = string
  validation {
    condition     = can(regex("^ami-[a-f0-9]{17}$", var.ami_id))
    error_message = "Supply a reviewed, prebuilt x86-64 flight AMI."
  }
}

variable "operator_role" {
  type = string
  validation {
    condition     = can(regex("^[A-Za-z0-9+=,.@_-]{1,64}$", var.operator_role))
    error_message = "Supply a specific sandbox IAM role name without a path."
  }
}

variable "enable_fis" {
  type    = bool
  default = false
}

locals {
  name     = "resiliencelab-sandbox"
  zones    = { "ap-south-1a" = 0, "ap-south-1b" = 1 }
  common   = { Project = "ResilienceLab", Environment = "sandbox" }
  eligible = merge(local.common, { ChaosEligible = "true", LabGroup = local.name })
}

resource "aws_vpc" "lab" {
  cidr_block           = "10.86.0.0/16"
  enable_dns_hostnames = true
  tags                 = { Name = local.name }
}

resource "aws_subnet" "public" {
  for_each          = local.zones
  vpc_id            = aws_vpc.lab.id
  availability_zone = each.key
  cidr_block        = cidrsubnet(aws_vpc.lab.cidr_block, 8, each.value)
}

resource "aws_subnet" "private" {
  for_each                = local.zones
  vpc_id                  = aws_vpc.lab.id
  availability_zone       = each.key
  cidr_block              = cidrsubnet(aws_vpc.lab.cidr_block, 8, each.value + 10)
  map_public_ip_on_launch = false
}

resource "aws_internet_gateway" "public" {
  vpc_id = aws_vpc.lab.id
}

resource "aws_route_table" "public" {
  vpc_id = aws_vpc.lab.id
  route {
    cidr_block = "0.0.0.0/0"
    gateway_id = aws_internet_gateway.public.id
  }
}

resource "aws_route_table_association" "public" {
  for_each       = aws_subnet.public
  subnet_id      = each.value.id
  route_table_id = aws_route_table.public.id
}

resource "aws_security_group" "edge" {
  name   = "${local.name}-edge"
  vpc_id = aws_vpc.lab.id
}

resource "aws_security_group" "flight" {
  name   = "${local.name}-flight"
  vpc_id = aws_vpc.lab.id
}

resource "aws_vpc_security_group_ingress_rule" "operator" {
  security_group_id = aws_security_group.edge.id
  cidr_ipv4         = var.operator_cidr
  ip_protocol       = "tcp"
  from_port         = 443
  to_port           = 443
}

resource "aws_vpc_security_group_egress_rule" "to_app" {
  security_group_id            = aws_security_group.edge.id
  referenced_security_group_id = aws_security_group.flight.id
  ip_protocol                  = "tcp"
  from_port                    = 8000
  to_port                      = 8000
}

resource "aws_vpc_security_group_ingress_rule" "from_alb" {
  security_group_id            = aws_security_group.flight.id
  referenced_security_group_id = aws_security_group.edge.id
  ip_protocol                  = "tcp"
  from_port                    = 8000
  to_port                      = 8000
}

resource "aws_lb" "lab" {
  name                       = local.name
  internal                   = false
  load_balancer_type         = "application"
  subnets                    = values(aws_subnet.public)[*].id
  security_groups            = [aws_security_group.edge.id]
  drop_invalid_header_fields = true
  depends_on                 = [aws_route_table_association.public]
}

resource "aws_lb_target_group" "flight" {
  name                 = local.name
  vpc_id               = aws_vpc.lab.id
  port                 = 8000
  protocol             = "HTTP"
  target_type          = "instance"
  deregistration_delay = 10
  health_check {
    path                = "/health/ready"
    matcher             = "200"
    interval            = 5
    timeout             = 2
    healthy_threshold   = 2
    unhealthy_threshold = 2
  }
}

resource "aws_lb_listener" "https" {
  load_balancer_arn = aws_lb.lab.arn
  port              = 443
  protocol          = "HTTPS"
  certificate_arn   = var.certificate_arn
  ssl_policy        = "ELBSecurityPolicy-TLS13-1-2-2021-06"
  default_action {
    type             = "forward"
    target_group_arn = aws_lb_target_group.flight.arn
  }
  lifecycle {
    precondition {
      condition     = split(":", var.certificate_arn)[4] == var.account_id
      error_message = "The certificate must belong to this sandbox."
    }
  }
}

data "aws_ami" "flight" {
  owners = [var.account_id]
  filter {
    name   = "image-id"
    values = [var.ami_id]
  }
  filter {
    name   = "tag:Project"
    values = ["ResilienceLab"]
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

resource "aws_launch_template" "flight" {
  name          = local.name
  image_id      = data.aws_ami.flight.id
  instance_type = "t3.micro"
  credit_specification {
    cpu_credits = "standard"
  }
  vpc_security_group_ids = [aws_security_group.flight.id]
  metadata_options {
    http_endpoint               = "enabled"
    http_tokens                 = "required"
    http_put_response_hop_limit = 1
  }
  block_device_mappings {
    device_name = data.aws_ami.flight.root_device_name
    ebs {
      encrypted             = true
      delete_on_termination = true
      volume_type           = "gp3"
      volume_size           = 8
    }
  }
}

resource "aws_autoscaling_group" "flight" {
  name                      = local.name
  min_size                  = 2
  desired_capacity          = 2
  max_size                  = 2
  vpc_zone_identifier       = values(aws_subnet.private)[*].id
  health_check_type         = "ELB"
  health_check_grace_period = 90
  target_group_arns         = [aws_lb_target_group.flight.arn]
  launch_template {
    id      = aws_launch_template.flight.id
    version = tostring(aws_launch_template.flight.latest_version)
  }
  dynamic "tag" {
    for_each = local.eligible
    content {
      key                 = tag.key
      value               = tag.value
      propagate_at_launch = true
    }
  }
  depends_on = [aws_lb_listener.https, aws_vpc_security_group_ingress_rule.from_alb, aws_vpc_security_group_egress_rule.to_app]
}

resource "aws_cloudwatch_metric_alarm" "capacity" {
  alarm_name  = "${local.name}-no-healthy-target"
  namespace   = "AWS/ApplicationELB"
  metric_name = "HealthyHostCount"
  dimensions = {
    LoadBalancer = aws_lb.lab.arn_suffix
    TargetGroup  = aws_lb_target_group.flight.arn_suffix
  }
  statistic           = "Minimum"
  period              = 60
  evaluation_periods  = 1
  comparison_operator = "LessThanThreshold"
  threshold           = 1
  treat_missing_data  = "breaching"
}

output "sandbox" {
  value = {
    account       = var.account_id
    ami_id        = var.ami_id
    region        = "ap-south-1"
    group         = aws_autoscaling_group.flight.name
    target_group  = aws_lb_target_group.flight.arn
    load_balancer = aws_lb.lab.arn
    dns           = aws_lb.lab.dns_name
    alarm         = aws_cloudwatch_metric_alarm.capacity.arn
    observer      = aws_iam_role.observer.arn
    template      = one(aws_fis_experiment_template.loss[*].id)
    fis_role      = one(aws_iam_role.fis[*].arn)
  }
}
