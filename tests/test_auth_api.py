"""E2.3: autenticación y acceso multiempresa de extremo a extremo (PostgreSQL 17 + JWKS local).

Los tokens los firma un emisor FALSO de la propia prueba. No hay proveedor OIDC real ni red.
"""

import threading
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, create_engine, text

import marketpilot.api.v1 as v1_module
import marketpilot.auth.deps as deps_module
from marketpilot.auth.permissions import MATRIX, Role
from marketpilot.db.identity import ResolvedMembership
from marketpilot.main import create_app

from .authkit import FakeIdp, FakeJwksFetcher, auth_settings, new_subject, rsa_key
from .e22b import ISSUER_1, Seeder
from .pg import PgUrls

pytestmark = pytest.mark.integration

ROLES = ["owner", "admin", "editor", "approver", "viewer"]


# ------------------------------------------------------------------ escenario
@dataclass
class Cast:
    t1: uuid.UUID  # activo
    t2: uuid.UUID  # activo
    suspended: uuid.UUID
    archived: uuid.UUID
    users: dict[str, uuid.UUID]
    subjects: dict[str, str]


@pytest.fixture
def idp() -> FakeIdp:
    provider = FakeIdp(ISSUER_1)  # el mismo emisor con el que el Seeder crea usuarios
    provider.add_key("k1", rsa_key(slot=11), "RS256")
    return provider


@pytest.fixture
def admin(pg: PgUrls) -> Iterator[Engine]:
    engine = create_engine(pg.admin, pool_size=8, max_overflow=8)
    yield engine
    engine.dispose()


@pytest.fixture
def cast(seeder: Seeder, admin: Engine) -> Cast:
    t1, t2 = seeder.tenant(), seeder.tenant()
    suspended, archived = seeder.tenant(status="suspended"), seeder.tenant(status="archived")
    users: dict[str, uuid.UUID] = {}
    subjects: dict[str, str] = {}

    def person(name: str) -> uuid.UUID:
        subjects[name] = new_subject()
        users[name] = seeder.user(subject=subjects[name])
        return users[name]

    for name in (
        "owner1",
        "owner2",
        "admin1",
        "editor1",
        "approver1",
        "viewer1",
        "other2",
        "disabled",
        "outsider",
        "target",
    ):
        person(name)
    subjects["ghost"] = new_subject()  # token válido, sin fila en users
    for name, role in (
        ("owner1", "owner"), ("owner2", "owner"), ("admin1", "admin"), ("editor1", "editor"),
        ("approver1", "approver"), ("viewer1", "viewer"), ("disabled", "viewer"),
    ):  # fmt: skip
        seeder.member(t1, users[name], role)
    seeder.member(t2, users["owner1"], "viewer")
    seeder.member(t2, users["other2"], "owner")
    seeder.member(suspended, users["owner1"], "owner")
    seeder.member(archived, users["owner1"], "owner")
    with admin.begin() as conn:
        conn.execute(
            text("UPDATE users SET status = 'disabled' WHERE id = :u"), {"u": users["disabled"]}
        )
    return Cast(t1, t2, suspended, archived, users, subjects)


@pytest.fixture
def fetcher(idp: FakeIdp) -> FakeJwksFetcher:
    return FakeJwksFetcher(idp)


@pytest.fixture
def client(pg: PgUrls, idp: FakeIdp, fetcher: FakeJwksFetcher) -> Iterator[TestClient]:
    app = create_app(auth_settings(pg.app, pg.auth, idp), jwks_fetcher=fetcher)
    with TestClient(app) as c:
        yield c


class Caller:
    def __init__(self, client: TestClient, idp: FakeIdp, cast: Cast) -> None:
        self.client, self.idp, self.cast = client, idp, cast

    def token(self, who: str) -> str:
        return self.idp.mint(self.cast.subjects[who])

    def __call__(
        self,
        method: str,
        path: str,
        who: str | None = None,
        tenant: uuid.UUID | str | None = None,
        json: Any = None,
        token: str | None = None,
    ) -> Any:
        headers: dict[str, str] = {}
        if token is None and who is not None:
            token = self.token(who)
        if token is not None:
            headers["Authorization"] = f"Bearer {token}"
        if tenant is not None:
            headers["X-Tenant-Id"] = str(tenant)
        return self.client.request(method, path, headers=headers, json=json)


