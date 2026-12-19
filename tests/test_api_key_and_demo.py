import os

import httpx
from fastapi.testclient import TestClient

from app import app
from tests.helpers import auth_header, login_ready

client = TestClient(app)
OPERATOR = os.getenv("OPERATOR_BASE", "http://127.0.0.1:8100")


def test_api_key_scopes_required_and_listed():
    token = login_ready(client, "admin")
    headers = auth_header(token)
    catalog = client.get("/api/v1/admin/api-keys/scopes", headers=headers)
    assert catalog.status_code == 200, catalog.text
    scopes = [row["scope"] for row in catalog.json()["data"]]
    assert "demo.timeseries" in scopes

    missing = client.post(
        "/api/v1/admin/api-keys",
        headers=headers,
        json={"name": "pytest-key", "scopes": []},
    )
    assert missing.status_code == 400
    assert missing.json()["error_code"] == "SCOPE_REQUIRED"

    invalid = client.post(
        "/api/v1/admin/api-keys",
        headers=headers,
        json={"name": "pytest-key", "scopes": ["not.a.scope"]},
    )
    assert invalid.status_code == 400
    assert invalid.json()["error_code"] == "INVALID_SCOPE"

    data_token = login_ready(client, "data01")
    denied = client.get("/api/v1/admin/api-keys/scopes", headers=auth_header(data_token))
    assert denied.status_code == 403


def test_admin_creates_api_key_and_operator_writes_demo():
    token = login_ready(client, "admin")
    created = client.post(
        "/api/v1/admin/api-keys",
        headers=auth_header(token),
        json={"name": "pytest-key", "scopes": ["demo.timeseries"]},
    )
    assert created.status_code == 200, created.text
    raw = created.json()["data"]["api_key"]
    assert raw.startswith("dso_")

    web_write = client.post(
        "/api/v1/demo/timeseries",
        headers=auth_header(token),
        json={"source": "pytest-web", "metric": "mw", "value": 12.5},
    )
    assert web_write.status_code == 200

    try:
        health = httpx.get(f"{OPERATOR}/health", timeout=3.0)
    except httpx.HTTPError:
        return
    if health.status_code != 200:
        return

    op = httpx.post(
        f"{OPERATOR}/api/v1/demo/timeseries",
        headers={"X-API-KEY": raw},
        json={"source": "pytest-op", "metric": "mw", "value": 33.3},
        timeout=5.0,
    )
    assert op.status_code == 200, op.text
    listed = httpx.get(
        f"{OPERATOR}/api/v1/demo/timeseries",
        headers={"X-API-KEY": raw},
        params={"source": "pytest-op"},
        timeout=5.0,
    )
    assert listed.status_code == 200
    assert listed.json()["data"]
