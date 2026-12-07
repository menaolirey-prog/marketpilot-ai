"""Reels in the editorial calendar: a publication may carry an approved reel (video).

Revision ID: 0027_reel_publications
Revises: 0026_social

The reel must be approved, not discarded and made from the same approved carousel (render_id) of the
same company; LinkedIn video is not supported by the adapter, so reels go only to Instagram/Facebook.
One carousel post AND one reel per source and channel, each published at most once.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0027_reel_publications"
down_revision: str | None = "0026_social"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_ACTIVE = "('programada', 'enviando', 'publicada', 'revisar')"


def upgrade() -> None:
    op.execute(
        "ALTER TABLE publications ADD COLUMN reel_id uuid REFERENCES creative_reels (id) ON DELETE RESTRICT"
    )
    op.execute(
        "ALTER TABLE publications ADD CONSTRAINT publications_reel_channel "
        "CHECK (reel_id IS NULL OR channel IN ('instagram', 'facebook'))"
    )
    op.execute("DROP INDEX publications_once")
    op.execute(
        "CREATE UNIQUE INDEX publications_once ON publications (tenant_id, render_id, channel, (reel_id IS NOT NULL)) "
        f"WHERE status IN {_ACTIVE}"
    )
    op.execute(
        """
        CREATE FUNCTION publication_reel_guard() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE
            r record;
        BEGIN
            IF NEW.reel_id IS NULL THEN
                RETURN NEW;
            END IF;
            SELECT tenant_id, status, source_render_id,
                   EXISTS (SELECT 1 FROM reel_discards d WHERE d.reel_id = creative_reels.id) AS discarded
              INTO r FROM creative_reels WHERE id = NEW.reel_id;
            IF r IS NULL OR r.tenant_id <> NEW.tenant_id OR r.status <> 'aprobado' OR r.discarded
               OR r.source_render_id <> NEW.render_id THEN
                RAISE EXCEPTION 'publication_err:reel_not_approved';
            END IF;
            RETURN NEW;
        END $$
        """
    )
    op.execute("REVOKE ALL ON FUNCTION publication_reel_guard() FROM PUBLIC")
    op.execute(
        "CREATE TRIGGER publications_reel_guard_trg BEFORE INSERT ON publications "
        "FOR EACH ROW EXECUTE FUNCTION publication_reel_guard()"
    )


def downgrade() -> None:
    # The old schema cannot represent reel publications: they are removed when going back.
    op.execute("ALTER TABLE publications DISABLE TRIGGER publications_guard_trg")
    op.execute("ALTER TABLE publications DISABLE TRIGGER publications_history_trg")
    op.execute("ALTER TABLE publication_events DISABLE TRIGGER USER")
    op.execute(
        "DELETE FROM publication_events WHERE publication_id IN (SELECT id FROM publications WHERE reel_id IS NOT NULL)"
    )
    op.execute("DELETE FROM publications WHERE reel_id IS NOT NULL")
    op.execute("ALTER TABLE publication_events ENABLE TRIGGER USER")
    op.execute("ALTER TABLE publications ENABLE TRIGGER publications_history_trg")
    op.execute("ALTER TABLE publications ENABLE TRIGGER publications_guard_trg")
    op.execute("DROP TRIGGER publications_reel_guard_trg ON publications")
    op.execute("DROP FUNCTION publication_reel_guard()")
    op.execute("DROP INDEX publications_once")
    op.execute(
        "CREATE UNIQUE INDEX publications_once ON publications (tenant_id, render_id, channel) "
        f"WHERE status IN {_ACTIVE}"
    )
    op.execute("ALTER TABLE publications DROP CONSTRAINT publications_reel_channel")
    op.execute("ALTER TABLE publications DROP COLUMN reel_id")
