"""Block 2.1: brand kit and PNG ad pieces from approved content (real PostgreSQL, simulated provider)."""
# ruff: noqa: F811

import base64
import io
import os
import uuid
import zipfile
from pathlib import Path
from typing import Any

import pytest
from PIL import Image
from sqlalchemy import Engine, text

from marketpilot.creative import render as R
from marketpilot.db.rls_audit import audit_all

from .test_agents_flow import artifacts, blocked_campaign, corrected, latest, put_content
from .test_auth_api import Caller, Cast, admin, call, cast, client, detail, fetcher, idp  # noqa: F401
from .test_campaigns import cmd, configure_llm, new_campaign, world  # noqa: F401
from .test_kb_api import approve, approved, create, product, submit_ready, team, vurl  # noqa: F401

BRAND = R.Brand("Academia Aurora (ficticia)", "#fdfaf3", "#14213d", "#d9480f", "poppins")
BODY = (
    "Curso ficticio de Python: curso inventado de introducción. 8 semanas ficticias. "
    "Proyecto final inventado. Precio: 111.11 USD."
)
FORMATS = list(R.SIZES)


def _logo_png() -> bytes:
    out = io.BytesIO()
    Image.new("RGBA", (200, 80), (217, 72, 15, 255)).save(out, "PNG")
    return out.getvalue()


KIT: dict[str, Any] = {
    "brand_name": "Academia Aurora (ficticia)",
    "background": "#fdfaf3",
    "text_color": "#14213d",
    "accent": "#d9480f",
    "font": "poppins",
    "logo_png_base64": base64.b64encode(_logo_png()).decode(),
}


# ------------------------------------------------------------------ renderer (no database)
@pytest.mark.parametrize("fmt", FORMATS)
@pytest.mark.parametrize("template", ["banda", "marco"])
def test_every_format_renders_a_real_png_of_the_right_size(fmt: str, template: str) -> None:
    slides = R.slides_for(fmt, "Curso ficticio de Python", BODY, "Escríbenos para más información.")
    assert len(slides) == (5 if fmt == "carrusel" else 1)
    for i, slide in enumerate(slides, 1):
        png = R.render(BRAND, slide, fmt, template, (i, 5) if fmt == "carrusel" else None)
        with Image.open(io.BytesIO(png)) as img:
            assert img.format == "PNG" and img.size == R.SIZES[fmt]
        if os.environ.get("CREATIVE_OUT"):  # optional local visual check
            Path(os.environ["CREATIVE_OUT"], f"{fmt}-{template}-{i}.png").write_bytes(png)


@pytest.mark.parametrize("font", list(R.FONTS))
def test_every_bundled_font_renders(font: str) -> None:
    brand = R.Brand("Marca ficticia ñ", "#ffffff", "#111111", "#1d4ed8", font)
    assert R.render(
        brand, R.Slide("Título con acentos: más", BODY, "Ver"), "post_cuadrado", "banda"
    )


def test_carousel_uses_only_the_approved_sentences_in_order() -> None:
    slides = R.slides_for("carrusel", "Titular", BODY, "Ver")
    assert " ".join(s.body for s in slides[1:4]) == BODY
    assert (slides[0].headline, slides[4].cta) == ("Titular", "Ver")


def test_text_is_never_truncated_and_bad_input_is_rejected() -> None:
    with pytest.raises(R.RenderError, match="text_does_not_fit"):
        R.render(BRAND, R.Slide("T", "palabra " * 800, "Ver"), "post_cuadrado", "banda")
    with pytest.raises(R.RenderError, match="not_enough_text_for_carousel"):
        R.slides_for("carrusel", "T", "Una sola frase.", "Ver")
    low = R.Brand("x", "#ffffff", "#eeeeee", "#000000", "inter")
    with pytest.raises(R.RenderError, match="low_contrast"):
        R.render(low, R.Slide("T"), "post_cuadrado", "banda")
    for raw in (b"no es una imagen", b"\xff\xd8\xff\xe0jpeg"):
        with pytest.raises(R.RenderError, match="logo_invalid_png"):
            R.clean_logo(raw)
    assert b"EXTRA" not in R.clean_logo(_logo_png() + b"EXTRA-PAYLOAD")


