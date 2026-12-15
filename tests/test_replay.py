import json
from dataclasses import replace

import pytest

from resiliencelab.__main__ import write_run
from resiliencelab.domain import evaluate, summarize
from resiliencelab.fixtures import ORIGINAL, FakeFault, replay


@pytest.mark.parametrize(
    "name,verdict,service,capacity",
    [
        ("pass", "PASS", 10, 85),
        ("slow-replacement", "FAIL", 10, 135),
        ("missing-health", "INCONCLUSIVE", 10, None),
        ("exact-error", "FAIL", 10, 85),
        ("boundary", "PASS", 10, 120),
        ("no-degradation", "PASS", 0, 85),
        ("unverified", "INCONCLUSIVE", None, None),
        ("blocked", "BLOCKED", None, None),
        ("aborted", "ABORTED", None, None),
    ],
)
def test_acceptance(name, verdict, service, capacity):
    provider = FakeFault()
    r, rows, health, receipt = replay(name, provider=provider)
    assert r["verdict"] == verdict
    assert r["service_recovery_s"] == service
    assert r["capacity_recovery_s"] == capacity
    assert r["recovery_s"] == (max(service, capacity) if capacity is not None else None)
    assert provider.starts == int(name != "blocked")
    if name == "aborted":
        assert len(rows) == 1800 and r["failed"] == 18 and r["missing"] == 3000
    if name == "boundary":
        assert r["p95_ms"] == 500 and r["confirmed_s"] == 130
    if name == "exact-error":
        assert r["failed"] == 36 and r["error_rate"] == 0.01
    if name == "missing-health":
        assert r["missing_health_s"] == [90]


def test_worked_example():
    r, rows, health, receipt = replay("pass")
    assert len(rows) == 4800 and len(health) == 48
    assert r["scheduled"] == 3600 and r["failed"] == 18
    assert r["error_rate"] == 0.005 and r["windows"][0]["error_rate"] == 0.09
    assert r["p95_ms"] == 260 and r["confirmed_s"] == 95
    assert r["service_confirmed_s"] == 40 and r["replacement"] == "D"
    assert all(w["passed"] for w in r["baseline"]["windows"])


def test_repeatable_files(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    for folder in (a, b):
        write_run("pass", folder)
    for path in a.iterdir():
        assert path.read_bytes() == (b / path.name).read_bytes()
    assert json.loads((a / "report.json").read_text())["verdict"] == "PASS"
    with pytest.raises(FileExistsError):
        write_run("pass", a)


def test_missing_duplicate_and_dropped():
    _, rows, health, receipt = replay("exact-error")
    for probes, dropped in [(rows[:-1], 0), (rows + [rows[-1]], 0), (rows, 1)]:
        r = evaluate(
            probes, health, receipt.started_at, ORIGINAL, receipt, dropped=dropped
        )
        assert r["verdict"] == "INCONCLUSIVE"
        assert "Error rate reached or exceeded limit" in r["reasons"]


def test_last_window_regression():
    _, rows, health, receipt = replay("pass")
    rows[-2:] = [replace(row, result="timeout") for row in rows[-2:]]
    r = evaluate(rows, health, receipt.started_at, ORIGINAL, receipt)
    assert r["verdict"] == "FAIL" and r["service_recovery_s"] is None


@pytest.mark.parametrize(
    "ids,expected", [(None, "INCONCLUSIVE"), (frozenset(), "FAIL"), (ORIGINAL, "FAIL")]
)
def test_health_meaning(ids, expected):
    _, rows, health, receipt = replay("pass")
    health = [
        replace(h, healthy_ids=ids) if h.at >= receipt.started_at else h for h in health
    ]
    assert (
        evaluate(rows, health, receipt.started_at, ORIGINAL, receipt)["verdict"]
        == expected
    )


def test_nearest_rank():
    _, rows, _, _ = replay("pass")
    rows = [replace(row, elapsed_ms=i) for i, row in enumerate(rows[:20], 1)]
    assert summarize(rows, 20)["p95_ms"] == 19
    assert summarize([replace(rows[0], result="timeout")], 1)["p95_ms"] is None
