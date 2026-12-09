"""Background queue for reel renders: states, progress, retries and recovery after a crash.

Revision ID: 0025_reel_jobs
Revises: 0024_quotes_agenda

One active job per (source render, voice key): asking twice returns the same job. A single worker
thread in the API process renders one job at a time. mp_scheduler only sees pending or running rows,
to learn which company has work; it cannot read the request or change anything.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0025_reel_jobs"
down_revision: str | None = "0024_quotes_agenda"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_CTX = "tenant_id = app_current_tenant()"
_READ = "(app_actor_has_role(ARRAY['viewer', 'editor', 'approver', 'admin', 'owner']) OR app_actor_is_system())"
_WRITERS = "app_actor_has_role(ARRAY['editor', 'approver', 'admin', 'owner'])"


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE reel_jobs (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id uuid NOT NULL REFERENCES tenants (id) ON DELETE RESTRICT,
            campaign_id uuid NOT NULL,
            source_render_id uuid NOT NULL,
            voice_key text NOT NULL CHECK (char_length(voice_key) <= 200),
            request jsonb NOT NULL CHECK (jsonb_typeof(request) = 'object'),
            status text NOT NULL DEFAULT 'en_cola'
                CHECK (status IN ('en_cola', 'procesando', 'completado', 'fallido', 'cancelado')),
            stage text NOT NULL DEFAULT 'en cola' CHECK (char_length(stage) <= 60),
            progress integer NOT NULL DEFAULT 0 CHECK (progress BETWEEN 0 AND 100),
            attempts integer NOT NULL DEFAULT 0 CHECK (attempts BETWEEN 0 AND 3),
            next_attempt_at timestamptz NOT NULL DEFAULT now(),
            heartbeat_at timestamptz,
            error_code text CHECK (error_code IS NULL OR char_length(error_code) <= 80),
            reel_id uuid REFERENCES creative_reels (id) ON DELETE RESTRICT,
            created_by uuid NOT NULL REFERENCES users (id) ON DELETE RESTRICT,
            created_at timestamptz NOT NULL DEFAULT now(),
            started_at timestamptz,
            finished_at timestamptz,
            UNIQUE (tenant_id, id),
            FOREIGN KEY (tenant_id, campaign_id) REFERENCES campaigns (tenant_id, id) ON DELETE RESTRICT,
            CONSTRAINT reel_jobs_done CHECK ((status = 'completado') = (reel_id IS NOT NULL)),
            CONSTRAINT reel_jobs_failed CHECK ((status = 'fallido') = (error_code IS NOT NULL)),
            CONSTRAINT reel_jobs_finished CHECK ((status IN ('completado', 'fallido', 'cancelado')) = (finished_at IS NOT NULL))
        )
        """
    )
    op.execute(
        "CREATE UNIQUE INDEX reel_jobs_active ON reel_jobs (tenant_id, source_render_id, voice_key) "
        "WHERE status IN ('en_cola', 'procesando')"
    )
    op.execute("CREATE INDEX reel_jobs_queue ON reel_jobs (status, next_attempt_at)")
    op.execute("REVOKE ALL ON TABLE reel_jobs FROM PUBLIC, mp_app")
    op.execute("GRANT SELECT, INSERT, UPDATE ON TABLE reel_jobs TO mp_app")
    op.execute("ALTER TABLE reel_jobs ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE reel_jobs FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY reel_jobs_select ON reel_jobs FOR SELECT TO mp_app USING ({_CTX} AND {_READ})"
    )
    op.execute(
        f"CREATE POLICY reel_jobs_insert ON reel_jobs FOR INSERT TO mp_app WITH CHECK "
        f"({_CTX} AND {_WRITERS} AND created_by = app_actor_user() AND status = 'en_cola')"
    )
    op.execute(
        f"CREATE POLICY reel_jobs_update ON reel_jobs FOR UPDATE TO mp_app "
        f"USING ({_CTX} AND ({_WRITERS} OR app_actor_is_system())) "
        f"WITH CHECK ({_CTX} AND ({_WRITERS} OR app_actor_is_system()))"
    )
    op.execute(
        "CREATE TRIGGER reel_jobs_no_delete BEFORE DELETE ON reel_jobs "
        "FOR EACH ROW EXECUTE FUNCTION camp_reject_change()"
    )
    op.execute(
        "CREATE TRIGGER reel_jobs_no_truncate BEFORE TRUNCATE ON reel_jobs "
        "FOR EACH STATEMENT EXECUTE FUNCTION camp_reject_change()"
    )
    op.execute("REVOKE ALL ON TABLE reel_jobs FROM mp_scheduler")
    op.execute("GRANT SELECT ON TABLE reel_jobs TO mp_scheduler")
    op.execute(
        "CREATE POLICY reel_jobs_pending ON reel_jobs FOR SELECT TO mp_scheduler "
        "USING (status IN ('en_cola', 'procesando'))"
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS reel_jobs")