# ------------------------------------------------------------------ API (PostgreSQL)
def _approved_campaign(call: Caller, tenant: uuid.UUID) -> tuple[str, str]:
    d = blocked_campaign(call, tenant)
    content = latest(artifacts(call, "approver1", tenant, d["id"]), "content")
    findings = content["latest_check"]["findings"]
    fixed = corrected(content["body"], findings)
    saved = put_content(call, "editor1", tenant, d["id"], fixed, d["row_version"])
    assert saved.status_code == 200, saved.text
    d = cmd(call, "editor1", tenant, d["id"], "REVALIDATE", d["row_version"]).json()["campaign"]
    d = cmd(call, "approver1", tenant, d["id"], "APPROVE_CONTENT", d["row_version"]).json()[
        "campaign"
    ]
    assert d["state"] == "CONTENIDO_APROBADO"
    return d["id"], fixed["pieces"][0]["id"]


@pytest.mark.integration
def test_kit_approval_render_approval_download_and_isolation(
    call: Caller, world: Cast, admin: Engine
) -> None:
    cid, ref = _approved_campaign(call, world.t1)
    render = {"campaign_id": cid, "piece_ref": ref, "format": "post_cuadrado"}

    def post(who: str, path: str, body: Any = None, tenant: uuid.UUID = world.t1) -> Any:
        return call("POST", f"/v1/creative{path}", who, tenant, json=body)

    assert detail(post("editor1", "/renders", render)) == "brand_kit_not_approved"
    assert post("viewer1", "/brand-kits", KIT).status_code == 403
    assert (
        detail(post("editor1", "/brand-kits", {**KIT, "text_color": "#fdfaf0"})) == "low_contrast"
    )
    kit = post("approver1", "/brand-kits", KIT).json()
    assert detail(post("approver1", f"/brand-kits/{kit['id']}/approve")) == "author_cannot_approve"
    assert post("approver2", f"/brand-kits/{kit['id']}/approve").status_code == 200

    first = post("editor1", "/renders", render)
    assert first.status_code == 201, first.text
    again = post("editor1", "/renders", render).json()
    assert again["replayed"] is True and again["render_id"] == first.json()["render_id"]
    rid = first.json()["render_id"]
    pieces = call("GET", f"/v1/creative/campaigns/{cid}/pieces", "viewer1", world.t1).json()
    assert [(p["width"], p["height"], p["status"]) for p in pieces] == [(1080, 1080, "borrador")]
    assert post("editor1", f"/renders/{rid}/approve").status_code == 403
    assert post("approver1", f"/renders/{rid}/approve").status_code == 200

    url = f"/v1/creative/pieces/{pieces[0]['id']}/download"
    png = call("GET", url, "viewer1", world.t1)
    assert png.headers["content-type"] == "image/png" and png.content[:8] == b"\x89PNG\r\n\x1a\n"
    assert "attachment" in png.headers["content-disposition"]
    archive = call("GET", f"/v1/creative/renders/{rid}/zip", "viewer1", world.t1)
    assert len(zipfile.ZipFile(io.BytesIO(archive.content)).namelist()) == 1

    # Another company can neither see, download, approve nor render from this data.
    assert call("GET", url, "other2", world.t2).status_code == 404
    assert call("GET", f"/v1/creative/renders/{rid}/zip", "other2", world.t2).status_code == 404
    assert call("GET", f"/v1/creative/campaigns/{cid}/pieces", "other2", world.t2).json() == []
    assert call("GET", "/v1/creative/brand-kits", "other2", world.t2).json() == []
    assert post("other2", f"/renders/{rid}/approve", tenant=world.t2).status_code == 404
    assert post("other2", "/renders", render, tenant=world.t2).status_code == 404

    with admin.connect() as conn:
        assert audit_all(conn) == []
    with pytest.raises(Exception, match="creative_err"), admin.begin() as conn:
        conn.execute(text("UPDATE creative_pieces SET width = 10"))


@pytest.mark.integration
def test_unapproved_content_cannot_be_rendered(call: Caller, world: Cast) -> None:
    c = new_campaign(call, "editor1", world.t1)
    r = call("POST", "/v1/creative/renders", "editor1", world.t1,
             json={"campaign_id": c["id"], "piece_ref": "email-v1", "format": "post_cuadrado"})  # fmt: skip
    assert r.status_code == 409 and detail(r) == "content_not_approved"
