"""Focal points and crop control, art-directed 9:16 layers and MP4, copy criteria and AI batches
(fake provider: no real request)."""
# ruff: noqa: F811

import base64
import io
import json
import shutil
from typing import Any

import pytest
from PIL import Image, ImageDraw
from pydantic import SecretStr

from marketpilot.agents import editorial
from marketpilot.agents.schemas import ContentBundle
from marketpilot.creative import art_direction as D
from marketpilot.creative import focus, motion, quality
from marketpilot.creative import html_render as H
from marketpilot.creative import render as R
from marketpilot.creative.reel import subtitle_for

from .test_auth_api import Caller, Cast, admin, call, cast, client, detail, fetcher, idp  # noqa: F401
from .test_campaigns import world  # noqa: F401
from .test_creative import KIT, _approved_campaign
from .test_kb_api import team  # noqa: F401

BRAND = R.Brand("Marca Ficticia", "#ffffff", "#14213d", "#029fc0", "montserrat", None)
ROLES = ("gancho", "problema", "posibilidades", "evaluacion", "cta")


def _subject(left: int, top: int, colour: int = 245) -> bytes:
    img = Image.new("RGB", (1200, 1200), (12, 24, 48))
    pen = ImageDraw.Draw(img)
    pen.rectangle([left, top, left + 280, top + 280], fill=(colour, colour, colour))
    pen.line([left + 40, top + 40, left + 240, top + 240], fill=(0, 120, 200), width=18)
    out = io.BytesIO()
    img.save(out, "JPEG", quality=92)
    return out.getvalue()


@pytest.mark.parametrize(("left", "top"), [(80, 80), (840, 100), (460, 820)])
def test_focus_follows_the_subject(left: int, top: int) -> None:
    found = focus.analyse(_subject(left, top))
    assert abs(found.x - (left + 140) / 1200) < 0.08 and abs(found.y - (top + 140) / 1200) < 0.08


def test_flat_image_keeps_the_centre_and_coverage_is_a_share() -> None:
    out = io.BytesIO()
    Image.new("RGB", (400, 400), "#123456").save(out, "JPEG")
    assert focus.analyse(out.getvalue()).x == 0.5
    assert focus.covered((0.5, 0.0, 1.0, 1.0), (0.0, 0.0, 0.75, 1.0)) == pytest.approx(0.5)


def test_automatic_crop_keeps_the_subject_and_a_wrong_manual_one_is_reported() -> None:
    slide = R.Slide(
        "Un titular claro", "Un apoyo breve.", "Escríbanos", "", "evaluacion", "post-dividida"
    )
    photo = _subject(860, 460)
    with H.studio(BRAND, 0.5) as studio:
        studio.png("direccion", (1080, 1080), slide, None, photo)
        automatic = {f["code"] for f in quality.probe(studio.page, studio.subjects)}
        studio.png("direccion", (1080, 1080), slide, None, photo, focal=(0.0, 0.5))
        manual = {f["code"] for f in quality.probe(studio.page, studio.subjects)}
    assert "recorte_pierde_sujeto" not in automatic and "recorte_pierde_sujeto" in manual


def test_chosen_design_survives_storage() -> None:
    stored = D.encode_design("post-dividida", True, (70, 40))
    assert len(stored) <= 80 and D.decode_design(stored) == ("post-dividida", True, (70, 40))
    assert D.decode_design("") == ("", False, None)


@pytest.mark.parametrize("size", [(1080, 1350), (1080, 1920)])
def test_every_post_layout_works_as_a_vertical_ad(size: tuple[int, int]) -> None:
    cta = "Conozca más en https://www.example.invalid/"
    problems = []
    with H.studio(BRAND, 0.5) as studio:
        for key, layout in D.CATALOGUE.items():
            if layout.kind != "post":
                continue
            slide = R.Slide(
                "Una idea principal por pieza",
                "Un apoyo breve y claro.",
                cta,
                "",
                "evaluacion",
                key,
            )
            studio.png("direccion", size, slide, None, _subject(460, 460))
            found = [f for f in quality.probe(studio.page, studio.subjects)
                     if f["code"] in ("texto_fuera_del_lienzo", "texto_desbordado", "bloques_superpuestos", "url_incompleta_o_partida")]  # fmt: skip
            if found:
                problems.append((key, found))
    assert problems == []