@pytest.fixture
def call(client: TestClient, idp: FakeIdp, cast: Cast) -> Caller:
    return Caller(client, idp, cast)


def detail(response: Any) -> str:
    return str(response.json().get("detail"))


# ------------------------------------------------------------------ configuración pública
def test_auth_config_is_disabled_without_a_ready_public_client(call: Caller) -> None:
    body = call("GET", "/v1/auth/config").json()
    assert body == {
        "enabled": False, "dev_login": False, "issuer": None, "client_id": None,
        "authorization_endpoint": None, "token_endpoint": None, "scope": None,
    }  # fmt: skip


def test_auth_config_exposes_only_public_pkce_data(pg: PgUrls, idp: FakeIdp) -> None:
    from marketpilot.core.config import OidcIssuer, Settings

    settings = Settings(
        _env_file=None,
        database_url=pg.app,
        auth_database_url=pg.auth,
        oidc_issuers=(
            OidcIssuer(
                issuer=idp.issuer, audience=idp.audience, jwks_uri=idp.jwks_uri,
                client_id="spa-publico", authorization_endpoint="https://idp.example.invalid/authorize",
                token_endpoint="https://idp.example.invalid/token",
            ),
        ),
    )  # fmt: skip
    with TestClient(create_app(settings, jwks_fetcher=FakeJwksFetcher(idp))) as c:
        body = c.get("/v1/auth/config").json()
    assert body["enabled"] is True and body["client_id"] == "spa-publico"
    assert set(body) == {
        "enabled",
        "dev_login",
        "issuer",
        "client_id",
        "authorization_endpoint",
        "token_endpoint",
        "scope",
    }
    assert body["dev_login"] is False
    assert "jwks_uri" not in body and "audience" not in body


# ------------------------------------------------------------------ T-AUTH-2: autenticación
def test_missing_malformed_and_invalid_tokens_get_401(
    call: Caller, idp: FakeIdp, cast: Cast
) -> None:
    sub = cast.subjects["owner1"]
    assert (
        call("GET", "/v1/me").status_code == 401
        and detail(call("GET", "/v1/me")) == "missing_token"
    )
    assert call("GET", "/v1/me", token="basura").status_code == 401
    assert call("GET", "/v1/me").headers["www-authenticate"] == "Bearer"
    expired = call("GET", "/v1/me", token=idp.mint(sub, exp_in=-3600))
    assert expired.status_code == 401 and detail(expired) == "token_expired"
    for bad in (
        idp.mint(sub, aud="otra"),
        idp.mint(sub, iss="https://otro.example.invalid"),
        idp.mint(sub, kid="k1", key=rsa_key(slot=77)),  # firma inválida
        idp.mint(sub, alg="RS256", headers={"jku": "https://x.example.invalid"}),
    ):
        r = call("GET", "/v1/me", token=bad)
        assert r.status_code == 401 and detail(r) == "invalid_token", r.text
    # Esquema distinto de Bearer.
    r = call.client.get("/v1/me", headers={"Authorization": f"Basic {idp.mint(sub)}"})
    assert r.status_code == 401


def test_every_protected_route_requires_a_token(call: Caller, cast: Cast) -> None:
    for method, path in (
        ("GET", "/v1/me"), ("GET", "/v1/workspace"), ("GET", "/v1/members"),
        ("POST", "/v1/members"), ("PATCH", f"/v1/members/{uuid.uuid4()}"),
        ("DELETE", f"/v1/members/{uuid.uuid4()}"),
    ):  # fmt: skip
        r = call(method, path, tenant=cast.t1, json={} if method in ("POST", "PATCH") else None)
        assert r.status_code == 401, (method, path)


def test_without_configured_issuers_protected_routes_are_unavailable(pg: PgUrls) -> None:
    from marketpilot.core.config import Settings

    settings = Settings(_env_file=None, database_url=pg.app)
    with TestClient(create_app(settings)) as c:
        r = c.get("/v1/me", headers={"Authorization": "Bearer x.y.z"})
        assert r.status_code == 503 and r.json()["detail"] == "auth_not_configured"
        assert c.get("/health").status_code == 200  # el resto sigue funcionando


