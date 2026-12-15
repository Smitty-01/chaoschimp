import json
from datetime import UTC, datetime, timedelta
import pytest
from resiliencelab.local import Stream, Local
from resiliencelab.storage import Ledger, Conflict
from resiliencelab.worker import Simulated, run
from resiliencelab.evidence import replay


def test_remote_context_blocked(monkeypatch):
    from resiliencelab.local import docker

    monkeypatch.setenv("DOCKER_HOST", "tcp://remote.example:2375")
    monkeypatch.setattr(
        "resiliencelab.local._command", lambda *args: pytest.fail("unexpected command")
    )
    with pytest.raises(ValueError, match="Local Docker"):
        docker("ps")


@pytest.mark.parametrize(
    "failures,remaining,abort", [(20, 2, False), (21, 2, True), (0, 1, True)]
)
def test_complete_window_safety(tmp_path, failures, remaining, abort):
    db = Ledger(tmp_path)
    db.submit("safety", dict(mode="local"))
    job = db.claim(True)
    local = Local(job)
    anchor = datetime.now(UTC) - timedelta(seconds=10)
    stream = Stream(tmp_path / "unwritten")
    stream.starts = {"search_outcome": anchor, "proxy_health": anchor}
    stream.probes = {i: ("timeout" if i < failures else "ok", 5) for i in range(200)}
    stream.health = {i: frozenset("AC"[:remaining]) for i in range(11)}
    local.stream = stream
    result = local.observe(dict(anchor=anchor.isoformat(), delay_s=15))
    assert isinstance(result, str) == abort
    db.engine.dispose()


def test_restart_after_local_stop(tmp_path, monkeypatch):
    db = Ledger(tmp_path)
    db.submit("local", dict(mode="local"))
    job = db.claim(True)
    local = Local(job)
    now = db.clock().isoformat()
    replica = dict(Id="B", State=dict(Status="exited", FinishedAt=now))
    monkeypatch.setattr("resiliencelab.local.containers", lambda: [{}, replica, {}])
    monkeypatch.setattr(
        "resiliencelab.local.docker", lambda *args: pytest.fail("unexpected command")
    )
    state = dict(container="B", intent=dict(token="saved", target="B", submitted=now))
    result = local.reconcile(state)
    assert result["token"] == "saved" and result["started"] == now
    replica["Id"] = "other"
    with pytest.raises(RuntimeError):
        local.reconcile(state)


def test_clock_alignment_and_partial_records(tmp_path):
    path = tmp_path / "test.jsonl"
    tags = dict(
        start="1700000000000", slot="0", result="ok", known="true", members='{"a":"A"}'
    )

    def point(name, slot):
        return (
            json.dumps(
                dict(
                    type="Point",
                    metric=name,
                    data=dict(value=5, tags=dict(tags, slot=str(slot))),
                )
            )
            + "\n"
        )

    path.write_text(
        point("search_outcome", 0)
        + point("proxy_health", 0)
        + point("search_outcome", 1201)[:-1]
    )
    stream = Stream(path)
    stream.refresh()
    assert len(stream.probes) == 1
    with path.open("a") as f:
        f.write("\n" + point("proxy_health", 61) + point("dropped_iterations", 0))
    stream.refresh()
    anchor = datetime.fromtimestamp(1700000060.007, UTC)
    probes, health, meta = stream.window(anchor, True)
    assert probes[1].scheduled_at == anchor
    assert health[1].at == anchor and health[1].healthy_ids == {"A"}
    assert meta["first_health_slot"] == 61 and meta["dropped"] == 5
    assert probes[0].scheduled_at == anchor - timedelta(seconds=60)


def test_quarantine(tmp_path):
    db = Ledger(tmp_path)
    body = dict(mode="replay", fixture="pass")
    db.submit("one", body)
    job = db.claim()

    class Unsafe(Simulated):
        def cleanup(self, state):
            return False

    run(job, Unsafe(job))
    assert replay(job.path)["cleanup"] == "NEEDS_ATTENTION"
    with pytest.raises(Conflict):
        db.submit("two", body)


def test_local_opt_in_and_target_recheck(tmp_path, monkeypatch):
    db = Ledger(tmp_path)
    db.submit("one", dict(mode="local"))
    assert db.claim() is None
    job = db.claim(True)
    local = Local(job)
    monkeypatch.setattr("resiliencelab.local.containers", lambda: [])
    monkeypatch.setattr(
        "resiliencelab.local.docker", lambda *args: pytest.fail("unexpected command")
    )
    with pytest.raises(RuntimeError):
        local.inject(dict(original=["A", "B", "C"]))


def test_ambiguous_action_is_never_retried(tmp_path):
    db = Ledger(tmp_path)
    db.submit("one", dict(mode="replay", fixture="pass"))
    job = db.claim()
    job.checkpoint(
        "INJECTING",
        intent=dict(target="B", token="old", submitted=db.clock().isoformat()),
    )
    run(job)
    assert job.read()["verdict"] == "INCONCLUSIVE"
    assert not (job.path / "accepted").exists()
