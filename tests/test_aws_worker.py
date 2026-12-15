import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from resiliencelab.api import create_app
from resiliencelab.aws import AwsSandbox, AwsSettings, align_health
from resiliencelab.evidence import replay
from resiliencelab.preflight import GROUP, TAGS
from resiliencelab.storage import Conflict, Ledger


def _write_allowlist(path: Path, *, with_fis: bool = True) -> Path:
    data = json.loads(Path("infra/aws/allowlist.example.json").read_text())
    if with_fis:
        data["template"] = "EXT123456"
        data["fis_role"] = f"arn:aws:iam::{data['account']}:role/{GROUP}-fis"
    path.write_text(json.dumps(data), encoding="utf8")
    return path


def _write_k6_probes(
    raw_path: Path,
    start: datetime,
    *,
    total_s: int = 310,
    fault_offset_s: int = 65,
    failures: int = 0,
):
    start_ms = str(int(start.timestamp() * 1000))
    fault_slot = fault_offset_s * 20
    lines = []
    for slot in range(total_s * 20):
        result = "http_error" if fault_slot <= slot < fault_slot + failures else "ok"
        lines.append(
            json.dumps(
                {
                    "type": "Point",
                    "metric": "search_outcome",
                    "data": {
                        "value": 45.0,
                        "tags": {
                            "slot": str(slot),
                            "start": start_ms,
                            "result": result,
                            "replica": "i-a",
                        },
                    },
                }
            )
        )
    raw_path.parent.mkdir(parents=True, exist_ok=True)
    raw_path.write_text("\n".join(lines) + "\n", encoding="utf8")


class FakeClock:
    def __init__(self, start: datetime):
        self.now = start

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


