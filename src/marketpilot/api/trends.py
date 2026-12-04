"""Trend research over public feeds (real network) and critical reading of active content."""

import uuid
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from marketpilot.agents import caption_lint, critic
from marketpilot.agents.context import load_tenant_facts
from marketpilot.agents.schemas import ContentBundle
from marketpilot.api.campaigns import _service as campaign_service
from marketpilot.api.common import audit, engine_of, fail
from marketpilot.auth.deps import AccessContext, require
from marketpilot.auth.permissions import Action
from marketpilot.campaigns.service import BriefFields
from marketpilot.campaigns.versions import active_content
from marketpilot.db.tenancy import tenant_transaction
from marketpilot.trends import analysis, feeds

router = APIRouter(prefix="/v1/trends")
Reader = Annotated[AccessContext, Depends(require(Action.READ))]
Writer = Annotated[AccessContext, Depends(require(Action.CAMPAIGN_WRITE))]
MAX_FEEDS = 20
PER_REFRESH = 8


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class FeedIn(_In):
    title: Annotated[str, Field(min_length=2, max_length=120)]
    url: Annotated[str, Field(min_length=12, max_length=500)]
    every_hours: Annotated[int, Field(ge=1, le=168)] = 24


class FeedUpdate(_In):
    active: bool
    every_hours: Annotated[int, Field(ge=1, le=168)]


class DraftIn(_In):
    key: Annotated[str, Field(min_length=2, max_length=40)]


@router.get("/feeds")
def list_feeds(request: Request, access: Reader) -> list[dict[str, Any]]:
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        rows = conn.execute(
            text(
                "SELECT f.id, f.title, f.url, f.active, f.every_hours, l.status AS last_status, "
                "l.new_items AS last_new, l.created_at AS last_at, "
                "(SELECT count(*) FROM trend_items i WHERE i.feed_id = f.id) AS items "
                "FROM trend_feeds f LEFT JOIN LATERAL (SELECT status, new_items, created_at "
                "FROM trend_fetches t WHERE t.feed_id = f.id ORDER BY created_at DESC LIMIT 1) l "
                "ON true ORDER BY f.created_at"
            )
        )
        return [dict(r._mapping) for r in rows]


@router.post("/feeds", status_code=201)
def add_feed(body: FeedIn, request: Request, access: Writer) -> dict[str, Any]:
    try:
        feeds.check_url(body.url)
    except feeds.FeedError as exc:
        raise fail(422, exc.code) from None
    try:
        with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
            if conn.execute(text("SELECT count(*) FROM trend_feeds")).scalar_one() >= MAX_FEEDS:
                raise fail(409, "feed_limit")
            feed_id = conn.execute(
                text(
                    "INSERT INTO trend_feeds (tenant_id, title, url, every_hours, created_by) "
                    "VALUES (:t, :n, :u, :h, :a) RETURNING id"
                ),
                {"t": access.tenant_id, "n": body.title, "u": body.url, "h": body.every_hours,
                 "a": access.principal.user_id},
            ).scalar_one()  # fmt: skip
            audit(conn, access, request, "trends.feed_added", "trend_feed", feed_id)
    except IntegrityError:
        raise fail(409, "feed_exists") from None
    return {"id": feed_id}


@router.post("/feeds/{feed_id}")
def update_feed(
    feed_id: uuid.UUID, body: FeedUpdate, request: Request, access: Writer
) -> dict[str, Any]:
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        done = conn.execute(
            text("UPDATE trend_feeds SET active = :a, every_hours = :h WHERE id = :i"),
            {"a": body.active, "h": body.every_hours, "i": feed_id},
        )
        if done.rowcount != 1:
            raise fail(404, "feed_not_found")
        audit(conn, access, request, "trends.feed_updated", "trend_feed", feed_id)
    return {"id": feed_id}


