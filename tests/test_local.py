import pytest

from load.baseline import analyze


def points():
    for metric, count in [("search_outcome", 1200), ("proxy_health", 12)]:
        for i in range(count):
            tags = dict(
                slot=str(i),
                start="1500000000000",
                result="ok",
                replica=str(i % 3),
                known="true",
                ids="abc",
            )
            yield dict(type="Point", metric=metric, data=dict(value=4, tags=tags))


def test_local_baseline():
    assert analyze(points())["passed"]


@pytest.mark.parametrize("offset,expected", [(1, True), (50, False)])
def test_executor_skew(offset, expected):
    rows = list(points())
    for row in rows[-12:]:
        row["data"]["tags"]["start"] = str(1500000000000 + offset)
    assert analyze(rows)["passed"] is expected


@pytest.mark.parametrize(
    "problem", ["drop", "missing", "duplicate", "empty", "down", "unknown"]
)
def test_unsafe_baseline(problem):
    rows = list(points())
    if problem == "drop":
        rows.append(dict(type="Point", metric="dropped_iterations", data=dict(value=1)))
    if problem == "missing":
        rows.pop(0)
    if problem == "duplicate":
        rows[1] = rows[0]
    if problem == "empty":
        for row in rows[:2]:
            row["data"]["tags"]["result"] = "invalid_body"
    if problem == "down":
        rows[-1]["data"]["tags"]["ids"] = "ac"
    if problem == "unknown":
        rows[-1]["data"]["tags"]["known"] = "false"
    assert not analyze(rows)["passed"]
