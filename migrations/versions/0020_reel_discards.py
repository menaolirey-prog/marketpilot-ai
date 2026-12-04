"""Discarded reels (kept, never approvable) and narrated reels of up to 45 seconds.

Revision ID: 0020_reel_discards
Revises: 0019_reel_voice
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0020_reel_discards"
down_revision: str | None = "0019_reel_voice"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_CTX = "tenant_id = app_current_tenant()"
_READ = "(app_actor_has_role(ARRAY['viewer', 'editor', 'approver', 'admin', 'owner']) OR app_actor_is_system())"
_WRITERS = "app_actor_has_role(ARRAY['editor', 'approver', 'admin', 'owner'])"


def _secure(table: str, insert_check: str) -> None:
    op.execute(f"REVOKE ALL ON TABLE {table} FROM PUBLIC, mp_app")
    op.execute(f"GRANT SELECT, INSERT ON TABLE {table} TO mp_app")
    op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY {table}_select ON {table} FOR SELECT TO mp_app USING ({_CTX} AND {_READ})"
    )
    op.execute(
        f"CREATE POLICY {table}_insert ON {table} FOR INSERT TO mp_app WITH CHECK ({_CTX} AND {insert_check})"
    )
    op.execute(
        f"CREATE TRIGGER {table}_append_only BEFORE UPDATE OR DELETE ON {table} "
        "FOR EACH ROW EXECUTE FUNCTION camp_reject_change()"
    )
    op.execute(
        f"CREATE TRIGGER {table}_no_truncate BEFORE TRUNCATE ON {table} "
        "FOR EACH STATEMENT EXECUTE FUNCTION camp_reject_change()"
    )


def upgrade() -> None:
    op.execute("ALTER TABLE creative_reels DROP CONSTRAINT reels_duration")
    op.execute(
        "ALTER TABLE creative_reels ADD CONSTRAINT reels_duration CHECK "
        "(duration_ms BETWEEN 15000 AND CASE WHEN has_audio THEN 45000 ELSE 30000 END)"
    )
    op.execute(
        """
        CREATE TABLE reel_discards (
            tenant_id uuid NOT NULL,
            reel_id uuid NOT NULL REFERENCES creative_reels (id) ON DELETE RESTRICT,
            reason text NOT NULL,
            actor uuid NOT NULL REFERENCES users (id) ON DELETE RESTRICT,
            created_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (tenant_id, reel_id),
            CONSTRAINT reel_discards_reason CHECK (char_length(btrim(reason)) BETWEEN 3 AND 300)
        )
        """
    )
    _secure(
        "reel_discards",
        f"{_WRITERS} AND actor = app_actor_user() AND EXISTS "  # noqa: S608
        "(SELECT 1 FROM creative_reels r WHERE r.id = reel_id AND r.tenant_id = reel_discards.tenant_id)",
    )
    op.execute(
        """
        CREATE FUNCTION reel_not_discarded() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.status = 'aprobado' AND OLD.status <> 'aprobado'
               AND EXISTS (SELECT 1 FROM reel_discards d WHERE d.reel_id = NEW.id) THEN
                RAISE EXCEPTION 'reel_err:discarded';
            END IF;
            RETURN NEW;
        END $$
        """
    )
    op.execute("REVOKE ALL ON FUNCTION reel_not_discarded() FROM PUBLIC")
    op.execute(
        "CREATE TRIGGER reel_not_discarded_trg BEFORE UPDATE ON creative_reels "
        "FOR EACH ROW EXECUTE FUNCTION reel_not_discarded()"
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS reel_not_discarded_trg ON creative_reels")
    op.execute("DROP FUNCTION IF EXISTS reel_not_discarded()")
    op.execute("DROP TABLE IF EXISTS reel_discards")
    op.execute("ALTER TABLE creative_reels DROP CONSTRAINT reels_duration")
    op.execute("ALTER TABLE creative_reels NO FORCE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE creative_reels DISABLE TRIGGER creative_reels_guard_trg")
    op.execute("DELETE FROM creative_reels WHERE duration_ms > 30000")
    op.execute("ALTER TABLE creative_reels ENABLE TRIGGER creative_reels_guard_trg")
    op.execute("ALTER TABLE creative_reels FORCE ROW LEVEL SECURITY")
    op.execute(
        "ALTER TABLE creative_reels ADD CONSTRAINT reels_duration CHECK (duration_ms BETWEEN 15000 AND 30000)"
    )
