import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from marketpilot.core.config import Environment
from marketpilot.main import create_app

from .conftest import make_settings


def test_rejects_placeholder_credentials() -> None:
    with pytest.raises(ValidationError):
        make_settings(url="postgresql+psycopg://u:REPLACE_ME@127.0.0.1:5432/db")


def test_rejects_wrong_scheme() -> None:
    with pytest.raises(ValidationError):
        make_settings(url="sqlite:///x.db")


def test_database_url_not_in_repr() -> None:
    assert "not-a-real-secret" not in repr(make_settings())


def test_docs_disabled_in_production() -> None:
    with TestClient(create_app(make_settings(env=Environment.PRODUCTION))) as c:
        assert c.get("/docs").status_code == 404
        assert c.get("/openapi.json").status_code == 404


def test_docs_enabled_in_development() -> None:
    with TestClient(create_app(make_settings(env=Environment.DEVELOPMENT))) as c:
        assert c.get("/docs").status_code == 200