# ------------------------------------------------------------------ identidad y usuario activo
def test_unprovisioned_and_disabled_users_are_rejected(call: Caller, cast: Cast) -> None:
    ghost = call("GET", "/v1/me", "ghost")
    assert ghost.status_code == 403 and detail(ghost) == "unknown_user"
    disabled = call("GET", "/v1/me", "disabled")
    assert disabled.status_code == 403 and detail(disabled) == "user_disabled"
    r = call("GET", "/v1/workspace", "disabled", cast.t1)
    assert r.status_code == 403 and detail(r) == "user_disabled"


def test_me_lists_only_own_tenants_with_roles_and_selectability(call: Caller, cast: Cast) -> None:
    body = call("GET", "/v1/me", "owner1").json()
    assert body["user_id"] == str(cast.users["owner1"])
    tenants = {t["id"]: t for t in body["tenants"]}
    assert set(tenants) == {str(cast.t1), str(cast.t2), str(cast.suspended), str(cast.archived)}
    assert tenants[str(cast.t1)]["role"] == "owner" and tenants[str(cast.t2)]["role"] == "viewer"
    assert tenants[str(cast.t1)]["selectable"] is True
    assert (
        tenants[str(cast.suspended)]["selectable"] is False
        and tenants[str(cast.suspended)]["status"] == "suspended"
    )
    assert tenants[str(cast.archived)]["selectable"] is False
    outsider = call("GET", "/v1/me", "outsider").json()
    assert outsider["tenants"] == []
    other = {t["id"] for t in call("GET", "/v1/me", "other2").json()["tenants"]}
    assert other == {str(cast.t2)}


