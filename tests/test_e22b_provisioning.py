"""E2.2-b C: aprovisionamiento transaccional con mp_provisioner (CLI local). PostgreSQL 17 real."""

import logging
import uuid
from collections.abc import Iterator

import pytest
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.exc import DBAPIError

from marketpilot.db import provision
from marketpilot.db.identity import VerifiedIdentity, resolve_identity
from marketpilot.db.provision import provision_tenant
from marketpilot.db.tenancy import tenant_transaction

from .e22b import (
    ISSUER_1,
    Seeder,
    assert_permission_denied,
    assert_rls_denied,
    sqlstate,
)
from .pg import PgUrls, app_engine

pytestmark = pytest.mark.integration


@pytest.fixture
def admin(pg: PgUrls) -> Iterator[Engine]:
    engine = create_engine(pg.admin)
    yield engine
    engine.dispose()


@pytest.fixture
def prov(pg: PgUrls) -> Iterator[Engine]:
    engine = app_engine(pg.provisioner, pool_size=1)
    yield engine
    engine.dispose()


def _args(seeder: Seeder, tag: str | None = None) -> dict[str, object]:
    tag = tag or uuid.uuid4().hex[:12]
    return {
        "name": f"Empresa {tag}",
        "slug": f"emp-{tag}",
        "owner": VerifiedIdentity(ISSUER_1, f"owner-{tag}"),
        "owner_email": f"Owner-{tag}@Example.invalid",
        "operator": "operador.local",
    }


def _track(seeder: Seeder, admin: Engine, name: str) -> None:
    with admin.connect() as conn:
        for tid in conn.execute(
            text("SELECT id FROM tenants WHERE name = :n"), {"n": name}
        ).scalars():
            seeder.tenants.append(tid)


def _counts(admin: Engine, name: str, subject: str) -> tuple[int, int, int, int]:
    with admin.connect() as conn:
        t = conn.execute(
            text("SELECT count(*) FROM tenants WHERE name = :n"), {"n": name}
        ).scalar_one()
        u = conn.execute(
            text("SELECT count(*) FROM users WHERE idp_subject = :s"), {"s": subject}
        ).scalar_one()
        m = conn.execute(
            text(
                "SELECT count(*) FROM memberships m JOIN tenants t ON t.id = m.tenant_id WHERE t.name = :n"
            ),
            {"n": name},
        ).scalar_one()
        a = conn.execute(
            text(
                "SELECT count(*) FROM audit_log a JOIN tenants t ON t.id = a.tenant_id WHERE t.name = :n"
            ),
            {"n": name},
        ).scalar_one()
    return t, u, m, a


def test_provisioning_creates_everything_atomically_and_audits_it(
    prov: Engine, admin: Engine, seeder: Seeder, pg: PgUrls
) -> None:
    args = _args(seeder)
    result = provision_tenant(prov, **args)  # type: ignore[arg-type]
    seeder.tenants.append(result.tenant_id)
    name, owner = str(args["name"]), args["owner"]
    assert isinstance(owner, VerifiedIdentity)
    assert _counts(admin, name, owner.subject) == (1, 1, 1, 3)
    with admin.connect() as conn:
        role = conn.execute(
            text("SELECT role FROM memberships WHERE tenant_id = :t AND user_id = :u"),
            {"t": result.tenant_id, "u": result.user_id},
        ).scalar_one()
        email = conn.execute(
            text("SELECT email FROM users WHERE id = :u"), {"u": result.user_id}
        ).scalar_one()
        audits = conn.execute(
            text("SELECT actor, action FROM audit_log WHERE tenant_id = :t ORDER BY action"),
            {"t": result.tenant_id},
        ).all()
    assert role == "owner"
    assert email == email.lower()  # el correo se normaliza; no es identificador
    assert {a.actor for a in audits} == {"operator:operador.local"}
    assert [a.action for a in audits] == [
        "membership.owner_granted",
        "tenant.provisioned",
        "user.provisioned",
    ]
    # La identidad provisionada se resuelve con mp_auth y el tenant es visible solo para sí mismo.
    auth = app_engine(pg.auth, pool_size=1)
    app = app_engine(pg.app, pool_size=1)
    try:
        resolved = resolve_identity(auth, owner)
        assert resolved is not None and resolved.user_id == result.user_id
        assert [(m.tenant_id, m.role) for m in resolved.memberships] == [
            (result.tenant_id, "owner")
        ]
        with tenant_transaction(app, result.tenant_id) as conn:
            assert conn.execute(text("SELECT count(*) FROM tenants")).scalar_one() == 1
            assert conn.execute(text("SELECT count(*) FROM audit_log")).scalar_one() == 3
    finally:
        auth.dispose()
        app.dispose()


