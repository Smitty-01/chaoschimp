from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import Mock

import pytest
from resiliencelab.preflight import serving_ids
from pydantic import ValidationError

from resiliencelab.evidence import replay
from resiliencelab.sandbox_replay import rehearse
from resiliencelab.preflight import (
    GROUP,
    TAGS,
    Allowlist,
    inspect,
    check_template,
    check_role,
)


def test_only_healthy_in_service_members_count():
    members = [
        dict(InstanceId=k, HealthStatus="Healthy", LifecycleState=state)
        for k, state in (("A", "InService"), ("B", "Terminating"), ("C", "InService"))
    ]
    targets = [
        dict(Target={"Id": k}, TargetHealth={"State": state})
        for k, state in (
            ("A", "healthy"),
            ("B", "healthy"),
            ("C", "initial"),
            ("unrelated", "healthy"),
        )
    ]
    assert serving_ids(members, targets) == {"A"}
    targets[2]["TargetHealth"]["State"] = "healthy"
    assert serving_ids(members, targets) == {"A", "C"}


@pytest.mark.parametrize(
    "options,verdict",
    [
        ({}, "PASS"),
        ({"lost": "A", "replacement_s": 120}, "PASS"),
        ({"replacement_s": 125}, "FAIL"),
        ({"replacement_s": 180}, "FAIL"),
        ({"missing": 85}, "INCONCLUSIVE"),
        ({"outage": 5}, "ABORTED"),
        ({"failures": 20}, "PASS"),
        ({"failures": 21}, "ABORTED"),
    ],
)
def test_sandbox_replay(tmp_path, options, verdict):
    result = rehearse(tmp_path / "run", **options)
    assert result == replay(tmp_path / "run")
    assert result["verdict"] == verdict
    assert result["lost"] == options.get("lost", "B")
    assert result["scheduled"] == 3600 and result["missing"] == 0
    if verdict == "PASS":
        assert result["replacement"] == "C"
        assert result["capacity_recovery_s"] == options.get("replacement_s", 85)
        assert result["confirmed_s"] == result["capacity_recovery_s"] + 10


@pytest.fixture
def cfg():
    return Allowlist.model_validate_json(
        Path("infra/aws/allowlist.example.json").read_text()
    )


@pytest.fixture
def now():
    return datetime(2026, 1, 1, tzinfo=UTC)


@pytest.fixture
def services(cfg, now):
    api = Mock()
    api.get_caller_identity.return_value = dict(
        Account=cfg.account,
        Arn=f"arn:aws:sts::{cfg.account}:assumed-role/{GROUP}-observer/test",
    )
    members = [
        dict(
            InstanceId="i-" + zone,
            HealthStatus="Healthy",
            LifecycleState="InService",
            AvailabilityZone="ap-south-1" + zone,
            LaunchTemplate={"Version": "1"},
        )
        for zone in "ab"
    ]
    api.describe_auto_scaling_groups.return_value = {
        "AutoScalingGroups": [
            dict(
                AutoScalingGroupName=GROUP,
                TargetGroupARNs=[cfg.target_group],
                HealthCheckType="ELB",
                MaxSize=2,
                MinSize=2,
                DesiredCapacity=2,
                Instances=members,
                LaunchTemplate={"Version": "1"},
                Tags=[
                    dict(Key=k, Value=v, PropagateAtLaunch=True)
                    for k, v in TAGS.items()
                ],
            )
        ]
    }
    api.describe_instance_refreshes.return_value = {"InstanceRefreshes": []}
    matches = [
        dict(
            InstanceId=m["InstanceId"],
            State=dict(Name="running"),
            ImageId=cfg.ami_id,
            InstanceType="t3.micro",
            MetadataOptions={"HttpTokens": "required"},
        )
        for m in members
    ]
    api.get_paginator.return_value.paginate.return_value = [
        {"Reservations": [{"Instances": matches}]}
    ]
    api.describe_target_groups.return_value = {
        "TargetGroups": [
            dict(
                LoadBalancerArns=[cfg.load_balancer],
                HealthCheckPath="/health/ready",
                Port=8000,
            )
        ]
    }
    api.describe_target_health.return_value = {
        "TargetHealthDescriptions": [
            dict(Target=dict(Id=m["InstanceId"]), TargetHealth=dict(State="healthy"))
            for m in members
        ]
    }
    api.describe_alarms.return_value = {
        "MetricAlarms": [
            dict(
                AlarmArn=cfg.alarm,
                Namespace="AWS/ApplicationELB",
                MetricName="HealthyHostCount",
                Statistic="Minimum",
                Period=60,
                EvaluationPeriods=1,
                Threshold=1,
                ComparisonOperator="LessThanThreshold",
                TreatMissingData="breaching",
                StateValue="OK",
                Dimensions=[
                    dict(
                        Name="LoadBalancer",
                        Value=cfg.load_balancer.split("loadbalancer/")[1],
                    ),
                    dict(Name="TargetGroup", Value=cfg.target_group.split(":")[-1]),
                ],
            )
        ]
    }
    api.get_metric_statistics.return_value = {
        "Datapoints": [dict(Minimum=2, Timestamp=now - timedelta(seconds=90))]
    }
    return api


