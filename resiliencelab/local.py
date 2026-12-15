"""Worker-only adapter for the fixed, disposable ResilienceLab Compose stack."""

import json
import math
import os
import shutil
import subprocess
import time
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from .domain import V1, Probe, HealthSample, baseline
from .storage import utc

ROOT = Path(__file__).resolve().parents[1]
COMPOSE = ("compose", "-p", "resiliencelab", "-f", str(ROOT / "compose.yaml"))
SERVICES = ["flight-a", "flight-b", "flight-c"]


@dataclass(frozen=True)
class LocalPolicy:
    version: str = "local-safety-v1"
    delay_s: int = 15
    minimum_healthy: int = 2
    maximum_window_errors: float = 0.10


POLICY = LocalPolicy()


def _command(*args):
    return subprocess.run(
        ["docker", *args],
        cwd=ROOT,
        timeout=25,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def docker(*args):
    endpoint = os.environ.get("DOCKER_HOST") or _command(
        "context", "inspect", "--format", "{{.Endpoints.docker.Host}}"
    )
    if not endpoint.startswith(("unix:///", "npipe:////./pipe/")):
        raise ValueError("Local Docker socket required")
    return _command("--host", endpoint, *args)


def containers():
    rows = json.loads(
        docker("inspect", *["resiliencelab-" + s + "-1" for s in SERVICES])
    )
    members = docker(*COMPOSE, "ps", "-a", "-q", *SERVICES).splitlines()
    if len(rows) != 3 or set(members) != {r["Id"] for r in rows}:
        raise ValueError("Incorrect replica count")
    for name, row in zip(SERVICES, rows):
        labels = row["Config"]["Labels"]
        if (
            labels["com.docker.compose.project"] != "resiliencelab"
            or labels["com.docker.compose.service"] != name
            or Path(labels["com.docker.compose.project.working_dir"]).resolve() != ROOT
            or row["Config"]["Image"] != "resiliencelab:local"
        ):
            raise ValueError("Unexpected Compose scope")
    return rows


def healthy(row):
    return (
        row["State"].get("Health", {}).get("Status") == "healthy"
        and row["State"]["Running"]
    )


class Stream:
    """Read complete k6 records incrementally. The raw file survives a worker restart."""

    def __init__(self, path, include_health=True):
        self.path = path
        self.include_health = include_health
        self.position = 0
        self.probes = {}
        self.health = {}
        self.starts = {}
        self.dropped = 0
        self.invalid = False

    def refresh(self):
        if not self.path.exists():
            return
        with self.path.open("rb") as stream:
            stream.seek(self.position)
            while line := stream.readline():
                if not line.endswith(b"\n"):
                    break
                item = json.loads(line)
                self.position = stream.tell()
                if item["type"] != "Point":
                    continue
                name = item["metric"]
                data = item["data"]
                if name == "dropped_iterations":
                    self.dropped += int(data["value"])
                if name not in ("search_outcome", "proxy_health"):
                    continue
                tags = data["tags"]
                start = datetime.fromtimestamp(int(tags["start"]) / 1000, UTC)
                if self.starts.setdefault(name, start) != start:
                    self.invalid = True
                i = int(tags["slot"])
                if name == "search_outcome":
                    if i in self.probes:
                        self.invalid = True
                    self.probes[i] = (tags["result"], data["value"])
                else:
                    if i in self.health:
                        self.invalid = True
                    self.health[i] = (
                        frozenset(json.loads(tags["members"]).values())
                        if tags["known"] == "true"
                        else None
                    )

    def window(self, anchor, include_observation):
        probes = []
        samples = []
        expected = 2 if self.include_health else 1
        if len(self.starts) != expected or "search_outcome" not in self.starts:
            return probes, samples, {}
        # Schedule slots are relative to each k6 executor. Map only the first
        # baseline minute and the half-open post-loss interval to evaluator slots.
        first = self.starts["search_outcome"]
        request_slot = math.ceil((anchor - first).total_seconds() * V1.rate)
        for i in range(-1200, 3600 if include_observation else 0):
            slot = i + 1200 if i < 0 else request_slot + i
            if slot in self.probes:
                result, elapsed = self.probes[slot]
                probes.append(
                    Probe(
                        f"search-{slot}",
                        anchor + timedelta(seconds=i / V1.rate),
                        elapsed,
                        result,
                    )
                )
        extra = dict(
            traffic_start=first.isoformat(),
            first_request_slot=request_slot,
            clock_uncertainty_ms=1000,
            dropped=self.dropped,
        )
        if self.include_health:
            poll = self.starts["proxy_health"]
            health_slot = math.ceil((anchor - poll).total_seconds())
            for i in range(-60, 180 if include_observation else 0, 5):
                slot = i + 60 if i < 0 else health_slot + i
                if slot in self.health:
                    samples.append(
                        HealthSample(anchor + timedelta(seconds=i), self.health[slot])
                    )
            extra.update(
                health_start=poll.isoformat(),
                first_health_slot=health_slot,
            )
        return probes, samples, extra


class Local:
    delay = POLICY.delay_s

    def __init__(self, job):
        self.job = job
        self.name = "rl-" + job.id
        self.stream = Stream(ROOT / "artifacts" / "local" / (job.id + ".jsonl"))
        self.observation_origin = None

    def generator(self):
        return docker(
            "ps",
            "-aq",
            "--no-trunc",
            "--filter",
            "name=^/" + self.name + "$",
            "--filter",
            "label=com.docker.compose.project=resiliencelab",
            "--filter",
            "label=com.docker.compose.service=k6",
        )

    def prepare(self):
        if shutil.disk_usage(ROOT).free < 100_000_000:
            raise OSError("Insufficient storage")
        rows = containers()
        if not all(map(healthy, rows)):
            raise RuntimeError("Unhealthy replica")
        if not self.generator():
            if self.stream.path.exists():
                raise RuntimeError("Orphaned load evidence")
            docker(
                *COMPOSE,
                "run",
                "--no-deps",
                "-d",
                "--name",
                self.name,
                "-e",
                "LAB_EXPERIMENT=1",
                "--entrypoint",
                "k6",
                "k6",
                "run",
                "--quiet",
                "--out",
                f"json=/artifacts/{self.job.id}.jsonl",
                "/load/search.js",
            )
        return dict(
            safety=asdict(POLICY),
            original=[r["Id"][:12] for r in rows],
            target=rows[1]["Id"][:12],
            container=rows[1]["Id"],
            load_started=utc().isoformat(),
        )

    def baseline(self, state):
        self.stream.refresh()
        stream = self.stream
        if (utc() - datetime.fromisoformat(state["load_started"])).total_seconds() > 78:
            return False
        if len(stream.starts) != 2:
            return None
        first = stream.starts["search_outcome"]
        elapsed = (utc() - first).total_seconds()
        if elapsed < 62:
            self.job.checkpoint(
                metrics=dict(searches=len(stream.probes), dropped=stream.dropped)
            )
            return None
        anchor = first + timedelta(seconds=60)
        self.job.checkpoint(anchor=anchor.isoformat())
        probes, samples, _ = stream.window(anchor, False)
        return (
            not stream.invalid
            and not stream.dropped
            and elapsed < 78
            and abs((first - stream.starts["proxy_health"]).total_seconds()) < 0.05
            and baseline(probes, samples, anchor, frozenset(state["original"]))[
                "passed"
            ]
        )

    def inject(self, state):
        rows = containers()
        if (
            not all(map(healthy, rows))
            or [r["Id"][:12] for r in rows] != state["original"]
            or rows[1]["Id"] != state["container"]
        ):
            raise RuntimeError("Target changed")
        if self.job.checkpoint()["stop"]:
            raise RuntimeError("Cancelled")
        docker("stop", "-t", "2", rows[1]["Id"])
        return self.reconcile(state)

    def reconcile(self, state):
        row = containers()[1]
        if row["Id"] != state["container"] or row["State"]["Status"] != "exited":
            raise RuntimeError("Ambiguous fault")
        started = datetime.fromisoformat(row["State"]["FinishedAt"])
        if (
            abs(
                (
                    started - datetime.fromisoformat(state["intent"]["submitted"])
                ).total_seconds()
            )
            > 15
        ):
            raise RuntimeError("Unexpected stop time")
        return dict(
            state["intent"],
            external=state["container"],
            started=started.isoformat(),
            status="CONFIRMED",
        )

    def restore(self, state):
        row = containers()[1]
        if row["Id"] == state["container"] and row["State"]["Status"] == "exited":
            self.job.checkpoint(restoring=True)
            docker(
                *COMPOSE,
                "up",
                "-d",
                "--no-deps",
                "--no-build",
                "--pull",
                "never",
                "--force-recreate",
                "--wait",
                "flight-b",
            )
        self.job.checkpoint(restored=True)

    def observe(self, state):
        anchor = datetime.fromisoformat(state["anchor"])
        if self.observation_origin is None:
            self.observation_origin = (
                time.monotonic() - (utc() - anchor).total_seconds()
            )
        elapsed = time.monotonic() - self.observation_origin
        if elapsed >= state["delay_s"] and not state.get("restored"):
            self.restore(state)
        self.stream.refresh()
        stream = self.stream
        if stream.invalid or stream.dropped:
            raise RuntimeError("Invalid load schedule")
        start = math.ceil(
            (anchor - stream.starts["search_outcome"]).total_seconds() * 20
        )
        latest = max(stream.probes, default=-1) - start
        if elapsed > 5 and latest / 20 < elapsed - 5:
            raise RuntimeError("Stale load")
        health_start = math.ceil(
            (anchor - stream.starts["proxy_health"]).total_seconds()
        )
        if elapsed > 5 and max(stream.health, default=-1) - health_start < elapsed - 5:
            raise RuntimeError("Stale health")
        for i in range(
            health_start, min(health_start + 180, max(stream.health, default=0) + 1), 5
        ):
            ids = stream.health.get(i)
            if ids is None:
                raise RuntimeError("Health observation missing")
            if len(ids) < POLICY.minimum_healthy:
                return "Fewer than two healthy replicas"
        failed = 0
        for offset in range(0, min(3600, latest - 198), 200):
            outcomes = [
                stream.probes.get(i)
                for i in range(start + offset, start + offset + 200)
            ]
            if all(outcomes):
                errors = sum(r[0] != "ok" for r in outcomes)
                if errors / len(outcomes) > POLICY.maximum_window_errors:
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
        try:
            generator = self.generator()
            if generator:
                docker("stop", "-t", "4", generator)
                docker("rm", generator)
        finally:
            if "intent" in state and not state.get("restored"):
                self.restore(state)
        rows = containers()
        return all(map(healthy, rows)) and (
            "intent" not in state
            or rows[1]["Id"] != state["container"]
            or ("receipt" not in state and state.get("stop_reason") is not None)
        )

    def collect(self, state):
        self.stream.refresh()
        first = self.stream.starts.get("search_outcome", utc())
        anchor = (
            datetime.fromisoformat(state["anchor"])
            if "anchor" in state
            else first + timedelta(seconds=60)
        )
        probes, samples, extra = self.stream.window(anchor, "receipt" in state)
        extra["anchor"] = anchor.isoformat()
        extra["safety"] = state.get("safety")
        return probes, samples, extra
