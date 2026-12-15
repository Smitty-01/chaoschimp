import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from fastapi.testclient import TestClient

from resiliencelab.api import create_app
from resiliencelab.dashboard import sanitize_report, timeline_summary
from resiliencelab.storage import Ledger
from resiliencelab.worker import run


def test_sanitize_report_aliases_raw_ids():
    raw = {
        "run_id": "run_abc",
        "verdict": "ABORTED",
        "lost": "i-07d56eb241cc136fb",
        "replacement": "i-09faf3c4219b46bbb",
        "reasons": ["Lost i-07d56eb241cc136fb before replacement"],
        "diagnostics": ["INJECTING: i-07d56eb241cc136fb timeout"],
    }
    clean = sanitize_report(raw)
    assert clean["sanitized"] is True
    assert clean["lost"] != "i-07d56eb241cc136fb"
    assert clean["replacement"] != "i-09faf3c4219b46bbb"
    assert "i-07d56eb241cc136fb" not in json.dumps(clean)
    assert "i-09faf3c4219b46bbb" not in json.dumps(clean)
    assert raw["lost"] == "i-07d56eb241cc136fb"


def test_timeline_summary_extracts_markers():
    t0 = datetime(2026, 12, 16, 0, 0, 0, tzinfo=UTC)
    report = {
        "observation_start": t0.isoformat(),
        "objectives": {"replicas": 3},
        "baseline": {
            "windows": [
                {
                    "start_s": -10,
                    "failed": 0,
                    "scheduled": 200,
                    "missing": 0,
                    "error_rate": 0.0,
                    "passed": True,
                }
            ],
            "missing": 0,
            "missing_health_s": [],
        },
        "windows": [
            {
                "start_s": 0,
                "failed": 18,
                "scheduled": 200,
                "missing": 0,
                "error_rate": 0.09,
                "passed": False,
            },
            {
                "start_s": 10,
                "failed": 0,
                "scheduled": 200,
                "missing": 0,
                "error_rate": 0.0,
                "passed": True,
            },
        ],
        "missing": 0,
        "dropped": 0,
        "invalid_schedule": False,
        "missing_health_s": [90],
    }
    health = [
        {"at": (t0 - timedelta(seconds=5)).isoformat(), "healthy_ids": ["A", "B", "C"]},
        {"at": t0.isoformat(), "healthy_ids": ["A", "C"]},
    ]
    markers = timeline_summary(report, health)
    assert markers["fault_at"] == t0.isoformat()
    assert markers["peak_window"]["start_s"] == 0
    assert markers["last_good_sample"]["offset_s"] == -5
    assert markers["telemetry_gaps"]["missing_health_s"] == [90]


def test_dashboard_routes_and_sanitized_download(tmp_path: Path):
    db = Ledger(tmp_path)
    with TestClient(create_app(db)) as client:
        home = client.get("/")
        assert home.status_code == 200
        assert "Run Offline Replay" in home.text

        # Queue via browser form (replay only) without follow_redirects first
        queued = client.post(
            "/dashboard/replay", data={"fixture": "pass"}, follow_redirects=False
        )
        assert queued.status_code == 303
        detail_url = queued.headers["location"]
        rid1 = detail_url.rsplit("/", 1)[-1]

        # Pending view shows stale/in-progress banner & sanitized download returns 409
        pending_html = client.get(detail_url).text
        assert "Run is in progress" in pending_html
        assert client.get(f"/runs/{rid1}/report/sanitized").status_code == 409

        # Execute run 1 (pass) and run 2 (missing-health)
        run(db.claim())
        rid2 = db.submit(
            "missing-key",
            {
                "mode": "replay",
                "profile": "single-instance-loss-v1",
                "fixture": "missing-health",
            },
        )
        run(db.claim())

        runs_html = client.get("/dashboard").text
        assert rid1[:16] in runs_html and rid2[:16] in runs_html
        assert "PASS" in runs_html and "INCONCLUSIVE" in runs_html

        detail_html = client.get(f"/dashboard/runs/{rid1}").text
        assert "Service Recovery" in detail_html
        assert "Capacity Recovery" in detail_html
        assert "Fault timestamp" in detail_html
        assert "Last good sample" in detail_html
        assert "Peak error window" in detail_html
        assert "Telemetry gaps" in detail_html
        assert f"/runs/{rid1}/report/sanitized" in detail_html

        missing_html = client.get(f"/dashboard/runs/{rid2}").text
        assert "GAP" in missing_html

        dl = client.get(f"/runs/{rid1}/report/sanitized")
        assert dl.status_code == 200
        assert "attachment;" in dl.headers["content-disposition"]
        assert dl.json()["sanitized"] is True
        assert dl.json()["verdict"] == "PASS"

        cmp_html = client.get(f"/dashboard/compare?runs={rid1}&runs={rid2}").text
        assert "Comparison Summary" in cmp_html
        assert "Sample count: 2 runs" in cmp_html

        assert client.get("/dashboard/compare?runs=does-not-exist").status_code == 404
    db.engine.dispose()
