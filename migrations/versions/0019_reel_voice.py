"""Narrated reels: voice, captions and the narration script stored with the reel.

Revision ID: 0019_reel_voice
Revises: 0018_reel_engine_versions

A silent reel and a narrated one (or two voices) can coexist for the same approved carousel.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0019_reel_voice"
down_revision: str | None = "0018_reel_engine_versions"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("ALTER TABLE creative_reels ADD COLUMN voice_key text NOT NULL DEFAULT ''")
    op.execute("ALTER TABLE creative_reels ADD COLUMN has_audio boolean NOT NULL DEFAULT false")
    op.execute("ALTER TABLE creative_reels ADD COLUMN narration jsonb NOT NULL DEFAULT '{}'::jsonb")
    op.execute(
        "ALTER TABLE creative_reels ADD CONSTRAINT reels_voice_key_len CHECK (char_length(voice_key) <= 80)"
    )
    op.execute(
        "ALTER TABLE creative_reels ADD CONSTRAINT reels_narration_object CHECK (jsonb_typeof(narration) = 'object')"
    )
    op.execute("ALTER TABLE creative_reels DROP CONSTRAINT reels_source_key")
    op.execute(
        "ALTER TABLE creative_reels ADD CONSTRAINT reels_source_key "
        "UNIQUE (tenant_id, source_render_id, engine_version, voice_key)"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE creative_reels NO FORCE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE creative_reels DISABLE TRIGGER creative_reels_guard_trg")
    op.execute("DELETE FROM creative_reels WHERE voice_key <> ''")
    op.execute("ALTER TABLE creative_reels ENABLE TRIGGER creative_reels_guard_trg")
    op.execute("ALTER TABLE creative_reels FORCE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE creative_reels DROP CONSTRAINT reels_source_key")
    op.execute(
        "ALTER TABLE creative_reels ADD CONSTRAINT reels_source_key UNIQUE (tenant_id, source_render_id, engine_version)"
    )
    op.execute("ALTER TABLE creative_reels DROP CONSTRAINT reels_narration_object")
    op.execute("ALTER TABLE creative_reels DROP CONSTRAINT reels_voice_key_len")
    op.execute("ALTER TABLE creative_reels DROP COLUMN narration")
    op.execute("ALTER TABLE creative_reels DROP COLUMN has_audio")
    op.execute("ALTER TABLE creative_reels DROP COLUMN voice_key")