def test_read_only(cfg, services, now):
    calls = []

    def client(name):
        calls.append(name)
        return services

    report = inspect(cfg, client, now)
    assert not report["execution_authorized"]
    assert calls == ["sts", "autoscaling", "ec2", "elbv2", "cloudwatch"]
    assert all(c[0].startswith(("get_", "describe_")) for c in services.mock_calls)


@pytest.mark.parametrize(
    "fault",
    [
        "caller",
        "tags",
        "refresh",
        "extra",
        "alb",
        "alarm",
        "missing",
        "stale",
        "public",
    ],
)
def test_invalid_preflight(cfg, services, now, fault):
    api = services
    instances = api.get_paginator.return_value.paginate.return_value[0]["Reservations"][
        0
    ]["Instances"]
    if fault == "caller":
        api.get_caller_identity.return_value["Account"] = "000000000000"
    if fault == "tags":
        api.describe_auto_scaling_groups.return_value["AutoScalingGroups"][0][
            "Tags"
        ].pop()
    if fault == "refresh":
        api.describe_instance_refreshes.return_value["InstanceRefreshes"] = [
            dict(Status="InProgress")
        ]
    if fault == "extra":
        instances.append(dict(instances[0], InstanceId="i-extra"))
    if fault == "public":
        instances[0]["PublicIpAddress"] = "192.0.2.1"
    if fault == "alb":
        api.describe_target_health.return_value["TargetHealthDescriptions"].pop()
    if fault == "alarm":
        api.describe_alarms.return_value["MetricAlarms"][0]["StateValue"] = "ALARM"
    if fault == "missing":
        api.get_metric_statistics.return_value["Datapoints"] = []
    if fault == "stale":
        now += timedelta(minutes=5)
    with pytest.raises(ValueError):
        inspect(cfg, lambda _: api, now)


def test_scope(cfg):
    for key, value in (
        ("region", "us-east-1"),
        ("group", "other"),
        ("template", "EXT123"),
        ("alarm", "other"),
    ):
        with pytest.raises(ValidationError):
            Allowlist.model_validate(dict(cfg.model_dump(), **{key: value}))


def test_optional_template(cfg):
    cfg = Allowlist.model_validate(
        dict(
            cfg.model_dump(),
            template="EXT123",
            fis_role=f"arn:aws:iam::{cfg.account}:role/{GROUP}-fis",
        )
    )
    template = dict(
        id=cfg.template,
        roleArn=cfg.fis_role,
        stopConditions=[dict(source="aws:cloudwatch:alarm", value=cfg.alarm)],
        targets=dict(
            flight=dict(
                resourceType="aws:ec2:instance",
                selectionMode="COUNT(1)",
                resourceTags=TAGS,
            )
        ),
        actions=dict(
            loss=dict(
                actionId="aws:ec2:terminate-instances", targets={"Instances": "flight"}
            )
        ),
    )
    check_template(cfg, template)
    for bad in [
        dict(stopConditions=[]),
        dict(actions=dict(template["actions"], extra={})),
        dict(
            targets=dict(
                flight=dict(template["targets"]["flight"], selectionMode="ALL")
            )
        ),
        dict(roleArn="wrong"),
    ]:
        with pytest.raises(ValueError):
            check_template(cfg, dict(template, **bad))
    iam = Mock()
    iam.get_role.return_value = {
        "Role": dict(
            Arn=cfg.fis_role,
            AssumeRolePolicyDocument={
                "Statement": [
                    dict(
                        Effect="Allow",
                        Action="sts:AssumeRole",
                        Principal={"Service": "fis.amazonaws.com"},
                        Condition={
                            "StringEquals": {"aws:SourceAccount": cfg.account},
                            "ArnLike": {
                                "aws:SourceArn": f"arn:aws:fis:{cfg.region}:{cfg.account}:experiment/*"
                            },
                        },
                    )
                ]
            },
        )
    }
    iam.list_attached_role_policies.return_value = {"AttachedPolicies": []}
    iam.list_role_policies.return_value = {"PolicyNames": ["single-loss"]}
    tags = {"ec2:ResourceTag/" + k: v for k, v in TAGS.items()}
    tags["ec2:ResourceTag/aws:autoscaling:groupName"] = GROUP
    permissions = [
        dict(
            Effect="Allow",
            Action=[
                "ec2:DescribeInstances",
                "cloudwatch:DescribeAlarms",
                "tag:GetResources",
            ],
            Resource="*",
        ),
        dict(
            Effect="Allow",
            Action="ec2:TerminateInstances",
            Resource=f"arn:aws:ec2:{cfg.region}:{cfg.account}:instance/*",
            Condition=dict(StringEquals=tags),
        ),
    ]
    iam.get_role_policy.return_value = {"PolicyDocument": {"Statement": permissions}}
    check_role(cfg, iam)
    permissions[1]["Resource"] = "*"
    with pytest.raises(ValueError):
        check_role(cfg, iam)