def test_same_subject_under_another_issuer_is_not_the_same_user(
    pg: PgUrls, idp: FakeIdp, cast: Cast, fetcher: FakeJwksFetcher
) -> None:
    other_issuer = FakeIdp("https://issuer-9.example.invalid")
    other_issuer.add_key("z1", rsa_key(slot=12), "RS256")
    app = create_app(
        auth_settings(pg.app, pg.auth, idp, other_issuer),
        jwks_fetcher=FakeJwksFetcher(idp, other_issuer),
    )
    with TestClient(app) as c:
        token = other_issuer.mint(cast.subjects["owner1"])  # mismo `sub`, emisor distinto
        r = c.get("/v1/me", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 403 and detail(r) == "unknown_user"


# ------------------------------------------------------------------ selección de tenant
def test_tenant_selection_requires_a_real_active_membership(call: Caller, cast: Cast) -> None:
    assert detail(call("GET", "/v1/workspace", "owner1")) == "tenant_required"
    assert call("GET", "/v1/workspace", "owner1", tenant="no-es-uuid").status_code == 400
    foreign, nonexistent = (
        call("GET", "/v1/workspace", "other2", cast.t1),
        call("GET", "/v1/workspace", "other2", uuid.uuid4()),
    )
    assert foreign.status_code == nonexistent.status_code == 403
    assert (
        detail(foreign) == detail(nonexistent) == "tenant_forbidden"
    )  # no se distingue "ajeno" de "inexistente"
    assert call("GET", "/v1/workspace", "outsider", cast.t1).status_code == 403
    for tenant in (cast.suspended, cast.archived):
        r = call("GET", "/v1/workspace", "owner1", tenant)
        assert r.status_code == 403 and detail(r) == "tenant_inactive"
    ok = call("GET", "/v1/workspace", "owner1", cast.t1)
    assert (
        ok.status_code == 200 and ok.json()["id"] == str(cast.t1) and ok.json()["role"] == "owner"
    )


def test_the_role_comes_from_the_selected_tenant_not_from_another_one(
    call: Caller, cast: Cast
) -> None:
    """owner1 es owner en T1 pero viewer en T2: en T2 no puede gestionar miembros."""
    assert call("GET", "/v1/members", "owner1", cast.t1).status_code == 200
    r = call("GET", "/v1/members", "owner1", cast.t2)
    assert r.status_code == 403 and detail(r) == "insufficient_role"
    assert call("GET", "/v1/workspace", "owner1", cast.t2).json()["role"] == "viewer"


def test_tenant_in_body_or_query_is_never_used(call: Caller, cast: Cast) -> None:
    r = call(
        "POST",
        "/v1/members",
        "owner1",
        cast.t1,
        json={"issuer": ISSUER_1, "subject": "x", "role": "viewer", "tenant_id": str(cast.t2)},
    )
    assert r.status_code == 422  # campos desconocidos prohibidos
    r = call.client.get(
        f"/v1/workspace?tenant_id={cast.t2}",
        headers={"Authorization": f"Bearer {call.token('owner1')}", "X-Tenant-Id": str(cast.t1)},
    )
    assert r.status_code == 200 and r.json()["id"] == str(cast.t1)


# ------------------------------------------------------------------ T-AUTH-1: matriz rol por endpoint
ARCH_MATRIX = {  # tabla de ARQUITECTURA §4 (✔ = permitido)
    "read": {"viewer", "editor", "approver", "admin", "owner"},
    "kb_write": {"editor", "approver", "admin", "owner"},
    "kb_approve": {"approver", "owner"},
    "campaign_write": {"editor", "approver", "admin", "owner"},
    "campaign_approve": {"approver", "owner"},
    "members_manage": {"admin", "owner"},
    "runs_view": {"approver", "admin", "owner"},
    "tenant_delete": {"owner"},
}


def test_permission_matrix_equals_the_architecture_table() -> None:
    assert {a.value for a in MATRIX} == set(ARCH_MATRIX)
    for action, roles in MATRIX.items():
        assert {r.value for r in roles} == ARCH_MATRIX[action.value], action


ROLE_USER = {
    "owner": "owner1",
    "admin": "admin1",
    "editor": "editor1",
    "approver": "approver1",
    "viewer": "viewer1",
}


@pytest.mark.parametrize("role", ROLES)
def test_role_by_endpoint_matrix(call: Caller, cast: Cast, seeder: Seeder, role: str) -> None:
    who = ROLE_USER[role]
    assert call("GET", "/v1/workspace", who, cast.t1).status_code == 200  # lectura: todos
    ws = call("GET", "/v1/workspace", who, cast.t1).json()
    assert ws["permissions"] == sorted(
        a.value for a, roles in MATRIX.items() if Role(role) in roles
    )
    can_manage = role in ("owner", "admin")
    listed = call("GET", "/v1/members", who, cast.t1)
    assert (listed.status_code == 200) is can_manage
    if not can_manage:
        assert detail(listed) == "insufficient_role"
    victim = seeder.user()
    seeder.member(cast.t1, victim, "viewer")
    other = seeder.user()  # usuario existente sin membresías
    sub = other_sub(seeder, other)
    add = call(
        "POST",
        "/v1/members",
        who,
        cast.t1,
        json={"issuer": ISSUER_1, "subject": sub, "role": "viewer"},
    )
    assert (add.status_code == 201) is can_manage, add.text
    patch = call("PATCH", f"/v1/members/{victim}", who, cast.t1, json={"role": "editor"})
    assert (patch.status_code == 200) is can_manage, patch.text
    delete = call("DELETE", f"/v1/members/{victim}", who, cast.t1)
    assert (delete.status_code == 204) is can_manage, delete.text


def other_sub(seeder: Seeder, user: uuid.UUID) -> str:
    with seeder.admin.connect() as conn:
        return str(
            conn.execute(
                text("SELECT idp_subject FROM users WHERE id = :u"), {"u": user}
            ).scalar_one()
        )


# ------------------------------------------------------------------ escalamiento de privilegios
def test_admin_cannot_grant_or_touch_owner_and_admin_roles(
    call: Caller, cast: Cast, seeder: Seeder
) -> None:
    target = cast.users["target"]
    sub = cast.subjects["target"]
    for role in ("owner", "admin"):
        r = call(
            "POST",
            "/v1/members",
            "admin1",
            cast.t1,
            json={"issuer": ISSUER_1, "subject": sub, "role": role},
        )
        assert r.status_code == 403 and detail(r) == "insufficient_role"
    assert (
        call(
            "PATCH",
            f"/v1/members/{cast.users['owner2']}",
            "admin1",
            cast.t1,
            json={"role": "viewer"},
        ).status_code
        == 403
    )
    assert (
        call(
            "PATCH",
            f"/v1/members/{cast.users['editor1']}",
            "admin1",
            cast.t1,
            json={"role": "admin"},
        ).status_code
        == 403
    )
    assert (
        call(
            "PATCH",
            f"/v1/members/{cast.users['editor1']}",
            "admin1",
            cast.t1,
            json={"role": "owner"},
        ).status_code
        == 403
    )
    assert (
        call("DELETE", f"/v1/members/{cast.users['owner2']}", "admin1", cast.t1).status_code == 403
    )
    peer = seeder.user()
    seeder.member(cast.t1, peer, "admin")
    assert (
        call("DELETE", f"/v1/members/{peer}", "admin1", cast.t1).status_code == 403
    )  # admin no revoca admin
    with seeder.admin.connect() as conn:  # nada cambió
        roles: dict[Any, Any] = dict(
            conn.execute(
                text("SELECT user_id, role FROM memberships WHERE tenant_id = :t"), {"t": cast.t1}
            ).all()
        )
    assert (
        roles[cast.users["owner2"]] == "owner"
        and roles[cast.users["editor1"]] == "editor"
        and target not in roles
    )


def test_nobody_changes_or_revokes_their_own_membership(call: Caller, cast: Cast) -> None:
    for who in ("owner1", "admin1"):
        uid = cast.users[who]
        assert (
            detail(call("PATCH", f"/v1/members/{uid}", who, cast.t1, json={"role": "owner"}))
            == "cannot_modify_self"
        )
        assert detail(call("DELETE", f"/v1/members/{uid}", who, cast.t1)) == "cannot_modify_self"
    r = call(
        "POST",
        "/v1/members",
        "owner1",
        cast.t1,
        json={"issuer": ISSUER_1, "subject": cast.subjects["owner1"], "role": "owner"},
    )
    assert r.status_code == 403 and detail(r) == "cannot_modify_self"


def test_lower_roles_cannot_manage_anyone(call: Caller, cast: Cast) -> None:
    for who in ("editor1", "approver1", "viewer1"):
        r = call(
            "PATCH", f"/v1/members/{cast.users['viewer1']}", who, cast.t1, json={"role": "owner"}
        )
        assert r.status_code == 403 and detail(r) == "insufficient_role"
        assert (
            call("DELETE", f"/v1/members/{cast.users['editor1']}", who, cast.t1).status_code == 403
        )


def test_owner_can_promote_and_the_new_owner_gets_owner_rights(call: Caller, cast: Cast) -> None:
    r = call(
        "PATCH", f"/v1/members/{cast.users['admin1']}", "owner1", cast.t1, json={"role": "owner"}
    )
    assert r.status_code == 200 and r.json()["role"] == "owner"
    assert call("GET", "/v1/workspace", "admin1", cast.t1).json()["role"] == "owner"
    assert (
        call(
            "PATCH",
            f"/v1/members/{cast.users['editor1']}",
            "admin1",
            cast.t1,
            json={"role": "admin"},
        ).status_code
        == 200
    )


def test_invalid_roles_and_unknown_members(call: Caller, cast: Cast) -> None:
    uid = cast.users["viewer1"]
    assert (
        call(
            "PATCH", f"/v1/members/{uid}", "owner1", cast.t1, json={"role": "superadmin"}
        ).status_code
        == 422
    )
    assert (
        call(
            "PATCH", f"/v1/members/{uuid.uuid4()}", "owner1", cast.t1, json={"role": "viewer"}
        ).status_code
        == 404
    )
    assert call("DELETE", f"/v1/members/{uuid.uuid4()}", "owner1", cast.t1).status_code == 404
    # Un usuario de otro tenant no es visible como miembro de este.
    assert (
        detail(call("DELETE", f"/v1/members/{cast.users['other2']}", "owner1", cast.t1))
        == "member_not_found"
    )
    bad = call(
        "POST",
        "/v1/members",
        "owner1",
        cast.t1,
        json={"issuer": "http://x", "subject": "s", "role": "viewer"},
    )
    assert bad.status_code == 422


# ------------------------------------------------------------------ gestión de miembros
def test_add_list_change_and_revoke_members_with_audit(
    call: Caller, cast: Cast, admin: Engine
) -> None:
    sub = cast.subjects["target"]
    added = call(
        "POST",
        "/v1/members",
        "owner1",
        cast.t1,
        json={"issuer": ISSUER_1, "subject": sub, "role": "editor"},
    )
    assert added.status_code == 201 and added.json()["role"] == "editor"
    assert added.json()["user_id"] == str(cast.users["target"])
    dup = call(
        "POST",
        "/v1/members",
        "owner1",
        cast.t1,
        json={"issuer": ISSUER_1, "subject": sub, "role": "viewer"},
    )
    assert dup.status_code == 409 and detail(dup) == "already_member"
    ids = {m["user_id"] for m in call("GET", "/v1/members", "owner1", cast.t1).json()}
    assert (
        str(cast.users["target"]) in ids and str(cast.users["other2"]) not in ids
    )  # solo su tenant
    assert (
        call("GET", "/v1/workspace", "target", cast.t1).json()["role"] == "editor"
    )  # ya puede entrar
    changed = call(
        "PATCH", f"/v1/members/{cast.users['target']}", "owner1", cast.t1, json={"role": "approver"}
    )
    assert changed.json()["role"] == "approver"
    assert (
        call("DELETE", f"/v1/members/{cast.users['target']}", "owner1", cast.t1).status_code == 204
    )
    with admin.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT actor, action, entity_id FROM audit_log WHERE tenant_id = :t ORDER BY at, action"
            ),
            {"t": cast.t1},
        ).all()
    assert {r.action for r in rows} == {"member.added", "member.role_changed", "member.revoked"}
    assert {r.actor for r in rows} == {
        f"user:{cast.users['owner1']}"
    }  # identidad autenticada, no texto libre
    assert {r.entity_id for r in rows} == {str(cast.users["target"])}


