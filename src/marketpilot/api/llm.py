"""API del registro LLM por empresa (plan E3). Nunca devuelve secretos, prompts ni respuestas."""

import re
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Header, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from marketpilot.api.common import audit, engine_of, fail
from marketpilot.auth.deps import AccessContext, require
from marketpilot.auth.permissions import Action
from marketpilot.db.tenancy import tenant_transaction
from marketpilot.llm.base import LlmError
from marketpilot.llm.service import LlmService, period_of

router = APIRouter(prefix="/v1/llm")

Manager = Annotated[AccessContext, Depends(require(Action.MEMBERS_MANAGE))]  # admin, owner
Viewer = Annotated[AccessContext, Depends(require(Action.RUNS_VIEW))]  # approver, admin, owner
_MODEL = r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,99}$"
_KEY = re.compile(r"^[A-Za-z0-9._:-]{8,128}$")


class SettingsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")  # una clave API enviada como campo extra se rechaza

    provider: Literal["mock", "groq", "gemini"]
    model: str = Field(pattern=_MODEL)
    endpoint: str | None = Field(default=None, pattern=r"^https://[^\s]{1,500}$")
    secret_ref: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_.:/-]{1,200}$")
    max_tokens: int = Field(default=1024, ge=1, le=100000)
    timeout_seconds: int = Field(default=30, ge=1, le=300)
    max_retries: int = Field(default=2, ge=0, le=5)


class SettingsOut(SettingsIn):
    configured: bool = True
    has_secret: bool = False


class ModelOut(BaseModel):
    model: str
    version: int
    currency: str
    unit_price_in: str
    unit_price_out: str


class BudgetIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    limit_tokens: int | None = Field(default=None, ge=0)
    limit_amount: Decimal | None = Field(default=None, ge=0, max_digits=18, decimal_places=4)
    currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")
    hard_stop: bool = True


class BudgetOut(BaseModel):
    period: str
    limit_tokens: int | None
    limit_amount: str | None
    currency: str | None
    hard_stop: bool
    used_tokens: int
    reserved_tokens: int
    used_amount: str
    reserved_amount: str


class RunOut(BaseModel):
    id: uuid.UUID
    campaign_id: uuid.UUID | None
    agent: str
    prompt_template: str
    provider: str
    model: str
    status: str
    error_code: str | None
    tokens_in: int
    tokens_out: int
    cost_estimate: str
    cost_actual: str | None
    currency: str | None
    price_book_version: int | None
    latency_ms: int | None
    attempts: int
    created_at: datetime
    finished_at: datetime | None


class UsageRow(BaseModel):
    agent: str
    runs: int
    ok: int
    tokens: int
    cost_estimate: str


class ProbeOut(BaseModel):
    run_id: uuid.UUID
    status: str
    tokens_in: int
    tokens_out: int
    cost_estimate: str
    cost_actual: str | None
    replay: bool


def _llm(request: Request) -> LlmService:
    service: LlmService = request.app.state.llm_service
    return service


_LLM_ERRORS = {
    "BUDGET": (409, "budget_exceeded"),
    "BUDGET_NOT_CONFIGURED": (409, "budget_not_configured"),
    "NOT_CONFIGURED": (409, "llm_not_configured"),
    "NO_PRICE": (409, "model_without_price"),
    "UNKNOWN_PROVIDER": (409, "llm_not_configured"),
    "IN_PROGRESS": (409, "run_in_progress"),
    "TIMEOUT": (504, "llm_timeout"),
    "RATE_LIMITED": (429, "provider_rate_limited"),
    "PROVIDER_QUOTA": (429, "provider_quota_exhausted"),
    "PROVIDER_RATE_LIMITED": (429, "provider_minute_window_full"),
    "PROVIDER_REQUEST_TOO_LARGE": (422, "provider_request_too_large"),
    "CIRCUIT_OPEN": (503, "provider_temporarily_disabled"),
    "PROVIDER_NOT_ENABLED": (409, "provider_not_enabled"),
    "MISSING_API_KEY": (409, "provider_not_enabled"),
}


class ProviderOut(BaseModel):
    provider: str
    kind: str
    usable: bool
    integration_status: str  # simulado | no_configurado | pendiente_de_validacion | habilitado
    enabled: bool = False
    free_tier_confirmed: bool = False
    key_present: bool = False  # solo si la variable existe: la clave nunca se devuelve
    default_model: str | None = None
    verified_source: str | None = None
    limits: dict[str, Any] = {}
    circuit_open: bool = False


