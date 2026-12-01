"""Visual library, proposals, multi-photo compositions and measurable quality checks."""
# ruff: noqa: F811

import base64
import io
from typing import Any

import pytest
from PIL import Image, ImageDraw
from sqlalchemy import Engine, text

from marketpilot.creative import art_direction as D
from marketpilot.creative import html_render as H
from marketpilot.creative import library, quality
from marketpilot.creative import render as R
from marketpilot.db.rls_audit import audit_all

from .test_auth_api import Caller, Cast, admin, call, cast, client, detail, fetcher, idp  # noqa: F401
from .test_campaigns import world  # noqa: F401
from .test_creative import KIT, _approved_campaign
from .test_kb_api import team  # noqa: F401

DETAILS = {"source": "pexels", "author": "Autora Ficticia", "source_url": "https://www.pexels.com/photo/1/",
           "license_name": "Licencia ficticia", "commercial_use": True, "no_watermark": True,
           "topic": "automatización oficina"}  # fmt: skip


def _photo(shift: int, size: tuple[int, int] = (1200, 1200)) -> bytes:
    img = Image.new("RGB", size, (20 + shift % 200, 40, 70))
    ImageDraw.Draw(img).ellipse([shift, shift, shift + 500, shift + 400], fill=(2, 159, 192))
    out = io.BytesIO()
    img.save(out, "JPEG")
    return out.getvalue()


@pytest.mark.parametrize(
    ("change", "code"),
    [({"commercial_use": False}, "photo_license_not_commercial"), ({"no_watermark": False}, "photo_has_watermark"),
     ({"source_url": "https://images.google.com/x"}, "photo_source_url_mismatch"),
     ({"source_url": "https://pexels.com.example.invalid/x"}, "photo_source_url_mismatch"),
     ({"author": " "}, "photo_author_required")],
)  # fmt: skip
def test_import_rules(change: dict[str, Any], code: str) -> None:
    with pytest.raises(library.LibraryError) as caught:
        library.check_details({**DETAILS, **change}, 1200, 1200)
    assert caught.value.code == code


def test_low_resolution_is_refused_and_a_complete_record_passes() -> None:
    library.check_details(DETAILS, 1920, 1080)
    with pytest.raises(library.LibraryError, match="photo_low_resolution"):
        library.check_details(DETAILS, 1920, 800)


def test_suggestion_needs_shared_words_and_penalises_reuse() -> None:
    piece = {"headline": "Automatización de reportes", "body": "En la oficina"}
    photos = [{"id": "a", "title": "oficina", "topic": "reportes"}, {"id": "b", "title": "oficina"},
              {"id": "c", "title": "playa"}]  # fmt: skip
    assert [s["id"] for s in library.suggest(piece, photos, "k", set())] == ["a", "b"]
    assert [s["id"] for s in library.suggest(piece, photos, "k", {"a"})] == ["b", "a"]


@pytest.mark.parametrize("has_photo", [False, True])
def test_three_proposals_differ_in_image_place_and_style(has_photo: bool) -> None:
    for kind, planned, role in (("post", "post-protagonista", ""), ("horizontal", "hor-ejecutiva", ""),
                                ("carrusel", "car-portada-inmersiva", "gancho")):  # fmt: skip
        keys = D.proposals(kind, "atraer", planned, has_photo, role)
        layouts = [D.CATALOGUE[k] for k in keys]
        assert len(keys) == 3 and len({x.image for x in layouts}) == 3, (kind, keys)
        assert len({(x.family, x.ground) for x in layouts}) == 3
        if has_photo:
            assert all(x.image != "sin imagen" for x in layouts)


def test_photos_are_never_repeated_inside_a_piece() -> None:
    keys = [
        "car-portada-inmersiva",
        "car-problema-fotocollage",
        "car-evaluacion-pasos",
        "car-problema-collage",
    ]
    assert D.assign_photos(keys, 5) == [[0], [1, 2, 3], [], [4]]
    assert D.assign_photos(keys, 1) == [[0], [], [], []]


BRAND = R.Brand("Marca Ficticia", "#ffffff", "#14213d", "#029fc0", "montserrat", None)


def test_collage_places_three_different_photos_and_mirror_moves_the_image() -> None:
    cta = "Más en https://www.example.invalid/"
    with H.studio(BRAND, 0.5) as studio:
        slide = R.Slide(
            "Un titular claro", "Un apoyo breve.", cta, "", "evaluacion", "post-collage"
        )
        studio.png("direccion", (1080, 1080), slide, None, [_photo(i * 150) for i in range(3)])
        sources = studio.page.evaluate(
            "[...document.querySelectorAll('.tile img')].map(i => i.src)"
        )
        assert len(sources) == 3 == len(set(sources))
        split = R.Slide(
            "Un titular claro", "Un apoyo breve.", cta, "", "evaluacion", "post-dividida"
        )
        sides = []
        for mirror in (False, True):
            studio.png("direccion", (1080, 1080), split, None, _photo(0), mirror=mirror)
            sides.append(
                studio.page.evaluate(
                    "document.querySelector('.visual').getBoundingClientRect().left"
                )
            )
    assert sides[0] < 100 < sides[1]