def test_adding_unknown_or_disabled_users_fails_cleanly(call: Caller, cast: Cast) -> None:
    unknown = call(
        "POST",
        "/v1/members",
        "owner1",
        cast.t1,
        json={"issuer": ISSUER_1, "subject": "no-existe", "role": "viewer"},
    )
    assert unknown.status_code == 404 and detail(unknown) == "user_not_found"
    dis = call(
        "POST",
        "/v1/members",
        "owner1",
        cast.t2,
        json={"issuer": ISSUER_1, "subject": cast.subjects["disabled"], "role": "viewer"},
    )
    assert dis.status_code == 403  # owner1 es viewer en T2
    dis = call(
        "POST",
        "/v1/members",
        "owner1",
        cast.t1,
        json={"issuer": ISSUER_1, "subject": cast.subjects["disabled"], "role": "viewer"},
    )
    assert dis.status_code == 409 and detail(dis) == "user_disabled"


def test_revoked_user_loses_access_on_the_very_next_request_with_a_valid_token(
    call: Caller, cast: Cast
) -> None:
    """T-AUTH-4: el token sigue vigente, pero la membresía ya no existe."""
    token = call.token("viewer1")
    assert call("GET", "/v1/workspace", token=token, tenant=cast.t1).status_code == 200
    assert (
        call("DELETE", f"/v1/members/{cast.users['viewer1']}", "owner1", cast.t1).status_code == 204
    )
    r = call("GET", "/v1/workspace", token=token, tenant=cast.t1)
    assert r.status_code == 403 and detail(r) == "tenant_forbidden"
    assert call("GET", "/v1/me", token=token).json()["tenants"] == []


