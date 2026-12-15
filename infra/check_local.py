"""Run manually inside flight-a against the disposable Compose database only."""

from time import monotonic

import httpx
from sqlalchemy import text

from flight_api.app import make_engine

with httpx.Client(base_url="http://proxy:8080", timeout=3) as client:
    route = "/flights?origin=BOM&destination=DEL"
    responses = [client.get(route) for _ in range(6)]
    assert all(
        r.json()
        == {
            "flights": [
                {
                    "id": "LAB101",
                    "origin": "BOM",
                    "destination": "DEL",
                    "available_seats": 42,
                }
            ]
        }
        for r in responses
    )
    ids = {r.headers["X-Replica"] for r in responses}
    assert len(ids) == 3, ids
    print("Seeded route served by", sorted(ids))
    assert client.get("/flights?origin=DEL&destination=BOM").json() == {"flights": []}
    print("Empty route OK")
    with make_engine().begin() as conn:
        conn.execute(text("LOCK TABLE flights IN ACCESS EXCLUSIVE MODE"))
        start = monotonic()
        r = client.get(route)
        elapsed = monotonic() - start
        assert (
            r.status_code == 504
            and r.json()["detail"] == "database timeout"
            and elapsed < 2
        )
        assert client.get("/health/ready").status_code == 200
        print("Database timeout", r.status_code, round(elapsed, 3), "s")
    assert client.get(route).status_code == 200
