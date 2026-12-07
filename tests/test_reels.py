"""Block 2.2: vertical MP4 reels from an approved carousel (real FFmpeg, PostgreSQL, no network)."""
# ruff: noqa: F811

import io
import os
import secrets
import shutil
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi import HTTPException
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.pool import NullPool

from marketpilot.api import reels as reels_api
from marketpilot.creative import jobs, motion, reel
from marketpilot.creative import render as R
from marketpilot.db.bootstrap import bootstrap_roles
from marketpilot.db.rls_audit import audit_all
from marketpilot.publishing import worker as pub_worker
from marketpilot.publishing.dispatch import SocialPublisher
from marketpilot.publishing.simulator import Simulator

from .pg import PgUrls
from .test_auth_api import Caller, Cast, admin, call, cast, client, detail, fetcher, idp  # noqa: F401
from .test_campaigns import configure_llm, world  # noqa: F401
from .test_creative import BODY, BRAND, KIT, _approved_campaign
from .test_kb_api import approve, approved, create, product, submit_ready, team, vurl  # noqa: F401

needs_ffmpeg = pytest.mark.skipif(
    shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None, reason="requiere FFmpeg"
)


def test_scene_durations_always_produce_15_to_30_seconds() -> None:
    for words in ([1] * 5, [8, 12, 6, 5, 4], [60, 60, 60, 60, 40]):
        seconds = reel.durations([" ".join(["palabra"] * n) for n in words])
        total = sum(seconds) - reel.FADE * 4
        assert reel.MIN_SECONDS <= total <= reel.MAX_SECONDS
        assert min(seconds) > 2 * reel.FADE
    with pytest.raises(R.RenderError, match="invalid_scene_count"):
        reel.durations(["una"])


def test_command_limits_threads_and_never_adds_audio() -> None:
    cmd = reel.command("ffmpeg", [Path("a"), Path("b")], [8.0, 8.0], Path("o.mp4"))
    assert cmd[len(cmd) - 1 - cmd[::-1].index("-threads") + 1] == "2"  # encoder
    assert "-an" in cmd and "xfade" in cmd[cmd.index("-filter_complex") + 1]
    assert cmd[cmd.index("-filter_complex_threads") + 1] == "1"


def test_subtitles_use_only_approved_text_and_never_truncate() -> None:
    slides = R.slides_for("carrusel", "Titular", BODY, "Ver")
    assert " ".join(reel.subtitle_for(s) for s in slides) == f"Titular {BODY} Ver"
    png = R.render(BRAND, slides[0], "carrusel", "banda", (1, 5))
    with pytest.raises(R.RenderError, match="subtitle_does_not_fit"):
        reel.frame(BRAND, png, "palabra " * 200)


def test_one_render_at_a_time_and_memory_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(reel, "_tool", lambda name: name)
    scenes = [(b"", "uno dos tres")] * 2
    with reel._RENDER_LOCK, pytest.raises(R.RenderError, match="renderer_busy"):
        reel.render_reel(BRAND, scenes)
    monkeypatch.setattr(reel, "available_memory_mb", lambda: 50)
    with pytest.raises(R.RenderError, match="insufficient_memory"):
        reel.render_reel(BRAND, scenes)
    assert reel._RENDER_LOCK.acquire(blocking=False)  # released after the failure
    reel._RENDER_LOCK.release()


@needs_ffmpeg
def test_validation_rejects_a_file_that_is_not_a_valid_reel(tmp_path: Path) -> None:
    fake = tmp_path / "x.mp4"
    fake.write_bytes(b"\x00\x00\x00\x18ftypisom" + b"0" * 2000)
    with pytest.raises(R.RenderError, match="invalid_video"):
        reel.validate(fake)


