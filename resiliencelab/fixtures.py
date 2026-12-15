from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from .domain import V1, HealthSample, Probe, Receipt, baseline, evaluate

ORIGINAL = frozenset("ABC")


@dataclass(frozen=True)
class Scenario:
    failures: int = 18
    replacement_s: int = 85
    latency_ms: int = 260
    omit_s: int | None = None
    verified: bool = True
    bad_baseline: bool = False
    stop_s: int | None = None


FIXTURES = {
    "pass": Scenario(),
    "slow-replacement": Scenario(replacement_s=135),
    "missing-health": Scenario(omit_s=90),
    "exact-error": Scenario(failures=36),
    "boundary": Scenario(replacement_s=120, latency_ms=500),
    "no-degradation": Scenario(failures=0),
    "unverified": Scenario(verified=False),
    "blocked": Scenario(bad_baseline=True),
    "aborted": Scenario(stop_s=30),
}


@dataclass(frozen=True)
class FakeClock:
    anchor: datetime = datetime(2026, 1, 1, tzinfo=UTC)

    def at(self, offset):
        return self.anchor + timedelta(seconds=offset)


@dataclass
class FakeFault:
    starts: int = 0

    def start(self, clock, verified):
        self.starts += 1
        return Receipt(
            clock.at(-1),
            clock.anchor,
            "B" if verified else None,
            "CONFIRMED" if verified else "UNKNOWN",
        )


def samples(case, clock, begin, end):
    probes = []
    health = []
    for i in range(begin * V1.rate, end * V1.rate):
        failed = 0 <= i < case.failures or (case.bad_baseline and -2 <= i < 0)
        probes.append(
            Probe(
                f"search-{i}",
                clock.at(i / V1.rate),
                100 if failed else case.latency_ms,
                "http_error" if failed else "ok",
            )
        )
    for s in range(begin, end, V1.poll_s):
        if s == case.omit_s:
            continue
        ids = (
            ORIGINAL if s < 0 else frozenset("AC" if s < case.replacement_s else "ACD")
        )
        health.append(HealthSample(clock.at(s), ids))

    return probes, health


def replay(name, clock=FakeClock(), provider=None):
    case = FIXTURES[name]
    provider = provider or FakeFault()
    probes, health = samples(case, clock, -V1.baseline_s, 0)
    receipt = None
    if baseline(probes, health, clock.anchor, ORIGINAL)["passed"]:
        receipt = provider.start(clock, case.verified)
        traffic, polls = samples(case, clock, 0, case.stop_s or V1.duration_s)
        probes.extend(traffic)
        health.extend(polls)
    stop = f"Operator stop at {case.stop_s}s" if case.stop_s else None
    result = evaluate(probes, health, clock.anchor, ORIGINAL, receipt, stop)
    result.update(
        run_id=f"replay-{name}",
        fixture=name,
        mode="replay",
        simulation=True,
        provider_status=receipt.status if receipt else "NOT_STARTED",
        observation_start=clock.anchor if receipt else None,
        observation_end_exclusive=clock.at(case.stop_s or V1.duration_s)
        if receipt
        else None,
        clock_uncertainty_ms=0,
        cleanup="COMPLETE",
        diagnostics=[],
    )
    return result, probes, health, receipt
