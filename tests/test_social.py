"""Meta and LinkedIn adapters against the contract simulator (no network, no accounts)."""

import base64
import secrets
import uuid

import pytest

from marketpilot.publishing import linkedin, meta, social
from marketpilot.publishing.simulator import SIM_IG, SIM_PAGE, SIM_TOKEN, Simulator

PNG = social.Media("image", b"\x89PNG fake", "image/png", "https://cdn.example/a.png")
MP4 = social.Media(
    "video", b"\x00\x00\x00\x18ftypmp42 fake", "video/mp4", "https://cdn.example/a.mp4"
)


def _meta(sim: Simulator) -> meta.MetaClient:
    return meta.MetaClient(sim, sleep=lambda _: None)


def test_meta_oauth_lists_only_pages_where_the_person_can_publish() -> None:
    sim = Simulator()
    client = _meta(sim)
    url = client.authorize_url("123", "https://app.example/oauth/meta/callback", "st4te")
    assert (
        url.startswith("https://www.facebook.com/v23.0/dialog/oauth?")
        and "instagram_content_publish" in url
    )
    token = client.exchange_code("123", "secret", "https://app.example/cb", "code")
    accounts = client.accounts(token)
    assert [(a.kind, a.external_id) for a in accounts] == [
        ("facebook_page", SIM_PAGE),
        ("instagram", SIM_IG),
    ]


def test_facebook_photo_album_and_reel_follow_the_documented_flows() -> None:
    sim = Simulator()
    client = _meta(sim)
    one = client.publish_facebook(SIM_PAGE, SIM_TOKEN, social.Post("Hola", (PNG,)))
    assert one.startswith(SIM_PAGE + "_")
    client.publish_facebook(SIM_PAGE, SIM_TOKEN, social.Post("Álbum", (PNG, PNG, PNG)))
    client.publish_facebook(SIM_PAGE, SIM_TOKEN, social.Post("Reel", (MP4,)))
    assert [(p["kind"], p.get("media")) for p in sim.posts] == [
        ("photo", None),
        ("album", 3),
        ("reel", None),
    ]
    with pytest.raises(social.SocialError, match="meta_token_expired"):
        client.publish_facebook(SIM_PAGE, "otro", social.Post("x", (PNG,)))


def test_instagram_waits_for_containers_and_needs_public_urls() -> None:
    sim = Simulator(container_polls=2)
    client = _meta(sim)
    client.publish_instagram(SIM_IG, SIM_TOKEN, social.Post("Carrusel", (PNG, PNG)))
    client.publish_instagram(SIM_IG, SIM_TOKEN, social.Post("Reel", (MP4,)))
    assert [p["kind"] for p in sim.posts] == ["CAROUSEL", "REELS"]
    local = social.Media("image", b"x", "image/png")
    with pytest.raises(social.SocialError, match="public_media_url_required"):
        client.publish_instagram(SIM_IG, SIM_TOKEN, social.Post("x", (local,)))
    slow = Simulator(container_polls=99)
    with pytest.raises(social.SocialError, match="meta_container_timeout") as exc:
        _meta(slow).publish_instagram(SIM_IG, SIM_TOKEN, social.Post("x", (PNG,)))
    assert exc.value.transient and slow.posts == []


def test_errors_are_classified_without_storing_raw_responses() -> None:
    sim = Simulator(fail_next=[(400, {"error": {"code": 4, "message": "rate"}})])
    with pytest.raises(social.SocialError) as exc:
        _meta(sim).publish_facebook(SIM_PAGE, SIM_TOKEN, social.Post("x", (PNG,)))
    assert (exc.value.code, exc.value.transient) == ("meta_rate_limited", True)
    sim = Simulator(fail_next=[(403, {"serviceErrorCode": 100, "message": "no"})])
    with pytest.raises(social.SocialError, match="linkedin_permission_missing"):
        linkedin.LinkedInClient(sim).publish(SIM_TOKEN, "urn:li:person:x", social.Post("x", ()))