@pytest.mark.parametrize("failure", ["slug", "identity", "email", "slug_format"])
def test_provisioning_rolls_back_completely_on_any_failure(
    prov: Engine, admin: Engine, seeder: Seeder, failure: str
) -> None:
    first = _args(seeder)
    ok = provision_tenant(prov, **first)  # type: ignore[arg-type]
    seeder.tenants.append(ok.tenant_id)
    second = _args(seeder)
    second_owner = second["owner"]
    assert isinstance(second_owner, VerifiedIdentity)
    if failure == "slug":  # falla al insertar el tenant
        second["slug"] = first["slug"]
    elif failure == "identity":  # falla DESPUÉS de insertar el tenant (al insertar el usuario)
        second["owner"] = first["owner"]
    elif failure == "email":  # CHECK del usuario, tras insertar el tenant
        second["owner_email"] = "correo-invalido"
    else:
        second["slug"] = "Slug Inválido"
    with pytest.raises(DBAPIError) as info:
        provision_tenant(prov, **second)  # type: ignore[arg-type]
    assert sqlstate(info.value) in ("23505", "23514")
    # Nada quedó a medias: ni tenant, ni usuario nuevo, ni membresía, ni auditoría.
    name = str(second["name"])
    assert _counts(admin, name, second_owner.subject)[:1] == (0,)
    assert _counts(admin, name, second_owner.subject) == (0, 0, 0, 0)
    # Y el aprovisionamiento correcto previo no se alteró.
    first_owner = first["owner"]
    assert isinstance(first_owner, VerifiedIdentity)
    assert _counts(admin, str(first["name"]), first_owner.subject)[0] == 1


def test_invalid_operator_is_rejected_before_touching_the_database(
    prov: Engine, admin: Engine, seeder: Seeder
) -> None:
    args = _args(seeder)
    for bad in ("", "con espacio", "a;b", "x" * 65):
        args["operator"] = bad
        with pytest.raises(ValueError):
            provision_tenant(prov, **args)  # type: ignore[arg-type]
    assert _counts(admin, str(args["name"]), "x")[:1] == (0,)


def test_provisioner_cannot_read_modify_or_exceed_its_mandate(
    prov: Engine, seeder: Seeder, admin: Engine
) -> None:
    tenant = seeder.tenant()
    user = seeder.user()
    for sql in (
        "SELECT * FROM users",
        "SELECT * FROM tenants",
        "SELECT * FROM memberships",
        "SELECT * FROM audit_log",
        "UPDATE tenants SET name = 'x'",
        "UPDATE users SET status = 'disabled'",
        "UPDATE memberships SET role = 'admin'",
        "DELETE FROM memberships",
        "DELETE FROM users",
        "DELETE FROM audit_log",
        "UPDATE audit_log SET action = 'x'",
        "TRUNCATE audit_log",
        "SELECT * FROM alembic_version",
        "SELECT app_current_tenant()",
    ):
        with pytest.raises(DBAPIError) as info, prov.begin() as conn:
            conn.execute(text(sql))
        assert_permission_denied(info.value)
    # Política (no privilegio): solo puede crear owners, tenants/usuarios activos y auditoría de operador.
    cases = {
        "membership no owner": (
            "INSERT INTO memberships (tenant_id, user_id, role) VALUES (:t, :u, 'admin')",
        ),
        "tenant suspendido": (
            "INSERT INTO tenants (name, slug, status) VALUES ('x', 'sus-' || :slug, 'suspended')",
        ),
        "usuario deshabilitado": (
            "INSERT INTO users (idp_issuer, idp_subject, email, status) "
            "VALUES ('https://i.invalid', 's-' || :slug, 'a@e.invalid', 'disabled')",
        ),
        "actor no operador": (
            "INSERT INTO audit_log (tenant_id, actor, action, entity) VALUES (:t, 'system', 'x', 'e')",
        ),
        "actor vacío tras prefijo": (
            "INSERT INTO audit_log (tenant_id, actor, action, entity) VALUES (:t, 'operator:', 'x', 'e')",
        ),
    }
    for label, (sql,) in cases.items():
        with pytest.raises(DBAPIError) as info, prov.begin() as conn:
            conn.execute(text(sql), {"t": tenant, "u": user, "slug": uuid.uuid4().hex[:8]})
        assert_rls_denied(info.value)
        assert label
    with admin.connect() as conn:  # no se creó nada de lo anterior
        assert (
            conn.execute(
                text("SELECT count(*) FROM memberships WHERE tenant_id = :t"), {"t": tenant}
            ).scalar_one()
            == 0
        )


