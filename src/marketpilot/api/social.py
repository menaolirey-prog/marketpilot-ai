"""Social connections through the official OAuth flows (Meta, LinkedIn) and the contract simulator.

Passwords are never asked for or seen: the person logs in on facebook.com / linkedin.com and the
platform sends back a single-use code. Tokens are sealed before storage and never returned.
"""

import hashlib
import secrets
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, ConfigDict
from sqlalchemy import Connection, text

from marketpilot.api.common import audit, engine_of, fail
from marketpilot.auth.deps import AccessContext, require
from marketpilot.auth.permissions import Action
from marketpilot.core.config import Settings
from marketpilot.db.tenancy import Actor, tenant_transaction
from marketpilot.publishing import linkedin, meta, social
from marketpilot.publishing.simulator import Simulator

router = APIRouter(prefix="/v1/social")
callback = APIRouter(prefix="/oauth")
Reader = Annotated[AccessContext, Depends(require(Action.READ))]
Manager = Annotated[AccessContext, Depends(require(Action.MEMBERS_MANAGE))]
Provider = Literal["meta", "linkedin"]
STATE_TTL = timedelta(minutes=10)
# (kind, external_id, display_name, page_id, token)
Found = tuple[str, str, str, str | None, str | None]


class SimulatedIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    provider: Provider
    organization: bool = True


