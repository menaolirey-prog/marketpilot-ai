"""One-step campaigns: the orchestrator chains strategy and content, and a person approves the whole package.

Revision ID: 0030_autopilot
Revises: 0029_resume_max_calls

`autopilot` is decided when the campaign is created and cannot be switched on later. The only new
command is a SYSTEM one (AUTO_CONTINUE) and the database only accepts it for those campaigns: from the
strategy to the content, and ONCE to rewrite content that the claim verifier blocked. It does not approve
anything: the strategy stays a draft until the person who approves the content approves both.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0030_autopilot"
down_revision: str | None = "0029_resume_max_calls"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE campaigns ADD COLUMN autopilot boolean NOT NULL DEFAULT false, "
        "ADD COLUMN event_date date"
    )
    op.execute(
        "INSERT INTO campaign_transition_rules VALUES "
        "('AUTO_CONTINUE', 'ESTRATEGIA_EN_REVISION', 'GENERANDO_CONTENIDO', 'system', ARRAY['system']), "
        "('AUTO_CONTINUE', 'CONTENIDO_BLOQUEADO', 'GENERANDO_CONTENIDO', 'system', ARRAY['system'])"
    )
    op.execute(
        """
        CREATE FUNCTION campaign_autopilot_guard() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_TABLE_NAME = 'campaigns' THEN
                RAISE EXCEPTION 'camp_err:immutable_identity';
            END IF;
            IF NOT EXISTS (
                   SELECT 1 FROM campaigns c JOIN campaign_artifacts a
                     ON a.tenant_id = c.tenant_id AND a.campaign_id = c.id
                   WHERE c.tenant_id = NEW.tenant_id AND c.id = NEW.campaign_id AND c.autopilot
                     AND a.kind = 'strategy' AND a.status = 'borrador') THEN
                RAISE EXCEPTION 'camp_err:invalid_transition';
            END IF;
            IF NEW.from_state = 'CONTENIDO_BLOQUEADO' AND EXISTS (
                   SELECT 1 FROM campaign_events e
                   WHERE e.tenant_id = NEW.tenant_id AND e.campaign_id = NEW.campaign_id
                     AND e.command = 'AUTO_CONTINUE' AND e.from_state = 'CONTENIDO_BLOQUEADO') THEN
                RAISE EXCEPTION 'camp_err:invalid_transition';
            END IF;
            RETURN NEW;
        END $$
        """
    )
    op.execute("REVOKE ALL ON FUNCTION campaign_autopilot_guard() FROM PUBLIC")
    op.execute(
        "CREATE TRIGGER campaign_events_autopilot_trg BEFORE INSERT ON campaign_events FOR EACH ROW "
        "WHEN (NEW.command = 'AUTO_CONTINUE') EXECUTE FUNCTION campaign_autopilot_guard()"
    )
    op.execute(
        "CREATE TRIGGER campaigns_autopilot_trg BEFORE UPDATE ON campaigns FOR EACH ROW "
        "WHEN (NEW.autopilot IS DISTINCT FROM OLD.autopilot OR NEW.event_date IS DISTINCT FROM OLD.event_date) "
        "EXECUTE FUNCTION campaign_autopilot_guard()"
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS campaigns_autopilot_trg ON campaigns")
    op.execute("DROP TRIGGER IF EXISTS campaign_events_autopilot_trg ON campaign_events")
    op.execute("DROP FUNCTION IF EXISTS campaign_autopilot_guard()")
    op.execute(
        "ALTER TABLE campaign_transition_rules DISABLE TRIGGER campaign_transition_rules_immutable"
    )
    op.execute("DELETE FROM campaign_transition_rules WHERE command = 'AUTO_CONTINUE'")
    op.execute(
        "ALTER TABLE campaign_transition_rules ENABLE TRIGGER campaign_transition_rules_immutable"
    )
    op.execute("ALTER TABLE campaigns DROP COLUMN event_date, DROP COLUMN autopilot")