@router.post("/refresh")
def refresh(request: Request, access: Writer) -> dict[str, Any]:
    """Reads the active feeds whose interval has passed. Network happens outside any transaction."""
    engine = engine_of(request)
    results = []
    with request.app.state.agent_limiter.slot(access.tenant_id, access.principal.user_id):
        with tenant_transaction(engine, access.tenant_id, access.actor) as conn:
            due = conn.execute(
                text(
                    "SELECT f.id, f.title, f.url FROM trend_feeds f WHERE f.active AND NOT EXISTS ("
                    "SELECT 1 FROM trend_fetches t WHERE t.feed_id = f.id AND t.created_at > now() - "
                    "make_interval(hours => CASE WHEN t.status = 'ok' THEN f.every_hours ELSE 1 END)) "
                    "ORDER BY f.created_at LIMIT :n"
                ),
                {"n": PER_REFRESH},
            ).all()
        for feed in due:
            status, new = "ok", 0
            entries: list[feeds.Entry] = []
            try:
                entries = feeds.parse(feeds.fetch(feed.url))
            except feeds.FeedError as exc:
                status = exc.code
            with tenant_transaction(engine, access.tenant_id, access.actor) as conn:
                for entry in entries:
                    new += conn.execute(
                        text(
                            "INSERT INTO trend_items (tenant_id, feed_id, title, url, summary, published_at) "
                            "VALUES (:t, :f, :n, :u, :s, :p) ON CONFLICT DO NOTHING"
                        ),
                        {"t": access.tenant_id, "f": feed.id, "n": entry.title, "u": entry.url,
                         "s": entry.summary, "p": entry.published_at},
                    ).rowcount  # fmt: skip
                conn.execute(
                    text(
                        "INSERT INTO trend_fetches (tenant_id, feed_id, status, new_items, actor) "
                        "VALUES (:t, :f, :s, :n, :a)"
                    ),
                    {"t": access.tenant_id, "f": feed.id, "s": status, "n": new,
                     "a": access.principal.user_id},
                )  # fmt: skip
            results.append({"feed": feed.title, "status": status, "new_items": new})
    return {"checked": len(results), "results": results}


def _opportunities(request: Request, access: AccessContext) -> list[dict[str, Any]]:
    now = datetime.now(UTC)
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        rows = conn.execute(
            text(
                "SELECT i.title, i.url, i.summary, i.published_at, i.fetched_at, f.title AS source "
                "FROM trend_items i JOIN trend_feeds f ON f.id = i.feed_id "
                "WHERE i.published_at > :since ORDER BY i.published_at DESC LIMIT 1500"
            ),
            {"since": now - analysis.WINDOW},
        ).all()
        facts = load_tenant_facts(conn)
    authorised = [
        (f.title, " ".join([f.description, *f.features, f.value_proposition])) for f in facts
    ]
    return analysis.opportunities([dict(r._mapping) for r in rows], authorised, now)


@router.get("/opportunities")
def list_opportunities(request: Request, access: Reader) -> list[dict[str, Any]]:
    return _opportunities(request, access)


@router.post("/drafts", status_code=201)
def to_draft(body: DraftIn, request: Request, access: Writer) -> dict[str, Any]:
    """Turns an opportunity into a campaign DRAFT. It approves and publishes nothing."""
    found = next((o for o in _opportunities(request, access) if o["key"] == body.key), None)
    if found is None:
        raise fail(404, "opportunity_not_found")
    sources = "; ".join(
        f"{e['title'][:110]} ({e['source']}, {e['published_at']:%Y-%m-%d}) {e['url']}"
        for e in found["evidence"][:2]
    )
    objective = (
        f"{found['justification']} Gancho propuesto: {found['hook']} "
        f"Formatos: {', '.join(found['formats'])}. Señal: {found['signal']}. "
        f"Referencias públicas consultadas (no son afirmaciones de la empresa): {sources}"
    )
    today = datetime.now(UTC).date()
    week = today - timedelta(days=today.weekday())
    campaign_id, replayed = campaign_service(request).create(
        access.tenant_id,
        access.actor,
        BriefFields(
            f"Tendencia: {found['topic']}", objective[:2000], "", found["channels"], None, None
        ),
        f"trend:{body.key}:{week}",
    )
    if not replayed:
        with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
            audit(conn, access, request, "trends.draft_created", "campaign", campaign_id)
    return {"campaign_id": campaign_id, "replayed": replayed}


@router.get("/campaigns/{campaign_id}/critique")
def critique(campaign_id: uuid.UUID, request: Request, access: Reader) -> dict[str, Any]:
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        artifact = active_content(conn, campaign_id)
        if artifact is None:
            raise fail(404, "content_not_approved")
        bundle = ContentBundle.model_validate(artifact.body)
    return {
        "remarks": [asdict(r) for r in critic.review(bundle)],
        "pieces": [
            {
                "id": p.id,
                "channel": p.channel,
                "hooks": [asdict(h) for h in critic.hooks(p)],
                "reel_script": critic.reel_script(p.slides, p.cta) if p.slides else [],
                "caption_lint": caption_lint.lint(
                    "\n\n".join(x for x in (p.body, p.cta, " ".join(p.hashtags)) if x), p.channel
                )
                if p.channel in caption_lint.VISIBLE
                else None,
            }
            for p in bundle.pieces
        ],
    }