@needs_ffmpeg
@pytest.mark.integration
def test_reel_flow_approval_download_and_isolation(
    call: Caller, world: Cast, admin: Engine, pg: PgUrls, client: Any
) -> None:
    cid, ref = _approved_campaign(call, world.t1)
    engine: Engine = client.app.state.engine
    password = secrets.token_hex(24)
    bootstrap_roles(*pg.bootstrap_args(), databases=[pg.database], scheduler_password=password)
    scheduler = create_engine(
        make_url(pg.app).set(username="mp_scheduler", password=password), poolclass=NullPool
    )

    def job(jid: Any, who: str = "viewer1", tenant: Any = world.t1) -> Any:
        return call("GET", f"/v1/creative/reel-jobs/{jid}", who, tenant)

    def render(body: Any) -> Any:
        queued = post("editor1", "/reels", body)
        if queued.status_code == 200:
            return queued.json()
        assert queued.status_code == 202 and queued.json()["status"] == "en_cola", queued.text
        assert jobs.run_once(scheduler, engine, reels_api.produce, memory=lambda: True) == 1
        done = job(queued.json()["job_id"]).json()
        assert done["status"] == "completado" and done["progress"] == 100, done
        return {"reel_id": done["reel_id"], "replayed": False}

    def post(who: str, path: str, body: Any = None, tenant: Any = world.t1) -> Any:
        return call("POST", f"/v1/creative{path}", who, tenant, json=body)

    kit = post("editor1", "/brand-kits", KIT).json()
    assert post("approver1", f"/brand-kits/{kit['id']}/approve").status_code == 200
    base = {"campaign_id": cid, "piece_ref": ref}
    square = post("editor1", "/renders", {**base, "format": "post_cuadrado"}).json()["render_id"]
    assert (
        detail(post("editor1", "/reels", {"source_render_id": square})) == "source_must_be_carousel"
    )
    made = post("editor1", "/renders", {**base, "format": "carrusel"})
    assert made.status_code == 201, made.text
    source = {"source_render_id": made.json()["render_id"]}
    assert detail(post("editor1", "/reels", source)) == "source_not_approved"
    assert post("approver1", f"/renders/{source['source_render_id']}/approve").status_code == 200
    assert post("viewer1", "/reels", source).status_code == 403

    rid = render(source)["reel_id"]
    assert post("editor1", "/reels", source).json() == {"reel_id": rid, "replayed": True}
    listed = call("GET", f"/v1/creative/campaigns/{cid}/reels", "viewer1", world.t1).json()
    assert 15000 <= listed[0]["duration_ms"] <= 30000
    assert [(x["width"], x["height"], x["status"], len(x["storyboard"])) for x in listed] == [
        (720, 1280, "borrador", 5)
    ]
    assert post("editor1", f"/reels/{rid}/approve").status_code == 403
    assert post("approver1", f"/reels/{rid}/approve").status_code == 200
    # A newer motion engine gives a new DRAFT from the same approved carousel; the old one stays.
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(motion, "ENGINE_VERSION", motion.ENGINE_VERSION + 1)
        newer = render(source)
        assert newer["reel_id"] != rid
        assert post("editor1", "/reels", source).json()["replayed"] is True
        both = call("GET", f"/v1/creative/campaigns/{cid}/reels", "viewer1", world.t1).json()
    assert sorted((x["status"], x["current_engine"]) for x in both) == [
        ("aprobado", False), ("borrador", True)]  # fmt: skip

    draft = next(x["id"] for x in both if x["status"] == "borrador")
    reason = {"reason": "Subtítulo ilegible"}
    assert post("viewer1", f"/reels/{draft}/discard", reason).status_code == 403
    assert post("other2", f"/reels/{draft}/discard", reason, tenant=world.t2).status_code == 404
    assert post("editor1", f"/reels/{draft}/discard", reason).status_code == 200
    assert post("editor1", f"/reels/{draft}/discard", reason).status_code == 200  # idempotent
    assert detail(post("approver1", f"/reels/{draft}/approve")) == "reel_discarded"
    again = call("GET", f"/v1/creative/campaigns/{cid}/reels", "viewer1", world.t1).json()
    assert {x["id"]: x["discarded_reason"] for x in again}[draft] == "Subtítulo ilegible"

    # The approved reel goes to the calendar and, in SIMULADOR mode, through the official adapters.
    created = call(
        "POST", "/v1/social/connections/simulated", "admin1", world.t1, json={"provider": "meta"}
    )
    assert created.status_code == 201, created.text
    accounts = call("GET", "/v1/social/connections", "viewer1", world.t1).json()["connections"]
    kind = {a["kind"]: a["id"] for a in accounts}
    when = datetime.now(UTC).isoformat()

    def schedule(channel: str, reel: str, conn: str | None) -> Any:
        body = {"render_id": source["source_render_id"], "channel": channel, "scheduled_at": when,
                "mode": "SIMULADOR", "connection_id": conn, "reel_id": reel}  # fmt: skip
        return call("POST", "/v1/publications", "editor1", world.t1, json=body)

    assert (
        detail(schedule("instagram", draft, kind["instagram"])) == "reel_not_approved"
    )  # discarded draft
    assert detail(schedule("linkedin", rid, kind["instagram"])) == "reel_channel_not_supported"
    ig = schedule("instagram", rid, kind["instagram"]).json()["id"]
    fb = schedule("facebook", rid, kind["facebook_page"]).json()["id"]
    sim = Simulator(container_polls=0)
    assert (
        pub_worker.run_once(
            scheduler, engine, pub_worker.DemoPublisher(), SocialPublisher(simulator=sim)
        )
        == 2
    )
    items = {
        i["id"]: i for i in call("GET", "/v1/publications", "viewer1", world.t1).json()["items"]
    }
    assert {items[ig]["status"], items[fb]["status"]} == {"publicada"}, items
    assert items[ig]["reel_id"] == rid and sorted(x["kind"] for x in sim.posts) == ["REELS", "reel"]

    url = f"/v1/creative/reels/{rid}/download"
    video = call("GET", url, "viewer1", world.t1)
    assert video.headers["content-type"] == "video/mp4" and video.content[4:8] == b"ftyp"
    assert "attachment" in video.headers["content-disposition"]
    if os.environ.get("CREATIVE_OUT"):
        Path(os.environ["CREATIVE_OUT"], "reel-aprobado.mp4").write_bytes(video.content)

    assert call("GET", url, "other2", world.t2).status_code == 404
    assert call("GET", f"/v1/creative/campaigns/{cid}/reels", "other2", world.t2).json() == []
    assert post("other2", "/reels", source, tenant=world.t2).status_code == 404
    assert post("other2", f"/reels/{rid}/approve", tenant=world.t2).status_code == 404

    # Queue behaviour with a stand-in renderer: low memory, transient retry, permanent failure,
    # recovery of an interrupted job, cancellation, idempotent enqueue and isolation.
    def fake(error: HTTPException) -> Any:
        def produce(*_: Any) -> uuid.UUID:
            raise error

        return produce

    voiced = {**source, "voice": {"voice_id": "kokoro-em_alex"}}
    first = post("editor1", "/reels", voiced).json()
    assert post("editor1", "/reels", voiced).json() == {**first, "replayed": True}
    jid = first["job_id"]
    assert jobs.run_once(scheduler, engine, fake(HTTPException(500)), memory=lambda: False) == 0
    assert job(jid).json()["status"] == "en_cola"
    jobs.run_once(
        scheduler, engine, fake(HTTPException(503, "insufficient_memory")), memory=lambda: True
    )
    retry = job(jid).json()
    assert (retry["status"], retry["attempts"]) == ("en_cola", 1) and "reintentará" in retry[
        "stage"
    ]
    assert (
        jobs.run_once(scheduler, engine, fake(HTTPException(500)), memory=lambda: True) == 0
    )  # not due yet
    with admin.begin() as conn:
        conn.execute(text("UPDATE reel_jobs SET next_attempt_at = now() WHERE id = :i"), {"i": jid})
    jobs.run_once(
        scheduler, engine, fake(HTTPException(409, "content_changed")), memory=lambda: True
    )
    assert (job(jid).json()["status"], job(jid).json()["error_code"]) == (
        "fallido",
        "content_changed",
    )

    other = post("editor1", "/reels", {**source, "voice": {"voice_id": "kokoro-ef_dora"}}).json()[
        "job_id"
    ]
    with admin.begin() as conn:
        conn.execute(text("UPDATE reel_jobs SET status = 'procesando', attempts = 1, started_at = now() - interval '1 hour', "
                          "heartbeat_at = now() - interval '1 hour' WHERE id = :i"), {"i": other})  # fmt: skip
    assert jobs.run_once(scheduler, engine, fake(HTTPException(500)), memory=lambda: False) == 1
    assert job(other).json()["status"] == "en_cola"  # recovered after the interruption
    assert job(other, "other2", world.t2).status_code == 404
    assert post("viewer1", f"/reel-jobs/{other}/cancel").status_code == 403
    assert post("editor1", f"/reel-jobs/{other}/cancel").json()["status"] == "cancelado"
    assert detail(post("editor1", f"/reel-jobs/{other}/cancel")) == "job_not_cancellable"
    listed_jobs = call("GET", f"/v1/creative/campaigns/{cid}/reel-jobs", "viewer1", world.t1).json()
    assert {j["status"] for j in listed_jobs} >= {"completado", "fallido", "cancelado"}
    with pytest.raises(Exception, match="permission denied"), scheduler.begin() as conn:
        conn.execute(text("UPDATE reel_jobs SET status = 'cancelado'"))
    assert [j for j in jobs.pending(scheduler) if j[1] == uuid.UUID(str(jid))] == []
    scheduler.dispose()

    with admin.connect() as conn:
        assert audit_all(conn) == []
    assert io.BytesIO(video.content).getbuffer().nbytes < reel.MAX_BYTES