class FakeAwsWorld:
    def __init__(self, allowlist: Path, clock: FakeClock, *, start_time: datetime):
        self.cfg = json.loads(allowlist.read_text())
        self.clock = clock
        self.start_time = start_time
        self.t0 = start_time + timedelta(seconds=60)
        self.injected = False
        self.stopped = False
        self.fis_calls = []
        self.stop_calls = []
        self.alarm_state = "OK"
        self.replacement_at = 85
        self.outage_at = None
        self.fail_health_at = None
        self.never_start = False
        self.never_recover = False
        self.exp_id = "EXP001"
        self.saved_tags = {}

    def _members_and_targets(self):
        elapsed = (self.clock() - self.t0).total_seconds()
        if not self.injected:
            ids = ("i-a", "i-b")
        elif self.outage_at is not None and abs(elapsed - self.outage_at) < 2:
            ids = ()
        elif not self.never_recover and elapsed >= self.replacement_at:
            ids = ("i-a", "i-c")
        else:
            ids = ("i-a",)
        members = [
            {
                "InstanceId": iid,
                "HealthStatus": "Healthy",
                "LifecycleState": "InService",
                "AvailabilityZone": "ap-south-1a" if iid == "i-a" else "ap-south-1b",
                "LaunchTemplate": {"Version": "1"},
            }
            for iid in ids
        ]
        targets = [
            {"Target": {"Id": iid}, "TargetHealth": {"State": "healthy"}} for iid in ids
        ]
        return members, targets

    def observer(self, service: str):
        now = self.clock()
        api = Mock()
        if service == "sts":
            api.get_caller_identity.return_value = {
                "Account": self.cfg["account"],
                "Arn": f"arn:aws:sts::{self.cfg['account']}:assumed-role/{GROUP}-observer/test",
            }
        elif service == "autoscaling":
            members, _ = self._members_and_targets()
            api.describe_auto_scaling_groups.return_value = {
                "AutoScalingGroups": [
                    {
                        "AutoScalingGroupName": GROUP,
                        "TargetGroupARNs": [self.cfg["target_group"]],
                        "HealthCheckType": "ELB",
                        "MaxSize": 2,
                        "MinSize": 2,
                        "DesiredCapacity": 2,
                        "Instances": members,
                        "LaunchTemplate": {"Version": "1"},
                        "Tags": [
                            {"Key": k, "Value": v, "PropagateAtLaunch": True}
                            for k, v in TAGS.items()
                        ],
                    }
                ]
            }
            api.describe_instance_refreshes.return_value = {"InstanceRefreshes": []}
        elif service == "ec2":
            elapsed = (now - self.t0).total_seconds()
            ids = ("i-a", "i-b")
            rows = []
            for iid in ids:
                state = "terminated" if self.injected and iid == "i-b" else "running"
                rows.append(
                    {
                        "InstanceId": iid,
                        "State": {"Name": state},
                        "ImageId": self.cfg["ami_id"],
                        "InstanceType": "t3.micro",
                        "MetadataOptions": {"HttpTokens": "required"},
                    }
                )
            if (
                self.injected
                and not self.never_recover
                and elapsed >= self.replacement_at
            ):
                rows.append(
                    {
                        "InstanceId": "i-c",
                        "State": {"Name": "running"},
                        "ImageId": self.cfg["ami_id"],
                        "InstanceType": "t3.micro",
                        "MetadataOptions": {"HttpTokens": "required"},
                    }
                )
            api.get_paginator.return_value.paginate.return_value = [
                {
                    "Reservations": [
                        {
                            "Instances": [
                                r for r in rows if r["State"]["Name"] != "terminated"
                            ]
                        }
                    ]
                }
            ]
        elif service == "elbv2":
            if (
                self.fail_health_at is not None
                and abs((now - self.t0).total_seconds() - self.fail_health_at) < 2
            ):
                api.describe_target_health.side_effect = RuntimeError("ELB timeout")
                return api
            _, targets = self._members_and_targets()
            api.describe_target_groups.return_value = {
                "TargetGroups": [
                    {
                        "LoadBalancerArns": [self.cfg["load_balancer"]],
                        "HealthCheckPath": "/health/ready",
                        "Port": 8000,
                    }
                ]
            }
            api.describe_target_health.return_value = {
                "TargetHealthDescriptions": targets
            }
        elif service == "cloudwatch":
            api.describe_alarms.return_value = {
                "MetricAlarms": [
                    {
                        "AlarmArn": self.cfg["alarm"],
                        "Namespace": "AWS/ApplicationELB",
                        "MetricName": "HealthyHostCount",
                        "Statistic": "Minimum",
                        "Period": 60,
                        "EvaluationPeriods": 1,
                        "Threshold": 1,
                        "ComparisonOperator": "LessThanThreshold",
                        "TreatMissingData": "breaching",
                        "StateValue": self.alarm_state,
                        "Dimensions": [
                            {
                                "Name": "LoadBalancer",
                                "Value": self.cfg["load_balancer"].split(
                                    "loadbalancer/"
                                )[1],
                            },
                            {
                                "Name": "TargetGroup",
                                "Value": self.cfg["target_group"].split(":")[-1],
                            },
                        ],
                    }
                ]
            }
            api.get_metric_statistics.return_value = {
                "Datapoints": [{"Minimum": 2, "Timestamp": now - timedelta(seconds=60)}]
            }
        elif service == "fis":
            api.get_experiment_template.return_value = {
                "experimentTemplate": {
                    "id": self.cfg["template"],
                    "roleArn": self.cfg["fis_role"],
                    "stopConditions": [
                        {"source": "aws:cloudwatch:alarm", "value": self.cfg["alarm"]}
                    ],
                    "targets": {
                        "flight": {
                            "resourceType": "aws:ec2:instance",
                            "selectionMode": "COUNT(1)",
                            "resourceTags": TAGS,
                        }
                    },
                    "actions": {
                        "loss": {
                            "actionId": "aws:ec2:terminate-instances",
                            "targets": {"Instances": "flight"},
                        }
                    },
                }
            }
        elif service == "iam":
            api.get_role.return_value = {
                "Role": {
                    "Arn": self.cfg["fis_role"],
                    "AssumeRolePolicyDocument": {
                        "Statement": [
                            {
                                "Effect": "Allow",
                                "Action": "sts:AssumeRole",
                                "Principal": {"Service": "fis.amazonaws.com"},
                                "Condition": {
                                    "StringEquals": {
                                        "aws:SourceAccount": self.cfg["account"]
                                    },
                                    "ArnLike": {
                                        "aws:SourceArn": f"arn:aws:fis:{self.cfg['region']}:{self.cfg['account']}:experiment/*"
                                    },
                                },
                            }
                        ]
                    },
                }
            }
            api.list_attached_role_policies.return_value = {"AttachedPolicies": []}
            api.list_role_policies.return_value = {"PolicyNames": ["single-loss"]}
            cond = {"ec2:ResourceTag/" + k: v for k, v in TAGS.items()}
            cond["ec2:ResourceTag/aws:autoscaling:groupName"] = GROUP
            api.get_role_policy.return_value = {
                "PolicyDocument": {
                    "Statement": [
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
                            "Resource": f"arn:aws:ec2:{self.cfg['region']}:{self.cfg['account']}:instance/*",
                            "Condition": {"StringEquals": cond},
                        },
                    ]
                }
            }
        return api

    def fis(self, _service: str = "fis"):
        api = Mock()

        def start_experiment(**kwargs):
            self.fis_calls.append(kwargs)
            self.injected = True
            self.t0 = self.clock()
            self.saved_tags = kwargs.get("tags", {})
            return {"experiment": {"id": self.exp_id}}

        def get_experiment(**kwargs):
            action_state = "pending" if self.never_start else "completed"
            exp_state = (
                "stopped"
                if self.stopped
                else "running"
                if self.never_start
                else "completed"
            )
            action = {"state": {"status": action_state}}
            if not self.never_start:
                action["startTime"] = self.t0
            return {
                "experiment": {
                    "id": kwargs["id"],
                    "state": {"status": exp_state},
                    "tags": self.saved_tags,
                    "actions": {"loss": action},
                }
            }

        def list_experiments(**_kwargs):
            if not self.injected:
                return {"experiments": []}
            return {"experiments": [{"id": self.exp_id}]}

        def stop_experiment(**kwargs):
            self.stop_calls.append(kwargs["id"])
            self.stopped = True
            return {"experiment": {"id": kwargs["id"], "state": {"status": "stopping"}}}

        api.start_experiment.side_effect = start_experiment
        api.get_experiment.side_effect = get_experiment
        api.list_experiments.side_effect = list_experiments
        api.stop_experiment.side_effect = stop_experiment
        return api