def test_linkedin_member_and_organization_posts_with_images() -> None:
    sim = Simulator()
    client = linkedin.LinkedInClient(sim)
    assert "w_organization_social" in client.authorize_url(
        "id", "https://app.example/cb", "s", organization=True
    )
    token, expires = client.exchange_code("id", "secret", "https://app.example/cb", "code")
    authors = client.authors(token, organization=True)
    assert [a.kind for a in authors] == ["linkedin_member", "linkedin_organization"]
    urn = client.publish(
        token, authors[1].urn, social.Post("Texto (con) #IA y @menciones", (PNG, PNG))
    )
    assert urn.startswith("urn:li:share:") and expires > 0
    assert (
        sim.posts[0]["media"] == 2
        and "{hashtag|\\#|IA}" in sim.posts[0]["text"]
        and "\\(con\\)" in sim.posts[0]["text"]
    )
    with pytest.raises(social.SocialError, match="linkedin_video_not_supported"):
        client.publish(token, authors[0].urn, social.Post("x", (MP4,)))
    old = linkedin.LinkedInClient(sim, version="202001")
    with pytest.raises(social.SocialError, match="linkedin_error_426"):
        old.publish(token, authors[0].urn, social.Post("x", ()))


def test_caption_is_the_approved_text_and_respects_limits() -> None:
    piece = {"body": "Cuerpo aprobado.", "cta": "Escríbenos.", "hashtags": ["#IA", "#Pymes"]}
    assert social.caption(piece, "instagram") == "Cuerpo aprobado.\n\nEscríbenos.\n\n#IA #Pymes"
    with pytest.raises(social.SocialError, match="caption_too_long"):
        social.caption({"body": "x" * 2300, "cta": "y"}, "instagram")


def test_tokens_are_sealed_and_bound_to_tenant_and_connection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    key = secrets.token_bytes(32)
    monkeypatch.setenv(social.KEY_ENV, base64.b64encode(key).decode())
    assert social.token_key() == key
    t, c = uuid.uuid4(), uuid.uuid4()
    blob = social.seal("token-real", t, c, key)
    assert b"token-real" not in blob and social.unseal(blob, t, c, key) == "token-real"
    with pytest.raises(social.SocialError, match="token_unreadable"):
        social.unseal(blob, uuid.uuid4(), c, key)
    monkeypatch.setenv(social.KEY_ENV, "corta")
    assert social.token_key() is None


def test_real_transport_refuses_anything_but_official_https_hosts() -> None:
    for url in (
        "http://graph.facebook.com/x",
        "https://evil.example/x",
        "https://graph.facebook.com:8443/x",
    ):
        with pytest.raises(social.SocialError, match="host_not_allowed"):
            social.https_transport("GET", url)


# ------------------------------------------------------------------ integration (PostgreSQL)
# ruff: noqa: E402, F811
from datetime import UTC, datetime
from typing import Any
from urllib.parse import parse_qs, urlsplit

from pydantic import SecretStr
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.pool import NullPool

from marketpilot.db.bootstrap import bootstrap_roles
from marketpilot.db.rls_audit import audit_all
from marketpilot.db.tenancy import Actor, tenant_transaction
from marketpilot.publishing import worker
from marketpilot.publishing.dispatch import SocialPublisher

from .pg import PgUrls
from .test_auth_api import Caller, Cast, admin, call, cast, client, detail, fetcher, idp  # noqa: F401
from .test_campaigns import world  # noqa: F401
from .test_creative import KIT, _approved_campaign
from .test_kb_api import team  # noqa: F401


class Broken:
    def __call__(self, *_: Any, **__: Any) -> social.Reply:
        raise RuntimeError("connection reset after sending")


