"""Vertical MP4 reels (block 2.2) built from an approved carousel render.

Revision ID: 0012_creative_reels
Revises: 0011_creative_kit

Same rules as creative_pieces: forced RLS, immutable except status/approval, four eyes.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0012_creative_reels"
down_revision: str | None = "0011_creative_kit"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_CTX = "tenant_id = app_current_tenant()"
_READ = "app_actor_has_role(ARRAY['viewer', 'editor', 'approver', 'admin', 'owner'])"
_WRITE = "app_actor_has_role(ARRAY['editor', 'approver', 'admin', 'owner'])"


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE creative_reels (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id uuid NOT NULL,
            campaign_id uuid NOT NULL,
            artifact_id uuid NOT NULL,
            brand_kit_id uuid NOT NULL,
            source_render_id uuid NOT NULL,
            width integer NOT NULL,
            height integer NOT NULL,
            duration_ms integer NOT NULL,
            storyboard jsonb NOT NULL,
            mp4 bytea NOT NULL,
            sha256 text NOT NULL,
            status text NOT NULL DEFAULT 'borrador',
            created_by uuid NOT NULL REFERENCES users (id) ON DELETE RESTRICT,
            created_at timestamptz NOT NULL DEFAULT now(),
            approved_by uuid REFERENCES users (id) ON DELETE RESTRICT,
            approved_at timestamptz,
            FOREIGN KEY (tenant_id, campaign_id) REFERENCES campaigns (tenant_id, id) ON DELETE RESTRICT,
            FOREIGN KEY (tenant_id, artifact_id) REFERENCES campaign_artifacts (tenant_id, id) ON DELETE RESTRICT,
            FOREIGN KEY (tenant_id, brand_kit_id) REFERENCES brand_kits (tenant_id, id) ON DELETE RESTRICT,
            CONSTRAINT reels_source_key UNIQUE (tenant_id, source_render_id),
            CONSTRAINT reels_size CHECK (width = 720 AND height = 1280),
            CONSTRAINT reels_duration CHECK (duration_ms BETWEEN 15000 AND 30000),
            CONSTRAINT reels_storyboard CHECK (jsonb_typeof(storyboard) = 'array'),
            CONSTRAINT reels_mp4_size CHECK (octet_length(mp4) BETWEEN 1000 AND 10485760),
            CONSTRAINT reels_sha CHECK (sha256 ~ '^[0-9a-f]{64}$'),
            CONSTRAINT reels_status CHECK (status IN ('borrador', 'aprobado')),
            CONSTRAINT reels_four_eyes CHECK (approved_by IS NULL OR approved_by <> created_by),
            CONSTRAINT reels_approved CHECK ((status = 'aprobado') = (approved_by IS NOT NULL))
        )
        """
    )
    op.execute("REVOKE ALL ON TABLE creative_reels FROM PUBLIC, mp_app")
    op.execute("GRANT SELECT, INSERT, UPDATE ON TABLE creative_reels TO mp_app")
    op.execute("ALTER TABLE creative_reels ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE creative_reels FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY creative_reels_select ON creative_reels FOR SELECT TO mp_app USING ({_CTX} AND {_READ})"
    )
    op.execute(
        f"CREATE POLICY creative_reels_insert ON creative_reels FOR INSERT TO mp_app WITH CHECK "
        f"({_CTX} AND {_WRITE} AND created_by = app_actor_user() AND status = 'borrador' AND approved_by IS NULL)"
    )
    op.execute(
        f"CREATE POLICY creative_reels_update ON creative_reels FOR UPDATE TO mp_app "
        f"USING ({_CTX} AND {_WRITE}) WITH CHECK ({_CTX} AND {_WRITE})"
    )
    op.execute(
        "CREATE TRIGGER creative_reels_no_truncate BEFORE TRUNCATE ON creative_reels "
        "FOR EACH STATEMENT EXECUTE FUNCTION camp_reject_change()"
    )
    op.execute(
        "CREATE TRIGGER creative_reels_guard_trg BEFORE UPDATE OR DELETE ON creative_reels "
        "FOR EACH ROW EXECUTE FUNCTION creative_guard()"
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS creative_reels")
