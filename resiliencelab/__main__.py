import argparse
import hashlib
import json
from dataclasses import asdict
from datetime import datetime
from pathlib import Path

from .domain import V1
from .fixtures import FIXTURES, replay


def encode(value):
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, frozenset):
        return sorted(value)
    return asdict(value)


def write_run(name, out):
    result, probes, health, receipt = replay(name)
    out.mkdir(parents=True, exist_ok=True)
    if (out / "report.json").exists():
        raise FileExistsError("Report already exists. Choose a fresh output directory.")
    suffix = ".partial" if result["verdict"] == "ABORTED" else ""
    evidence = {
        "probes": f"probes{suffix}.jsonl",
        "health": f"health{suffix}.jsonl",
        "fault": "fault.json",
    }
    # Exclusive creation keeps earlier evidence intact.
    for key, rows in (("probes", probes), ("health", health), ("fault", [receipt])):
        with (out / evidence[key]).open("x", encoding="utf-8", newline="\n") as stream:
            for row in rows:
                stream.write(json.dumps(row, default=encode, sort_keys=True) + "\n")
    profile = asdict(V1)
    digest = hashlib.sha256(json.dumps(profile, sort_keys=True).encode()).hexdigest()
    result.update(
        schema_version=1,
        evaluation_version=1,
        profile=V1.name,
        profile_digest=digest,
        objectives=profile,
        evidence=evidence,
    )
    temp = out / "report.json.partial"
    with temp.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(result, stream, default=encode, sort_keys=True, indent=2)
        stream.write("\n")
    temp.replace(out / "report.json")
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["replay"])
    parser.add_argument("--fixture", choices=FIXTURES, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    try:
        result = write_run(args.fixture, args.out)
    except OSError as error:
        parser.error(str(error))
    print(result["verdict"], args.out / "report.json", *result["reasons"])


if __name__ == "__main__":
    main()
