resource "aws_iam_role" "observer" {
  name = "${local.name}-observer"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { AWS = "arn:aws:iam::${var.account_id}:role/${var.operator_role}" }
      Action    = "sts:AssumeRole"
    }]
  })
}

resource "aws_iam_role_policy" "observer" {
  role = aws_iam_role.observer.id
  name = "preflight"
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = concat([{
      Effect    = "Allow"
      Action    = ["autoscaling:DescribeAutoScalingGroups", "autoscaling:DescribeInstanceRefreshes", "elasticloadbalancing:DescribeTargetHealth", "elasticloadbalancing:DescribeTargetGroups", "ec2:DescribeInstances", "cloudwatch:DescribeAlarms", "cloudwatch:GetMetricStatistics"]
      Resource  = "*"
      Condition = { StringEquals = { "aws:RequestedRegion" = "ap-south-1" } }
      }], var.enable_fis ? [{
      Effect   = "Allow"
      Action   = ["fis:GetExperimentTemplate"]
      Resource = "arn:aws:fis:ap-south-1:${var.account_id}:experiment-template/${aws_fis_experiment_template.loss[0].id}"
      }, {
      Effect   = "Allow"
      Action   = ["iam:GetRole", "iam:GetRolePolicy", "iam:ListAttachedRolePolicies", "iam:ListRolePolicies"]
      Resource = aws_iam_role.fis[0].arn
    }] : [])
  })
}

resource "aws_iam_role" "fis" {
  count = var.enable_fis ? 1 : 0
  name  = "${local.name}-fis"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "fis.amazonaws.com" }
      Action    = "sts:AssumeRole"
      Condition = {
        StringEquals = { "aws:SourceAccount" = var.account_id }
        ArnLike      = { "aws:SourceArn" = "arn:aws:fis:ap-south-1:${var.account_id}:experiment/*" }
      }
    }]
  })
}

resource "aws_iam_role_policy" "fis" {
  count = var.enable_fis ? 1 : 0
  name  = "single-loss"
  role  = aws_iam_role.fis[0].id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = ["ec2:DescribeInstances", "cloudwatch:DescribeAlarms", "tag:GetResources"]
      Resource = "*"
      }, {
      Effect   = "Allow"
      Action   = "ec2:TerminateInstances"
      Resource = "arn:aws:ec2:ap-south-1:${var.account_id}:instance/*"
      Condition = { StringEquals = merge(
        { for k, v in local.eligible : "ec2:ResourceTag/${k}" => v },
        { "ec2:ResourceTag/aws:autoscaling:groupName" = local.name }
      ) }
    }]
  })
}

resource "aws_fis_experiment_template" "loss" {
  count       = var.enable_fis ? 1 : 0
  description = "Single disposable flight replica loss"
  role_arn    = aws_iam_role.fis[0].arn
  stop_condition {
    source = "aws:cloudwatch:alarm"
    value  = aws_cloudwatch_metric_alarm.capacity.arn
  }
  target {
    name           = "flight"
    resource_type  = "aws:ec2:instance"
    selection_mode = "COUNT(1)"
    dynamic "resource_tag" {
      for_each = local.eligible
      content {
        key   = resource_tag.key
        value = resource_tag.value
      }
    }
  }
  action {
    name      = "loss"
    action_id = "aws:ec2:terminate-instances"
    target {
      key   = "Instances"
      value = "flight"
    }
  }
  depends_on = [aws_iam_role_policy.fis]
}