def _make_provider(
    job,
    allowlist: Path,
    clock: FakeClock,
    world: FakeAwsWorld,
    out_dir: Path,
    *,
    failures: int = 0,
):
    raw_path = out_dir / f"{job.id}.jsonl"
    load_runner = Mock()
    load_runner.start.side_effect = lambda _rid: _write_k6_probes(
        raw_path, world.start_time, failures=failures
    )
    settings = AwsSettings(
        allowlist=allowlist,
        observer_profile="lab-observer",
        fis_profile="lab-fis",
    )

    def advance_sleep(seconds: float):
        clock.advance(seconds)

    return AwsSandbox(
        job,
        settings,
        observer_clients=world.observer,
        fis_clients=world.fis,
        load_runner=load_runner,
        evidence_dir=out_dir,
        clock=clock,
        sleep=advance_sleep,
    )


def _drive_run(
    job,
    provider,
    clock: FakeClock,
    world: FakeAwsWorld,
    *,
    tick: float = 5,
    on_observing=None,
):
    from resiliencelab.worker import step

    while True:
        phase = job.read()["phase"]
        if phase == "OBSERVING" and on_observing is not None:
            on_observing()
        try:
            if step(job, provider):
                return
        except SystemExit:
            raise
        except Exception as exc:
            row = job.read()
            if row["phase"] == "FINALIZING":
                raise
            job.checkpoint(
                "FINALIZING",
                problem="Provider or evidence error",
                diagnostics=[f"{row['phase']}: {type(exc).__name__}"],
                stop_reason="Operator stop" if row["stop"] else None,
            )
            continue
        if phase == "BASELINING":
            if (clock() - world.start_time).total_seconds() < 65:
                clock.advance(tick)
        elif phase == "OBSERVING":
            clock.advance(tick)


def test_api_aws_opt_in_and_claim_gating(tmp_path):
    db = Ledger(tmp_path)
    with TestClient(create_app(db, allow_aws=False)) as client:
        profiles = client.get("/profiles").json()
        assert [p["name"] for p in profiles] == [
            "single-instance-loss-v1",
            "two-instance-loss-v1",
        ]
        res = client.post(
            "/runs",
            json={"mode": "aws", "profile": "two-instance-loss-v1"},
            headers={"Idempotency-Key": "k1"},
        )
        assert res.status_code == 422

    with TestClient(create_app(db, allow_aws=True)) as client:
        for bad in [
            {"mode": "aws", "profile": "single-instance-loss-v1"},
            {"mode": "aws", "profile": "two-instance-loss-v1", "fixture": "pass"},
            {"mode": "replay", "profile": "two-instance-loss-v1", "fixture": "pass"},
        ]:
            assert (
                client.post(
                    "/runs", json=bad, headers={"Idempotency-Key": "bad"}
                ).status_code
                == 422
            )
        ok = client.post(
            "/runs",
            json={"mode": "aws", "profile": "two-instance-loss-v1"},
            headers={"Idempotency-Key": "aws-1"},
        )
        assert ok.status_code == 202
        assert ok.json()["profile"] == "two-instance-loss-v1"
        assert db.claim() is None
        assert db.claim(local=True) is None
        job = db.claim(aws=True)
        assert job is not None and job.mode == "aws"
    db.engine.dispose()


