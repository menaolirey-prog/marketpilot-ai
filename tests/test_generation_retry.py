"""Reintento ÚNICO de la generación cuando el proveedor rechaza su salida con `json_validate_failed`.

PostgreSQL 17 real, proveedor SIMULADO (sin red), IdP FALSO. Cada intento es una ejecución E3 distinta
(fila propia en llm_runs y reserva propia); ante 401/403/429 no hay reintento; si la campaña cambia
durante la espera, el reintento no sale.
"""
# ruff: noqa: F811

import json
import uuid
from collections.abc import Callable
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text

from marketpilot.llm.base import InvalidOutputError, LlmError, ProviderCallError, RateLimitError
from marketpilot.llm.mock import MockProvider
from marketpilot.main import create_app

from .authkit import FakeJwksFetcher, auth_settings
from .pg import PgUrls
from .test_auth_api import Caller, Cast, admin, call, cast, client, detail, fetcher, idp  # noqa: F401
from .test_campaigns import cmd, configure_llm, new_campaign, world  # noqa: F401
from .test_kb_api import approve, approved, create, product, submit_ready, team, vurl  # noqa: F401

pytestmark = pytest.mark.integration


def schema_rejected() -> LlmError:
    exc = InvalidOutputError()
    exc.http_status, exc.provider_code = 400, "json_validate_failed"
    return exc


def scripted(*errors: LlmError | None) -> tuple[type[MockProvider], list[int]]:
    """Proveedor simulado: la llamada N lanza errors[N] (None = respuesta simulada válida)."""
    calls: list[int] = []

    class Scripted(MockProvider):
        def complete(self, request: Any, *, api_key: str | None, timeout_seconds: float) -> Any:
            calls.append(1)
            planned = errors[len(calls) - 1] if len(calls) <= len(errors) else None
            if planned is not None:
                raise planned
            return super().complete(request, api_key=api_key, timeout_seconds=timeout_seconds)

    return Scripted, calls


def submit(
    pg: PgUrls, idp: Any, fetcher: FakeJwksFetcher, call: Caller, tenant: uuid.UUID,
    provider: type[MockProvider], on_sleep: Callable[[float], None] | None = None,
) -> tuple[dict[str, Any], list[float]]:  # fmt: skip
    sleeps: list[float] = []
    app = create_app(
        auth_settings(pg.app, pg.auth, idp), jwks_fetcher=fetcher, llm_factories={"mock": provider}
    )
    with TestClient(app) as client:
        service = app.state.campaign_service
        service._retry_wait = lambda: 61.0

        def sleep(seconds: float) -> None:
            sleeps.append(seconds)
            if on_sleep is not None:
                on_sleep(seconds)

        service._sleep = sleep
        hcall = Caller(client, idp, call.cast)
        c = new_campaign(hcall, "editor1", tenant)
        d = cmd(hcall, "editor1", tenant, c["id"], "SUBMIT_BRIEF", 0).json()["campaign"]
    return d, sleeps


def runs(admin: Engine, cid: str) -> list[tuple[str, str | None]]:
    with admin.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT status, error_code FROM llm_runs WHERE campaign_id = :c ORDER BY created_at"
            ),
            {"c": cid},
        ).all()
    return [(r.status, r.error_code) for r in rows]


def failure_payload(admin: Engine, cid: str) -> dict[str, Any]:
    with admin.connect() as conn:
        raw = conn.execute(
            text(
                "SELECT payload FROM campaign_events WHERE campaign_id = :c AND command = 'GENERATION_FAILED'"
            ),
            {"c": cid},
        ).scalar_one()
    return raw if isinstance(raw, dict) else json.loads(raw)


def test_schema_rejection_is_retried_once_in_its_own_run(
    pg: PgUrls, call: Caller, world: Cast, idp: Any, fetcher: FakeJwksFetcher, admin: Engine
) -> None:
    provider, calls = scripted(schema_rejected())
    d, sleeps = submit(pg, idp, fetcher, call, world.t1, provider)
    assert d["state"] == "ESTRATEGIA_EN_REVISION"
    assert len(calls) == 2 and sleeps == [61.0]  # espera al minuto siguiente: cuota propia
    assert runs(admin, d["id"]) == [("error", "INVALID_OUTPUT"), ("ok", None)]


def test_schema_rejection_twice_fails_without_a_third_request(
    pg: PgUrls, call: Caller, world: Cast, idp: Any, fetcher: FakeJwksFetcher, admin: Engine
) -> None:
    provider, calls = scripted(schema_rejected(), schema_rejected(), None)
    d, sleeps = submit(pg, idp, fetcher, call, world.t1, provider)
    assert d["state"] == "FALLIDA" and d["last_error_code"] == "INVALID_OUTPUT"
    assert len(calls) == 2 and len(sleeps) == 1
    assert runs(admin, d["id"]) == [("error", "INVALID_OUTPUT")] * 2
    payload = failure_payload(admin, d["id"])
    assert (
        payload["code"] == "INVALID_OUTPUT" and payload["provider_code"] == "json_validate_failed"
    )


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (ProviderCallError("AUTH"), "AUTH"),  # 401 / 403
        (RateLimitError(None), "RATE_LIMITED"),  # 429
        (ProviderCallError("MODEL_NOT_AUTHORIZED"), "MODEL_NOT_AUTHORIZED"),
        (ProviderCallError("UNAVAILABLE", retryable=True), "UNAVAILABLE"),
        (InvalidOutputError(), "INVALID_OUTPUT"),  # esquema rechazado SIN código del proveedor
    ],
    ids=["auth", "429", "modelo", "5xx", "invalid-sin-codigo"],
)
def test_no_retry_for_other_provider_errors(
    pg: PgUrls, call: Caller, world: Cast, idp: Any, fetcher: FakeJwksFetcher, admin: Engine,
    error: LlmError, code: str,
) -> None:  # fmt: skip
    provider, calls = scripted(error, None)
    d, sleeps = submit(pg, idp, fetcher, call, world.t1, provider)
    assert d["state"] == "FALLIDA" and d["last_error_code"] == code
    assert len(calls) == 1 and sleeps == []  # max_retries=0 en la configuración del tenant
    assert len(runs(admin, d["id"])) == 1


def test_no_retry_if_the_campaign_changed_during_the_wait(
    pg: PgUrls, call: Caller, world: Cast, idp: Any, fetcher: FakeJwksFetcher, admin: Engine
) -> None:
    provider, calls = scripted(schema_rejected(), None)

    def concurrent_change(_: float) -> None:  # otra operación gana la carrera durante la espera
        with admin.begin() as conn:
            conn.execute(text("SET LOCAL session_replication_role = replica"))
            conn.execute(text("UPDATE campaigns SET row_version = row_version + 1 WHERE tenant_id = :t "
                              "AND state = 'GENERANDO_ESTRATEGIA'"), {"t": world.t1})  # fmt: skip

    d, sleeps = submit(pg, idp, fetcher, call, world.t1, provider, on_sleep=concurrent_change)
    assert len(calls) == 1 and len(sleeps) == 1  # el reintento no salió a la red
    assert len(runs(admin, d["id"])) == 1
