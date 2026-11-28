"""Editorial calendar and DEMO publication queue (real PostgreSQL, RLS and triggers)."""
# ruff: noqa: F811

import secrets
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.pool import NullPool

from marketpilot.db.bootstrap import bootstrap_roles
from marketpilot.db.rls_audit import audit_all
from marketpilot.db.tenancy import Actor, tenant_transaction
from marketpilot.publishing import worker

from .pg import PgUrls
from .test_auth_api import Caller, Cast, admin, call, cast, client, detail, fetcher, idp  # noqa: F401
from .test_campaigns import world  # noqa: F401
from .test_creative import KIT, _approved_campaign
from .test_kb_api import team  # noqa: F401


def _when(**delta: int) -> str:
    return (datetime.now(UTC) + timedelta(**delta)).isoformat()


class Flaky:
    def __init__(self) -> None:
        self.keys: list[str] = []

    def publish(self, *, idempotency_key: str, channel: str) -> str:
        self.keys.append(idempotency_key)
        raise worker.TransientPublishError("channel_unavailable")


@pytest.mark.integration
def test_schedule_publish_once_cancel_retry_pause_and_isolation(
    call: Caller, world: Cast, admin: Engine, pg: PgUrls, client: Any
) -> None:
    cid, ref = _approved_campaign(call, world.t1)
    tenant = world.t1

    def api(method: str, path: str, who: str, body: Any = None, t: uuid.UUID = tenant) -> Any:
        return call(method, f"/v1/publications{path}", who, t, json=body)

    def creative(who: str, path: str, body: Any = None) -> Any:
        return call("POST", f"/v1/creative{path}", who, tenant, json=body)

    kit = creative("approver1", "/brand-kits", KIT).json()
    assert creative("approver2", f"/brand-kits/{kit['id']}/approve").status_code == 200
    renders = []
    for fmt in ("post_cuadrado", "post_vertical"):
        body = {"campaign_id": cid, "piece_ref": ref, "format": fmt}
        renders.append(creative("editor1", "/renders", body).json()["render_id"])
    first = {"render_id": renders[0], "channel": "instagram", "scheduled_at": _when(seconds=0)}

    # Only approved pieces can be scheduled, by people with write access, in a valid time.
    assert detail(api("POST", "", "editor1", first)) == "render_not_approved"
    for rid in renders:
        assert creative("approver1", f"/renders/{rid}/approve").status_code == 200
    assert api("POST", "", "viewer1", first).status_code == 403
    assert detail(api("POST", "", "editor1", {**first, "scheduled_at": _when(days=-2)})) == (
        "invalid_schedule_time"
    )
    made = api("POST", "", "editor1", first)
    assert made.status_code == 201, made.text
    pid = made.json()["id"]
    again = api("POST", "", "editor1", first).json()
    assert again == {"id": pid, "replayed": True}

    # Another company sees nothing and can change nothing.
    assert api("GET", "", "other2", t=world.t2).json()["items"] == []
    assert api("POST", f"/{pid}/cancel", "other2", t=world.t2).status_code == 404
    assert api("POST", "", "other2", first, t=world.t2).status_code == 404

    engine: Engine = client.app.state.engine
    # A person (even an owner) cannot mark something as published.
    with (
        pytest.raises(Exception, match="publication_err"),
        tenant_transaction(engine, tenant, Actor(world.users["approver1"], "approver")) as conn,
    ):
        conn.execute(
            text(
                "UPDATE publications SET status = 'publicada', published_at = now(), external_ref = 'x'"
            )
        )

    # General pause stops the worker; only owner/admin can toggle it.
    assert api("PUT", "/pause", "editor1", {"paused": True}).status_code == 403
    assert api("PUT", "/pause", "admin1", {"paused": True}).status_code == 200
    assert worker.process_job(engine, tenant, uuid.UUID(pid), worker.DemoPublisher()) is None
    assert api("PUT", "/pause", "admin1", {"paused": False}).status_code == 200

    # The scheduler role discovers the pending job but can do nothing else.
    password = secrets.token_hex(24)
    bootstrap_roles(*pg.bootstrap_args(), databases=[pg.database], scheduler_password=password)
    url = make_url(pg.app).set(username="mp_scheduler", password=password)
    scheduler = create_engine(url, poolclass=NullPool)
    assert (tenant, uuid.UUID(pid)) in worker.due_jobs(scheduler)
    for forbidden in ("SELECT 1 FROM campaigns", "UPDATE publications SET attempts = 1"):
        with pytest.raises(Exception, match="permission denied"), scheduler.begin() as conn:
            conn.execute(text(forbidden))

    # Published exactly once, even if the worker runs again after a "restart".
    assert worker.run_once(scheduler, engine, worker.DemoPublisher()) >= 1
    assert worker.process_job(engine, tenant, uuid.UUID(pid), worker.DemoPublisher()) is None
    item = api("GET", "", "viewer1").json()["items"][0]
    assert item["status"] == "publicada" and item["external_ref"] == f"DEMO-instagram-{pid}"
    events = api("GET", f"/{pid}/events", "viewer1").json()
    assert [e["event"] for e in events] == ["programada", "publicada"]
    assert events[-1]["actor_user_id"] is None
    assert api("POST", "", "editor1", first).json() == {"id": pid, "replayed": True}
    assert detail(api("POST", f"/{pid}/cancel", "editor1")) == "publication_not_pending"

    # Future jobs wait; they can be rescheduled and cancelled, then scheduled again.
    later = {"render_id": renders[1], "channel": "facebook", "scheduled_at": _when(days=2)}
    future = api("POST", "", "editor1", later).json()["id"]
    assert worker.process_job(engine, tenant, uuid.UUID(future), worker.DemoPublisher()) is None
    moved = api("POST", f"/{future}/reschedule", "approver1", {"scheduled_at": _when(days=3)})
    assert moved.status_code == 200, moved.text
    assert api("POST", f"/{future}/cancel", "editor1").status_code == 200
    replacement = api("POST", "", "editor1", {**later, "scheduled_at": _when(seconds=0)}).json()
    assert replacement["replayed"] is False

    # Limited retries with the same idempotency key, then a final failure.
    job = uuid.UUID(replacement["id"])
    flaky = Flaky()
    states = []
    for _ in range(4):
        states.append(worker.process_job(engine, tenant, job, flaky))
        with tenant_transaction(
            engine, tenant, Actor(world.users["approver1"], "approver")
        ) as conn:
            conn.execute(
                text(
                    "UPDATE publications SET next_attempt_at = now() WHERE id = :i AND status = 'programada'"
                ),
                {"i": job},
            )
    assert states == ["programada", "programada", "fallida", None]
    assert flaky.keys == [str(job)] * 3
    failed = api("GET", f"/{job}/events", "viewer1").json()
    assert [e["event"] for e in failed] == ["programada", "reintento", "reintento", "fallida"]

    # If whoever scheduled it loses access, nothing is published.
    orphan = api(
        "POST", "", "editor1", {**later, "channel": "instagram", "scheduled_at": _when(seconds=0)}
    )
    with admin.begin() as conn:
        conn.execute(
            text("DELETE FROM memberships WHERE tenant_id = :t AND user_id = :u"),
            {"t": tenant, "u": world.users["editor1"]},
        )
    job = uuid.UUID(orphan.json()["id"])
    assert worker.process_job(engine, tenant, job, worker.DemoPublisher()) == "fallida"
    assert (
        api("GET", f"/{job}/events", "viewer1").json()[-1]["detail"] == "scheduler_without_access"
    )

    with admin.connect() as conn:
        assert audit_all(conn) == []
    with pytest.raises(Exception, match="publication_err"), admin.begin() as conn:
        conn.execute(text("DELETE FROM publications"))
    scheduler.dispose()