def test_a_suspended_tenant_blocks_even_its_owner_for_every_operation(
    call: Caller, cast: Cast
) -> None:
    for method, path in (("GET", "/v1/workspace"), ("GET", "/v1/members")):
        r = call(method, path, "owner1", cast.suspended)
        assert r.status_code == 403 and detail(r) == "tenant_inactive"


# ------------------------------------------------------------------ último owner y concurrencia
def test_cross_revocation_of_the_only_two_owners_never_leaves_the_tenant_without_owner(
    pg: PgUrls, idp: FakeIdp, fetcher: FakeJwksFetcher, seeder: Seeder, admin: Engine
) -> None:
    clients = [
        TestClient(create_app(auth_settings(pg.app, pg.auth, idp), jwks_fetcher=fetcher))
        for _ in range(2)
    ]
    for c in clients:
        c.__enter__()
    try:
        outcomes: list[tuple[int, int]] = []
        for _ in range(15):
            tenant = seeder.tenant()
            a, b = new_subject(), new_subject()
            ua, ub = seeder.user(subject=a), seeder.user(subject=b)
            seeder.member(tenant, ua, "owner")
            seeder.member(tenant, ub, "owner")
            barrier = threading.Barrier(2, timeout=20)

            def revoke(
                i: int,
                tenant: uuid.UUID = tenant,
                a: str = a,
                b: str = b,
                ua: uuid.UUID = ua,
                ub: uuid.UUID = ub,
                barrier: threading.Barrier = barrier,
            ) -> int:
                who, victim = ((a, ub), (b, ua))[i]
                barrier.wait()
                r = clients[i].delete(
                    f"/v1/members/{victim}",
                    headers={
                        "Authorization": f"Bearer {idp.mint(who)}",
                        "X-Tenant-Id": str(tenant),
                    },
                )
                return int(r.status_code)

            with ThreadPoolExecutor(max_workers=2) as pool:
                first, second = (
                    f.result() for f in [pool.submit(revoke, 0), pool.submit(revoke, 1)]
                )
            outcomes.append((first, second))
            with admin.connect() as conn:
                owners = conn.execute(
                    text(
                        "SELECT count(*) FROM memberships WHERE tenant_id = :t AND role = 'owner'"
                    ),
                    {"t": tenant},
                ).scalar_one()
            assert owners == 1, (first, second)
            assert sorted((first, second))[0] == 204 and sorted((first, second))[1] in (403, 409), (
                first,
                second,
            )
        print(f"revocación cruzada de owners: {sorted(set(outcomes))}")
    finally:
        for c in clients:
            c.__exit__(None, None, None)


