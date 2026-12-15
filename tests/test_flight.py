from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError

from flight_api.app import app


def test_readiness_and_liveness():
    with TestClient(app) as client:
        assert client.get("/health/ready").status_code == 200
        app.state.ready = False
        assert client.get("/health/live").status_code == 200
        assert client.get("/health/ready").status_code == 503


def test_unavailable_database(monkeypatch):
    def unavailable():
        raise OperationalError(None, None, Exception("sensitive details"))

    with TestClient(app) as client:
        monkeypatch.setattr(app.state.engine, "connect", unavailable)
        assert client.get("/flights?origin=bom&destination=DEL").status_code == 422
        r = client.get("/flights?origin=BOM&destination=DEL")
        assert r.status_code == 503 and "sensitive" not in r.text
        assert client.get("/health/ready").status_code == 200
