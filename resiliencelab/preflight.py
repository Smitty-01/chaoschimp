"""Read-only checks for an explicitly selected, already provisioned sandbox."""

import argparse
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

GROUP = "resiliencelab-sandbox"
TAGS = {
    "Project": "ResilienceLab",
    "Environment": "sandbox",
    "ChaosEligible": "true",
    "LabGroup": GROUP,
}


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


class Allowlist(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    account: str = Field(pattern=r"^[0-9]{12}$")
    region: Literal["ap-south-1"]
    group: Literal["resiliencelab-sandbox"]
    target_group: str
    load_balancer: str
    alarm: str
    ami_id: str = Field(pattern=r"^ami-[0-9a-f]{17}$")
    template: str | None = Field(default=None, pattern=r"^EXT[A-Za-z0-9]+$")
    fis_role: str | None = None

    @model_validator(mode="after")
    def scope(self):
        prefix = f"arn:aws:elasticloadbalancing:{self.region}:{self.account}:"
        require(
            self.target_group.startswith(prefix + "targetgroup/" + GROUP + "/"),
            "Unexpected target group",
        )
        require(
            self.load_balancer.startswith(prefix + "loadbalancer/app/" + GROUP + "/"),
            "Unexpected ALB",
        )
        require(
            self.alarm
            == f"arn:aws:cloudwatch:{self.region}:{self.account}:alarm:{GROUP}-no-healthy-target",
            "Unexpected alarm",
        )
        expected = (
            f"arn:aws:iam::{self.account}:role/{GROUP}-fis" if self.template else None
        )
        require(
            self.fis_role == expected, "FIS role and template must be pinned together"
        )
        return self


def check_template(cfg, template):
    require(
        cfg.template
        and template["id"] == cfg.template
        and template["roleArn"] == cfg.fis_role,
        "FIS identity mismatch",
    )
    require(
        template["stopConditions"]
        == [{"source": "aws:cloudwatch:alarm", "value": cfg.alarm}],
        "Wrong FIS stop condition",
    )
    options = template.get("experimentOptions", {})
    require(
        options.get("accountTargeting", "single-account") == "single-account"
        and options.get("emptyTargetResolutionMode", "fail") == "fail",
        "Unsafe FIS options",
    )
    require(
        set(template["targets"]) == {"flight"} and set(template["actions"]) == {"loss"},
        "Unexpected actions or targets",
    )
    target = template["targets"]["flight"]
    action = template["actions"]["loss"]
    require(
        target["resourceType"] == "aws:ec2:instance"
        and target["selectionMode"] == "COUNT(1)"
        and target["resourceTags"] == TAGS
        and not any(target.get(k) for k in ("filters", "parameters", "resourceArns")),
        "Unexpected FIS target scope",
    )
    require(
        action["actionId"] == "aws:ec2:terminate-instances"
        and action["targets"] == {"Instances": "flight"}
        and not action.get("parameters")
        and not action.get("startAfter"),
        "Unexpected FIS action",
    )


def check_role(cfg, iam):
    name = GROUP + "-fis"
    role = iam.get_role(RoleName=name)["Role"]
    require(role["Arn"] == cfg.fis_role, "Unexpected execution role")
    trust = {
        "Effect": "Allow",
        "Principal": {"Service": "fis.amazonaws.com"},
        "Action": "sts:AssumeRole",
        "Condition": {
            "StringEquals": {"aws:SourceAccount": cfg.account},
            "ArnLike": {
                "aws:SourceArn": f"arn:aws:fis:{cfg.region}:{cfg.account}:experiment/*"
            },
        },
    }
    require(
        role["AssumeRolePolicyDocument"]["Statement"] == [trust],
        "Unexpected trust policy",
    )
    attached = iam.list_attached_role_policies(RoleName=name)
    inline = iam.list_role_policies(RoleName=name)
    require(
        not attached["AttachedPolicies"]
        and not attached.get("IsTruncated")
        and not inline.get("IsTruncated")
        and inline["PolicyNames"] == ["single-loss"],
        "Unreviewed FIS role attachments",
    )
    policy = iam.get_role_policy(RoleName=name, PolicyName="single-loss")[
        "PolicyDocument"
    ]
    conditions = {"ec2:ResourceTag/" + k: v for k, v in TAGS.items()}
    conditions["ec2:ResourceTag/aws:autoscaling:groupName"] = GROUP
    expected = [
        {
            "Effect": "Allow",
            "Action": [
                "ec2:DescribeInstances",
                "cloudwatch:DescribeAlarms",
                "tag:GetResources",
            ],
            "Resource": "*",
        },
        {
            "Effect": "Allow",
            "Action": "ec2:TerminateInstances",
            "Resource": f"arn:aws:ec2:{cfg.region}:{cfg.account}:instance/*",
            "Condition": {"StringEquals": conditions},
        },
    ]
    require(policy["Statement"] == expected, "Unreviewed FIS permissions")


def check_alarm(cfg, cw, now):
    response = cw.describe_alarms(AlarmNames=[cfg.alarm.split(":")[-1]])
    (alarm,) = response["MetricAlarms"]
    dimensions = {
        "LoadBalancer": cfg.load_balancer.split("loadbalancer/")[1],
        "TargetGroup": cfg.target_group.split(":")[-1],
    }
    expected = dict(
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
    )
    require(
        all(alarm.get(k) == v for k, v in expected.items())
        and {v["Name"]: v["Value"] for v in alarm["Dimensions"]} == dimensions,
        "Alarm unsafe or incorrectly scoped",
    )
    data = cw.get_metric_statistics(
        Namespace=alarm["Namespace"],
        MetricName=alarm["MetricName"],
        Dimensions=alarm["Dimensions"],
        Period=60,
        Statistics=["Minimum"],
        StartTime=now - timedelta(minutes=4),
        EndTime=now,
    )["Datapoints"]
    require(data, "No alarm datapoints")
    latest = max(data, key=lambda d: d["Timestamp"])
    require(
        0 <= (now - latest["Timestamp"]).total_seconds() <= 180
        and latest["Minimum"] == 2,
        "Stale or degraded ALB data",
    )


def serving_ids(members, targets):
    """Capacity requires both InService membership and healthy ALB registration."""
    active = {
        m["InstanceId"]
        for m in members
        if m["LifecycleState"] == "InService" and m["HealthStatus"] == "Healthy"
    }
    ready = {
        t["Target"]["Id"] for t in targets if t["TargetHealth"]["State"] == "healthy"
    }
    return frozenset(active & ready)


def inspect(cfg, client, now):
    caller = client("sts").get_caller_identity()
    require(
        caller["Account"] == cfg.account
        and caller["Arn"].startswith(
            f"arn:aws:sts::{cfg.account}:assumed-role/{GROUP}-observer/"
        ),
        "Unexpected account or observer",
    )
    asg = client("autoscaling")
    (group,) = asg.describe_auto_scaling_groups(AutoScalingGroupNames=[GROUP])[
        "AutoScalingGroups"
    ]
    require(
        group["AutoScalingGroupName"] == GROUP
        and group["TargetGroupARNs"] == [cfg.target_group]
        and group["HealthCheckType"] == "ELB"
        and not group.get("SuspendedProcesses")
        and all(group[k] == 2 for k in ("MaxSize", "MinSize", "DesiredCapacity")),
        "Unexpected group or scaling configuration",
    )
    require(
        {t["Key"]: t["Value"] for t in group["Tags"] if t["PropagateAtLaunch"]}.items()
        >= TAGS.items(),
        "Missing propagated tags",
    )
    members = group["Instances"]
    ids = {m["InstanceId"] for m in members}
    require(
        len(ids) == len(members) == 2
        and {m["AvailabilityZone"] for m in members} == {"ap-south-1a", "ap-south-1b"}
        and all(
            m["LifecycleState"] == "InService"
            and m["HealthStatus"] == "Healthy"
            and m["LaunchTemplate"] == group["LaunchTemplate"]
            for m in members
        ),
        "Expected two stable healthy instances",
    )
    refreshes = asg.describe_instance_refreshes(
        AutoScalingGroupName=GROUP, MaxRecords=1
    )["InstanceRefreshes"]
    require(
        all(
            r["Status"]
            in {
                "Successful",
                "Cancelled",
                "RollbackSuccessful",
            }
            for r in refreshes
        ),
        "Deployment in progress or unresolved failure",
    )
    filters = [{"Name": "tag:" + k, "Values": [v]} for k, v in TAGS.items()]
    pages = client("ec2").get_paginator("describe_instances").paginate(Filters=filters)
    matches = [
        i
        for page in pages
        for r in page["Reservations"]
        for i in r["Instances"]
        if i["State"]["Name"] != "terminated"
    ]
    require(
        {i["InstanceId"] for i in matches} == ids
        and all(
            i["State"]["Name"] == "running"
            and not i.get("PublicIpAddress")
            and i["ImageId"] == cfg.ami_id
            and i["InstanceType"] == "t3.micro"
            and i["MetadataOptions"]["HttpTokens"] == "required"
            for i in matches
        ),
        "Eligible fleet differs from approved group",
    )
    elb = client("elbv2")
    (target,) = elb.describe_target_groups(TargetGroupArns=[cfg.target_group])[
        "TargetGroups"
    ]
    require(
        target["LoadBalancerArns"] == [cfg.load_balancer]
        and target["HealthCheckPath"] == "/health/ready"
        and target["Port"] == 8000,
        "Target group mismatch",
    )
    health = elb.describe_target_health(TargetGroupArn=cfg.target_group)[
        "TargetHealthDescriptions"
    ]
    require(
        len(health) == 2 and serving_ids(members, health) == ids,
        "ALB membership mismatch",
    )
    check_alarm(cfg, client("cloudwatch"), now)
    if cfg.template:
        check_template(
            cfg,
            client("fis").get_experiment_template(id=cfg.template)[
                "experimentTemplate"
            ],
        )
        check_role(cfg, client("iam"))
    return {
        "status": "READ_ONLY_CHECKS_PASSED",
        "replicas": 2,
        "fis_reviewed": bool(cfg.template),
        "execution_authorized": False,
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--allowlist", type=Path, required=True)
    parser.add_argument("--profile", required=True)
    args = parser.parse_args()
    try:
        cfg = Allowlist.model_validate_json(args.allowlist.read_text(encoding="utf8"))
        import boto3
        from botocore.config import Config

        session = boto3.Session(profile_name=args.profile)
        require(session.region_name == cfg.region, "Unexpected configured region")
        config = Config(
            connect_timeout=3,
            read_timeout=5,
            retries={"total_max_attempts": 2},
            ignore_configured_endpoint_urls=True,
        )

        def client(name):
            return session.client(name, region_name=cfg.region, config=config)

        print(json.dumps(inspect(cfg, client, datetime.now(UTC))))
    except Exception as exc:
        reason = str(exc) if type(exc) is ValueError else type(exc).__name__
        parser.exit(1, "BLOCKED: " + reason + "\n")


if __name__ == "__main__":
    main()
