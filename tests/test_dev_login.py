"""Entrada local de desarrollo: solo development + loopback, nunca contenedor ni producción. Sin base de datos."""

from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from marketpilot.auth import dev_login
from marketpilot.core.config import Environment, Settings
from marketpilot.main import create_app

DB = "postgresql+psycopg://u:ci-only-ephemeral-xxxxxxxx@127.0.0.1:1/x"  # pragma: allowlist secret


def make(env: Environment = Environment.DEVELOPMENT, **kw: Any) -> Settings:
    return Settings(_env_file=None, env=env, database_url=DB, **({"auth_database_url": DB} | kw))


def test_off_by_default_no_endpoint_no_flag() -> None:
    with TestClient(create_app(make(dev_login=False))) as c:
        assert c.post("/v1/dev/login").status_code == 404
        assert c.get("/v1/auth/config").json()["dev_login"] is False


@pytest.mark.parametrize("env", [Environment.PRODUCTION, Environment.TEST])
def test_refuses_outside_development(env: Environment) -> None:
    with pytest.raises(ValidationError):
        make(env, dev_login=True)


def test_refuses_in_container(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MARKETPILOT_IN_CONTAINER", "1")
    with pytest.raises(ValidationError):
        make(dev_login=True)


def test_requires_auth_database() -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, env=Environment.DEVELOPMENT, database_url=DB, dev_login=True)


def test_token_issued_on_loopback_and_verified() -> None:
    app = create_app(make(dev_login=True))
    with TestClient(app, base_url="http://127.0.0.1:8000", client=("127.0.0.1", 5000)) as c:
        assert c.get("/v1/auth/config").json() == {
            "enabled": False, "dev_login": True, "issuer": None, "client_id": None,
            "authorization_endpoint": None, "token_endpoint": None, "scope": None,
        }  # fmt: skip
        token = c.post("/v1/dev/login").json()["access_token"]
        identity = app.state.verifier.verify(token)
        assert (identity.issuer, identity.subject) == (dev_login.DEV_ISSUER, dev_login.DEV_SUBJECT)


def test_rejects_non_loopback_host() -> None:
    with TestClient(
        create_app(make(dev_login=True)), base_url="http://evil.example", client=("127.0.0.1", 5000)
    ) as c:
        assert c.post("/v1/dev/login").status_code == 404


def test_rejects_non_loopback_client() -> None:
    app = create_app(make(dev_login=True))
    with TestClient(app, base_url="http://127.0.0.1", client=("203.0.113.9", 5000)) as c:
        assert c.post("/v1/dev/login").status_code == 404
