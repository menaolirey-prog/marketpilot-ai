"""Temporary provider limits: the campaign keeps its state, a resumption is scheduled (no HTTP wait,
no immediate retry), and the background worker resumes it at the interrupted step without using the
person's retries. Simulated provider only: no real tokens."""
# ruff: noqa: F811

import secrets
from typing import Any

import pytest
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.pool import NullPool

from marketpilot.campaigns import resume
from marketpilot.db.bootstrap import bootstrap_roles
from marketpilot.db.rls_audit import audit_all
from marketpilot.llm.mock import MockProvider, MockStep

from .pg import PgUrls
from .test_auth_api import Caller, Cast, admin, call, cast, client, detail, fetcher, idp  # noqa: F401
from .test_campaigns import cmd, current, new_campaign, world  # noqa: F401
from .test_kb_api import team  # noqa: F401


class Switchable:
    """Simulated provider that answers «rate limited» while `limited` is True."""

    def __init__(self) -> None:
        self.limited = True
        self.calls = 0

    def __call__(self) -> MockProvider:
        self.calls += 1
        return MockProvider([MockStep("rate_limited")] if self.limited else [])


@pytest.mark.integration
def test_temporary_limit_schedules_a_resumption_that_continues_from_the_interrupted_step(
    call: Caller,
    world: Cast,
    admin: Engine,
    pg: PgUrls,
    client: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = client.app.state.campaign_service
    provider = Switchable()
    monkeypatch.setattr(service._llm, "_factories", {**service._llm._factories, "mock": provider})

    c = new_campaign(call, "editor1", world.t1)
    failed = cmd(call, "editor1", world.t1, c["id"], "SUBMIT_BRIEF", c["row_version"]).json()[
        "campaign"
    ]
    assert failed["state"] == "FALLIDA" and failed["last_error_code"] == "RATE_LIMITED"
    assert provider.calls == 1  # a single request: no immediate retry against a quota error
    shown = current(call, "viewer1", world.t1, c["id"])
    assert shown["pending_resume"]["reason"] == "RATE_LIMITED" and shown["retry_count"] == 0

    # Users cannot fire the system resumption themselves.
    assert (
        cmd(call, "editor1", world.t1, c["id"], "AUTO_RESUME", failed["row_version"]).status_code
        == 422
    )

    password = secrets.token_hex(24)
    bootstrap_roles(*pg.bootstrap_args(), databases=[pg.database], scheduler_password=password)
    scheduler = create_engine(
        make_url(pg.app).set(username="mp_scheduler", password=password), poolclass=NullPool
    )
    assert resume.run_once(scheduler, service) == 0  # not due yet: nothing is called early
    assert provider.calls == 1

    provider.limited = False
    with admin.begin() as conn:
        conn.execute(
            text("UPDATE generation_resumes SET resume_at = now() WHERE campaign_id = :c"),
            {"c": c["id"]},
        )
    assert resume.run_once(scheduler, service) == 1
    resumed = current(call, "viewer1", world.t1, c["id"])
    assert resumed["state"] == "ESTRATEGIA_EN_REVISION" and resumed["retry_count"] == 0
    assert resumed["pending_resume"] is None
    assert [e["command"] for e in resumed["events"]][-2:] in (["AUTO_RESUME", "STRATEGY_READY"],
                                                             ["STRATEGY_READY", "AUTO_RESUME"])  # fmt: skip

    # A resumption is discarded if a person acted first (e.g. cancelled): nothing is generated.
    provider.limited = True
    c2 = new_campaign(call, "editor1", world.t1, name="Segunda campaña ficticia")
    f2 = cmd(call, "editor1", world.t1, c2["id"], "SUBMIT_BRIEF", c2["row_version"]).json()[
        "campaign"
    ]
    assert cmd(call, "admin1", world.t1, c2["id"], "CANCEL", f2["row_version"]).status_code == 200
    with admin.begin() as conn:
        conn.execute(
            text("UPDATE generation_resumes SET resume_at = now() WHERE campaign_id = :c"),
            {"c": c2["id"]},
        )
    calls = provider.calls
    resume.run_once(scheduler, service)
    assert (
        provider.calls == calls
        and current(call, "viewer1", world.t1, c2["id"])["state"] == "CANCELADA"
    )
    with admin.connect() as conn:
        assert conn.execute(
            text("SELECT status, outcome FROM generation_resumes WHERE campaign_id = :c"),
            {"c": c2["id"]},
        ).one() == ("descartada", "sin_cambios_necesarios")
        assert audit_all(conn) == []
    with pytest.raises(Exception, match="permission denied"), scheduler.begin() as conn:
        conn.execute(text("UPDATE generation_resumes SET status = 'hecha'"))
    scheduler.dispose()


class Scripted:
    """Simulated provider shared by every client: each REQUEST (complete) consumes the next step,
    so `calls` counts real requests, including in-request retries."""

    def __init__(self, *steps: str) -> None:
        self.steps = list(steps)
        self.calls = 0

    def __call__(self) -> Any:
        outer = self

        class Counting(MockProvider):
            def complete(self, request: Any, *, api_key: str | None, timeout_seconds: float) -> Any:
                outer.calls += 1
                step = outer.steps.pop(0) if outer.steps else "ok"
                return MockProvider([MockStep(step)]).complete(  # type: ignore[arg-type]
                    request, api_key=api_key, timeout_seconds=timeout_seconds
                )

        return Counting()


@pytest.mark.integration
@pytest.mark.parametrize("second", ["invalid_json", "rate_limited"])
def test_a_single_call_resumption_makes_exactly_one_request_and_never_reschedules(
    call: Caller,
    world: Cast,
    admin: Engine,
    pg: PgUrls,
    client: Any,
    monkeypatch: pytest.MonkeyPatch,
    second: str,
) -> None:
    """Authorised single call: an invalid answer or a temporary limit stops everything for review:
    no second attempt, no in-request retry, no new automatic resumption."""
    service = client.app.state.campaign_service
    provider = Scripted("rate_limited", "rate_limited", "rate_limited", second, second, second)
    monkeypatch.setattr(service._llm, "_factories", {**service._llm._factories, "mock": provider})
    with admin.begin() as conn:  # several in-request retries configured: the cap must override them
        conn.execute(
            text("UPDATE tenant_llm_settings SET max_retries = 2 WHERE tenant_id = :t"),
            {"t": world.t1},
        )
    c = new_campaign(call, "editor1", world.t1)
    failed = cmd(call, "editor1", world.t1, c["id"], "SUBMIT_BRIEF", c["row_version"]).json()[
        "campaign"
    ]
    assert failed["state"] == "FALLIDA"
    before = provider.calls  # with max_retries = 2 the first (uncapped) run may retry in-request
    with admin.begin() as conn:
        conn.execute(
            text(
                "UPDATE generation_resumes SET resume_at = now(), max_calls = 1 WHERE campaign_id = :c"
            ),
            {"c": c["id"]},
        )
    password = secrets.token_hex(24)
    bootstrap_roles(*pg.bootstrap_args(), databases=[pg.database], scheduler_password=password)
    scheduler = create_engine(
        make_url(pg.app).set(username="mp_scheduler", password=password), poolclass=NullPool
    )
    assert resume.run_once(scheduler, service) == 1
    assert provider.calls == before + 1  # exactly ONE more request, despite max_retries = 2
    after = current(call, "viewer1", world.t1, c["id"])
    assert (
        after["state"] == "FALLIDA"
        and after["retry_count"] == 0
        and after["pending_resume"] is None
    )
    with admin.connect() as conn:
        rows = (
            conn.execute(
                text(
                    "SELECT status FROM generation_resumes WHERE campaign_id = :c ORDER BY created_at"
                ),
                {"c": c["id"]},
            )
            .scalars()
            .all()
        )
    assert rows == ["hecha"]  # nothing new was scheduled
    assert resume.run_once(scheduler, service) == 0 and provider.calls == before + 1
    scheduler.dispose()


@pytest.mark.integration
def test_a_resumption_tells_the_model_what_was_rejected_and_each_step_has_its_own_limit(
    call: Caller,
    world: Cast,
    admin: Engine,
    pg: PgUrls,
    client: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Rejected answer + full minute window: the resumed request must carry the reasons (before, it
    repeated the same request and failed the same way until the resumptions ran out)."""
    service = client.app.state.campaign_service
    steps = ["invalid_json", "rate_limited", "rate_limited", "ok"]
    prompts: list[str] = []

    class Recording(MockProvider):
        def complete(self, request: Any, *, api_key: str | None, timeout_seconds: float) -> Any:
            prompts.append(request.prompt)
            step = steps.pop(0) if steps else "ok"
            return MockProvider([MockStep(step)]).complete(  # type: ignore[arg-type]
                request, api_key=api_key, timeout_seconds=timeout_seconds
            )

    monkeypatch.setattr(service._llm, "_factories", {**service._llm._factories, "mock": Recording})
    c = new_campaign(call, "editor1", world.t1)
    failed = cmd(call, "editor1", world.t1, c["id"], "SUBMIT_BRIEF", c["row_version"]).json()
    assert failed["campaign"]["last_error_code"] == "RATE_LIMITED"

    password = secrets.token_hex(24)
    bootstrap_roles(*pg.bootstrap_args(), databases=[pg.database], scheduler_password=password)
    scheduler = create_engine(
        make_url(pg.app).set(username="mp_scheduler", password=password), poolclass=NullPool
    )

    def resume_now() -> None:
        with admin.begin() as conn:
            conn.execute(
                text(
                    "UPDATE generation_resumes SET resume_at = now() "
                    "WHERE campaign_id = :c AND status = 'pendiente'"
                ),
                {"c": c["id"]},
            )
        assert resume.run_once(scheduler, service) == 1

    resume_now()  # limited again: the reasons are still kept
    resume_now()
    marked = ["CORRECCION_OBLIGATORIA" in p for p in prompts]
    assert marked == [False, True, True, True]
    done = current(call, "viewer1", world.t1, c["id"])
    assert done["state"] == "ESTRATEGIA_EN_REVISION" and done["retry_count"] == 0

    # The content step starts with its own 3 resumptions (2 were already used by the strategy).
    prompts.clear()
    steps.extend(["rate_limited"] * 3)
    r = cmd(call, "approver1", world.t1, c["id"], "APPROVE_STRATEGY", done["row_version"])
    assert r.status_code == 200, r.text
    ready = r.json()["campaign"]["row_version"]
    r = cmd(call, "editor1", world.t1, c["id"], "START_CONTENT", ready)
    assert r.json()["campaign"]["state"] == "FALLIDA", r.text
    resume_now()
    resume_now()
    resume_now()
    assert "CORRECCION_OBLIGATORIA" not in prompts[0]
    assert len(prompts) == 4 and current(call, "viewer1", world.t1, c["id"])["state"] != "FALLIDA"
    scheduler.dispose()
