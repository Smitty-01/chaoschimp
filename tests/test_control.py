from datetime import UTC, datetime, timedelta
import pytest
from fastapi.testclient import TestClient
from resiliencelab.api import create_app
from resiliencelab.storage import Ledger, LostLease, sql
from resiliencelab.worker import Simulated, run, step
from resiliencelab.evidence import replay

BODY = dict(mode="replay", profile="single-instance-loss-v1", fixture="pass")
HEAD = {"Idempotency-Key": "one"}


def test_concurrent_submits_and_claims(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    db = Ledger(tmp_path)
    with ThreadPoolExecutor(4) as pool:
        ids = list(pool.map(lambda _: db.submit("same", BODY), range(8)))
        jobs = list(pool.map(lambda _: db.claim(), range(4)))
    assert len(set(ids)) == 1
    assert sum(job is not None for job in jobs) == 1
    db.engine.dispose()


def test_tampered_evidence(lab):
    db, _ = lab
    db.submit("one", BODY)
    job = db.claim()
    run(job)
    with (job.path / "probes.jsonl").open("a") as f:
        f.write("{}\n")
    with pytest.raises(ValueError, match="checksum"):
        replay(job.path)


def test_stop_before_baseline(lab):
    db, c = lab
    rid = db.submit("one", BODY)
    db.stop(rid)
    run(db.claim())
    assert c.get(f"/runs/{rid}/report").json()["verdict"] == "ABORTED"
    with db.engine.connect() as conn:
        assert sql(conn, "select count(*) from actions").scalar() == 0


@pytest.fixture
def lab(tmp_path):
    db = Ledger(tmp_path)
    with TestClient(create_app(db)) as client:
        yield db, client
    db.engine.dispose()


def test_api(lab):
    db, c = lab

    def post(key="one", **changes):
        return c.post(
            "/runs", json=dict(BODY, **changes), headers={"Idempotency-Key": key}
        )

    assert c.get("/profiles").json()[0]["name"] == BODY["profile"]
    for changes in [
        dict(mode="aws"),
        dict(mode="local"),
        dict(fixture="x"),
        dict(target="flight-c"),
    ]:
        assert post(**changes).status_code == 422
    assert c.get("/runs/unknown").status_code == 404
    res = post()
    assert res.status_code == 202
    url = res.json()["status_url"]
    assert post().json() == res.json()
    assert post("two").status_code == 409
    assert post(fixture="blocked").status_code == 409
    assert c.get(url + "/report").status_code == 409
    job = db.claim()
    assert db.claim() is None
    run(job)
    report = c.get(url + "/report").json()
    assert report["verdict"] == "PASS" and report == replay(job.path)
    assert post().json()["run_id"] == job.id
    assert len(c.get("/runs").json()) == 1
    assert c.get(url + "/events?after=1").json()[0]["event"] == "PREFLIGHT"
    with db.engine.connect() as conn:
        assert sql(conn, "select count(*) from actions").scalar() == 1


@pytest.mark.parametrize("phase", ["BASELINING", "OBSERVING"])
def test_stop(lab, phase):
    db, c = lab
    url = c.post("/runs", json=BODY, headers=HEAD).json()["status_url"]
    job = db.claim()
    provider = Simulated(job)
    while job.read()["phase"] != phase:
        step(job, provider)
    for _ in range(2):
        assert c.post(url + "/stop").json()["stop"]
    run(job)
    assert c.get(url + "/report").json()["verdict"] == "ABORTED"
    assert (job.path / "accepted").exists() == (phase == "OBSERVING")
    assert (
        sum(e["event"] == "STOP_REQUESTED" for e in c.get(url + "/events").json()) == 1
    )


def test_crash(lab):
    db, c = lab
    now = datetime.now(UTC)
    db.clock = lambda: now
    db.submit("first", BODY)
    old = db.claim()

    class Crash(Simulated):
        def inject(self, state):
            super().inject(state)
            raise SystemExit

    with pytest.raises(SystemExit):
        run(old, Crash(old))
    assert old.read()["phase"] == "INJECTING"
    now += timedelta(minutes=2)
    fresh = Ledger(db.root, db.clock).claim()
    with pytest.raises(LostLease):
        old.checkpoint("OBSERVING")
    run(fresh)
    assert fresh.read()["verdict"] == "PASS"
    assert (
        fresh.read()["state"]["receipt"]["external"]
        == (old.path / "accepted").read_text()
    )


@pytest.mark.parametrize(
    "fixture,verdict",
    [
        ("blocked", "BLOCKED"),
        ("aborted", "ABORTED"),
        ("slow-replacement", "FAIL"),
        ("missing-health", "INCONCLUSIVE"),
    ],
)
def test_fixtures(lab, fixture, verdict):
    db, _ = lab
    db.submit("one", dict(BODY, fixture=fixture))
    job = db.claim()
    run(job)
    assert job.read()["verdict"] == verdict
