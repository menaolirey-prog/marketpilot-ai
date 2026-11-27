"""Corporate photos (rights, approval, isolation), photo layouts and onboarding draft updates."""
# ruff: noqa: F811

import base64
import io
import json
import os
import uuid
from pathlib import Path
from typing import Any

import pytest
from PIL import Image
from sqlalchemy import Engine, create_engine, text

from marketpilot.creative import render as R
from marketpilot.db import onboard
from marketpilot.db.identity import IdentityRef
from marketpilot.db.rls_audit import audit_all

from .pg import PgUrls, app_engine
from .test_auth_api import Caller, Cast, admin, call, cast, client, detail, fetcher, idp  # noqa: F401
from .test_campaigns import configure_llm, world  # noqa: F401
from .test_creative import BODY, BRAND, KIT, _approved_campaign
from .test_kb_api import approve, approved, create, product, submit_ready, team, vurl  # noqa: F401
from .test_onboard import package


def _jpeg(
    color: tuple[int, int, int] = (20, 120, 160), size: tuple[int, int] = (1200, 800)
) -> bytes:
    out = io.BytesIO()
    exif = Image.Exif()
    exif[0x010F] = "SECRET-CAMERA-OWNER"
    Image.new("RGB", size, color).save(out, "JPEG", exif=exif)
    return out.getvalue()


def test_photo_is_validated_and_stripped_of_metadata() -> None:
    cleaned, width, height = R.clean_photo(_jpeg())
    assert (width, height) == (1200, 800) and b"SECRET-CAMERA-OWNER" not in cleaned
    for raw, code in ((b"nada", "photo_invalid"), (_jpeg(size=(300, 300)), "photo_bad_size")):
        with pytest.raises(R.RenderError, match=code):
            R.clean_photo(raw)


@pytest.mark.parametrize("fmt", list(R.SIZES))
@pytest.mark.parametrize("template", ["banda", "marco"])
def test_every_format_renders_with_a_photo(fmt: str, template: str) -> None:
    photo = R.clean_photo(_jpeg())[0]
    slide = R.slides_for(fmt, "Capacitación ejecutiva", BODY, "Solicita información.")[0]
    plain = R.render(BRAND, slide, fmt, template)
    with_photo = R.render(BRAND, slide, fmt, template, photo=photo)
    assert with_photo != plain
    with Image.open(io.BytesIO(with_photo)) as img:
        assert img.size == R.SIZES[fmt]
    if os.environ.get("CREATIVE_OUT"):
        Path(os.environ["CREATIVE_OUT"], f"photo-{fmt}-{template}.png").write_bytes(with_photo)


@pytest.mark.integration
def test_photo_rights_approval_render_and_isolation(
    call: Caller, world: Cast, admin: Engine
) -> None:
    cid, ref = _approved_campaign(call, world.t1)

    def post(who: str, path: str, body: Any = None, tenant: uuid.UUID = world.t1) -> Any:
        return call("POST", f"/v1/creative{path}", who, tenant, json=body)

    upload = {
        "title": "Aula",
        "provenance": "Foto propia de prueba",
        "rights_confirmed": True,
        "image_base64": base64.b64encode(_jpeg()).decode(),
    }
    assert post("editor1", "/photos", {**upload, "rights_confirmed": False}).status_code == 422
    assert post("viewer1", "/photos", upload).status_code == 403
    photo = post("editor1", "/photos", upload).json()
    kit = post("editor1", "/brand-kits", KIT).json()
    assert post("approver1", f"/brand-kits/{kit['id']}/approve").status_code == 200
    render = {
        "campaign_id": cid,
        "piece_ref": ref,
        "format": "post_cuadrado",
        "photo_id": photo["id"],
    }
    assert detail(post("editor1", "/renders", render)) == "photo_not_approved"
    assert post("editor1", f"/photos/{photo['id']}/approve").status_code == 403
    assert post("approver1", f"/photos/{photo['id']}/approve").status_code == 200
    with_photo = post("editor1", "/renders", render).json()
    without = post("editor1", "/renders", {**render, "photo_id": None}).json()
    assert with_photo["render_id"] != without["render_id"]
    assert post("editor1", "/renders", render).json()["render_id"] == with_photo["render_id"]

    url = f"/v1/creative/photos/{photo['id']}/download"
    assert call("GET", url, "viewer1", world.t1).headers["content-type"] == "image/jpeg"
    assert call("GET", url, "other2", world.t2).status_code == 404
    assert call("GET", "/v1/creative/photos", "other2", world.t2).json() == []
    assert post("other2", f"/photos/{photo['id']}/approve", tenant=world.t2).status_code == 404
    with admin.connect() as conn:
        assert audit_all(conn) == []


@pytest.mark.integration
def test_onboarding_updates_unsubmitted_drafts_without_duplicates(
    pg: PgUrls, admin: Engine, tmp_path: Path
) -> None:
    path = tmp_path / "p.json"
    base = package(f"real-{uuid.uuid4().hex[:8]}")
    path.write_text(json.dumps(base), encoding="utf-8")
    first = onboard.load_package(path)
    provisioner, app = create_engine(pg.provisioner), app_engine(pg.app)
    try:
        owner = IdentityRef("https://idp.example", f"sub-{uuid.uuid4().hex}")
        tenant, user = onboard.tenant_for(provisioner, first.company, owner, "o@empresa.example")
        onboard.register(app, tenant, user, first, owner)
        doc = {
            "evidence_type": "documento",
            "reference": "Brochure.pdf, p. 4",
            "checksum": "a" * 64,
        }
        service = base["entries"][1]
        base["entries"][1] = {
            **service,
            "key": "servicio-de-consultoria",
            "evidence": [*service["evidence"], doc],
            "fields": {"title": "Consultoría estratégica", "description": "Texto del brochure."},
        }
        path.write_text(json.dumps(base), encoding="utf-8")
        second = onboard.load_package(path)
        assert onboard.register(app, tenant, user, second, owner, True) == [
            "service:servicio-de-consultoria"
        ]
        assert onboard.register(app, tenant, user, second, owner, True) == []
        with admin.connect() as conn:
            rows = conn.execute(
                text(
                    "SELECT title, status FROM kb_entry_versions WHERE tenant_id = :t ORDER BY title"
                ),
                {"t": tenant},
            ).all()
            assert [tuple(r) for r in rows] == [
                ("Consultoría estratégica", "PENDIENTE"),
                ("Empresa de prueba", "PENDIENTE"),
            ]
    finally:
        provisioner.dispose()
        app.dispose()
