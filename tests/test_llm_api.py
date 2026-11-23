"""API del registro LLM: configuración por empresa, presupuesto, ejecuciones y sondeo (proveedor simulado)."""
# ruff: noqa: F811

import uuid

import pytest
from sqlalchemy import Engine, text

from .e22b import Seeder
from .test_auth_api import Caller, Cast, admin, call, cast, client, detail, fetcher, idp  # noqa: F401

pytestmark = pytest.mark.integration

CANARY = "CANARY-API-KEY-93b1"


@pytest.fixture
def model(seeder: Seeder) -> str:
    return seeder.price_model("0.25", "0.75")


def settings(model: str, **over: object) -> dict[str, object]:
    return {
        "provider": "mock",
        "model": model,
        "max_tokens": 64,
        "timeout_seconds": 5,
        "max_retries": 0,
        **over,
    }


def test_only_admin_and_owner_manage_settings_and_budget(
    call: Caller, cast: Cast, model: str
) -> None:
    for who in ("editor1", "approver1", "viewer1"):
        assert call("GET", "/v1/llm/settings", who, cast.t1).status_code == 403, who
        assert (
            call("PUT", "/v1/llm/settings", who, cast.t1, json=settings(model)).status_code == 403
        ), who
        assert (
            call("PUT", "/v1/llm/budget", who, cast.t1, json={"limit_tokens": 10}).status_code
            == 403
        ), who
        assert call("POST", "/v1/llm/probe", who, cast.t1).status_code == 403, who
    assert call("GET", "/v1/llm/settings", "admin1", cast.t1).json() is None
    put = call(
        "PUT",
        "/v1/llm/settings",
        "admin1",
        cast.t1,
        json=settings(model, secret_ref="env:MARKETPILOT_SECRET_DEMO"),
    )
    assert (
        put.status_code == 200
        and put.json()["has_secret"] is True
        and put.json()["secret_ref"] is None
    )
    got = call("GET", "/v1/llm/settings", "owner1", cast.t1).json()
    assert (
        got["model"] == model and got["secret_ref"] is None and got["has_secret"] is True
    )  # el puntero no se devuelve
    again = call("PUT", "/v1/llm/settings", "admin1", cast.t1, json=settings(model, max_tokens=128))
    assert again.json()["has_secret"] is True  # no enviar el puntero lo conserva
    assert [
        m["model"]
        for m in call("GET", "/v1/llm/models", "admin1", cast.t1).json()
        if m["model"] == model
    ] == [model]


def test_settings_validation_rejects_unknown_models_secrets_and_insecure_endpoints(
    call: Caller, cast: Cast, model: str
) -> None:
    bad = [
        settings("modelo-no-listado"),
        settings(model, api_key=CANARY),  # una clave nunca se acepta como campo
        settings(model, secret_ref=CANARY + " con espacios"),
        settings(model, endpoint="http://inseguro.example.invalid"),
        settings(model, provider="otro"),
        settings(model, max_tokens=0),
        settings(model, timeout_seconds=9999),
        {**settings(model), "tenant_id": str(cast.t2)},
    ]
    for body in bad:
        r = call("PUT", "/v1/llm/settings", "admin1", cast.t1, json=body)
        assert r.status_code == 422, (body, r.text)
    assert CANARY not in call("GET", "/v1/llm/settings", "admin1", cast.t1).text


