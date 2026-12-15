"""Prepare a CreateImage request from saved AWS responses. Never call AWS."""

import argparse
import base64
import json
from pathlib import Path
import re


def prepare(config, instance_id, description, console):
    (reservation,) = description["Reservations"]
    (instance,) = reservation["Instances"]
    (disk,) = instance["BlockDeviceMappings"]
    (group,) = instance["SecurityGroups"]
    digest = config["bundle_sha256"]
    if not (
        re.fullmatch(r"[0-9a-f]{64}", digest)
        and re.fullmatch(r"i-[0-9a-f]{17}", instance_id)
        and reservation["OwnerId"] == config["account_id"]
        and instance["InstanceId"] == console["InstanceId"] == instance_id
        and instance["ImageId"] == config["base_ami"]
        and instance["InstanceType"] == "t3.micro"
        and instance["State"]["Name"] == "stopped"
        and instance["SubnetId"] == config["subnet_id"]
        and group["GroupId"] == config["security_group_id"]
        and instance["MetadataOptions"]["HttpTokens"] == "required"
        and not instance.get("PublicIpAddress")
        and not instance.get("IamInstanceProfile")
        and not instance.get("KeyName")
        and disk["DeviceName"] == instance["RootDeviceName"]
        and disk["Ebs"]["DeleteOnTermination"]
    ):
        raise ValueError("Unexpected builder identity, storage, networking or state")
    tags = {t["Key"]: t["Value"] for t in instance["Tags"]}
    required = dict(
        Project="ResilienceLab",
        Purpose="ImageBuilder",
        BuildScope=config["subnet_id"],
        BundleSHA256=digest,
    )
    if not required.items() <= tags.items() or "ChaosEligible" in tags:
        raise ValueError("Builder tags mismatch")
    output = console["Output"]
    if "RESILIENCELAB_IMAGE_OK" not in output:
        output = base64.b64decode(output, validate=True).decode(errors="replace")
    if "RESILIENCELAB_IMAGE_OK " + digest not in output.splitlines():
        raise ValueError("Missing exact post-reboot success marker")
    name = f"resiliencelab-flight-{digest[:12]}-{instance_id}"
    image_tags = dict(
        Project="ResilienceLab", Purpose="FlightImage", BundleSHA256=digest, Name=name
    )
    return dict(
        InstanceId=instance_id,
        Name=name,
        NoReboot=True,
        TagSpecifications=[
            dict(
                ResourceType=kind,
                Tags=[dict(Key=k, Value=v) for k, v in image_tags.items()],
            )
            for kind in ("image", "snapshot")
        ],
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    parser.add_argument("instance_id")
    parser.add_argument("description", type=Path)
    parser.add_argument("console", type=Path)
    args = parser.parse_args()

    def read(path):
        return json.loads(path.read_text(encoding="utf-8-sig"))

    print(
        json.dumps(
            prepare(
                read(args.config),
                args.instance_id,
                read(args.description),
                read(args.console),
            ),
            indent=2,
        )
    )