def test_aws_settings_and_allowlist_checks(tmp_path):
    with pytest.raises(ValueError, match="HTTPS"):
        AwsSettings(
            allowlist=tmp_path / "a.json",
            observer_profile="obs",
            fis_profile="fis",
            target_url="http://flights.test/flights",
        )
    allowlist = _write_allowlist(tmp_path / "allowlist.json", with_fis=False)
    db = Ledger(tmp_path / "ledger")
    db.submit("aws", {"mode": "aws", "profile": "two-instance-loss-v1"})
    job = db.claim(aws=True)
    with pytest.raises(ValueError, match="FIS template"):
        AwsSandbox(
            job,
            AwsSettings(
                allowlist=allowlist,
                observer_profile="obs",
                fis_profile="fis",
            ),
        )
    db.engine.dispose()


def test_aws_full_pass_and_offline_replay(tmp_path):
    start = datetime(2026, 12, 15, 12, 0, 0, tzinfo=UTC)
    clock = FakeClock(start)
    allowlist = _write_allowlist(tmp_path / "allowlist.json")
    world = FakeAwsWorld(allowlist, clock, start_time=start)
    db = Ledger(tmp_path / "ledger", clock=clock)
    rid = db.submit("aws-pass", {"mode": "aws", "profile": "two-instance-loss-v1"})
    job = db.claim(aws=True)
    provider = _make_provider(
        job, allowlist, clock, world, tmp_path / "aws", failures=18
    )

    _drive_run(job, provider, clock, world)
    row = db.read(rid)
    assert row["verdict"] == "PASS"
    assert len(world.fis_calls) == 1
    assert world.fis_calls[0]["clientToken"] == row["state"]["intent"]["token"]
    assert world.fis_calls[0]["experimentTemplateId"] == "EXT123456"

    report = replay(job.path)
    assert report["verdict"] == "PASS"
    assert report["mode"] == "aws"
    assert report["lost"] == "i-b"
    assert report["replacement"] == "i-c"
    assert report["capacity_recovery_s"] == 85
    assert report["confirmed_s"] == 95
    assert report["cleanup"] == "COMPLETE"
    provider.load.stop.assert_called_with(rid)
    db.engine.dispose()


def test_aws_crash_after_fis_accept_reconciles_once(tmp_path, monkeypatch):
    monkeypatch.setattr("resiliencelab.storage.LEASE", 1)
    start = datetime(2026, 12, 15, 12, 0, 0, tzinfo=UTC)
    clock = FakeClock(start)
    allowlist = _write_allowlist(tmp_path / "allowlist.json")
    world = FakeAwsWorld(allowlist, clock, start_time=start)
    db = Ledger(tmp_path / "ledger", clock=clock)
    db.submit("aws-crash", {"mode": "aws", "profile": "two-instance-loss-v1"})
    old = db.claim(aws=True)
    out_dir = tmp_path / "aws"
    first_provider = _make_provider(old, allowlist, clock, world, out_dir)

    class CrashAfterAccept(AwsSandbox):
        def inject(self, state):
            self.fis().start_experiment(
                experimentTemplateId=self.cfg.template,
                clientToken=state["intent"]["token"],
                tags={
                    "ResilienceLabRun": self.job.id,
                    "ResilienceLabToken": state["intent"]["token"],
                },
            )
            raise SystemExit

    crash_provider = CrashAfterAccept(
        old,
        first_provider.settings,
        observer_clients=world.observer,
        fis_clients=world.fis,
        load_runner=first_provider.load,
        evidence_dir=out_dir,
        clock=clock,
        sleep=clock.advance,
    )
    with pytest.raises(SystemExit):
        _drive_run(old, crash_provider, clock, world, tick=0.5)
    assert old.read()["phase"] == "INJECTING"
    assert len(world.fis_calls) == 1

    clock.advance(1.1)
    fresh_db = Ledger(tmp_path / "ledger", clock=clock)
    fresh = fresh_db.claim(aws=True)
    second_provider = _make_provider(fresh, allowlist, clock, world, out_dir)
    _drive_run(fresh, second_provider, clock, world, tick=0.5)

    assert len(world.fis_calls) == 1
    assert fresh.read()["verdict"] == "PASS"
    assert replay(fresh.path)["lost"] == "i-b"
    db.engine.dispose()
    fresh_db.engine.dispose()