def test_provisioner_is_not_the_api_role_and_cannot_read_what_it_wrote(
    prov: Engine, seeder: Seeder
) -> None:
    result = provision_tenant(prov, **_args(seeder))  # type: ignore[arg-type]
    seeder.tenants.append(result.tenant_id)
    with pytest.raises(DBAPIError) as info, prov.begin() as conn:
        conn.execute(text("SELECT count(*) FROM tenants WHERE id = :t"), {"t": result.tenant_id})
    assert_permission_denied(info.value)


# ------------------------------------------------------------------ CLI
def test_cli_provisions_without_exposing_credentials(
    pg: PgUrls,
    admin: Engine,
    seeder: Seeder,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
) -> None:
    tag = uuid.uuid4().hex[:12]
    monkeypatch.setenv(provision.URL_ENV, pg.provisioner)
    argv = [
        "--name", f"CLI {tag}", "--slug", f"cli-{tag}", "--owner-issuer", ISSUER_1,
        "--owner-subject", f"cli-sub-{tag}", "--owner-email", f"cli-{tag}@example.invalid",
        "--operator", "ci.operador",
    ]  # fmt: skip
    with caplog.at_level(logging.INFO):
        assert provision.main(argv) == 0
    _track(seeder, admin, f"CLI {tag}")
    assert _counts(admin, f"CLI {tag}", f"cli-sub-{tag}") == (1, 1, 1, 3)
    out = capsys.readouterr()
    everything = caplog.text + out.out + out.err
    for secret in (pg.provisioner_password, pg.app_password, pg.admin):
        assert secret not in everything
    assert "tenant_id=" in caplog.text
    # La CLI no ofrece ningún argumento para credenciales.
    with pytest.raises(SystemExit):
        provision.main(["--help"])
    help_text = capsys.readouterr().out.lower()
    assert "password" not in help_text and "url" not in help_text


def test_cli_failure_is_rolled_back_and_does_not_leak_secrets(
    pg: PgUrls,
    admin: Engine,
    seeder: Seeder,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
) -> None:
    tag = uuid.uuid4().hex[:12]
    base = [
        "--slug", f"dup-{tag}", "--owner-issuer", ISSUER_1, "--owner-email", f"d-{tag}@example.invalid",
    ]  # fmt: skip
    monkeypatch.setenv(provision.URL_ENV, pg.provisioner)
    assert provision.main([*base, "--name", f"Dup {tag}", "--owner-subject", f"dup-a-{tag}"]) == 0
    _track(seeder, admin, f"Dup {tag}")
    with caplog.at_level(logging.INFO):
        code = provision.main([*base, "--name", f"Dup2 {tag}", "--owner-subject", f"dup-b-{tag}"])
    assert code == 1  # slug duplicado
    assert _counts(admin, f"Dup2 {tag}", f"dup-b-{tag}") == (0, 0, 0, 0)
    text_out = caplog.text + "".join(capsys.readouterr())
    assert pg.provisioner_password not in text_out and "SQLSTATE 23505" in text_out
    # Credenciales erróneas: falla sin revelar la URL ni la contraseña usada.
    bad = pg.provisioner.replace(pg.provisioner_password, "contraseña-incorrecta-xxxxxxxx")
    monkeypatch.setenv(provision.URL_ENV, bad)
    caplog.clear()
    with caplog.at_level(logging.INFO):
        assert provision.main([*base, "--name", f"X {tag}", "--owner-subject", f"x-{tag}"]) == 1
    leaked = caplog.text + "".join(capsys.readouterr())
    assert "contraseña-incorrecta" not in leaked and pg.provisioner_password not in leaked
    # Sin URL en el entorno: error de configuración.
    monkeypatch.delenv(provision.URL_ENV)
    assert provision.main([*base, "--name", "n", "--owner-subject", "s"]) == 2
    # Datos inválidos (issuer sin https) se rechazan antes de conectar.
    monkeypatch.setenv(provision.URL_ENV, pg.provisioner)
    assert (
        provision.main(
            [
                "--name",
                "n",
                "--slug",
                "s1",
                "--owner-issuer",
                "http://x",
                "--owner-subject",
                "s",
                "--owner-email",
                "a@e.invalid",
            ]
        )
        == 2
    )
