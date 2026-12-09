"""Automatic, scheduled resumption of a generation stopped by a TEMPORARY provider limit.

Revision ID: 0028_generation_resumes
Revises: 0027_reel_publications

When the provider's per-minute (or per-day) window is full, the campaign fails with the cause and a
resumption is scheduled for when the window reopens. A background worker resumes it with the system
command AUTO_RESUME, which goes back ONLY to the generative step that was interrupted (previous_state),
never repeats approved steps and does not consume the person's 3 retries. Requests that can never fit
the provider limit are not scheduled.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0028_generation_resumes"
down_revision: str | None = "0027_reel_publications"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_CTX = "tenant_id = app_current_tenant()"
_READ = "(app_actor_has_role(ARRAY['viewer', 'editor', 'approver', 'admin', 'owner']) OR app_actor_is_system())"
_RULES = (
    ("AUTO_RESUME", "FALLIDA", "GENERANDO_ESTRATEGIA"),
    ("AUTO_RESUME", "FALLIDA", "GENERANDO_CONTENIDO"),
)


def upgrade() -> None:
    for command, from_state, to_state in _RULES:
        op.execute(
            "INSERT INTO campaign_transition_rules VALUES "  # noqa: S608 constant values above
            f"('{command}', '{from_state}', '{to_state}', 'system', ARRAY['system'])"
        )
    op.execute(
        """
        CREATE FUNCTION campaign_auto_resume_guard() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE c campaigns%ROWTYPE;
        BEGIN
            IF NEW.command <> 'AUTO_RESUME' THEN
                RETURN NEW;
            END IF;
            SELECT * INTO c FROM campaigns WHERE tenant_id = NEW.tenant_id AND id = NEW.campaign_id;
            IF c.previous_state IS DISTINCT FROM NEW.to_state THEN
                RAISE EXCEPTION 'camp_err:resume_not_allowed';
            END IF;
            RETURN NEW;
        END $$
        """
    )
    op.execute("REVOKE ALL ON FUNCTION campaign_auto_resume_guard() FROM PUBLIC")
    op.execute(
        "CREATE TRIGGER campaign_events_auto_resume_trg BEFORE INSERT ON campaign_events "
        "FOR EACH ROW EXECUTE FUNCTION campaign_auto_resume_guard()"
    )
    op.execute(
        """
        CREATE TABLE generation_resumes (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id uuid NOT NULL REFERENCES tenants (id) ON DELETE RESTRICT,
            campaign_id uuid NOT NULL,
            failed_version integer NOT NULL CHECK (failed_version >= 1),
            reason text NOT NULL CHECK (reason ~ '^[A-Z_]{3,40}$'),
            resume_at timestamptz NOT NULL,
            status text NOT NULL DEFAULT 'pendiente' CHECK (status IN ('pendiente', 'hecha', 'descartada')),
            outcome text CHECK (outcome IS NULL OR char_length(outcome) <= 80),
            created_at timestamptz NOT NULL DEFAULT now(),
            done_at timestamptz,
            UNIQUE (tenant_id, campaign_id, failed_version),
            FOREIGN KEY (tenant_id, campaign_id) REFERENCES campaigns (tenant_id, id) ON DELETE RESTRICT,
            CONSTRAINT generation_resumes_done CHECK ((status = 'pendiente') = (done_at IS NULL))
        )
        """
    )
    op.execute(
        "CREATE INDEX generation_resumes_due ON generation_resumes (resume_at) WHERE status = 'pendiente'"
    )
    op.execute("REVOKE ALL ON TABLE generation_resumes FROM PUBLIC, mp_app")
    op.execute("GRANT SELECT, INSERT, UPDATE ON TABLE generation_resumes TO mp_app")
    op.execute("ALTER TABLE generation_resumes ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE generation_resumes FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY generation_resumes_select ON generation_resumes FOR SELECT TO mp_app USING ({_CTX} AND {_READ})"
    )
    op.execute(
        "CREATE POLICY generation_resumes_insert ON generation_resumes FOR INSERT TO mp_app "
        f"WITH CHECK ({_CTX} AND app_actor_is_system() AND status = 'pendiente')"
    )
    op.execute(
        "CREATE POLICY generation_resumes_update ON generation_resumes FOR UPDATE TO mp_app "
        f"USING ({_CTX} AND app_actor_is_system()) WITH CHECK ({_CTX} AND app_actor_is_system())"
    )
    op.execute(
        "CREATE TRIGGER generation_resumes_no_delete BEFORE DELETE OR TRUNCATE ON generation_resumes "
        "FOR EACH STATEMENT EXECUTE FUNCTION camp_reject_change()"
    )
    op.execute("REVOKE ALL ON TABLE generation_resumes FROM mp_scheduler")
    op.execute("GRANT SELECT ON TABLE generation_resumes TO mp_scheduler")
    op.execute(
        "CREATE POLICY generation_resumes_pending ON generation_resumes FOR SELECT TO mp_scheduler "
        "USING (status = 'pendiente')"
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS generation_resumes")
    op.execute("DROP TRIGGER IF EXISTS campaign_events_auto_resume_trg ON campaign_events")
    op.execute("DROP FUNCTION IF EXISTS campaign_auto_resume_guard()")
    op.execute(
        "ALTER TABLE campaign_transition_rules DISABLE TRIGGER campaign_transition_rules_immutable"
    )
    op.execute("DELETE FROM campaign_transition_rules WHERE command = 'AUTO_RESUME'")
    op.execute(
        "ALTER TABLE campaign_transition_rules ENABLE TRIGGER campaign_transition_rules_immutable"
    )
