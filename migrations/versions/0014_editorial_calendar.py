"""Editorial calendar: PostgreSQL publication queue, append-only history and a per-tenant pause.

Revision ID: 0014_editorial_calendar
Revises: 0013_brand_photos

Only the DEMO channel mode exists: no real network publishes anything. People schedule, reschedule
and cancel; only the server worker (system actor) can mark a publication as published or failed.
mp_scheduler (optional login) can only SEE pending rows, to learn which tenant has due work.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0014_editorial_calendar"
down_revision: str | None = "0013_brand_photos"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_CTX = "tenant_id = app_current_tenant()"
_READ = "(app_actor_has_role(ARRAY['viewer', 'editor', 'approver', 'admin', 'owner']) OR app_actor_is_system())"
_PEOPLE = "app_actor_has_role(ARRAY['editor', 'approver', 'admin', 'owner'])"
_ADMINS = "app_actor_has_role(ARRAY['admin', 'owner'])"


def _table_security(table: str, grants: str, policies: dict[str, str]) -> None:
    op.execute(f"REVOKE ALL ON TABLE {table} FROM PUBLIC, mp_app")
    op.execute(f"GRANT {grants} ON TABLE {table} TO mp_app")
    op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
    for command, clause in policies.items():
        op.execute(
            f"CREATE POLICY {table}_{command.lower()} ON {table} FOR {command} TO mp_app {clause}"
        )
    op.execute(
        f"CREATE TRIGGER {table}_no_truncate BEFORE TRUNCATE ON {table} "
        "FOR EACH STATEMENT EXECUTE FUNCTION camp_reject_change()"
    )


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE publications (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id uuid NOT NULL,
            campaign_id uuid NOT NULL,
            artifact_id uuid NOT NULL,
            render_id uuid NOT NULL,
            piece_ref text NOT NULL,
            channel text NOT NULL,
            mode text NOT NULL DEFAULT 'DEMO',
            status text NOT NULL DEFAULT 'programada',
            scheduled_at timestamptz NOT NULL,
            next_attempt_at timestamptz NOT NULL,
            attempts integer NOT NULL DEFAULT 0,
            last_error text,
            external_ref text,
            scheduled_by uuid NOT NULL REFERENCES users (id) ON DELETE RESTRICT,
            created_at timestamptz NOT NULL DEFAULT now(),
            published_at timestamptz,
            FOREIGN KEY (tenant_id, campaign_id) REFERENCES campaigns (tenant_id, id) ON DELETE RESTRICT,
            FOREIGN KEY (tenant_id, artifact_id) REFERENCES campaign_artifacts (tenant_id, id) ON DELETE RESTRICT,
            CONSTRAINT publications_tenant_id_key UNIQUE (tenant_id, id),
            CONSTRAINT publications_channel CHECK (channel IN ('instagram', 'facebook')),
            CONSTRAINT publications_mode CHECK (mode = 'DEMO'),
            CONSTRAINT publications_status CHECK (status IN ('programada', 'publicada', 'cancelada', 'fallida')),
            CONSTRAINT publications_attempts CHECK (attempts BETWEEN 0 AND 3),
            CONSTRAINT publications_error_len CHECK (char_length(coalesce(last_error, '')) <= 80),
            CONSTRAINT publications_published CHECK ((status = 'publicada') = (published_at IS NOT NULL AND external_ref IS NOT NULL))
        )
        """
    )
    # One live or completed publication per piece and channel: never published twice.
    op.execute(
        "CREATE UNIQUE INDEX publications_once ON publications (tenant_id, render_id, channel) "
        "WHERE status IN ('programada', 'publicada')"
    )
    op.execute(
        "CREATE INDEX publications_due ON publications (next_attempt_at) WHERE status = 'programada'"
    )
    op.execute(
        """
        CREATE TABLE publication_events (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            tenant_id uuid NOT NULL,
            publication_id uuid NOT NULL,
            event text NOT NULL,
            detail text,
            scheduled_at timestamptz NOT NULL,
            attempts integer NOT NULL,
            actor_user_id uuid,
            at timestamptz NOT NULL DEFAULT now(),
            FOREIGN KEY (tenant_id, publication_id) REFERENCES publications (tenant_id, id) ON DELETE RESTRICT
        )
        """
    )
    op.execute(
        """
        CREATE TABLE automation_settings (
            tenant_id uuid PRIMARY KEY REFERENCES tenants (id) ON DELETE RESTRICT,
            paused boolean NOT NULL,
            updated_by uuid NOT NULL REFERENCES users (id) ON DELETE RESTRICT,
            updated_at timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    _table_security(
        "publications",
        "SELECT, INSERT, UPDATE",
        {
            "SELECT": f"USING ({_CTX} AND {_READ})",
            "INSERT": f"WITH CHECK ({_CTX} AND {_PEOPLE} AND scheduled_by = app_actor_user() "
            "AND status = 'programada' AND attempts = 0)",
            "UPDATE": f"USING ({_CTX} AND ({_PEOPLE} OR app_actor_is_system())) "
            f"WITH CHECK ({_CTX} AND ({_PEOPLE} OR app_actor_is_system()))",
        },
    )
    _table_security(
        "publication_events",
        "SELECT, INSERT",
        {
            "SELECT": f"USING ({_CTX} AND {_READ})",
            "INSERT": f"WITH CHECK ({_CTX} AND ({_PEOPLE} OR app_actor_is_system()))",
        },
    )
    _table_security(
        "automation_settings",
        "SELECT, INSERT, UPDATE",
        {
            "SELECT": f"USING ({_CTX} AND {_READ})",
            "INSERT": f"WITH CHECK ({_CTX} AND {_ADMINS} AND updated_by = app_actor_user())",
            "UPDATE": f"USING ({_CTX} AND {_ADMINS}) WITH CHECK ({_CTX} AND {_ADMINS} AND updated_by = app_actor_user())",
        },
    )
    op.execute(
        "REVOKE ALL ON TABLE publications, publication_events, automation_settings FROM mp_scheduler"
    )
    op.execute("GRANT SELECT ON TABLE publications TO mp_scheduler")
    op.execute(
        "CREATE POLICY publications_pending ON publications FOR SELECT TO mp_scheduler USING (status = 'programada')"
    )
    op.execute(
        """
        CREATE FUNCTION publication_guard() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE
            mutable text[] := ARRAY['status', 'attempts', 'next_attempt_at', 'scheduled_at', 'last_error',
                                    'external_ref', 'published_at', 'scheduled_by'];
        BEGIN
            IF TG_OP = 'DELETE' THEN
                RAISE EXCEPTION 'publication_err:append_only';
            END IF;
            IF TG_OP = 'INSERT' THEN
                -- The piece must exist in this campaign and be approved in full.
                IF NOT EXISTS (SELECT 1 FROM creative_pieces p WHERE p.render_id = NEW.render_id
                               AND p.campaign_id = NEW.campaign_id AND p.artifact_id = NEW.artifact_id
                               AND p.piece_ref = NEW.piece_ref)
                   OR EXISTS (SELECT 1 FROM creative_pieces p WHERE p.render_id = NEW.render_id
                              AND p.status <> 'aprobado') THEN
                    RAISE EXCEPTION 'publication_err:render_not_approved';
                END IF;
                RETURN NEW;
            END IF;
            IF (to_jsonb(NEW) - mutable) IS DISTINCT FROM (to_jsonb(OLD) - mutable) THEN
                RAISE EXCEPTION 'publication_err:immutable';
            END IF;
            IF OLD.status <> 'programada' THEN
                RAISE EXCEPTION 'publication_err:final_state';
            END IF;
            IF app_actor_is_system() THEN
                IF NEW.status = 'cancelada' OR NEW.scheduled_at <> OLD.scheduled_at
                   OR NEW.scheduled_by <> OLD.scheduled_by OR NEW.attempts < OLD.attempts THEN
                    RAISE EXCEPTION 'publication_err:invalid_transition';
                END IF;
            ELSE
                -- People may only cancel or reschedule; rescheduling makes them responsible for it.
                IF NEW.status NOT IN ('programada', 'cancelada') OR NEW.attempts <> OLD.attempts
                   OR NEW.external_ref IS NOT NULL OR NEW.published_at IS NOT NULL
                   OR (NEW.scheduled_by <> OLD.scheduled_by AND NEW.scheduled_by IS DISTINCT FROM app_actor_user()) THEN
                    RAISE EXCEPTION 'publication_err:invalid_transition';
                END IF;
            END IF;
            RETURN NEW;
        END $$
        """
    )
    op.execute(
        """
        CREATE FUNCTION publication_history() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE
            what text;
        BEGIN
            IF TG_OP = 'INSERT' THEN what := 'programada';
            ELSIF NEW.status <> OLD.status THEN what := NEW.status;
            ELSIF NEW.scheduled_at <> OLD.scheduled_at THEN what := 'reprogramada';
            ELSIF NEW.attempts <> OLD.attempts THEN what := 'reintento';
            ELSE RETURN NEW;
            END IF;
            INSERT INTO publication_events (tenant_id, publication_id, event, detail, scheduled_at, attempts, actor_user_id)
            VALUES (NEW.tenant_id, NEW.id, what, coalesce(NEW.last_error, NEW.external_ref), NEW.scheduled_at,
                    NEW.attempts, app_actor_user());
            RETURN NEW;
        END $$
        """
    )
    for fn in ("publication_guard()", "publication_history()"):
        op.execute(f"REVOKE ALL ON FUNCTION {fn} FROM PUBLIC")
    op.execute(
        "CREATE TRIGGER publications_guard_trg BEFORE INSERT OR UPDATE OR DELETE ON publications "
        "FOR EACH ROW EXECUTE FUNCTION publication_guard()"
    )
    op.execute(
        "CREATE TRIGGER publications_history_trg AFTER INSERT OR UPDATE ON publications "
        "FOR EACH ROW EXECUTE FUNCTION publication_history()"
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS publication_events, automation_settings, publications")
    op.execute("DROP FUNCTION IF EXISTS publication_guard(), publication_history()")
