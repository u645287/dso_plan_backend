from fastapi.testclient import TestClient

from app import app

client = TestClient(app)


def test_health_liveness():
    res = client.get("/health")
    assert res.status_code == 200
    assert res.json()["status"] == "ok"


def test_health_deps():
    res = client.get("/health/deps")
    body = res.json()
    assert "items" in body
    assert "postgres" in body["items"]
    assert body["items"]["postgres"]["status"] == "ok"
    assert body["items"]["timescaledb"]["status"] == "ok"