@pytest.mark.integration
def test_social_publishing_simulator_oauth_confirmation_and_safety(
    call: Caller,
    world: Cast,
    admin: Engine,
    pg: PgUrls,
    client: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tenant = world.t1
    cid, ref = _approved_campaign(call, tenant)

    def api(method: str, path: str, who: str, body: Any = None, t: uuid.UUID = tenant) -> Any:
        return call(method, path, who, t, json=body)

    kit = api("POST", "/v1/creative/brand-kits", "approver1", KIT).json()
    assert (
        api("POST", f"/v1/creative/brand-kits/{kit['id']}/approve", "approver2").status_code == 200
    )
    renders = []
    for fmt in ("post_cuadrado", "post_vertical"):
        rid = api(
            "POST",
            "/v1/creative/renders",
            "editor1",
            {"campaign_id": cid, "piece_ref": ref, "format": fmt},
        ).json()["render_id"]
        assert api("POST", f"/v1/creative/renders/{rid}/approve", "approver1").status_code == 200
        renders.append(rid)

    # Simulated connections run the same adapter code against the contract simulator.
    assert (
        api("POST", "/v1/social/connections/simulated", "editor1", {"provider": "meta"}).status_code
        == 403
    )
    assert (
        api("POST", "/v1/social/connections/simulated", "admin1", {"provider": "meta"}).json()[
            "created"
        ]
        == 2
    )
    assert (
        api("POST", "/v1/social/connections/simulated", "admin1", {"provider": "linkedin"}).json()[
            "created"
        ]
        == 2
    )
    assert (
        api("POST", "/v1/social/connections/simulated", "admin1", {"provider": "meta"}).json()[
            "created"
        ]
        == 0
    )
    listed = api("GET", "/v1/social/connections", "viewer1").json()
    by_kind = {c["kind"]: c["id"] for c in listed["connections"]}
    assert set(by_kind) == {
        "facebook_page",
        "instagram",
        "linkedin_member",
        "linkedin_organization",
    }
    assert listed["oauth_missing"]["meta"] and not listed["real_publishing_enabled"]
    assert all("token_ciphertext" not in c for c in listed["connections"])
    assert detail(api("GET", "/v1/social/oauth/meta/start", "admin1")) == "oauth_not_configured"

    when = datetime.now(UTC).isoformat()

    def schedule(
        render: str,
        channel: str,
        mode: str = "SIMULADOR",
        conn: str | None = None,
        who: str = "editor1",
    ) -> Any:
        body = {
            "render_id": render,
            "channel": channel,
            "scheduled_at": when,
            "mode": mode,
            "connection_id": conn,
        }
        return api("POST", "/v1/publications", who, body)

    assert detail(schedule(renders[0], "instagram", conn=None)) == "connection_required"
    assert (
        detail(schedule(renders[0], "instagram", conn=by_kind["facebook_page"]))
        == "connection_mismatch"
    )
    assert (
        detail(schedule(renders[0], "instagram", "REAL", by_kind["instagram"]))
        == "real_publishing_disabled"
    )
    ig = schedule(renders[0], "instagram", conn=by_kind["instagram"]).json()["id"]
    fb = schedule(renders[0], "facebook", conn=by_kind["facebook_page"]).json()["id"]
    li = schedule(renders[0], "linkedin", conn=by_kind["linkedin_organization"]).json()["id"]

    engine: Engine = client.app.state.engine
    password = secrets.token_hex(24)
    bootstrap_roles(*pg.bootstrap_args(), databases=[pg.database], scheduler_password=password)
    scheduler = create_engine(
        make_url(pg.app).set(username="mp_scheduler", password=password), poolclass=NullPool
    )
    sim = Simulator(container_polls=1)
    sender = SocialPublisher(simulator=sim)
    assert worker.run_once(scheduler, engine, worker.DemoPublisher(), sender) == 3
    items = {i["id"]: i for i in api("GET", "/v1/publications", "viewer1").json()["items"]}
    assert all(
        items[p]["status"] == "publicada" and items[p]["external_ref"].startswith("SIM-")
        for p in (ig, fb, li)
    ), {p: (items[p]["status"], items[p]["last_error"]) for p in (ig, fb, li)}
    assert sorted(p["network"] for p in sim.posts) == ["facebook", "instagram", "linkedin"]
    approved_text = sim.posts[0]["text"]
    assert approved_text and all(p["text"] for p in sim.posts)

    # Transient error: back to the queue. Unknown outcome: «revisar», never retried by itself.
    flaky = schedule(renders[1], "instagram", conn=by_kind["instagram"]).json()["id"]
    sim.fail_next.append((400, {"error": {"code": 4, "message": "rate"}}))
    worker.run_once(scheduler, engine, worker.DemoPublisher(), sender)
    row = {i["id"]: i for i in api("GET", "/v1/publications", "viewer1").json()["items"]}[flaky]
    assert (row["status"], row["last_error"], row["attempts"]) == (
        "programada",
        "meta_rate_limited",
        1,
    )
    lost = schedule(renders[1], "facebook", conn=by_kind["facebook_page"]).json()["id"]
    assert (
        worker.run_once(
            scheduler, engine, worker.DemoPublisher(), SocialPublisher(simulator=Broken())
        )
        >= 1
    )
    row = {i["id"]: i for i in api("GET", "/v1/publications", "viewer1").json()["items"]}[lost]
    assert (row["status"], row["last_error"]) == ("revisar", "unknown_outcome")
    stuck = schedule(renders[1], "linkedin", conn=by_kind["linkedin_member"]).json()["id"]
    with tenant_transaction(engine, tenant, Actor.system()) as conn:
        conn.execute(
            text(
                "UPDATE publications SET status = 'enviando', next_attempt_at = now() - interval '1 hour' WHERE id = :i"
            ),
            {"i": stuck},
        )
    worker.run_once(scheduler, engine, worker.DemoPublisher(), sender)
    row = {i["id"]: i for i in api("GET", "/v1/publications", "viewer1").json()["items"]}[stuck]
    assert (row["status"], row["last_error"]) == ("revisar", "interrupted_while_sending")
    assert (
        detail(api("POST", f"/v1/publications/{stuck}/cancel", "editor1"))
        == "publication_not_pending"
    )

    # Official OAuth flow (the simulator plays Meta), sealed tokens, single-use state.
    key = secrets.token_bytes(32)
    monkeypatch.setenv(social.KEY_ENV, base64.b64encode(key).decode())
    settings = client.app.state.settings
    client.app.state.settings = settings.model_copy(update={
        "meta_app_id": "123", "meta_app_secret": SecretStr("s"),
        "oauth_redirect_base": "https://app.example/api", "social_real_publishing": True})  # fmt: skip
    real_sim = Simulator(container_polls=0)
    client.app.state.social_real_transport = real_sim
    try:
        start = api("GET", "/v1/social/oauth/meta/start", "admin1").json()["authorize_url"]
        state = parse_qs(urlsplit(start).query)["state"][0]
        assert "redirect_uri=https%3A%2F%2Fapp.example%2Fapi%2Foauth%2Fmeta%2Fcallback" in start
        back = client.get(
            "/oauth/meta/callback", params={"code": "abc", "state": state}, follow_redirects=False
        )
        assert back.status_code == 303 and "conectado" in back.headers["location"]
        replay = client.get(
            "/oauth/meta/callback", params={"code": "abc", "state": state}, follow_redirects=False
        )
        assert replay.status_code == 400
        with admin.connect() as conn:
            sealed = conn.execute(
                text("SELECT token_ciphertext FROM social_connections WHERE mode = 'real' LIMIT 1")
            ).scalar_one()
        assert b"SIMULADO" not in bytes(sealed)
        conns = api("GET", "/v1/social/connections", "viewer1").json()["connections"]
        real = {c["kind"]: c["id"] for c in conns if c["mode"] == "real"}

        # REAL needs a second person's confirmation before the worker will even look at it.
        assert api("POST", f"/v1/publications/{flaky}/cancel", "editor1").status_code == 200
        pid = schedule(renders[1], "instagram", "REAL", real["instagram"]).json()["id"]
        assert (tenant, uuid.UUID(pid)) not in worker.due_jobs(scheduler)
        assert detail(api("POST", f"/v1/publications/{pid}/confirm", "editor1")) in (
            "forbidden",
            "insufficient_role",
        )
        assert (
            detail(api("POST", f"/v1/publications/{fb}/confirm", "approver1"))
            == "confirmation_only_for_real"
        )
        mine = schedule(renders[0], "linkedin", "REAL", real["facebook_page"], who="approver1")
        assert detail(mine) == "connection_mismatch"
        assert (
            api("POST", f"/v1/publications/{pid}/confirm", "approver1").json()["confirmed"] is True
        )
        live = SocialPublisher(
            real=real_sim, real_enabled=True, public_media_base="https://cdn.example/media"
        )
        assert worker.run_once(scheduler, engine, worker.DemoPublisher(), live) == 1
        row = {i["id"]: i for i in api("GET", "/v1/publications", "viewer1").json()["items"]}[pid]
        assert row["status"] == "publicada" and not row["external_ref"].startswith("SIM-")
        assert [p["network"] for p in real_sim.posts] == ["instagram"]
    finally:
        client.app.state.settings = settings
        client.app.state.social_real_transport = None

    # Revoked connections can no longer be used.
    assert (
        api(
            "POST", f"/v1/social/connections/{by_kind['linkedin_member']}/revoke", "editor1"
        ).status_code
        == 403
    )
    assert (
        api(
            "POST", f"/v1/social/connections/{by_kind['linkedin_member']}/revoke", "admin1"
        ).status_code
        == 200
    )
    with admin.connect() as conn:
        assert (
            conn.execute(
                text(
                    "SELECT count(*) FROM social_connections WHERE status = 'revocada' AND token_ciphertext IS NOT NULL"
                )
            ).scalar_one()
            == 0
        )
    assert api("GET", "/v1/social/connections", "other2", t=world.t2).json()["connections"] == []
    scheduler.dispose()
    with admin.connect() as conn:
        assert audit_all(conn) == []
