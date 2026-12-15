"""One worker, one durable checkpoint per transition."""

import argparse
import json
import time
from dataclasses import asdict
from pathlib import Path
from uuid import uuid4
from . import evidence
from .domain import PROFILES, V1, baseline
from .fixtures import FakeClock, ORIGINAL, FIXTURES, samples
from .storage import Ledger, LostLease


class Simulated:
    delay = 0

    def __init__(self, job):
        self.job = job
        self.name = job.read()["fixture"]
        self.case = FIXTURES[self.name]
        self.clock = FakeClock()

    def prepare(self):
        return dict(
            original=sorted(ORIGINAL), target="B", anchor=FakeClock().anchor.isoformat()
        )

    def baseline(self, state):
        traffic, health = samples(self.case, self.clock, -V1.baseline_s, 0)
        return baseline(traffic, health, self.clock.anchor, ORIGINAL)["passed"]

    def inject(self, state):
        # This marker models provider-side acceptance independently of the ledger.
        token = state["intent"]["token"]
        with (self.job.path / "accepted").open("x") as stream:
            stream.write(token)
        return self.reconcile(state)

    def reconcile(self, state):
        marker = self.job.path / "accepted"
        if not marker.exists() or marker.read_text() != state["intent"]["token"]:
            raise RuntimeError("Cannot verify acceptance")
        return dict(
            state["intent"],
            external=state["intent"]["token"],
            started=state["anchor"],
            status="CONFIRMED" if self.case.verified else "UNKNOWN",
            target="B" if self.case.verified else None,
            submitted=self.clock.at(-1).isoformat(),
        )

    def observe(self, state):
        return "Operator stop at 30s" if self.name == "aborted" else True

    def cleanup(self, state):
        return True

    def collect(self, state):
        if "anchor" not in state:
            return [], [], {}
        end = 0
        if state.get("receipt"):
            end = self.case.stop_s or (0 if state.get("stop_reason") else V1.duration_s)
        probes, health = samples(self.case, self.clock, -V1.baseline_s, end)
        return probes, health, {}


def finish(job, provider, state):
    diagnostics = list(state.get("diagnostics", []))
    if "intent" in state and not state.get("receipt") and not state.get("stop_reason"):
        # A missing receipt can mean a successful provider call followed by a
        # transport error. Only inspect existing state here, never issue a stop twice.
        try:
            receipt = provider.reconcile(state)
            updates = {"receipt": receipt}
            if receipt.get("started"):
                updates["anchor"] = receipt["started"]
            state = job.checkpoint(**updates)["state"]
        except LostLease:
            raise
        except Exception as exc:
            diagnostics.append(type(exc).__name__ + " during reconciliation")
    try:
        safe = provider.cleanup(state)
    except LostLease:
        raise
    except Exception as exc:
        diagnostics.append(type(exc).__name__ + " during cleanup")
        safe = False
    folder = job.path
    job.checkpoint()
    if not (folder / "fault.json").exists():
        try:
            probes, health, extra = provider.collect(state)
        except Exception as exc:
            diagnostics.append(type(exc).__name__ + " collecting evidence")
            probes, health, extra = [], [], {}
            state["problem"] = "Evidence unavailable"
        meta = dict(
            run_id=job.id,
            mode=job.mode,
            original=state.get("original", []),
            anchor=state.get("anchor") or job.read()["created"],
            receipt=state.get("receipt"),
            attempted="intent" in state,
            profile=job.read()["profile"],
            dropped=0,
            problem=state.get("problem"),
            stop=state.get("stop_reason"),
            partial=bool(state.get("stop_reason") or state.get("problem")),
            diagnostics=diagnostics,
            delay_s=state.get("delay_s"),
            cleanup="COMPLETE" if safe else "NEEDS_ATTENTION",
        )
        meta.update(extra)
        evidence.save(folder, probes, health, meta)
    result = evidence.replay(folder)
    evidence.atomic(folder / "report.json", result)
    job.checkpoint(
        "FINISHED",
        report=result,
        files=result["evidence"],
        metrics={
            k: result.get(k)
            for k in ("failed", "missing", "p95_ms", "error_rate", "recovery_s")
        },
    )


