"""Semilla DEMO ficticia: solo en tenants demo, aislada de las empresas reales y editable solo vía nueva versión."""

import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text

from marketpilot.db.seed_demo import SLUG, seed_demo
from marketpilot.main import create_app

from .authkit import FakeIdp, FakeJwksFetcher, auth_settings, rsa_key
from .e22b import ISSUER_1, Seeder
from .pg import PgUrls
from .test_auth_api import Cast, admin, cast, detail, idp  # noqa: F401  (fixtures compartidas)
from .test_kb_api import DOC, create, iso, product, submit_ready, vurl

pytestmark = pytest.mark.integration
# ruff: noqa: F811


class Demo:
    def __init__(self, client: TestClient, idp: FakeIdp, tenant: uuid.UUID) -> None:
        self.client, self.idp, self.tenant = client, idp, tenant

    def __call__(
        self, method: str, path: str, who: str, tenant: uuid.UUID | None = None, json: Any = None
    ) -> Any:
        token = self.idp.mint(f"demo-{who}")
        headers = {"Authorization": f"Bearer {token}", "X-Tenant-Id": str(tenant or self.tenant)}
        return self.client.request(method, path, headers=headers, json=json)


@pytest.fixture
def demo(pg: PgUrls, admin: Engine, seeder: Seeder) -> Iterator[Demo]:
    with admin.begin() as conn:
        tenant = seed_demo(conn, ISSUER_1)
        seeder.tenants.append(tenant)
    idp = FakeIdp(ISSUER_1)
    idp.add_key("d1", rsa_key(slot=31), "RS256")
    app = create_app(auth_settings(pg.app, pg.auth, idp), jwks_fetcher=FakeJwksFetcher(idp))
    with TestClient(app) as client:
        yield Demo(client, idp, tenant)


def test_seed_is_idempotent_fictitious_and_only_in_a_demo_tenant(demo: Demo, admin: Engine) -> None:
    with admin.begin() as conn:
        again = seed_demo(conn, ISSUER_1)
    assert again == demo.tenant
    with admin.connect() as conn:
        row = conn.execute(
            text("SELECT is_demo, slug FROM tenants WHERE id = :t"), {"t": demo.tenant}
        ).one()
        statuses = {
            r
            for r in conn.execute(
                text("SELECT DISTINCT status FROM kb_entry_versions WHERE tenant_id = :t"),
                {"t": demo.tenant},
            ).scalars()
        }
        titles = list(
            conn.execute(
                text("SELECT title FROM kb_entry_versions WHERE tenant_id = :t"), {"t": demo.tenant}
            ).scalars()
        )
    assert row.is_demo is True and row.slug == SLUG and statuses == {"DEMO"}
    assert all("fictici" in t.lower() for t in titles)


def test_demo_data_is_current_for_every_role_and_isolated_from_real_tenants(
    demo: Demo, cast: Cast, idp: FakeIdp, pg: PgUrls
) -> None:
    for who in ("viewer", "editor", "approver", "owner"):
        rows = demo("GET", "/v1/kb/authorized", who).json()
        assert {r["key"] for r in rows} == {
            "profile",
            "curso-python-ficticio",
            "tutoria-ficticia",
        } and {r["status"] for r in rows} == {"DEMO"}
    # Una empresa real (T1 del reparto de pruebas) no ve nada de la demostración, aunque conozca los ids.
    entry_id = demo("GET", "/v1/kb/entries", "viewer").json()[0]["id"]
    real = TestClient(
        create_app(
            auth_settings(
                pg.app,
                pg.auth,
                idp,
            ),
            jwks_fetcher=FakeJwksFetcher(idp),
        )
    )
    with real:
        token = idp.mint(cast.subjects["editor1"])
        h = {"Authorization": f"Bearer {token}", "X-Tenant-Id": str(cast.t1)}
        assert real.get("/v1/kb/authorized", headers=h).json() == []
        assert real.get(f"/v1/kb/entries/{entry_id}", headers=h).status_code == 404
        assert real.get("/v1/kb/entries", headers=h).json() == []
        h2 = {**h, "X-Tenant-Id": str(demo.tenant)}
        assert (
            real.get("/v1/kb/authorized", headers=h2).status_code == 403
        )  # no pertenece a la demo


def test_changing_a_demo_price_requires_a_new_approval(demo: Demo) -> None:
    entries = {e["key"]: e for e in demo("GET", "/v1/kb/entries", "editor").json()}
    course = entries["curso-python-ficticio"]
    assert (
        course["authorized"]["status"] == "DEMO"
        and course["authorized"]["fields"]["price_amount"] == "111.11"
    )
    edited = demo(
        "PUT",
        f"/v1/kb/entries/{course['id']}/draft",
        "editor",
        json={
            "fields": {
                **course["latest"]["fields"],
                "price_amount": "129.99",
                "valid_from": iso(-1),
                "valid_until": iso(30),
                "review_due_at": iso(20),
                "key_dates": [],
            }
        },
    )
    assert edited.status_code == 200
    body = edited.json()
    assert body["latest"]["status"] == "PENDIENTE" and body["latest"]["version_no"] == 2
    assert (
        body["authorized"]["fields"]["price_amount"] == "111.11"
    )  # la información DEMO sigue hasta aprobar
    assert (
        demo("POST", vurl(course, body["latest"], "evidence"), "editor", json=DOC).status_code
        == 201
    )
    latest = demo("GET", f"/v1/kb/entries/{course['id']}", "editor").json()["latest"]
    assert (
        demo(
            "POST", vurl(course, latest, "submit"), "editor", json={"rev": latest["rev"]}
        ).status_code
        == 200
    )
    latest = demo("GET", f"/v1/kb/entries/{course['id']}", "approver").json()["latest"]
    # El autor no aprueba; otro usuario sí.
    assert (
        demo(
            "POST", vurl(course, latest, "approve"), "editor", json={"rev": latest["rev"]}
        ).status_code
        == 403
    )
    done = demo("POST", vurl(course, latest, "approve"), "approver", json={"rev": latest["rev"]})
    assert (
        done.status_code == 200 and done.json()["authorized"]["fields"]["price_amount"] == "129.99"
    )
    assert {v["version_no"]: v["derived"] for v in done.json()["versions"]} == {
        2: "vigente",
        1: "sustituida",
    }


def test_demo_tenants_can_use_the_api_like_any_other(demo: Demo) -> None:
    assert demo("GET", "/v1/workspace", "viewer").json()["is_demo"] is True
    entry = create(demo, "editor", demo.tenant, product("Taller ficticio nuevo"))  # type: ignore[arg-type]
    submit_ready(demo, "editor", demo.tenant, entry)  # type: ignore[arg-type]
    assert detail(
        demo("POST", vurl(entry, entry["latest"], "approve"), "editor", json={"rev": 99})
    ) in ("insufficient_role", "stale_revision")
