import os
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from marketpilot.core.config import Environment, Settings
from marketpilot.main import create_app

# URL sintáctica válida que apunta a un puerto cerrado: sirve para pruebas sin base de datos.
UNREACHABLE_URL = "postgresql+psycopg://user:not-a-real-secret@127.0.0.1:1/none"


def make_settings(env: Environment = Environment.TEST, url: str = UNREACHABLE_URL) -> Settings:
    # _env_file=None evita que un .env local contamine las pruebas.
    return Settings(_env_file=None, env=env, database_url=url)


@pytest.fixture
def client() -> Iterator[TestClient]:
    with TestClient(create_app(make_settings())) as c:
        yield c


@pytest.fixture
def test_database_url() -> str:
    url = os.environ.get("MARKETPILOT_TEST_DATABASE_URL")
    if not url:
        pytest.skip("MARKETPILOT_TEST_DATABASE_URL no definida")
    return url
