"""Portable per-run evidence and deterministic offline evaluation."""

import hashlib
import json
from dataclasses import asdict
from datetime import datetime, timedelta
from pathlib import Path
from .domain import V1, AWS_V1, Probe, HealthSample, Receipt, evaluate
from .__main__ import encode


def atomic(path, data):
    temp = path.with_suffix(".partial")
    temp.write_text(
        json.dumps(data, default=encode, indent=2, sort_keys=True), encoding="utf8"
    )
    temp.replace(path)


def save(folder, probes, health, metadata):
    for name, rows in [("probes", probes), ("health", health)]:
        path = folder / (name + ".jsonl")
        if path.exists():
            continue
        temp = path.with_suffix(".partial")
        with temp.open("w", encoding="utf8") as stream:
            for row in rows:
                stream.write(json.dumps(row, default=encode) + "\n")
        temp.replace(path)
    atomic(folder / "fault.json", metadata)


def manifest(folder):
    files = []
    for name in ("probes.jsonl", "health.jsonl", "fault.json"):
        data = (folder / name).read_bytes()
        files.append(
            dict(
                path=name,
                count=data.count(b"\n") if name.endswith("jsonl") else 1,
                sha=hashlib.sha256(data).hexdigest(),
                errors=None,
            )
        )
    return files


def replay(folder):
    def rows(name):
        with (folder / name).open(encoding="utf8") as stream:
            yield from map(json.loads, stream)

    files = manifest(folder)
    previous = folder / "report.json"
    if (
        previous.exists()
        and json.loads(previous.read_text(encoding="utf8"))["evidence"] != files
    ):
        raise ValueError("Evidence checksum mismatch")
    meta = json.loads((folder / "fault.json").read_text(encoding="utf8"))
    profile = AWS_V1 if meta["profile"] == asdict(AWS_V1) else V1
    if meta["profile"] != asdict(profile):
        raise ValueError("Unsupported profile")
    if meta["mode"] == "aws" and profile != AWS_V1:
        raise ValueError("AWS requires the two-instance profile")
    parse = datetime.fromisoformat
    probes = [
        Probe(**dict(r, scheduled_at=parse(r["scheduled_at"])))
        for r in rows("probes.jsonl")
    ]
    health = [
        HealthSample(
            parse(r["at"]),
            None if r["healthy_ids"] is None else frozenset(r["healthy_ids"]),
        )
        for r in rows("health.jsonl")
    ]
    anchor = parse(meta["anchor"])
    action = meta["receipt"]
    receipt = (
        Receipt(
            parse(action["submitted"]),
            parse(action["started"]) if action.get("started") else None,
            action["target"],
            action["status"],
        )
        if action
        else None
    )
    result = evaluate(
        probes,
        health,
        anchor,
        frozenset(meta["original"]),
        receipt,
        meta["stop"],
        meta["dropped"],
        p=profile,
    )
    if profile == AWS_V1:
        result["lost"] = receipt.lost if receipt and result["fault_verified"] else None
        result["safety"] = {"minimum_healthy": 1, "stop_error_rate_above": 0.10}
        if result["fault_verified"] and not meta["stop"] and not meta["problem"]:
            empty = any(
                anchor <= s.at < anchor + timedelta(seconds=profile.duration_s)
                and s.healthy_ids == frozenset()
                for s in health
            )
            spike = any(
                not w["missing"] and w["error_rate"] > 0.10 for w in result["windows"]
            )
            if empty or spike:
                result["verdict"] = "ABORTED"
                result["reasons"].insert(
                    0,
                    "No healthy replicas"
                    if empty
                    else "Search failures exceeded 10% in a complete window",
                )
    if meta["stop"] or meta["problem"]:
        result["verdict"] = (
            "ABORTED"
            if meta["stop"]
            else ("INCONCLUSIVE" if meta["attempted"] else "BLOCKED")
        )
        for reason in (meta["stop"], meta["problem"]):
            if reason and reason not in result["reasons"]:
                result["reasons"].append(reason)
    result.update(
        schema_version=1,
        evaluation_version=1,
        run_id=meta["run_id"],
        mode=meta["mode"],
        simulation=meta["mode"] == "replay",
        profile=profile.name,
        objectives=meta["profile"],
        profile_digest=hashlib.sha256(
            json.dumps(meta["profile"], sort_keys=True).encode()
        ).hexdigest(),
        provider_status=action["status"]
        if action
        else "UNKNOWN"
        if meta["attempted"]
        else "NOT_STARTED",
        observation_start=anchor.isoformat() if action else None,
        observation_end_exclusive=(
            anchor + timedelta(seconds=profile.duration_s)
        ).isoformat()
        if action
        else None,
        cleanup=meta["cleanup"],
        diagnostics=meta["diagnostics"],
        evidence=files,
        artificial_delay_s=meta.get("delay_s"),
        clock_uncertainty_ms=meta.get("clock_uncertainty_ms", 0),
    )
    return result


if __name__ == "__main__":
    import sys

    print(json.dumps(replay(Path(sys.argv[1])), indent=2))