def test_concurrent_requests_alternating_tenants_never_mix_data(
    call: Caller, cast: Cast, client: TestClient
) -> None:
    jobs = [(cast.t1, "owner"), (cast.t2, "viewer")] * 60
    tokens = {n: call.token(n) for n in ("owner1",)}

    def work(job: tuple[uuid.UUID, str]) -> str | None:
        tenant, role = job
        headers = {"Authorization": f"Bearer {tokens['owner1']}", "X-Tenant-Id": str(tenant)}
        w = client.get("/v1/workspace", headers=headers)
        if w.status_code != 200 or w.json()["id"] != str(tenant) or w.json()["role"] != role:
            return f"workspace {tenant}: {w.status_code} {w.text}"
        m = client.get("/v1/members", headers=headers)
        if role == "owner":
            ids = {x["user_id"] for x in m.json()}
            if (
                m.status_code != 200
                or str(cast.users["other2"]) in ids
                or str(cast.users["owner2"]) not in ids
            ):
                return f"members {tenant}: datos mezclados"
        elif m.status_code != 403:
            return f"members {tenant}: {m.status_code}"
        return None

    with ThreadPoolExecutor(max_workers=8) as pool:
        problems = [p for p in pool.map(work, jobs) if p]
    assert problems == []
    app_state: Any = client.app.state  # type: ignore[attr-defined]
    # Reutilización de conexiones: ninguna conexión del pool conserva tenant, actor ni identidad.
    for engine, keys in (
        (app_state.engine, ("app.tenant_id", "app.actor_user_id", "app.actor_role")),
        (app_state.auth_engine, ("app.auth_issuer", "app.auth_subject")),
    ):
        for _ in range(12):
            with engine.connect() as conn:
                for key in keys:
                    assert conn.execute(
                        text("SELECT current_setting(:k, true)"), {"k": key}
                    ).scalar_one() in (None, ""), key


