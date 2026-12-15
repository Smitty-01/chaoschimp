"""Worker-only adapter for the explicitly approved ResilienceLab AWS sandbox."""

import json
import math
import shutil
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from pathlib import Path

from pydantic import BaseModel, ConfigDict, field_validator

from .domain import AWS_V1, HealthSample, baseline
from .local import ROOT, Stream, docker
from .preflight import Allowlist, inspect, serving_ids
from .storage import utc


@dataclass(frozen=True)
class AwsPolicy:
    version: str = "aws-safety-v1"
    minimum_healthy: int = 1
    maximum_window_errors: float = 0.10
    start_timeout_s: int = 60


POLICY = AwsPolicy()


class AwsSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    allowlist: Path
    observer_profile: str
    fis_profile: str
    target_url: str = "https://flights.test/flights?origin=BOM&destination=DEL"
    ca_cert: Path | None = None
    alb_ip: str | None = None

    @field_validator("target_url")
    @classmethod
    def check_url(cls, value: str) -> str:
        if not value.startswith("https://"):
            raise ValueError("AWS target URL must use HTTPS")
        return value


def make_clients(profile: str, region: str):
    import boto3
    from botocore.config import Config

    session = boto3.Session(profile_name=profile)
    if session.region_name != region:
        raise ValueError("Unexpected configured region")
    config = Config(
        connect_timeout=3,
        read_timeout=5,
        retries={"total_max_attempts": 2},
        ignore_configured_endpoint_urls=True,
    )

    def client(name: str):
        return session.client(name, region_name=region, config=config)

    return client


class DockerK6:
    def __init__(self, settings: AwsSettings, out_dir: Path):
        self.settings = settings
        self.out_dir = out_dir
        self.out_dir.mkdir(parents=True, exist_ok=True)

    def container_name(self, run_id: str) -> str:
        return "rl-aws-" + run_id

    def running_id(self, run_id: str) -> str:
        return docker(
            "ps",
            "-aq",
            "--no-trunc",
            "--filter",
            "name=^/" + self.container_name(run_id) + "$",
        )

    def start(self, run_id: str) -> None:
        if self.running_id(run_id):
            return
        raw = self.out_dir / f"{run_id}.jsonl"
        if raw.exists():
            raise RuntimeError("Orphaned load evidence")
        args = [
            "run",
            "-d",
            "--name",
            self.container_name(run_id),
            "--user",
            "0:0",
            "--cap-drop",
            "ALL",
            "-e",
            "K6_NO_USAGE_REPORT=true",
            "-e",
            "LAB_EXPERIMENT=1",
            "-e",
            "LAB_HEALTH_SOURCE=none",
            "-e",
            f"LAB_TARGET_URL={self.settings.target_url}",
            "-v",
            f"{ROOT / 'load'}:/load:ro",
            "-v",
            f"{self.out_dir}:/artifacts",
        ]
        if self.settings.ca_cert is not None:
            args += [
                "-v",
                f"{self.settings.ca_cert.resolve()}:/ca/lab.pem:ro",
                "-e",
                "SSL_CERT_FILE=/ca/lab.pem",
            ]
        if self.settings.alb_ip:
            hosts = json.dumps({"flights.test": self.settings.alb_ip})
            args += ["-e", f"LAB_HOSTS={hosts}"]
        args += [
            "grafana/k6:1.3.0",
            "run",
            "--quiet",
            "--out",
            f"json=/artifacts/{run_id}.jsonl",
            "/load/search.js",
        ]
        docker(*args)

    def stop(self, run_id: str) -> None:
        cid = self.running_id(run_id)
        if cid:
            docker("stop", "-t", "4", cid)
            docker("rm", cid)


def align_health(polls, anchor: datetime, begin_s: int, end_s: int, step_s: int = 5):
    """Map raw UTC health polls to evaluator 5-second slots relative to anchor."""
    parsed = [
        (
            datetime.fromisoformat(row["at"]),
            None if row["ids"] is None else frozenset(row["ids"]),
        )
        for row in polls
    ]
    parsed.sort(key=lambda item: item[0])
    samples = []
    for offset in range(begin_s, end_s, step_s):
        target = anchor + timedelta(seconds=offset)
        chosen = None
        for at, ids in parsed:
            delta = (at - target).total_seconds()
            if -0.5 <= delta <= 1.5:
                chosen = (at, ids)
                break
        if chosen is not None:
            samples.append(HealthSample(target, chosen[1]))
    return samples