def test_budget_probe_runs_usage_and_audit_without_exposing_prompts_or_secrets(
    call: Caller, cast: Cast, model: str, admin: Engine
) -> None:
    assert (
        call("PUT", "/v1/llm/settings", "admin1", cast.t1, json=settings(model)).status_code == 200
    )
    assert detail(call("POST", "/v1/llm/probe", "admin1", cast.t1)) == "budget_not_configured"
    assert (
        call("PUT", "/v1/llm/budget", "admin1", cast.t1, json={"limit_amount": "1.0"}).status_code
        == 422
    )  # sin moneda
    b = call(
        "PUT", "/v1/llm/budget", "admin1", cast.t1, json={"limit_tokens": 1000, "hard_stop": True}
    )
    assert (
        b.status_code == 200 and b.json()["used_tokens"] == 0 and b.json()["limit_tokens"] == 1000
    )
    key = "sondeo-0000001"
    h = {
        "Authorization": f"Bearer {call.token('admin1')}",
        "X-Tenant-Id": str(cast.t1),
        "Idempotency-Key": key,
    }
    first = call.client.post("/v1/llm/probe", headers=h).json()
    second = call.client.post("/v1/llm/probe", headers=h).json()
    assert (
        first["status"] == "ok"
        and first["replay"] is False
        and second["replay"] is True
        and second["run_id"] == first["run_id"]
    )
    assert first["cost_actual"] is None and float(first["cost_estimate"]) > 0
    assert "text" not in first and "prompt" not in str(first)
    runs = call("GET", "/v1/llm/runs", "approver1", cast.t1).json()
    assert [r["status"] for r in runs] == [
        "ok",
        "budget_rejected",
    ]  # el rechazo previo también queda registrado
    assert (
        {r["agent"] for r in runs} == {"probe"}
        and runs[0]["model"] == model
        and runs[0]["tokens_out"] == 16
    )
    assert "input_hash" not in runs[0] and "idempotency_key" not in runs[0]
    usage = call("GET", "/v1/llm/usage", "owner1", cast.t1).json()
    assert usage[0]["agent"] == "probe" and usage[0]["ok"] == 1 and usage[0]["runs"] == 2
    budget = call("GET", "/v1/llm/budget", "approver1", cast.t1).json()
    assert (
        budget["used_tokens"] == first["tokens_in"] + first["tokens_out"]
        and budget["reserved_tokens"] == 0
    )
    for who in ("editor1", "viewer1"):  # el editor y el lector no ven ejecuciones ni uso
        assert call("GET", "/v1/llm/runs", who, cast.t1).status_code == 403
    # Presupuesto agotado: rechazo previo a la llamada.
    call("PUT", "/v1/llm/budget", "admin1", cast.t1, json={"limit_tokens": 1})
    r = call("POST", "/v1/llm/probe", "admin1", cast.t1)
    assert r.status_code == 409 and detail(r) == "budget_exceeded"
    with admin.connect() as conn:
        actions = {
            x
            for x in conn.execute(
                text("SELECT action FROM audit_log WHERE tenant_id = :t AND action LIKE 'llm.%'"),
                {"t": cast.t1},
            ).scalars()
        }
        rejected = conn.execute(
            text(
                "SELECT count(*) FROM llm_runs WHERE tenant_id = :t AND status = 'budget_rejected'"
            ),
            {"t": cast.t1},
        ).scalar_one()
    assert {"llm.settings_updated", "llm.budget_updated", "llm.probe"} <= actions and rejected >= 1


def test_llm_configuration_is_isolated_between_tenants(
    call: Caller, cast: Cast, model: str, seeder: Seeder
) -> None:
    other = seeder.price_model()
    call("PUT", "/v1/llm/settings", "admin1", cast.t1, json=settings(model))
    call("PUT", "/v1/llm/budget", "admin1", cast.t1, json={"limit_tokens": 100000})
    assert (
        call("PUT", "/v1/llm/settings", "other2", cast.t2, json=settings(other)).status_code == 200
    )
    assert call("GET", "/v1/llm/settings", "other2", cast.t2).json()["model"] == other
    assert call("GET", "/v1/llm/budget", "other2", cast.t2).json() is None
    assert call("POST", "/v1/llm/probe", "admin1", cast.t1).status_code == 200
    assert call("GET", "/v1/llm/runs", "other2", cast.t2).json() == []
    assert detail(call("GET", "/v1/llm/settings", "other2", cast.t1)) == "tenant_forbidden"
    assert uuid.UUID(call("GET", "/v1/llm/runs", "admin1", cast.t1).json()[0]["id"])
