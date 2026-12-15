from dataclasses import dataclass
from datetime import datetime, timedelta
from math import isfinite
from typing import Literal


@dataclass(frozen=True)
class Profile:
    name: str = "single-instance-loss-v1"
    baseline_s: int = 60
    duration_s: int = 180
    rate: int = 20
    window_s: int = 10
    poll_s: int = 5
    consecutive: int = 3
    error_limit: float = 0.01
    latency_ms: int = 500
    deadline_s: int = 120
    replicas: int = 3


V1 = Profile()
AWS_V1 = Profile(name="two-instance-loss-v1", replicas=2)
PROFILES = {V1.name: V1, AWS_V1.name: AWS_V1}


@dataclass(frozen=True)
class Probe:
    request_id: str
    scheduled_at: datetime
    elapsed_ms: float | None
    result: Literal["ok", "timeout", "http_error", "invalid_body", "missing"]


@dataclass(frozen=True)
class HealthSample:
    at: datetime
    healthy_ids: frozenset[str] | None


@dataclass(frozen=True)
class Receipt:
    submitted_at: datetime
    started_at: datetime | None
    lost: str | None
    status: str


def summarize(rows, expected, p=V1):
    durations = sorted(
        r.elapsed_ms
        for r in rows
        if r.result == "ok"
        and r.elapsed_ms is not None
        and isfinite(r.elapsed_ms)
        and r.elapsed_ms >= 0
    )
    failed = sum(r.result in {"timeout", "http_error", "invalid_body"} for r in rows)
    known = failed + len(durations)
    # Integer nearest rank, converted to a zero-based index.
    latency = durations[(95 * len(durations) - 1) // 100] if durations else None
    errors = failed / known if known else None
    return dict(
        scheduled=expected,
        failed=failed,
        missing=expected - known,
        error_rate=errors,
        p95_ms=latency,
        passed=known == expected
        and errors < p.error_limit
        and latency is not None
        and latency <= p.latency_ms,
    )


def measure(probes, health, anchor, begin, end, p=V1):
    """Reconcile a fixed-rate schedule by slot. Ignore events outside [begin,end)."""
    slots = {}
    ids = set()
    invalid = False
    for row in probes:
        delta = row.scheduled_at - anchor
        if not timedelta(seconds=begin) <= delta < timedelta(seconds=end):
            continue
        slot, remainder = divmod(delta * p.rate, timedelta(seconds=1))
        if remainder or slot in slots or not row.request_id or row.request_id in ids:
            invalid = True
            continue
        slots[slot] = row
        ids.add(row.request_id)
    windows = []
    for start in range(begin, end, p.window_s):
        rows = [
            slots[i]
            for i in range(start * p.rate, (start + p.window_s) * p.rate)
            if i in slots
        ]
        windows.append(dict(start_s=start, **summarize(rows, p.window_s * p.rate, p)))
    samples = dict.fromkeys(range(begin, end, p.poll_s))
    seen = set()
    for sample in health:
        offset = (sample.at - anchor).total_seconds()
        if begin <= offset < end:
            if offset not in samples or offset in seen:
                invalid = True
                continue
            samples[offset] = sample.healthy_ids
            seen.add(offset)
    totals = summarize(slots.values(), (end - begin) * p.rate, p)
    totals.pop("passed")
    return dict(
        **totals,
        windows=windows,
        invalid_schedule=invalid,
        missing_slots=[
            i for i in range(begin * p.rate, end * p.rate) if i not in slots
        ],
        missing_health_s=[s for s, v in samples.items() if v is None],
        expected_health=len(samples),
    ), samples


def baseline(probes, health, anchor, original, p=V1):
    data, samples = measure(probes, health, anchor, -p.baseline_s, 0, p)
    data["passed"] = (
        len(original) == p.replicas
        and all(ids == original for ids in samples.values())
        and all(w["passed"] for w in data["windows"])
        and not data["invalid_schedule"]
    )
    return data


def capacity(samples, original, lost, p):
    survivors = original - {lost}
    prior = None
    streak = 0
    for offset, ids in samples.items():
        if ids and len(ids) == p.replicas and survivors < ids and lost not in ids:
            streak = streak + 1 if ids == prior else 1
            if streak == p.consecutive:
                return (
                    offset - (streak - 1) * p.poll_s,
                    offset,
                    next(iter(ids - survivors)),
                )
        else:
            streak = 0
        prior = ids
    return None, None, None


def evaluate(probes, health, anchor, original, receipt, stop=None, dropped=0, p=V1):
    base = baseline(probes, health, anchor, original, p)
    verified = bool(
        receipt
        and receipt.status == "CONFIRMED"
        and receipt.started_at == anchor
        and receipt.lost in original
    )
    report = dict(
        baseline=base,
        fault_verified=verified,
        dropped=dropped,
        service_recovery_s=None,
        capacity_recovery_s=None,
        recovery_s=None,
        service_confirmed_s=None,
        capacity_confirmed_s=None,
        confirmed_s=None,
        replacement=None,
    )
    if not base["passed"] and receipt is None:
        return dict(
            **report, verdict="BLOCKED", reasons=["Unsafe or incomplete baseline"]
        )
    data, samples = measure(probes, health, anchor, 0, p.duration_s, p)
    report.update(data)
    gaps = []
    violations = []
    if not verified:
        gaps.append("Fault timing, identity or provider confirmation unavailable")
    if not base["passed"]:
        gaps.append("Invalid baseline")
    if data["missing"] or data["invalid_schedule"] or dropped:
        gaps.append("Missing, dropped or inconsistent traffic evidence")
    if data["missing_health_s"]:
        gaps.append("Missing health observations")
    if data["error_rate"] is not None and data["error_rate"] >= p.error_limit:
        violations.append("Error rate reached or exceeded limit")
    if data["p95_ms"] is None and data["missing"]:
        gaps.append("Insufficient evidence for successful latency")
    elif data["p95_ms"] is None:
        violations.append("No measured successful latency")
    elif data["p95_ms"] > p.latency_ms:
        violations.append("Successful p95 exceeded limit")
    if verified and not (
        data["missing"] or data["invalid_schedule"] or dropped or stop
    ):
        windows = data["windows"]
        start = max(
            (i + 1 for i, w in enumerate(windows) if not w["passed"]), default=0
        )
        if len(windows) - start >= p.consecutive:
            report.update(
                service_recovery_s=start * p.window_s,
                service_confirmed_s=(start + p.consecutive) * p.window_s,
            )
        else:
            violations.append("Service did not stabilize")
    if verified and not data["missing_health_s"]:
        t, confirmed, new = capacity(samples, original, receipt.lost, p)
        report.update(
            capacity_recovery_s=t, capacity_confirmed_s=confirmed, replacement=new
        )
        if t is None:
            violations.append("Replacement capacity never confirmed")
    for metric in ("service", "capacity"):
        value = report[metric + "_recovery_s"]
        if value is not None and value > p.deadline_s:
            violations.append(f"{metric.capitalize()} recovery exceeded deadline")
    if (
        report["service_recovery_s"] is not None
        and report["capacity_recovery_s"] is not None
    ):
        report.update(
            recovery_s=max(report["service_recovery_s"], report["capacity_recovery_s"]),
            confirmed_s=max(
                report["service_confirmed_s"], report["capacity_confirmed_s"]
            ),
        )
    verdict = (
        "ABORTED"
        if stop
        else "INCONCLUSIVE"
        if gaps
        else "FAIL"
        if violations
        else "PASS"
    )
    return dict(
        **report, verdict=verdict, reasons=([stop] if stop else []) + gaps + violations
    )
