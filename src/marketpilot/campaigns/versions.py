"""New content versions of an approved campaign, for any company.

The campaign stays CONTENIDO_APROBADO, so the version in production keeps working while another one
is drafted, verified and approved. Nothing here calls a language or image model.
"""

import uuid
from collections.abc import Callable
from typing import Any

from pydantic import ValidationError
from sqlalchemy import Connection, Engine, text
from sqlalchemy.exc import DBAPIError

from marketpilot.agents import content as content_agent
from marketpilot.agents.schemas import ContentBundle
from marketpilot.campaigns.machine import State
from marketpilot.campaigns.service import CampaignError, CampaignService, translate_db_error
from marketpilot.db.tenancy import Actor, tenant_transaction

Record = Callable[[Connection, uuid.UUID], None]
_APPROVERS = ("approver", "owner")
_COLUMNS = "id, tenant_id, campaign_id, version_no, status, body, kb_snapshot_no, created_by"


def active_content(conn: Connection, campaign_id: uuid.UUID) -> Any:
    """The approved version used to produce: the last one activated by a person; campaigns without
    activations use their newest approved version."""
    chosen = conn.execute(
        text(
            "SELECT a.id, a.tenant_id, a.campaign_id, a.version_no, a.status, a.body, a.kb_snapshot_no, a.created_by "
            "FROM content_version_events e JOIN campaign_artifacts a ON a.id = e.artifact_id "
            "WHERE e.campaign_id = :c AND e.event = 'activada' ORDER BY e.seq DESC LIMIT 1"
        ),
        {"c": campaign_id},
    ).one_or_none()
    if chosen is not None:
        # A reopened strategy replaces every artifact: then nothing is active.
        return chosen if chosen.status == "aprobado" else None
    return conn.execute(
        text(
            f"SELECT {_COLUMNS} FROM campaign_artifacts WHERE campaign_id = :c AND kind = 'content' "  # noqa: S608
            "AND status = 'aprobado' ORDER BY version_no DESC LIMIT 1"
        ),
        {"c": campaign_id},
    ).one_or_none()


def _event(conn: Connection, artifact: Any, event: str, actor: Actor) -> None:
    conn.execute(
        text(
            "INSERT INTO content_version_events (tenant_id, campaign_id, artifact_id, event, actor) "
            "VALUES (:t, :c, :a, :e, :u)"
        ),
        {"t": artifact.tenant_id, "c": artifact.campaign_id, "a": artifact.id, "e": event,
         "u": actor.user_id},
    )  # fmt: skip


