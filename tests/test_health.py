from fastapi.testclient import TestClient

from marketpilot import __version__


def test_health_ok(client: TestClient) -> None:
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "version": __version__}


def test_ready_returns_503_without_leaking_details(client: TestClient) -> None:
    response = client.get("/ready")
    assert response.status_code == 503
    assert response.json() == {"status": "unavailable"}
    assert "not-a-real-secret" not in response.text
    assert "127.0.0.1" not in response.text
