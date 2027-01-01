from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient


class FakeResult:
    def __init__(self, value):
        self.value = value

    def scalars(self):
        return self

    def first(self):
        return self.value


class FakeDatabase:
    def __init__(self, result=None):
        self.result = result
        self.added = None

    async def execute(self, _statement):
        return FakeResult(self.result)

    def add(self, instance):
        self.added = instance

    async def commit(self):
        pass

    async def refresh(self, instance):
        instance.id = 42


@pytest.fixture
def api_app(monkeypatch):
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("CORS_ORIGINS", "http://localhost:3000")
    from app.main import app

    yield app
    app.dependency_overrides.clear()


def create_client(api_app, database, client_ip):
    from app.database.database import get_db

    async def override_get_db():
        yield database

    api_app.dependency_overrides[get_db] = override_get_db
    return TestClient(
        api_app,
        raise_server_exceptions=False,
        client=(client_ip, 50000),
    )


def test_login_succeeds_and_returns_rate_limit_headers(api_app, monkeypatch):
    from app.api import auth

    user = SimpleNamespace(id=7, email="user@example.com", password_hash="hashed")
    client = create_client(api_app, FakeDatabase(user), "198.51.100.11")
    monkeypatch.setattr(auth, "verify_password", lambda _plain, _hashed: True)
    monkeypatch.setattr(auth, "create_access_token", lambda *_args: "test-token")

    try:
        response = client.post(
            "/api/auth/login",
            json={"email": "user@example.com", "password": "valid-password"},
        )
    finally:
        client.close()

    assert response.status_code == 200
    assert response.json() == {"access_token": "test-token", "token_type": "bearer"}
    assert response.headers["x-ratelimit-limit"] == "10"
    assert response.headers["x-ratelimit-remaining"] == "9"


def test_login_rejects_invalid_credentials(api_app, monkeypatch):
    from app.api import auth

    user = SimpleNamespace(id=7, email="user@example.com", password_hash="hashed")
    client = create_client(api_app, FakeDatabase(user), "198.51.100.12")
    monkeypatch.setattr(auth, "verify_password", lambda _plain, _hashed: False)

    try:
        response = client.post(
            "/api/auth/login",
            json={"email": "user@example.com", "password": "wrong-password"},
        )
    finally:
        client.close()

    assert response.status_code == 401
    assert response.json()["detail"] == "Invalid email or password"


def test_registration_creates_user_and_returns_rate_limit_headers(api_app, monkeypatch):
    from app.api import auth

    database = FakeDatabase()
    client = create_client(api_app, database, "198.51.100.13")
    monkeypatch.setattr(auth, "hash_password", lambda _password: "hashed-password")
    monkeypatch.setattr(auth, "create_access_token", lambda *_args: "registered-token")

    try:
        response = client.post(
            "/api/auth/register",
            json={
                "name": "Test User",
                "email": "new@example.com",
                "password": "strong-password",
            },
        )
    finally:
        client.close()

    assert response.status_code == 200
    assert response.json() == {
        "access_token": "registered-token",
        "token_type": "bearer",
    }
    assert database.added.email == "new@example.com"
    assert database.added.password_hash == "hashed-password"
    assert response.headers["x-ratelimit-limit"] == "10"


def test_auth_rate_limit_returns_429(api_app):
    client = create_client(api_app, FakeDatabase(), "198.51.100.14")
    payload = {"email": "user@example.com", "password": "wrong-password"}

    try:
        responses = [
            client.post("/api/auth/login", json=payload)
            for _ in range(11)
        ]
    finally:
        client.close()

    assert all(response.status_code == 401 for response in responses[:10])
    assert responses[10].status_code == 429


def test_unhandled_error_has_cors_headers_for_allowed_origin(api_app):
    from app.core.config import settings

    async def raise_unhandled_error():
        raise RuntimeError("test failure")

    api_app.add_api_route("/__test__/unhandled-error", raise_unhandled_error)
    origin = settings.CORS_ORIGINS.split(",")[0]
    client = TestClient(
        api_app,
        raise_server_exceptions=False,
        client=("198.51.100.15", 50000),
    )

    try:
        response = client.get(
            "/__test__/unhandled-error",
            headers={"Origin": origin},
        )
    finally:
        client.close()

    assert response.status_code == 500
    assert response.headers["access-control-allow-origin"] == origin
    assert response.headers["access-control-allow-credentials"] == "true"
    assert response.headers["vary"] == "Origin"