def test_quality_probe_reports_real_defects_and_accepts_a_clean_piece() -> None:
    clean = R.Slide(
        "Un titular claro", "Un apoyo breve.", "Escríbanos", "", "evaluacion", "post-tipografica"
    )
    with H.studio(BRAND, 0.5) as studio:
        studio.png("direccion", (1080, 1080), clean)
        assert quality.probe(studio.page) == []
        studio.page.add_style_tag(
            content=".fg h1 { color: #14213d !important } .fg .body { font-size: 14px !important }"
        )
        codes = {f["code"] for f in quality.probe(studio.page)}
    assert {"contraste_bajo", "texto_pequeno"} <= codes


@pytest.mark.integration
def test_blocked_photos_cannot_be_used_and_history_is_isolated(
    call: Caller, world: Cast, admin: Engine
) -> None:
    cid, ref = _approved_campaign(call, world.t1)

    def api(method: str, who: str, path: str, body: Any = None, t: Any = world.t1) -> Any:
        return call(method, f"/v1/creative{path}", who, t, json=body)

    kit = api("POST", "approver1", "/brand-kits", KIT).json()
    api("POST", "approver2", f"/brand-kits/{kit['id']}/approve")
    upload = {"title": "Oficina", "provenance": "Banco ficticio", "rights_confirmed": True,
              "image_base64": base64.b64encode(_photo(40)).decode(), "details": DETAILS}  # fmt: skip
    bad = {**upload, "details": {**DETAILS, "commercial_use": False}}
    assert detail(api("POST", "editor1", "/photos", bad)) == "photo_license_not_commercial"
    made = api("POST", "editor1", "/photos", upload)
    assert made.status_code == 201, made.text
    photo = made.json()["id"]
    smaller = {**upload, "image_base64": base64.b64encode(_photo(40, (1200, 1201))).decode()}
    assert detail(api("POST", "editor1", "/photos", smaller)) == "photo_too_similar"
    assert api("POST", "approver2", f"/photos/{photo}/approve").status_code == 200

    render = {"campaign_id": cid, "piece_ref": ref, "format": "post_cuadrado", "template": "direccion",
              "photo_id": photo}  # fmt: skip
    first = api("POST", "editor1", "/renders", render)
    assert first.status_code == 201, first.text
    proposals = api("POST", "editor1", "/renders/proposals", render).json()["proposals"]
    assert len(proposals) == 3
    other_design = api("POST", "editor1", "/renders", {**render, "design": proposals[1]["key"]})
    assert other_design.status_code == 201, other_design.text
    assert other_design.json()["render_id"] != first.json()["render_id"]

    reason = {"reason": "Licencia en duda"}
    assert api("POST", "editor1", f"/photos/{photo}/block/withdraw", reason).status_code == 403
    assert api(
        "POST", "other2", f"/photos/{photo}/block/withdraw", reason, world.t2
    ).status_code in (
        403,
        404,
    )
    assert (
        detail(api("POST", "approver2", f"/photos/{photo}/block/reject", reason))
        == "photo_wrong_status"
    )
    assert api("POST", "approver2", f"/photos/{photo}/block/withdraw", reason).status_code == 200
    listed = api("GET", "viewer1", "/photos").json()[0]
    assert listed["status"] == "retirada" and listed["blocked_reason"] == "Licencia en duda"
    assert detail(api("POST", "editor1", "/renders/preview", render)) == "photo_blocked"
    # An already made draft that used it can no longer be approved: clear refusal from the API...
    rid = first.json()["render_id"]
    blocked = api("POST", "approver1", f"/renders/{rid}/approve")
    assert blocked.status_code == 409 and detail(blocked) == "photo_blocked"
    # ...and the database refuses it too, without the application check.
    with pytest.raises(Exception, match="photo_err"), admin.begin() as conn:
        conn.execute(
            text(
                "UPDATE creative_pieces SET status = 'aprobado', approved_by = created_by WHERE render_id = :r"
            ),
            {"r": rid},
        )
    pieces = api("GET", "viewer1", f"/campaigns/{cid}/pieces").json()
    assert {p["status"] for p in pieces} == {"borrador"}
    assert (
        call("GET", f"/v1/creative/photos/{photo}/download", "viewer1", world.t1).status_code == 200
    )
    with admin.connect() as conn:
        assert audit_all(conn) == []
    with pytest.raises(Exception, match=r"camp_err|append"), admin.begin() as conn:
        conn.execute(text("DELETE FROM photo_events"))
