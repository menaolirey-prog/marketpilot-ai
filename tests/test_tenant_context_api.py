"""El tenant no puede definirse desde la petición (sin base de datos)."""

import uuid
from typing import Any

from fastapi import Depends, FastAPI, Request
from fastapi.testclient import TestClient

from marketpilot.core.config import Environment
from marketpilot.db.tenancy import TenantContext, require_tenant_context
from marketpilot.main import create_app

from .conftest import make_settings

FORBIDDEN_NAMES = {"tenant_id", "tenantid", "tenant"}


def _names_in_openapi(node: Any) -> set[str]:
    """Todos los nombres de parámetros y propiedades de esquema del contrato OpenAPI."""
    found: set[str] = set()
    if isinstance(node, dict):
        if isinstance(node.get("name"), str):
            found.add(node["name"].lower())
        props = node.get("properties")
        if isinstance(props, dict):
            found.update(str(k).lower() for k in props)
        for value in node.values():
            found |= _names_in_openapi(value)
    elif isinstance(node, list):
        for item in node:
            found |= _names_in_openapi(item)
    return found


def test_no_route_of_the_real_app_accepts_a_tenant_identifier() -> None:
    app = create_app(make_settings(Environment.DEVELOPMENT))
    assert _names_in_openapi(app.openapi()) & FORBIDDEN_NAMES == set()


def test_control_detection_works_when_a_route_accepts_tenant_id() -> None:
    """Mutación de control: una ruta que sí acepta tenant_id DEBE ser detectada."""
    app = FastAPI()

    @app.post("/malo")
    def malo(tenant_id: uuid.UUID) -> dict[str, str]:
        return {"tenant": str(tenant_id)}

    assert _names_in_openapi(app.openapi()) & FORBIDDEN_NAMES


def _protected_app() -> FastAPI:
    app = FastAPI()

    @app.post("/probe")
    def probe(ctx: TenantContext = Depends(require_tenant_context)) -> dict[str, str]:
        return {"tenant": str(ctx.tenant_id)}

    return app


def test_tenant_from_body_query_or_headers_is_ignored() -> None:
    client = TestClient(_protected_app())
    forged = str(uuid.uuid4())
    response = client.post(
        f"/probe?tenant_id={forged}",
        json={"tenant_id": forged},
        headers={"X-Tenant-Id": forged, "tenant_id": forged},
        cookies={"tenant_id": forged},
    )
    assert response.status_code == 401


def test_only_trusted_server_side_state_can_set_the_tenant() -> None:
    app = _protected_app()
    trusted = uuid.uuid4()

    @app.middleware("http")
    async def fake_auth(request: Request, call_next: Any) -> Any:
        request.state.tenant_id = trusted  # lo hará la capa de autenticación en E2.3
        return await call_next(request)

    response = TestClient(app).post("/probe", json={"tenant_id": str(uuid.uuid4())})
    assert response.status_code == 200
    assert response.json() == {"tenant": str(trusted)}


def test_x_tenant_id_is_only_a_header_selector_never_a_path_query_or_body_field() -> None:
    """X-Tenant-Id solo se acepta como cabecera (y se valida contra membresías); ningún otro
    parámetro ni propiedad del contrato puede llevar un identificador de tenant."""
    app = create_app(make_settings(Environment.DEVELOPMENT))
    spec = app.openapi()
    locations = {
        (p["name"].lower(), p["in"])
        for path in spec["paths"].values()
        for op in path.values()
        for p in op.get("parameters", [])
        if "tenant" in p["name"].lower()
    }
    assert locations <= {("x-tenant-id", "header")}
    assert locations  # el selector sí existe en las rutas de empresa
