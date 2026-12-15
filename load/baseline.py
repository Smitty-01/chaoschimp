import argparse
import json
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path

from resiliencelab.domain import V1, HealthSample, Probe, baseline


def analyze(points):
    probes = []
    samples = []
    replicas = Counter()
    dropped = 0
    starts = {"search_outcome": set(), "proxy_health": set()}
    for point in points:
        if point["type"] != "Point":
            continue
        metric = point["metric"]
        data = point["data"]
        if metric == "dropped_iterations":
            dropped += int(data["value"])
        if metric not in {"search_outcome", "proxy_health"}:
            continue
        tags = data["tags"]
        start = datetime.fromtimestamp(int(tags["start"]) / 1000, UTC)
        starts[metric].add(start)
        slot = int(tags["slot"])
        if metric == "search_outcome":
            at = start + timedelta(seconds=slot / V1.rate)
            probes.append(Probe(f"search-{slot}", at, data["value"], tags["result"]))
            replicas[tags["replica"]] += 1
        else:
            at = timedelta(seconds=slot * V1.poll_s)
            ids = tags["ids"]
            samples.append(
                (
                    at,
                    (frozenset() if ids == "none" else frozenset(ids))
                    if tags["known"] == "true"
                    else None,
                )
            )
    if not any(starts.values()):
        raise ValueError("No k6 observations")
    start = min(starts["search_outcome"] or starts["proxy_health"])
    # Independent k6 executors share a nominal schedule, not an exact epoch.
    skew = max(
        abs((s - start).total_seconds()) for values in starts.values() for s in values
    )
    samples = [HealthSample(start + offset, ids) for offset, ids in samples]
    report = baseline(
        probes, samples, start + timedelta(seconds=V1.baseline_s), frozenset("abc")
    )
    report.update(
        mode="local",
        profile=V1.name,
        start=start.isoformat(),
        scenario_skew_ms=round(skew * 1000, 3),
        dropped=dropped,
        replicas=dict(replicas),
        observed=len(probes),
        health_samples=len(samples),
    )
    report["passed"] = bool(
        report["passed"]
        and dropped == 0
        and all(len(values) == 1 for values in starts.values())
        and skew < 1 / V1.rate
        and len(probes) == report["scheduled"]
        and len(samples) == report["expected_health"]
        and len(replicas) == 3
        and "unknown" not in replicas
    )
    return report


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("raw", type=Path)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    with args.raw.open(encoding="utf-8") as stream:
        report = analyze(map(json.loads, stream))
    out = args.out or args.raw.with_suffix(".report.json")
    with out.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, indent=2)
    print(out, "PASS" if report["passed"] else "BLOCKED")
    raise SystemExit(0 if report["passed"] else 1)


if __name__ == "__main__":
    main()
