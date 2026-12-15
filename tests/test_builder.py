import base64
import hashlib
import json
from pathlib import Path

import pytest

from infra.builder.capture import prepare

TEMPLATE = Path("infra/builder/bootstrap.py.tftpl")
ID = "i-0123456789abcdef0"
DIGEST = hashlib.sha256(b"approved").hexdigest()


def test_staging_boundaries():
    resources = json.loads(Path("infra/bootstrap/builder-staging.json").read_text())[
        "Resources"
    ]
    assert not any(
        r["Type"]
        in {
            "AWS::EC2::InternetGateway",
            "AWS::EC2::NatGateway",
            "AWS::EC2::Instance",
            "AWS::IAM::Role",
        }
        for r in resources.values()
    )
    assert not resources["Subnet"]["Properties"]["MapPublicIpOnLaunch"]
    assert "SecurityGroupIngress" not in resources["Isolation"]["Properties"]
    assert all(
        resources["Bundle"]["Properties"]["PublicAccessBlockConfiguration"].values()
    )
    (read,) = resources["ReadBundle"]["Properties"]["PolicyDocument"]["Statement"]
    assert read["Condition"]["StringEquals"]["aws:SourceVpce"] == {"Ref": "Gateway"}
    assert (
        read["Action"] == "s3:GetObject"
        and read["Condition"]["Bool"]["aws:SecureTransport"] == "true"
    )
    policy = resources["BuilderPermissions"]["Properties"]
    assert policy["Roles"] == ["resiliencelab-terraform"]
    for stmt in policy["PolicyDocument"]["Statement"]:
        actions = (
            stmt["Action"] if isinstance(stmt["Action"], list) else [stmt["Action"]]
        )
        assert all(a.startswith(("s3:", "ec2:")) and "*" not in a for a in actions)
        if stmt["Resource"] == "*":
            assert all(a.startswith("ec2:Describe") for a in actions)
        if "ec2:TerminateInstances" in actions:
            assert stmt["Condition"]["StringEquals"]["ec2:ResourceTag/BuildScope"] == {
                "Ref": "Subnet"
            }


def test_cloud_init_rejects_untrusted_bytes(tmp_path):
    source = (
        TEMPLATE.read_text()
        .replace("${sha}", DIGEST)
        .replace("${bucket}", "test-bucket")
    )
    assert len(source.encode()) < 16384
    module = {"__name__": "offline"}
    exec(compile(source, "bootstrap.py", "exec"), module)
    with pytest.raises(ValueError, match="digest"):
        module["unpack"](b"untrusted", tmp_path / "out")
    assert not (tmp_path / "out").exists()


@pytest.fixture
def saved():
    cfg = dict(
        account_id="123456789012",
        base_ami="ami-0123456789abcdef0",
        bundle_sha256=DIGEST,
        subnet_id="subnet-example",
        security_group_id="sg-example",
    )
    tags = dict(
        Project="ResilienceLab",
        Purpose="ImageBuilder",
        BuildScope=cfg["subnet_id"],
        BundleSHA256=DIGEST,
    )
    row = dict(
        InstanceId=ID,
        ImageId=cfg["base_ami"],
        InstanceType="t3.micro",
        State=dict(Name="stopped"),
        SubnetId=cfg["subnet_id"],
        SecurityGroups=[dict(GroupId=cfg["security_group_id"])],
        MetadataOptions=dict(HttpTokens="required"),
        RootDeviceName="/dev/sda1",
        BlockDeviceMappings=[
            dict(DeviceName="/dev/sda1", Ebs=dict(DeleteOnTermination=True))
        ],
        Tags=[dict(Key=k, Value=v) for k, v in tags.items()],
    )
    return (
        cfg,
        ID,
        dict(Reservations=[dict(OwnerId=cfg["account_id"], Instances=[row])]),
        dict(InstanceId=ID, Output="RESILIENCELAB_IMAGE_OK " + DIGEST + "\r\n"),
    )


def test_request_only(saved):
    request = prepare(*saved)
    assert request["InstanceId"] == ID
    assert {s["ResourceType"] for s in request["TagSpecifications"]} == {
        "image",
        "snapshot",
    }
    saved[-1]["Output"] = base64.b64encode(saved[-1]["Output"].encode()).decode()
    assert prepare(*saved) == request


@pytest.mark.parametrize(
    "change",
    [
        dict(State=dict(Name="running")),
        dict(InstanceId="i-other"),
        dict(PublicIpAddress="192.0.2.1"),
        dict(KeyName="unexpected"),
        dict(Tags=[]),
        dict(IamInstanceProfile={"Arn": "other"}),
        dict(SubnetId="other"),
    ],
)
def test_capture_rejections(saved, change):
    saved[2]["Reservations"][0]["Instances"][0].update(change)
    with pytest.raises(ValueError):
        prepare(*saved)


def test_wrong_boot_marker(saved):
    saved[-1]["Output"] = "RESILIENCELAB_IMAGE_OK " + "0" * 64
    with pytest.raises(ValueError):
        prepare(*saved)
