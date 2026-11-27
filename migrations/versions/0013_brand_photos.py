"""Corporate photos for ad pieces, with provenance, rights confirmation and independent approval.

Revision ID: 0013_brand_photos
Revises: 0012_creative_reels
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0013_brand_photos"
down_revision: str | None = "0012_creative_reels"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_CTX = "tenant_id = app_current_tenant()"
_READ = "app_actor_has_role(ARRAY['viewer', 'editor', 'approver', 'admin', 'owner'])"
_WRITE = "app_actor_has_role(ARRAY['editor', 'approver', 'admin', 'owner'])"
_OLD_KEY = "tenant_id, artifact_id, brand_kit_id, format, template, piece_ref, slide_no"


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE brand_photos (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id uuid NOT NULL REFERENCES tenants (id) ON DELETE RESTRICT,
            title text NOT NULL,
            provenance text NOT NULL,
            rights_confirmed boolean NOT NULL,
            image bytea NOT NULL,
            width integer NOT NULL,
            height integer NOT NULL,
            sha256 text NOT NULL,
            status text NOT NULL DEFAULT 'borrador',
            created_by uuid NOT NULL REFERENCES users (id) ON DELETE RESTRICT,
            created_at timestamptz NOT NULL DEFAULT now(),
            approved_by uuid REFERENCES users (id) ON DELETE RESTRICT,
            approved_at timestamptz,
            CONSTRAINT brand_photos_tenant_id_key UNIQUE (tenant_id, id),
            CONSTRAINT brand_photos_content_key UNIQUE (tenant_id, sha256),
            CONSTRAINT brand_photos_title_len CHECK (char_length(btrim(title)) BETWEEN 1 AND 120),
            CONSTRAINT brand_photos_provenance_len CHECK (char_length(btrim(provenance)) BETWEEN 5 AND 500),
            CONSTRAINT brand_photos_rights CHECK (rights_confirmed),
            CONSTRAINT brand_photos_size CHECK (octet_length(image) BETWEEN 100 AND 2097152),
            CONSTRAINT brand_photos_sha CHECK (sha256 ~ '^[0-9a-f]{64}$'),
            CONSTRAINT brand_photos_status CHECK (status IN ('borrador', 'aprobado')),
            CONSTRAINT brand_photos_four_eyes CHECK (approved_by IS NULL OR approved_by <> created_by),
            CONSTRAINT brand_photos_approved CHECK ((status = 'aprobado') = (approved_by IS NOT NULL))
        )
        """
    )
    op.execute("REVOKE ALL ON TABLE brand_photos FROM PUBLIC, mp_app")
    op.execute("GRANT SELECT, INSERT, UPDATE ON TABLE brand_photos TO mp_app")
    op.execute("ALTER TABLE brand_photos ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE brand_photos FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY brand_photos_select ON brand_photos FOR SELECT TO mp_app USING ({_CTX} AND {_READ})"
    )
    op.execute(
        f"CREATE POLICY brand_photos_insert ON brand_photos FOR INSERT TO mp_app WITH CHECK "
        f"({_CTX} AND {_WRITE} AND created_by = app_actor_user() AND status = 'borrador' AND approved_by IS NULL)"
    )
    op.execute(
        f"CREATE POLICY brand_photos_update ON brand_photos FOR UPDATE TO mp_app "
        f"USING ({_CTX} AND {_WRITE}) WITH CHECK ({_CTX} AND {_WRITE})"
    )
    op.execute(
        "CREATE TRIGGER brand_photos_no_truncate BEFORE TRUNCATE ON brand_photos "
        "FOR EACH STATEMENT EXECUTE FUNCTION camp_reject_change()"
    )
    op.execute(
        "CREATE TRIGGER brand_photos_guard_trg BEFORE UPDATE OR DELETE ON brand_photos "
        "FOR EACH ROW EXECUTE FUNCTION creative_guard()"
    )
    op.execute("ALTER TABLE creative_pieces ADD COLUMN photo_id uuid")
    op.execute(
        "ALTER TABLE creative_pieces ADD CONSTRAINT creative_photo_fk FOREIGN KEY (tenant_id, photo_id) "
        "REFERENCES brand_photos (tenant_id, id) ON DELETE RESTRICT"
    )
    op.execute("ALTER TABLE creative_pieces DROP CONSTRAINT creative_slide_key")
    op.execute(
        "ALTER TABLE creative_pieces ADD CONSTRAINT creative_slide_key "
        f"UNIQUE NULLS NOT DISTINCT ({_OLD_KEY}, photo_id)"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE creative_pieces DROP CONSTRAINT creative_slide_key")
    # Reverting the feature removes only the pieces rendered with a photo (the old key cannot hold
    # them). The owner needs RLS not forced and the append-only guard paused for this one statement.
    op.execute("ALTER TABLE creative_pieces NO FORCE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE creative_pieces DISABLE TRIGGER creative_pieces_guard_trg")
    op.execute("DELETE FROM creative_pieces WHERE photo_id IS NOT NULL")
    op.execute("ALTER TABLE creative_pieces ENABLE TRIGGER creative_pieces_guard_trg")
    op.execute("ALTER TABLE creative_pieces FORCE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE creative_pieces ADD CONSTRAINT creative_slide_key UNIQUE ({_OLD_KEY})")
    op.execute("ALTER TABLE creative_pieces DROP CONSTRAINT creative_photo_fk")
    op.execute("ALTER TABLE creative_pieces DROP COLUMN photo_id")
    op.execute("DROP TABLE IF EXISTS brand_photos")