def _provider_rows(request: Request) -> list[ProviderOut]:
    out = []
    for p in _llm(request).provider_status():
        if p["kind"] == "simulado":
            status = "simulado"
        elif not p["enabled"]:
            status = "no_configurado"
        elif not p["usable"]:
            status = "pendiente_de_validacion"
        else:
            status = "habilitado"
        out.append(ProviderOut(**p, integration_status=status))
    return out


@router.get("/providers", response_model=list[ProviderOut])
def providers(request: Request, access: Manager) -> list[ProviderOut]:
    """Proveedores disponibles. Los reales solo se usan si el operador los habilitó y confirmó su nivel gratuito."""
    return _provider_rows(request)


def _db(exc: DBAPIError) -> Exception:
    message = str(exc.orig)
    if "llm_err:model_not_allowed" in message:
        return fail(422, "model_not_allowed")
    if "llm_err:" in message:
        return fail(409, "conflict")
    state = getattr(exc.orig, "sqlstate", None)
    if state in ("42501", "23514"):
        return fail(
            403 if state == "42501" else 422, "forbidden" if state == "42501" else "validation"
        )
    return fail(500, "internal_error")


@router.get("/settings", response_model=SettingsOut | None)
def get_settings(request: Request, access: Manager) -> SettingsOut | None:
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        row = conn.execute(
            text(
                "SELECT provider, model, endpoint, secret_ref, max_tokens, timeout_seconds, max_retries FROM tenant_llm_settings"
            )
        ).one_or_none()
    if row is None:
        return None
    data = row._asdict()
    return SettingsOut(
        **{**data, "secret_ref": None}, has_secret=bool(data["secret_ref"])
    )  # el puntero tampoco se devuelve


@router.put("/settings", response_model=SettingsOut)
def put_settings(body: SettingsIn, request: Request, access: Manager) -> SettingsOut:
    if body.provider != "mock":
        status = next(p for p in _provider_rows(request) if p.provider == body.provider)
        if not status.usable:
            raise fail(
                409, "provider_not_enabled"
            )  # falla cerrada: sin política verificada ni clave
        if body.endpoint is not None or body.secret_ref is not None:
            raise fail(
                422, "fixed_provider_endpoint"
            )  # URL fija y clave del operador (variable de entorno)
    params = {**body.model_dump(), "t": access.tenant_id, "u": access.principal.user_id}
    try:
        with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
            current = conn.execute(text("SELECT secret_ref FROM tenant_llm_settings")).one_or_none()
            if body.secret_ref is None and current is not None:
                params["secret_ref"] = current.secret_ref  # no enviar el puntero = conservarlo
            conn.execute(
                text(
                    "INSERT INTO tenant_llm_settings (tenant_id, provider, model, endpoint, secret_ref, max_tokens, "
                    "timeout_seconds, max_retries, updated_by) VALUES (:t, :provider, :model, :endpoint, :secret_ref, "
                    ":max_tokens, :timeout_seconds, :max_retries, :u) ON CONFLICT (tenant_id) DO UPDATE SET "
                    "provider = EXCLUDED.provider, model = EXCLUDED.model, endpoint = EXCLUDED.endpoint, "
                    "secret_ref = EXCLUDED.secret_ref, max_tokens = EXCLUDED.max_tokens, "
                    "timeout_seconds = EXCLUDED.timeout_seconds, max_retries = EXCLUDED.max_retries, "
                    "updated_by = EXCLUDED.updated_by"
                ),
                params,
            )
            audit(conn, access, request, "llm.settings_updated", "llm_settings", access.tenant_id)
    except DBAPIError as exc:
        raise _db(exc) from exc
    return SettingsOut(
        **{**body.model_dump(), "secret_ref": None}, has_secret=bool(params["secret_ref"])
    )


@router.get("/models", response_model=list[ModelOut])
def models(request: Request, access: Manager) -> list[ModelOut]:
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        rows = conn.execute(
            text(
                "SELECT DISTINCT ON (model) model, version, currency, unit_price_in, unit_price_out FROM price_book "
                "WHERE effective_from <= now() ORDER BY model, version DESC"
            )
        ).all()
    return [
        ModelOut(
            model=r.model,
            version=r.version,
            currency=r.currency,
            unit_price_in=str(r.unit_price_in),
            unit_price_out=str(r.unit_price_out),
        )
        for r in rows
    ]


def _budget_out(row: object) -> BudgetOut:
    d = row._asdict()  # type: ignore[attr-defined]
    return BudgetOut(
        period=d["period"], limit_tokens=d["limit_tokens"],
        limit_amount=None if d["limit_amount"] is None else str(d["limit_amount"]), currency=d["currency"],
        hard_stop=d["hard_stop"], used_tokens=d["used_tokens"], reserved_tokens=d["reserved_tokens"],
        used_amount=str(d["used_amount"]), reserved_amount=str(d["reserved_amount"]),
    )  # fmt: skip