def _settings(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


def missing_for(settings: Settings, provider: str) -> list[str]:
    """What the server still needs to run the real OAuth flow for this provider."""
    out = []
    if provider == "meta":
        if not settings.meta_app_id:
            out.append("MARKETPILOT_META_APP_ID (ID de la app de Meta)")
        if settings.meta_app_secret is None:
            out.append("MARKETPILOT_META_APP_SECRET (clave secreta de la app de Meta)")
    else:
        if not settings.linkedin_client_id:
            out.append("MARKETPILOT_LINKEDIN_CLIENT_ID")
        if settings.linkedin_client_secret is None:
            out.append("MARKETPILOT_LINKEDIN_CLIENT_SECRET")
    if not settings.oauth_redirect_base:
        out.append("MARKETPILOT_OAUTH_REDIRECT_BASE (dirección pública HTTPS del servidor)")
    if social.token_key() is None:
        out.append(f"{social.KEY_ENV} (clave de 32 bytes para cifrar tokens)")
    return out


def _redirect_uri(settings: Settings, provider: str) -> str:
    return f"{str(settings.oauth_redirect_base).rstrip('/')}/oauth/{provider}/callback"


def _store(conn: Connection, tenant_id: uuid.UUID, user_id: uuid.UUID, provider: str, mode: str,
           accounts: Sequence[Found],
           key: bytes | None, expires_at: datetime | None) -> list[uuid.UUID]:  # fmt: skip
    """accounts: (kind, external_id, display_name, page_id, token). Existing active ones are kept."""
    made = []
    for kind, external_id, name, page_id, token in accounts:
        cid = uuid.uuid4()
        sealed = (
            social.seal(token, tenant_id, cid, key) if mode == "real" and token and key else None
        )
        row = conn.execute(
            text(
                "INSERT INTO social_connections (id, tenant_id, provider, kind, external_id, display_name, page_id, "
                "mode, token_ciphertext, token_expires_at, created_by) VALUES (:id, :t, :p, :k, :e, :n, :pg, :m, "
                ":tok, :exp, :u) ON CONFLICT (tenant_id, kind, external_id, mode) WHERE status = 'activa' "
                "DO NOTHING RETURNING id"
            ),
            {"id": cid, "t": tenant_id, "p": provider, "k": kind, "e": external_id, "n": name[:160],
             "pg": page_id, "m": mode, "tok": sealed, "exp": expires_at, "u": user_id},
        ).scalar_one_or_none()  # fmt: skip
        if row is not None:
            made.append(row)
    return made


@router.get("/connections")
def connections(request: Request, access: Reader) -> dict[str, Any]:
    settings = _settings(request)
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        rows = [
            dict(r._mapping)
            for r in conn.execute(
                text(
                    "SELECT id, provider, kind, external_id, display_name, mode, status, token_expires_at, "
                    "created_at FROM social_connections WHERE status = 'activa' ORDER BY provider, kind, mode"
                )
            )
        ]
    return {
        "connections": rows,
        "real_publishing_enabled": settings.social_real_publishing,
        "oauth_missing": {p: missing_for(settings, p) for p in ("meta", "linkedin")},
    }


@router.post("/connections/simulated", status_code=201)
def connect_simulated(body: SimulatedIn, request: Request, access: Manager) -> dict[str, Any]:
    """Runs the same adapter code (code exchange, account listing) against the contract simulator."""
    sim = Simulator()
    accounts: list[Found]
    if body.provider == "meta":
        client = meta.MetaClient(sim)
        token = client.exchange_code(
            "sim-app", "sim-secret", "https://simulador.invalid/cb", "sim-code"
        )
        accounts = [
            (a.kind, a.external_id, f"{a.name} (simulador)", a.page_id, None)
            for a in client.accounts(token)
        ]
    else:
        lclient = linkedin.LinkedInClient(sim)
        token, _ = lclient.exchange_code(
            "sim-app", "sim-secret", "https://simulador.invalid/cb", "sim-code"
        )
        accounts = [
            (a.kind, a.urn.rsplit(":", 1)[-1], f"{a.name} (simulador)", None, None)
            for a in lclient.authors(token, body.organization)
        ]
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        made = _store(
            conn,
            access.tenant_id,
            access.principal.user_id,
            body.provider,
            "simulador",
            accounts,
            None,
            None,
        )
        for cid in made:
            audit(conn, access, request, "social.connected_simulator", "social_connection", cid)
    return {"created": len(made), "accounts": len(accounts)}


@router.get("/oauth/{provider}/start")
def oauth_start(provider: Provider, request: Request, access: Manager,
                organization: bool = Query(default=True)) -> dict[str, Any]:  # fmt: skip
    settings = _settings(request)
    missing = missing_for(settings, provider)
    if missing:
        raise fail(503, "oauth_not_configured")
    state = f"{access.tenant_id}.{secrets.token_urlsafe(24)}"
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        conn.execute(
            text(
                "INSERT INTO oauth_states (state_hash, tenant_id, provider, organization, created_by, expires_at) "
                "VALUES (:h, :t, :p, :o, :u, now() + make_interval(secs => :ttl))"
            ),
            {"h": hashlib.sha256(state.encode()).hexdigest(), "t": access.tenant_id, "p": provider,
             "o": organization, "u": access.principal.user_id, "ttl": int(STATE_TTL.total_seconds())},
        )  # fmt: skip
        audit(conn, access, request, "social.oauth_started", "tenant", access.tenant_id)
    redirect = _redirect_uri(settings, provider)
    if provider == "meta":
        url = meta.MetaClient(social.https_transport, settings.meta_graph_version).authorize_url(
            str(settings.meta_app_id), redirect, state
        )
    else:
        url = linkedin.LinkedInClient(
            social.https_transport, settings.linkedin_version
        ).authorize_url(str(settings.linkedin_client_id), redirect, state, organization)
    return {"authorize_url": url}


def _finish(request: Request, provider: str, code: str, state: str) -> int:
    settings = _settings(request)
    engine = engine_of(request)
    key = social.token_key()
    if missing_for(settings, provider) or key is None:
        raise fail(503, "oauth_not_configured")
    try:
        tenant_id = uuid.UUID(state.split(".", 1)[0])
    except ValueError:
        raise fail(400, "oauth_state_invalid") from None
    with tenant_transaction(engine, tenant_id, Actor.system()) as conn:
        row = conn.execute(
            text(
                "UPDATE oauth_states SET used_at = now() WHERE state_hash = :h AND provider = :p AND used_at IS NULL "
                "AND expires_at > now() RETURNING created_by, organization"
            ),
            {"h": hashlib.sha256(state.encode()).hexdigest(), "p": provider},
        ).one_or_none()
        if row is None:
            raise fail(400, "oauth_state_invalid")
        role = conn.execute(
            text(
                "SELECT m.role FROM memberships m JOIN users u ON u.id = m.user_id "
                "WHERE m.user_id = :u AND u.status = 'active'"
            ),
            {"u": row.created_by},
        ).scalar_one_or_none()
    if role not in ("admin", "owner"):
        raise fail(403, "oauth_requester_without_access")
    transport = getattr(request.app.state, "social_real_transport", None) or social.https_transport
    redirect = _redirect_uri(settings, provider)
    accounts: list[Found]
    if provider == "meta":
        client = meta.MetaClient(transport, settings.meta_graph_version)
        secret = settings.meta_app_secret.get_secret_value() if settings.meta_app_secret else ""
        user_token = client.exchange_code(str(settings.meta_app_id), secret, redirect, code)
        accounts = [
            (a.kind, a.external_id, a.name, a.page_id, a.token) for a in client.accounts(user_token)
        ]
        expires = None  # page tokens obtained from a long-lived user token do not expire
    else:
        lclient = linkedin.LinkedInClient(transport, settings.linkedin_version)
        secret = (
            settings.linkedin_client_secret.get_secret_value()
            if settings.linkedin_client_secret
            else ""
        )
        token, seconds = lclient.exchange_code(
            str(settings.linkedin_client_id), secret, redirect, code
        )
        accounts = [(a.kind, a.urn.rsplit(":", 1)[-1], a.name, None, token)
                    for a in lclient.authors(token, row.organization)]  # fmt: skip
        expires = datetime.now(UTC) + timedelta(seconds=seconds) if seconds else None
    with tenant_transaction(engine, tenant_id, Actor(row.created_by, role)) as conn:
        made = _store(conn, tenant_id, row.created_by, provider, "real", accounts, key, expires)
        for cid in made:
            conn.execute(
                text(
                    "INSERT INTO audit_log (tenant_id, actor, action, entity, entity_id) "
                    "VALUES (:t, :a, 'social.connected', 'social_connection', :e)"
                ),
                {"t": tenant_id, "a": f"user:{row.created_by}", "e": str(cid)},
            )
    return len(made)


@callback.get("/{provider}/callback")
def oauth_callback(provider: Provider, request: Request, code: str = "", state: str = "",
                   error: str = "") -> RedirectResponse:  # fmt: skip
    """Where Meta / LinkedIn send the browser back. Authenticated by the single-use state."""
    if error or not code or not state:
        return RedirectResponse("/?integraciones=cancelado", status_code=303)
    try:
        made = _finish(request, provider, code[:2000], state[:200])
    except social.SocialError as exc:
        return RedirectResponse(f"/?integraciones=error&codigo={exc.code}", status_code=303)
    return RedirectResponse(f"/?integraciones=conectado&cuentas={made}", status_code=303)


@router.post("/connections/{connection_id}/revoke")
def revoke(connection_id: uuid.UUID, request: Request, access: Manager) -> dict[str, Any]:
    """Stops using the connection here. Access should also be removed in the platform's settings."""
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        done = conn.execute(
            text(
                "UPDATE social_connections SET status = 'revocada', revoked_at = now(), token_ciphertext = NULL "
                "WHERE id = :i AND status = 'activa' RETURNING id"
            ),
            {"i": connection_id},
        ).first()
        if done is None:
            raise fail(404, "connection_not_found")
        audit(conn, access, request, "social.revoked", "social_connection", connection_id)
    return {"id": connection_id, "status": "revocada"}
