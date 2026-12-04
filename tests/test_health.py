from fastapi.testclient import TestClient

from app.main import app


def test_health_endpoint_is_live() -> None:
    response = TestClient(app).get("/healthz")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "replica_id": "unknown"}