# ------------------------------------------------------------------ mutaciones de control
def test_control_without_the_membership_check_foreign_tenant_data_leaks(
    call: Caller, cast: Cast, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Si se retira la comprobación de membresía, las pruebas de acceso cruzado DEBEN fallar."""
    assert call("GET", "/v1/workspace", "other2", cast.t1).status_code == 403  # comportamiento real

    def broken(principal: Any, tenant_id: uuid.UUID) -> ResolvedMembership:
        return ResolvedMembership(tenant_id, "owner", "active")

    monkeypatch.setattr(deps_module, "membership_for", broken)
    leaked = call("GET", "/v1/workspace", "other2", cast.t1)
    assert leaked.status_code == 200 and leaked.json()["id"] == str(cast.t1)  # fuga detectada


def test_control_defense_in_depth_db_blocks_writes_even_if_the_membership_check_is_removed(
    call: Caller, cast: Cast, monkeypatch: pytest.MonkeyPatch, admin: Engine
) -> None:
    def broken(principal: Any, tenant_id: uuid.UUID) -> ResolvedMembership:
        return ResolvedMembership(tenant_id, "owner", "active")

    monkeypatch.setattr(deps_module, "membership_for", broken)
    # other2 (owner de T2) se hace pasar por owner de T1: la lectura se filtra, la escritura NO.
    r = call(
        "POST",
        "/v1/members",
        "other2",
        cast.t1,
        json={"issuer": ISSUER_1, "subject": cast.subjects["target"], "role": "owner"},
    )
    assert (
        r.status_code == 403 and detail(r) == "forbidden"
    )  # la BD verifica al actor contra memberships
    with admin.connect() as conn:
        n = conn.execute(
            text("SELECT count(*) FROM memberships WHERE user_id = :u"), {"u": cast.users["target"]}
        ).scalar_one()
        audited = conn.execute(
            text("SELECT count(*) FROM audit_log WHERE tenant_id = :t AND action = 'member.added'"),
            {"t": cast.t1},
        ).scalar_one()
    assert (n, audited) == (0, 0)


def test_control_without_the_api_role_checks_the_database_still_denies_viewer_writes(
    call: Caller, cast: Cast, monkeypatch: pytest.MonkeyPatch, admin: Engine
) -> None:
    monkeypatch.setattr(deps_module, "can", lambda role, action: True)
    monkeypatch.setattr(v1_module, "assignable_roles", lambda role: frozenset(Role))
    assert (
        call("GET", "/v1/members", "viewer1", cast.t1).status_code == 200
    )  # fuga de lectura (control)
    r = call(
        "POST",
        "/v1/members",
        "viewer1",
        cast.t1,
        json={"issuer": ISSUER_1, "subject": cast.subjects["target"], "role": "owner"},
    )
    assert r.status_code == 403 and detail(r) == "forbidden"
    r = call(
        "PATCH", f"/v1/members/{cast.users['editor1']}", "viewer1", cast.t1, json={"role": "owner"}
    )
    assert r.status_code == 403 and detail(r) == "forbidden"
    r = call("DELETE", f"/v1/members/{cast.users['owner2']}", "viewer1", cast.t1)
    assert r.status_code == 403 and detail(r) == "forbidden"
    with admin.connect() as conn:
        roles: dict[Any, Any] = dict(
            conn.execute(
                text("SELECT user_id, role FROM memberships WHERE tenant_id = :t"), {"t": cast.t1}
            ).all()
        )
    assert (
        roles[cast.users["editor1"]] == "editor"
        and roles[cast.users["owner2"]] == "owner"
        and cast.users["target"] not in roles
    )


# ------------------------------------------------------------------ preparación (readiness)
def test_ready_verifies_the_auth_connection_uses_mp_auth(pg: PgUrls, idp: FakeIdp) -> None:
    with TestClient(
        create_app(auth_settings(pg.app, pg.auth, idp), jwks_fetcher=FakeJwksFetcher(idp))
    ) as c:
        assert c.get("/ready").status_code == 200
    for wrong in (pg.admin, pg.app, pg.provisioner):  # superusuario, API u otro rol de confianza
        with TestClient(
            create_app(auth_settings(pg.app, wrong, idp), jwks_fetcher=FakeJwksFetcher(idp))
        ) as c:
            assert c.get("/ready").status_code == 503, wrong.split("@")[0]