def test_aws_start_timeout_stops_fis_and_marks_inconclusive(tmp_path):
    start = datetime(2026, 12, 15, 12, 0, 0, tzinfo=UTC)
    clock = FakeClock(start)
    allowlist = _write_allowlist(tmp_path / "allowlist.json")
    world = FakeAwsWorld(allowlist, clock, start_time=start)
    world.never_start = True
    db = Ledger(tmp_path / "ledger", clock=clock)
    db.submit("aws-timeout", {"mode": "aws", "profile": "two-instance-loss-v1"})
    job = db.claim(aws=True)
    provider = _make_provider(job, allowlist, clock, world, tmp_path / "aws")

    _drive_run(job, provider, clock, world)
    assert world.stop_calls == ["EXP001"]
    assert job.read()["verdict"] == "INCONCLUSIVE"
    assert replay(job.path)["provider_status"] == "UNKNOWN"
    db.engine.dispose()


@pytest.mark.parametrize("reason", ["outage", "spike", "alarm"])
def test_aws_safety_aborts(tmp_path, reason):
    start = datetime(2026, 12, 15, 12, 0, 0, tzinfo=UTC)
    clock = FakeClock(start)
    allowlist = _write_allowlist(tmp_path / "allowlist.json")
    world = FakeAwsWorld(allowlist, clock, start_time=start)
    failures = 0
    if reason == "outage":
        world.outage_at = 10
    elif reason == "spike":
        failures = 21
    db = Ledger(tmp_path / "ledger", clock=clock)
    db.submit("aws-abort", {"mode": "aws", "profile": "two-instance-loss-v1"})
    job = db.claim(aws=True)
    provider = _make_provider(
        job, allowlist, clock, world, tmp_path / "aws", failures=failures
    )

    def trigger_alarm():
        if reason == "alarm":
            world.alarm_state = "ALARM"

    _drive_run(job, provider, clock, world, on_observing=trigger_alarm)

    assert job.read()["verdict"] == "ABORTED"
    assert replay(job.path)["verdict"] == "ABORTED"
    db.engine.dispose()


def test_aws_missing_health_and_cleanup_quarantine(tmp_path):
    start = datetime(2026, 12, 15, 12, 0, 0, tzinfo=UTC)
    clock = FakeClock(start)
    allowlist = _write_allowlist(tmp_path / "allowlist.json")
    world = FakeAwsWorld(allowlist, clock, start_time=start)
    world.fail_health_at = 10
    world.never_recover = True
    db = Ledger(tmp_path / "ledger", clock=clock)
    db.submit("aws-miss", {"mode": "aws", "profile": "two-instance-loss-v1"})
    job = db.claim(aws=True)
    provider = _make_provider(job, allowlist, clock, world, tmp_path / "aws")

    _drive_run(job, provider, clock, world)
    assert job.read()["verdict"] == "INCONCLUSIVE"
    assert replay(job.path)["cleanup"] == "NEEDS_ATTENTION"
    with pytest.raises(Conflict, match="reconciliation"):
        db.submit("aws-next", {"mode": "aws", "profile": "two-instance-loss-v1"})
    db.engine.dispose()


def test_align_health_picks_nearest_slot():
    anchor = datetime(2026, 12, 15, 12, 0, 0, tzinfo=UTC)
    polls = [
        {"at": (anchor + timedelta(seconds=0.3)).isoformat(), "ids": ["i-a"]},
        {"at": (anchor + timedelta(seconds=5.4)).isoformat(), "ids": None},
    ]
    aligned = align_health(polls, anchor, 0, 10, 5)
    assert len(aligned) == 2
    assert aligned[0].at == anchor and aligned[0].healthy_ids == {"i-a"}
    assert (
        aligned[1].at == anchor + timedelta(seconds=5)
        and aligned[1].healthy_ids is None
    )