def find_lost_instance(original: set[str], instances: list[dict], members: list[dict]):
    """Identify one instance from original that is terminating, terminated, or removed."""
    by_id = {row["InstanceId"]: row for row in instances}
    in_service = {
        m["InstanceId"]
        for m in members
        if m["LifecycleState"] == "InService" and m["HealthStatus"] == "Healthy"
    }
    affected = set()
    for iid in original:
        row = by_id.get(iid)
        state = row["State"]["Name"] if row else "missing"
        if state in {"shutting-down", "terminated", "stopped", "stopping", "missing"}:
            affected.add(iid)
        elif iid not in in_service and state != "running":
            affected.add(iid)
    if len(affected) == 1:
        return next(iter(affected))
    return None


class AwsSandbox:
    delay = 0

    def __init__(
        self,
        job,
        settings: AwsSettings,
        *,
        observer_clients=None,
        fis_clients=None,
        load_runner=None,
        evidence_dir: Path | None = None,
        clock=utc,
        sleep=time.sleep,
    ):
        self.job = job
        self.settings = settings
        self.cfg = Allowlist.model_validate_json(
            settings.allowlist.read_text(encoding="utf8")
        )
        if not self.cfg.template or not self.cfg.fis_role:
            raise ValueError("Allowlist must pin an approved FIS template and role")
        self._observer_clients = observer_clients
        self._fis_clients = fis_clients
        out_dir = evidence_dir or (ROOT / "artifacts" / "aws")
        self.load = load_runner or DockerK6(settings, out_dir)
        self.raw_path = out_dir / f"{job.id}.jsonl"
        self.health_path = out_dir / f"{job.id}.health.jsonl"
        self.stream = Stream(self.raw_path, include_health=False)
        self.clock = clock
        self.sleep = sleep
        self.last_poll: datetime | None = None
        self.last_alarm_check: datetime | None = None
        self.observation_origin: float | None = None

    def observer(self, name: str):
        if self._observer_clients is None:
            self._observer_clients = make_clients(
                self.settings.observer_profile, self.cfg.region
            )
        return self._observer_clients(name)

    def fis(self, name: str = "fis"):
        if self._fis_clients is None:
            self._fis_clients = make_clients(self.settings.fis_profile, self.cfg.region)
        return self._fis_clients(name)

    def _read_health_log(self) -> list[dict]:
        if not self.health_path.exists():
            return []
        rows = []
        with self.health_path.open(encoding="utf8") as stream:
            for line in stream:
                if line.endswith("\n"):
                    rows.append(json.loads(line))
        return rows

    def _append_health(self, at: datetime, ids: frozenset[str] | None) -> None:
        self.health_path.parent.mkdir(parents=True, exist_ok=True)
        entry = {
            "at": at.isoformat(),
            "ids": None if ids is None else sorted(ids),
        }
        with self.health_path.open("a", encoding="utf8") as stream:
            stream.write(json.dumps(entry) + "\n")

    def sample_health(self, at: datetime) -> frozenset[str] | None:
        try:
            groups = self.observer("autoscaling").describe_auto_scaling_groups(
                AutoScalingGroupNames=[self.cfg.group]
            )["AutoScalingGroups"]
            if len(groups) != 1:
                ids = None
            else:
                targets = self.observer("elbv2").describe_target_health(
                    TargetGroupArn=self.cfg.target_group
                )["TargetHealthDescriptions"]
                ids = serving_ids(groups[0]["Instances"], targets)
        except Exception:
            ids = None
        self._append_health(at, ids)
        self.last_poll = at
        return ids

    def _maybe_poll(self, now: datetime, interval_s: float) -> None:
        if (
            self.last_poll is None
            or (now - self.last_poll).total_seconds() >= interval_s
        ):
            self.sample_health(now)

    def prepare(self):
        if shutil.disk_usage(ROOT).free < 100_000_000:
            raise OSError("Insufficient storage")
        inspect(self.cfg, self.observer, self.clock())
        groups = self.observer("autoscaling").describe_auto_scaling_groups(
            AutoScalingGroupNames=[self.cfg.group]
        )["AutoScalingGroups"]
        targets = self.observer("elbv2").describe_target_health(
            TargetGroupArn=self.cfg.target_group
        )["TargetHealthDescriptions"]
        original = serving_ids(groups[0]["Instances"], targets)
        if len(original) != AWS_V1.replicas:
            raise RuntimeError("Expected two healthy replicas")
        self.load.start(self.job.id)
        return dict(
            safety=asdict(POLICY),
            original=sorted(original),
            target=f"COUNT(1):{self.cfg.group}",
            load_started=self.clock().isoformat(),
        )

    def baseline(self, state):
        now = self.clock()
        self._maybe_poll(now, 1.0)
        self.stream.refresh()
        stream = self.stream
        if (now - datetime.fromisoformat(state["load_started"])).total_seconds() > 78:
            return False
        if "search_outcome" not in stream.starts:
            return None
        first = stream.starts["search_outcome"]
        elapsed = (now - first).total_seconds()
        if elapsed < 62:
            self.job.checkpoint(
                metrics=dict(searches=len(stream.probes), dropped=stream.dropped)
            )
            return None
        anchor = first + timedelta(seconds=60)
        self.job.checkpoint(anchor=anchor.isoformat())
        probes, _, _ = stream.window(anchor, False)
        health = align_health(self._read_health_log(), anchor, -AWS_V1.baseline_s, 0, 5)
        return (
            not stream.invalid
            and not stream.dropped
            and elapsed < 78
            and baseline(
                probes, health, anchor, frozenset(state["original"]), p=AWS_V1
            )["passed"]
        )

    def inject(self, state):
        inspect(self.cfg, self.observer, self.clock())
        if self.job.checkpoint()["stop"]:
            raise RuntimeError("Cancelled")
        token = state["intent"]["token"]
        resp = self.fis().start_experiment(
            experimentTemplateId=self.cfg.template,
            clientToken=token,
            tags={
                "ResilienceLabRun": self.job.id,
                "ResilienceLabToken": token,
            },
        )
        external = resp["experiment"]["id"]
        saved = self.job.checkpoint(external=external)["state"]
        return self.reconcile(saved)

    def _find_experiment(self, state):
        external = state.get("external") or (state.get("receipt") or {}).get("external")
        fis = self.fis()
        if external:
            return fis.get_experiment(id=external)["experiment"]
        token = state["intent"]["token"]
        listing = fis.list_experiments(
            experimentTemplateId=self.cfg.template, maxResults=25
        )
        for item in listing.get("experiments", []):
            exp = fis.get_experiment(id=item["id"])["experiment"]
            tags = exp.get("tags") or {}
            if (
                tags.get("ResilienceLabToken") == token
                or tags.get("ResilienceLabRun") == self.job.id
            ):
                self.job.checkpoint(external=exp["id"])
                return exp
        return None

    def reconcile(self, state):
        exp = self._find_experiment(state)
        if exp is None:
            return dict(
                state["intent"],
                external=None,
                started=None,
                status="UNKNOWN",
                target=None,
            )
        fis = self.fis()
        submitted = datetime.fromisoformat(state["intent"]["submitted"])
        while True:
            action = (exp.get("actions") or {}).get("loss") or {}
            action_status = (action.get("state") or {}).get("status")
            exp_status = (exp.get("state") or {}).get("status")
            if action_status in {"running", "completed"} and action.get("startTime"):
                break
            if exp_status in {"completed", "stopped", "stopping", "failed"}:
                break
            if self.job.read()["stop"]:
                fis.stop_experiment(id=exp["id"])
                exp = fis.get_experiment(id=exp["id"])["experiment"]
                break
            if (self.clock() - submitted).total_seconds() > POLICY.start_timeout_s:
                fis.stop_experiment(id=exp["id"])
                return dict(
                    state["intent"],
                    external=exp["id"],
                    started=None,
                    status="UNKNOWN",
                    target=None,
                )
            self._maybe_poll(self.clock(), 1.0)
            self.sleep(1)
            exp = fis.get_experiment(id=exp["id"])["experiment"]

        action = (exp.get("actions") or {}).get("loss") or {}
        action_status = (action.get("state") or {}).get("status")
        start_time = action.get("startTime")
        start_iso = (
            start_time.isoformat()
            if hasattr(start_time, "isoformat")
            else str(start_time)
            if start_time is not None
            else None
        )
        if action_status not in {"running", "completed"} or start_iso is None:
            return dict(
                state["intent"],
                external=exp["id"],
                started=start_iso,
                status="UNKNOWN",
                target=None,
            )

        original = set(state["original"])
        lost = None
        deadline = submitted + timedelta(seconds=POLICY.start_timeout_s)
        while self.clock() <= deadline:
            instances = []
            for page in (
                self.observer("ec2")
                .get_paginator("describe_instances")
                .paginate(InstanceIds=sorted(original))
            ):
                for res in page["Reservations"]:
                    instances.extend(res["Instances"])
            members = self.observer("autoscaling").describe_auto_scaling_groups(
                AutoScalingGroupNames=[self.cfg.group]
            )["AutoScalingGroups"][0]["Instances"]
            lost = find_lost_instance(original, instances, members)
            if lost is not None:
                break
            self._maybe_poll(self.clock(), 1.0)
            self.sleep(1)

        if lost is None:
            return dict(
                state["intent"],
                external=exp["id"],
                started=start_iso,
                status="UNKNOWN",
                target=None,
            )
        return dict(
            state["intent"],
            external=exp["id"],
            started=start_iso,
            status="CONFIRMED",
            target=lost,
        )

    def _stop_active_fis(self, state):
        external = state.get("external") or (state.get("receipt") or {}).get("external")
        if not external:
            return True
        fis = self.fis()
        exp = fis.get_experiment(id=external)["experiment"]
        status = (exp.get("state") or {}).get("status")
        if status in {"pending", "initiating", "running"}:
            fis.stop_experiment(id=external)
            exp = fis.get_experiment(id=external)["experiment"]
            status = (exp.get("state") or {}).get("status")
        return status in {"completed", "stopped", "failed"}

    def observe(self, state):
        anchor = datetime.fromisoformat(state["anchor"])
        now = self.clock()
        if self.observation_origin is None:
            self.observation_origin = time.monotonic() - (now - anchor).total_seconds()
        elapsed = (now - anchor).total_seconds()

        polls = self._read_health_log()
        aligned = align_health(polls, anchor, 0, AWS_V1.duration_s, AWS_V1.poll_s)
        by_offset = {
            round((s.at - anchor).total_seconds()): s.healthy_ids for s in aligned
        }
        due = max(
            (
                slot
                for slot in range(0, AWS_V1.duration_s, AWS_V1.poll_s)
                if now >= anchor + timedelta(seconds=slot)
            ),
            default=None,
        )
        if due is not None and due not in by_offset:
            self.sample_health(now)
            polls = self._read_health_log()
            aligned = align_health(polls, anchor, 0, AWS_V1.duration_s, AWS_V1.poll_s)
            by_offset = {
                round((s.at - anchor).total_seconds()): s.healthy_ids for s in aligned
            }

        if (
            self.last_alarm_check is None
            or (now - self.last_alarm_check).total_seconds() >= 5.0
        ):
            alarms = self.observer("cloudwatch").describe_alarms(
                AlarmNames=[self.cfg.alarm.split(":")[-1]]
            )["MetricAlarms"]
            self.last_alarm_check = now
            if not alarms or alarms[0].get("StateValue") == "ALARM":
                self._stop_active_fis(state)
                return "CloudWatch stop alarm triggered"

        self.stream.refresh()
        stream = self.stream
        if stream.invalid or stream.dropped:
            raise RuntimeError("Invalid load schedule")
        start = math.ceil(
            (anchor - stream.starts["search_outcome"]).total_seconds() * AWS_V1.rate
        )
        latest = max(stream.probes, default=-1) - start
        if elapsed > 5 and latest / AWS_V1.rate < elapsed - 5:
            raise RuntimeError("Stale load")

        for slot in range(0, AWS_V1.duration_s, AWS_V1.poll_s):
            if elapsed >= slot + 2 and slot not in by_offset:
                raise RuntimeError("Health observation missing")
            if slot in by_offset:
                ids = by_offset[slot]
                if ids is None:
                    raise RuntimeError("Health observation missing")
                if len(ids) < POLICY.minimum_healthy:
                    self._stop_active_fis(state)
                    return "No healthy replicas"

        failed = 0
        for offset in range(0, min(3600, latest - 198), 200):
            outcomes = [
                stream.probes.get(i)
                for i in range(start + offset, start + offset + 200)
            ]
            if all(outcomes):
                errors = sum(r[0] != "ok" for r in outcomes)
                if errors / len(outcomes) > POLICY.maximum_window_errors:
                    self._stop_active_fis(state)
                    return "Search errors exceeded 10% in a complete window"
                failed += errors

        self.job.checkpoint(
            metrics=dict(
                observed_s=round(elapsed, 2),
                failed=failed,
                searches=min(3600, max(0, latest + 1)),
            )
        )
        return elapsed >= 183

    def cleanup(self, state):
        self.load.stop(self.job.id)
        stopped = self._stop_active_fis(state)
        groups = self.observer("autoscaling").describe_auto_scaling_groups(
            AutoScalingGroupNames=[self.cfg.group]
        )["AutoScalingGroups"]
        targets = self.observer("elbv2").describe_target_health(
            TargetGroupArn=self.cfg.target_group
        )["TargetHealthDescriptions"]
        healthy = (
            serving_ids(groups[0]["Instances"], targets) if groups else frozenset()
        )
        return stopped and len(healthy) == AWS_V1.replicas

    def collect(self, state):
        self.stream.refresh()
        first = self.stream.starts.get("search_outcome", self.clock())
        anchor = (
            datetime.fromisoformat(state["anchor"])
            if "anchor" in state
            else first + timedelta(seconds=60)
        )
        include_obs = "receipt" in state
        probes, _, extra = self.stream.window(anchor, include_obs)
        health = align_health(
            self._read_health_log(),
            anchor,
            -AWS_V1.baseline_s,
            AWS_V1.duration_s if include_obs else 0,
            AWS_V1.poll_s,
        )
        extra["anchor"] = anchor.isoformat()
        extra["safety"] = state.get("safety")
        return probes, health, extra
