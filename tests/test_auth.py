"""Bearer-token authentication tests."""
import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from utils import auth


@pytest.fixture
def client():
    app = FastAPI()

    @app.get("/protected")
    def protected(_=Depends(auth.verify_token)):
        return {"ok": True}

    return TestClient(app)


def test_missing_server_token_returns_503(client, monkeypatch):
    monkeypatch.delenv("API_TOKEN", raising=False)
    response = client.get("/protected", headers={"Authorization": "Bearer anything"})
    assert response.status_code == 503
    assert "API_TOKEN" in response.json()["detail"]


def test_blank_server_token_returns_503(client, monkeypatch):
    monkeypatch.setenv("API_TOKEN", "   ")
    response = client.get("/protected", headers={"Authorization": "Bearer anything"})
    assert response.status_code == 503


def test_missing_authorization_header_returns_401(client, monkeypatch):
    monkeypatch.setenv("API_TOKEN", "expected-token")
    response = client.get("/protected")
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"


def test_wrong_token_returns_401(client, monkeypatch):
    monkeypatch.setenv("API_TOKEN", "expected-token")
    response = client.get("/protected", headers={"Authorization": "Bearer wrong-token"})
    assert response.status_code == 401


def test_wrong_scheme_returns_401(client, monkeypatch):
    monkeypatch.setenv("API_TOKEN", "expected-token")
    response = client.get("/protected", headers={"Authorization": "Basic expected-token"})
    assert response.status_code == 401


def test_correct_token_succeeds_and_uses_constant_time_compare(client, monkeypatch):
    monkeypatch.setenv("API_TOKEN", " expected-token ")
    calls = []
    real_compare = auth.hmac.compare_digest

    def spy(a, b):
        calls.append((a, b))
        return real_compare(a, b)

    monkeypatch.setattr(auth.hmac, "compare_digest", spy)
    response = client.get("/protected", headers={"Authorization": "Bearer expected-token"})
    assert response.status_code == 200
    assert response.json() == {"ok": True}
    assert calls == [("expected-token", "expected-token")]


def test_token_is_read_at_request_time(client, monkeypatch):
    monkeypatch.setenv("API_TOKEN", "first-token")
    assert (
        client.get("/protected", headers={"Authorization": "Bearer first-token"}).status_code
        == 200
    )
    monkeypatch.setenv("API_TOKEN", "second-token")
    assert (
        client.get("/protected", headers={"Authorization": "Bearer first-token"}).status_code
        == 401
    )
    assert (
        client.get("/protected", headers={"Authorization": "Bearer second-token"}).status_code
        == 200
    )