def _reel_slides() -> list[R.Slide]:
    cta = "Conozca más en https://www.example.invalid/"
    keys = D.plan([{"id": "c", "channel": "instagram", "purpose": "educar",
                    "slides": [{"role": r} for r in ROLES]}])["c"]  # fmt: skip
    plain = [R.Slide(f"Idea {i} de ejemplo", "Un apoyo breve.", cta if r == "cta" else "", r)
             for i, r in enumerate(ROLES, 1)]  # fmt: skip
    return R.directed(plain, keys, "flujo_conectado")


def test_art_directed_text_layer_is_transparent_for_motion() -> None:
    with H.studio(BRAND, 0.5) as studio:
        for i, slide in enumerate(_reel_slides(), 1):
            png = studio.png("direccion", (1080, 1920), slide, (i, 5), None, "fg")
            with Image.open(io.BytesIO(png)) as img:
                assert img.convert("RGBA").getchannel("A").getpixel((3, 3)) == 0, slide.layout


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")
def test_art_directed_reel_is_a_real_mp4_within_limits() -> None:
    slides = _reel_slides()
    layers: dict[str, list[bytes]] = {}
    for layer, scale in (("bg", 4 / 3), ("fg", 2 / 3)):
        with H.studio(BRAND, scale) as studio:
            layers[layer] = [
                studio.png(
                    "direccion",
                    (1080, 1920),
                    s,
                    (i, 5),
                    _subject(460, 600) if i == 1 else None,
                    layer,
                )
                for i, s in enumerate(slides, 1)
            ]
    video, duration_ms = motion.render_motion_reel(
        list(zip(layers["bg"], layers["fg"], strict=True)), [subtitle_for(s) for s in slides]
    )
    assert video[4:8] == b"ftyp" and 15_000 <= duration_ms <= 30_500


def test_copy_review_flags_generic_buttons_and_dense_images() -> None:
    piece = {"schema_version": "content.v1", "id": "a", "channel": "instagram", "format": "post",
             "variant": 1, "headline": "Un titular", "body": "palabra " * 60, "cta": "¡Más información!"}  # fmt: skip
    bundle = ContentBundle.model_validate(
        {"schema_version": "content_bundle.v1", "pieces": [piece]}
    )
    assert {n.code for n in editorial.review(bundle)} >= {"cta_generico", "texto_denso_en_imagen"}


@pytest.mark.integration
def test_image_batch_is_limited_and_stops_at_the_first_failure(
    call: Caller, world: Cast, client: Any
) -> None:
    cid, ref = _approved_campaign(call, world.t1)

    def api(who: str, path: str, body: Any) -> Any:
        return call("POST", f"/v1/creative{path}", who, world.t1, json=body)

    kit = api("approver1", "/brand-kits", KIT).json()
    api("approver2", f"/brand-kits/{kit['id']}/approve", None)
    picture = base64.b64encode(_subject(200, 200)).decode()
    answers: list[tuple[int, Any]] = [
        (200, {"success": True, "result": {"image": picture}}),
        (429, {"success": False, "errors": [{"code": 3036}]}),
    ]
    sent: list[str] = []

    def transport(
        method: str, url: str, headers: dict[str, str], data: bytes | None
    ) -> tuple[int, bytes]:
        sent.append(url)
        status, payload = answers.pop(0)
        return status, json.dumps(payload).encode()

    state = client.app.state
    state.settings = state.settings.model_copy(
        update={"cloudflare_account_id": SecretStr("0" * 32), "cloudflare_api_token": SecretStr("fake"),
                "cloudflare_free_plan_confirmed": True}
    )  # fmt: skip
    state.image_transport = transport
    items = [{"piece_ref": ref, "variant": "a"}, {"piece_ref": ref, "variant": "b"}]
    batch = {"campaign_id": cid, "items": items, "rights_confirmed": True}
    assert (
        detail(api("editor1", "/images/batch", {**batch, "items": [items[0], items[0]]}))
        == "batch_items_repeated"
    )
    assert api("viewer1", "/images/batch", batch).status_code == 403
    assert api("editor1", "/images/batch", {**batch, "items": items[:1]}).status_code == 422
    made = api("editor1", "/images/batch", batch).json()
    assert [r["status"] for r in made["results"]] == ["borrador", "error"]
    assert made["results"][1]["error"] == "daily_quota_exhausted" and made["requested"] == 2
    assert len(sent) == 2  # one request per image, nothing retried
