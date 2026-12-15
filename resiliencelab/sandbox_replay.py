"""Two-replica rehearsal. All inputs are synthetic, with no AWS dependencies."""

import argparse
from dataclasses import asdict
from pathlib import Path

from .domain import AWS_V1, HealthSample
from .fixtures import FakeClock, Scenario, samples
from .evidence import atomic, save, replay


def rehearse(
    folder, *, replacement_s=85, lost="B", failures=18, missing=None, outage=None
):
    clock = FakeClock()
    p = AWS_V1
    original = frozenset("AB")
    survivor = original - {lost}
    probes, _ = samples(Scenario(failures=failures), clock, -p.baseline_s, p.duration_s)
    polls = []
    for t in range(-p.baseline_s, p.duration_s, p.poll_s):
        ids = original if t < 0 else survivor
        if t >= replacement_s:
            ids = survivor | {"C"}
        if t == outage:
            ids = frozenset()
        polls.append(HealthSample(clock.at(t), None if t == missing else ids))
    folder.mkdir(parents=True, exist_ok=False)
    save(
        folder,
        probes,
        polls,
        dict(
            profile=asdict(p),
            mode="replay",
            run_id="two-instance-rehearsal",
            original=sorted(original),
            anchor=clock.anchor,
            stop=None,
            problem=None,
            receipt=dict(
                target=lost,
                submitted=clock.at(-1),
                started=clock.anchor,
                status="CONFIRMED",
            ),
            attempted=True,
            cleanup="COMPLETE",
            diagnostics=[],
            dropped=0,
        ),
    )
    result = replay(folder)
    atomic(folder / "report.json", result)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    print("SIMULATION", rehearse(args.out)["verdict"])
