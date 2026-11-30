"""Content versions of an approved campaign: append-only history and the version used to produce.

Revision ID: 0016_content_versions
Revises: 0015_image_generations

A new version is an ordinary immutable draft artifact; the campaign state does not change, so the
approved version stays usable. Approving never switches production: only an 'activada' event does.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0016_content_versions"
down_revision: str | None = "0015_image_generations"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_CTX = "tenant_id = app_current_tenant()"
_READ = "(app_actor_has_role(ARRAY['viewer', 'editor', 'approver', 'admin', 'owner']) OR app_actor_is_system())"
_WRITERS = "app_actor_has_role(ARRAY['editor', 'approver', 'admin', 'owner'])"
_APPROVERS = "app_actor_has_role(ARRAY['approver', 'owner'])"


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE content_version_events (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            seq bigint GENERATED ALWAYS AS IDENTITY,
            tenant_id uuid NOT NULL,
            campaign_id uuid NOT NULL,
            artifact_id uuid NOT NULL,
            event text NOT NULL,
            actor uuid NOT NULL REFERENCES users (id) ON DELETE RESTRICT,
            created_at timestamptz NOT NULL DEFAULT now(),
            FOREIGN KEY (tenant_id, campaign_id) REFERENCES campaigns (tenant_id, id) ON DELETE RESTRICT,
            FOREIGN KEY (tenant_id, artifact_id) REFERENCES campaign_artifacts (tenant_id, id) ON DELETE RESTRICT,
            CONSTRAINT content_version_event_valid CHECK (event IN ('creada', 'enviada', 'aprobada', 'activada'))
        )
        """
    )
    op.execute(
        "CREATE INDEX content_version_events_idx ON content_version_events (tenant_id, campaign_id, seq)"
    )
    op.execute("REVOKE ALL ON TABLE content_version_events FROM PUBLIC, mp_app")
    op.execute("GRANT SELECT, INSERT ON TABLE content_version_events TO mp_app")
    op.execute("ALTER TABLE content_version_events ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE content_version_events FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY content_version_events_select ON content_version_events FOR SELECT TO mp_app "
        f"USING ({_CTX} AND {_READ})"
    )
    op.execute(
        f"CREATE POLICY content_version_events_insert ON content_version_events FOR INSERT TO mp_app "
        f"WITH CHECK ({_CTX} AND actor = app_actor_user() AND "
        f"((event IN ('creada', 'enviada') AND {_WRITERS}) OR (event IN ('aprobada', 'activada') AND {_APPROVERS})))"
    )
    # Second barrier for the rules of the service: same campaign, right status, four eyes and a
    # verification that passed in this very transaction.
    op.execute(
        """
        CREATE FUNCTION content_version_events_guard() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE a record;
        BEGIN
            IF TG_OP <> 'INSERT' THEN
                RAISE EXCEPTION 'camp_err:append_only';
            END IF;
            SELECT campaign_id, kind, status, created_by INTO a FROM campaign_artifacts WHERE id = NEW.artifact_id;
            IF a IS NULL OR a.campaign_id <> NEW.campaign_id OR a.kind <> 'content' THEN
                RAISE EXCEPTION 'camp_err:artifact_invalid_transition';
            END IF;
            IF (NEW.event IN ('creada', 'enviada', 'aprobada') AND a.status <> 'borrador')
               OR (NEW.event = 'activada' AND a.status <> 'aprobado') THEN
                RAISE EXCEPTION 'camp_err:artifact_invalid_transition';
            END IF;
            IF NEW.event IN ('enviada', 'aprobada') AND NOT EXISTS (
                   SELECT 1 FROM claim_checks k WHERE k.artifact_id = NEW.artifact_id
                   AND k.result = 'PASA' AND k.checked_at = now()) THEN
                RAISE EXCEPTION 'camp_err:claims_not_verified';
            END IF;
            IF NEW.event = 'aprobada' THEN
                IF a.created_by IS NOT DISTINCT FROM NEW.actor THEN
                    RAISE EXCEPTION 'camp_err:author_cannot_approve';
                END IF;
                IF NOT EXISTS (SELECT 1 FROM content_version_events e
                               WHERE e.artifact_id = NEW.artifact_id AND e.event = 'enviada') THEN
                    RAISE EXCEPTION 'camp_err:artifact_invalid_transition';
                END IF;
            END IF;
            RETURN NEW;
        END $$
        """
    )
    op.execute("REVOKE ALL ON FUNCTION content_version_events_guard() FROM PUBLIC")
    op.execute(
        "CREATE TRIGGER content_version_events_guard_trg BEFORE INSERT OR UPDATE OR DELETE "
        "ON content_version_events FOR EACH ROW EXECUTE FUNCTION content_version_events_guard()"
    )
    op.execute(
        "CREATE TRIGGER content_version_events_no_truncate BEFORE TRUNCATE ON content_version_events "
        "FOR EACH STATEMENT EXECUTE FUNCTION camp_reject_change()"
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS content_version_events")
    op.execute("DROP FUNCTION IF EXISTS content_version_events_guard()")