_BUDGET_COLS = "period, limit_tokens, limit_amount, currency, hard_stop, used_tokens, reserved_tokens, used_amount, reserved_amount"


@router.get("/budget", response_model=BudgetOut | None)
def get_budget(request: Request, access: Viewer) -> BudgetOut | None:
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        row = conn.execute(
            text(f"SELECT {_BUDGET_COLS} FROM usage_budgets WHERE period = :p"),
            {"p": period_of(datetime.now(UTC))},
        ).one_or_none()
    return None if row is None else _budget_out(row)


@router.put("/budget", response_model=BudgetOut)
def put_budget(body: BudgetIn, request: Request, access: Manager) -> BudgetOut:
    if body.limit_amount is not None and body.currency is None:
        raise fail(422, "currency_required")
    period = period_of(datetime.now(UTC))
    try:
        with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
            exists = conn.execute(
                text("SELECT 1 FROM usage_budgets WHERE period = :p"), {"p": period}
            ).scalar_one_or_none()
            params = {**body.model_dump(), "t": access.tenant_id, "p": period}
            if exists:
                conn.execute(
                    text(
                        "UPDATE usage_budgets SET limit_tokens = :limit_tokens, limit_amount = :limit_amount, currency = :currency, hard_stop = :hard_stop WHERE period = :p"
                    ),
                    params,
                )
            else:
                conn.execute(
                    text(
                        "INSERT INTO usage_budgets (tenant_id, period, limit_tokens, limit_amount, currency, hard_stop) VALUES (:t, :p, :limit_tokens, :limit_amount, :currency, :hard_stop)"
                    ),
                    params,
                )
            audit(conn, access, request, "llm.budget_updated", "llm_budget", access.tenant_id)
            row = conn.execute(
                text(f"SELECT {_BUDGET_COLS} FROM usage_budgets WHERE period = :p"), {"p": period}
            ).one()
    except DBAPIError as exc:
        raise _db(exc) from exc
    return _budget_out(row)


@router.get("/runs", response_model=list[RunOut])
def list_runs(request: Request, access: Viewer, limit: int = 50) -> list[RunOut]:
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        rows = conn.execute(
            text(
                "SELECT id, campaign_id, agent, prompt_template, provider, model, status, error_code, tokens_in, "
                "tokens_out, cost_estimate, cost_actual, currency, price_book_version, latency_ms, attempts, "
                "created_at, finished_at FROM llm_runs ORDER BY created_at DESC LIMIT :n"
            ),
            {"n": max(1, min(limit, 200))},
        ).all()
    out = []
    for r in rows:
        d = r._asdict()
        d["cost_estimate"] = str(d["cost_estimate"])
        d["cost_actual"] = None if d["cost_actual"] is None else str(d["cost_actual"])
        out.append(RunOut(**d))
    return out


@router.get("/usage", response_model=list[UsageRow])
def usage(request: Request, access: Viewer) -> list[UsageRow]:
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        rows = conn.execute(
            text(
                "SELECT agent, count(*) AS runs, count(*) FILTER (WHERE status = 'ok') AS ok, "
                "COALESCE(sum(tokens_in + tokens_out), 0) AS tokens, COALESCE(sum(cost_estimate), 0) AS cost "
                "FROM llm_runs GROUP BY agent ORDER BY agent"
            )
        ).all()
    return [
        UsageRow(
            agent=r.agent, runs=r.runs, ok=r.ok, tokens=int(r.tokens), cost_estimate=str(r.cost)
        )
        for r in rows
    ]


@router.post("/probe", response_model=ProbeOut)
def probe(
    request: Request,
    access: Manager,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> ProbeOut:
    """Ejecución de verificación con el proveedor configurado (prompt fijo interno; no acepta texto del cliente)."""
    if idempotency_key is not None and not _KEY.match(idempotency_key):
        raise fail(422, "invalid_idempotency_key")
    try:
        result = _llm(request).run(
            access.tenant_id, access.principal.user_id, agent="probe", prompt_template="probe@1",
            prompt="ping", idempotency_key=idempotency_key,
        )  # fmt: skip
    except LlmError as exc:
        status, code = _LLM_ERRORS.get(exc.code, (502, "llm_error"))
        raise fail(status, code) from exc
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        if not result.replay:
            audit(conn, access, request, "llm.probe", "llm_run", result.run_id)
    return ProbeOut(
        run_id=result.run_id, status=result.status, tokens_in=result.tokens_in, tokens_out=result.tokens_out,
        cost_estimate=str(result.cost_estimate), cost_actual=None if result.cost_actual is None else str(result.cost_actual),
        replay=result.replay,
    )  # fmt: skip