def step(job, provider):
    row = job.checkpoint()
    phase, state = row["phase"], row["state"]
    if phase == "FINALIZING":
        finish(job, provider, state)
        return True
    if row["stop"] and phase != "INJECTING":
        job.checkpoint("FINALIZING", stop_reason="Operator stop")
    elif phase == "QUEUED":
        job.checkpoint("PREFLIGHT")
    elif phase == "PREFLIGHT":
        expected = PROFILES.get(row["profile"]["name"])
        if expected is None or row["profile"] != asdict(expected):
            raise ValueError("Profile changed")
        job.checkpoint("BASELINING", delay_s=provider.delay, **provider.prepare())
    elif phase == "BASELINING":
        ready = provider.baseline(state)
        if ready is False:
            job.checkpoint("FINALIZING", problem="Unsafe or incomplete baseline")
        elif ready:
            intent = dict(
                token=uuid4().hex,
                target=state["target"],
                submitted=job.db.clock().isoformat(),
            )
            saved = job.checkpoint("INJECTING", intent=intent)
            if saved["stop"]:
                return False
            if job.checkpoint()["stop"]:
                job.checkpoint("FINALIZING", stop_reason="Operator stop")
                return False
            receipt = provider.inject(saved["state"])
            if receipt.get("started"):
                job.checkpoint("OBSERVING", receipt=receipt, anchor=receipt["started"])
            else:
                job.checkpoint(
                    "FINALIZING",
                    receipt=receipt,
                    problem="Fault action did not start",
                )
    elif phase == "INJECTING":
        # Never resubmit an ambiguous action, even with a new worker.
        receipt = provider.reconcile(state)
        if receipt.get("started"):
            job.checkpoint("OBSERVING", receipt=receipt, anchor=receipt["started"])
        else:
            job.checkpoint(
                "FINALIZING",
                receipt=receipt,
                problem="Fault action did not start",
            )
    elif phase == "OBSERVING":
        outcome = provider.observe(state)
        if isinstance(outcome, str):
            job.checkpoint("FINALIZING", stop_reason=outcome)
        elif outcome:
            job.checkpoint("EVALUATING")
    elif phase == "EVALUATING":
        job.checkpoint("FINALIZING")
    else:
        raise RuntimeError("Invalid phase")
    return False


def run(job, provider=None, aws_settings=None):
    if provider is None:
        if job.mode == "local":
            from .local import Local

            provider = Local(job)
        elif job.mode == "aws":
            from .aws import AwsSandbox

            if aws_settings is None:
                raise RuntimeError("AWS mode requires explicit --aws configuration")
            provider = AwsSandbox(job, aws_settings)
        else:
            provider = Simulated(job)
    while True:
        try:
            if step(job, provider):
                return
        except LostLease:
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
        if job.mode in ("local", "aws"):
            time.sleep(0.4)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--local",
        action="store_true",
        help="Enable the dedicated local Compose adapter",
    )
    parser.add_argument(
        "--aws",
        action="store_true",
        help="Enable the explicitly configured AWS sandbox adapter",
    )
    parser.add_argument("--allowlist", type=Path)
    parser.add_argument("--observer-profile")
    parser.add_argument("--fis-profile")
    parser.add_argument(
        "--target-url",
        default="https://flights.test/flights?origin=BOM&destination=DEL",
    )
    parser.add_argument("--ca-cert", type=Path)
    parser.add_argument("--alb-ip")
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    aws_settings = None
    if args.aws:
        from .aws import AwsSettings

        if not (args.allowlist and args.observer_profile and args.fis_profile):
            parser.error(
                "--aws requires --allowlist, --observer-profile and --fis-profile"
            )
        aws_settings = AwsSettings(
            allowlist=args.allowlist,
            observer_profile=args.observer_profile,
            fis_profile=args.fis_profile,
            target_url=args.target_url,
            ca_cert=args.ca_cert,
            alb_ip=args.alb_ip,
        )
    db = Ledger()
    while True:
        job = db.claim(local=args.local, aws=args.aws)
        if job:
            run(job, aws_settings=aws_settings)
            print(
                json.dumps({"run_id": job.id, "verdict": job.read()["verdict"]}),
                flush=True,
            )
        if args.once:
            return
        time.sleep(1)


if __name__ == "__main__":
    main()
