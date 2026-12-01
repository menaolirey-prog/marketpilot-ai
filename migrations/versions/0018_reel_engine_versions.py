"""One reel per approved carousel AND motion engine version.

Revision ID: 0018_reel_engine_versions
Revises: 0017_visual_library

A better engine can produce a new draft from the same approved carousel without asking people to
approve an identical copy. Earlier reels and their approvals are kept untouched.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0018_reel_engine_versions"
down_revision: str | None = "0017_visual_library"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("ALTER TABLE creative_reels ADD COLUMN engine_version smallint NOT NULL DEFAULT 1")
    op.execute(
        "ALTER TABLE creative_reels ADD CONSTRAINT reels_engine_version CHECK (engine_version BETWEEN 1 AND 999)"
    )
    op.execute("ALTER TABLE creative_reels DROP CONSTRAINT reels_source_key")
    op.execute(
        "ALTER TABLE creative_reels ADD CONSTRAINT reels_source_key "
        "UNIQUE (tenant_id, source_render_id, engine_version)"
    )


def downgrade() -> None:
    # Only the newer versions cannot fit the old key.
    op.execute("ALTER TABLE creative_reels NO FORCE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE creative_reels DISABLE TRIGGER creative_reels_guard_trg")
    op.execute("DELETE FROM creative_reels WHERE engine_version > 1")
    op.execute("ALTER TABLE creative_reels ENABLE TRIGGER creative_reels_guard_trg")
    op.execute("ALTER TABLE creative_reels FORCE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE creative_reels DROP CONSTRAINT reels_source_key")
    op.execute(
        "ALTER TABLE creative_reels ADD CONSTRAINT reels_source_key UNIQUE (tenant_id, source_render_id)"
    )
    op.execute("ALTER TABLE creative_reels DROP COLUMN engine_version")