class ContentVersions:
    def __init__(self, engine: Engine, service: CampaignService) -> None:
        self._engine = engine
        self._service = service

    def _approved_campaign(self, conn: Connection, campaign_id: uuid.UUID) -> Any:
        campaign = self._service._lock(conn, campaign_id)
        if campaign.state != State.CONTENIDO_APROBADO:
            raise CampaignError(409, "content_versions_unavailable")
        return campaign

    @staticmethod
    def _artifact(conn: Connection, campaign_id: uuid.UUID, artifact_id: uuid.UUID) -> Any:
        row = conn.execute(
            text(
                f"SELECT {_COLUMNS} FROM campaign_artifacts "  # noqa: S608
                "WHERE id = :i AND campaign_id = :c AND kind = 'content'"
            ),
            {"i": artifact_id, "c": campaign_id},
        ).one_or_none()
        if row is None:
            raise CampaignError(404, "version_not_found")
        return row

    def create(
        self,
        tenant_id: uuid.UUID,
        actor: Actor,
        campaign_id: uuid.UUID,
        body: dict[str, Any],
        latest_version_no: int,
        record: Record,
    ) -> uuid.UUID:
        """A new independent draft (also how a draft is edited: versions are immutable). It replaces
        any other open draft, never an approved version."""
        try:
            with tenant_transaction(self._engine, tenant_id, actor) as conn:
                if actor.role == "viewer":
                    raise CampaignError(403, "insufficient_role")
                campaign = self._approved_campaign(conn, campaign_id)
                latest = self._service._latest_artifact(conn, campaign_id, "content")
                if latest is None or latest.version_no != latest_version_no:
                    raise CampaignError(409, "stale_version")
                try:
                    bundle = ContentBundle.model_validate(body)
                except ValidationError:
                    raise CampaignError(422, "invalid_content") from None
                snapshot = self._service._current_snapshot(conn, campaign_id)
                context = self._service._context(conn, campaign, snapshot, "content")
                if content_agent.check(bundle, context):
                    raise CampaignError(422, "invalid_content")
                new_id = self._service._store_artifact(
                    conn, campaign, "content", bundle, None, snapshot, created_by=actor.user_id
                )
                artifact = self._artifact(conn, campaign_id, new_id)
                self._service._insert_check(
                    conn, artifact, self._service._verify_artifact(conn, artifact), "validation"
                )
                _event(conn, artifact, "creada", actor)
                record(conn, new_id)
                return new_id
        except DBAPIError as exc:
            raise translate_db_error(exc) from exc

    def verify(
        self, tenant_id: uuid.UUID, actor: Actor, campaign_id: uuid.UUID, artifact_id: uuid.UUID
    ) -> bool:
        try:
            with tenant_transaction(self._engine, tenant_id, actor) as conn:
                if actor.role == "viewer":
                    raise CampaignError(403, "insufficient_role")
                artifact = self._artifact(conn, campaign_id, artifact_id)
                result = self._service._verify_artifact(conn, artifact)
                self._service._insert_check(conn, artifact, result, "manual")
                return result.passed
        except DBAPIError as exc:
            raise translate_db_error(exc) from exc

    def _require_pass(self, conn: Connection, artifact: Any, reason: str) -> None:
        result = self._service._verify_artifact(conn, artifact)
        if not result.passed:
            raise CampaignError(409, "claims_blocked")
        self._service._insert_check(conn, artifact, result, reason)

    def submit(
        self,
        tenant_id: uuid.UUID,
        actor: Actor,
        campaign_id: uuid.UUID,
        artifact_id: uuid.UUID,
        record: Record,
    ) -> None:
        try:
            with tenant_transaction(self._engine, tenant_id, actor) as conn:
                if actor.role == "viewer":
                    raise CampaignError(403, "insufficient_role")
                self._approved_campaign(conn, campaign_id)
                artifact = self._artifact(conn, campaign_id, artifact_id)
                if artifact.status != "borrador" or self._submitted(conn, artifact_id):
                    raise CampaignError(409, "version_not_draft")
                self._require_pass(conn, artifact, "validation")
                _event(conn, artifact, "enviada", actor)
                record(conn, artifact_id)
        except DBAPIError as exc:
            raise translate_db_error(exc) from exc

    @staticmethod
    def _submitted(conn: Connection, artifact_id: uuid.UUID) -> bool:
        return bool(
            conn.execute(
                text(
                    "SELECT 1 FROM content_version_events WHERE artifact_id = :a AND event = 'enviada'"
                ),
                {"a": artifact_id},
            ).first()
        )

    def approve(
        self,
        tenant_id: uuid.UUID,
        actor: Actor,
        campaign_id: uuid.UUID,
        artifact_id: uuid.UUID,
        record: Record,
    ) -> None:
        """Approval of a submitted version by someone else. Production does NOT switch."""
        try:
            with tenant_transaction(self._engine, tenant_id, actor) as conn:
                if actor.role not in _APPROVERS:
                    raise CampaignError(403, "insufficient_role")
                self._approved_campaign(conn, campaign_id)
                artifact = self._artifact(conn, campaign_id, artifact_id)
                if artifact.status != "borrador" or not self._submitted(conn, artifact_id):
                    raise CampaignError(409, "version_not_submitted")
                if artifact.created_by == actor.user_id:
                    raise CampaignError(403, "author_cannot_approve")
                self._require_pass(conn, artifact, "approval")
                current = active_content(conn, campaign_id)
                if current is not None:
                    # Pins the version in production before another approved one exists.
                    _event(conn, current, "activada", actor)
                _event(conn, artifact, "aprobada", actor)
                conn.execute(
                    text(
                        "UPDATE campaign_artifacts SET status = 'aprobado', approved_by = :u WHERE id = :i"
                    ),
                    {"u": actor.user_id, "i": artifact_id},
                )
                record(conn, artifact_id)
        except DBAPIError as exc:
            raise translate_db_error(exc) from exc

    def activate(
        self,
        tenant_id: uuid.UUID,
        actor: Actor,
        campaign_id: uuid.UUID,
        artifact_id: uuid.UUID,
        record: Record,
    ) -> None:
        """Chooses which approved version produces pieces. Reversible; every choice is kept."""
        try:
            with tenant_transaction(self._engine, tenant_id, actor) as conn:
                if actor.role not in _APPROVERS:
                    raise CampaignError(403, "insufficient_role")
                self._approved_campaign(conn, campaign_id)
                artifact = self._artifact(conn, campaign_id, artifact_id)
                if artifact.status != "aprobado":
                    raise CampaignError(409, "version_not_approved")
                self._require_pass(conn, artifact, "approval")
                _event(conn, artifact, "activada", actor)
                record(conn, artifact_id)
        except DBAPIError as exc:
            raise translate_db_error(exc) from exc
