"""Visual library: licence metadata, rejection/withdrawal history, chosen design and extra photos.

Revision ID: 0017_visual_library
Revises: 0016_content_versions

A rejected or withdrawn photo can never be used again: the database refuses new pieces, piece
approvals and new publications that would use it. Existing files and history are kept.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0017_visual_library"
down_revision: str | None = "0016_content_versions"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_CTX = "tenant_id = app_current_tenant()"
_READ = "(app_actor_has_role(ARRAY['viewer', 'editor', 'approver', 'admin', 'owner']) OR app_actor_is_system())"
_WRITERS = "app_actor_has_role(ARRAY['editor', 'approver', 'admin', 'owner'])"
_APPROVERS = "app_actor_has_role(ARRAY['approver', 'owner'])"
_OLD_KEY = "tenant_id, artifact_id, brand_kit_id, format, template, piece_ref, slide_no, photo_id"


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
    op.execute(
        """
        CREATE TABLE photo_details (
            tenant_id uuid NOT NULL,
            photo_id uuid NOT NULL,
            source text NOT NULL,
            author text NOT NULL DEFAULT '',
            source_url text NOT NULL DEFAULT '',
            license_name text NOT NULL,
            license_terms text NOT NULL DEFAULT '',
            commercial_use boolean NOT NULL,
            no_watermark boolean NOT NULL,
            topic text NOT NULL DEFAULT '',
            sector text NOT NULL DEFAULT '',
            style text NOT NULL DEFAULT '',
            campaign_id uuid,
            created_by uuid NOT NULL REFERENCES users (id) ON DELETE RESTRICT,
            created_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (tenant_id, photo_id),
            FOREIGN KEY (tenant_id, photo_id) REFERENCES brand_photos (tenant_id, id) ON DELETE RESTRICT,
            FOREIGN KEY (tenant_id, campaign_id) REFERENCES campaigns (tenant_id, id) ON DELETE RESTRICT,
            CONSTRAINT photo_details_source CHECK (source IN ('pexels', 'unsplash', 'pixabay', 'propia', 'otra')),
            CONSTRAINT photo_details_usable CHECK (commercial_use AND no_watermark),
            CONSTRAINT photo_details_lengths CHECK (char_length(license_name) BETWEEN 2 AND 120
                AND char_length(author) <= 160 AND char_length(source_url) <= 500
                AND char_length(license_terms) <= 600 AND char_length(topic) <= 120
                AND char_length(sector) <= 80 AND char_length(style) <= 80)
        )
        """
    )
    _secure("photo_details", f"{_WRITERS} AND created_by = app_actor_user()")
    op.execute(
        """
        CREATE TABLE photo_events (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id uuid NOT NULL,
            photo_id uuid NOT NULL,
            event text NOT NULL,
            reason text NOT NULL,
            actor uuid NOT NULL REFERENCES users (id) ON DELETE RESTRICT,
            created_at timestamptz NOT NULL DEFAULT now(),
            FOREIGN KEY (tenant_id, photo_id) REFERENCES brand_photos (tenant_id, id) ON DELETE RESTRICT,
            CONSTRAINT photo_events_one_block UNIQUE (tenant_id, photo_id),
            CONSTRAINT photo_events_event CHECK (event IN ('rechazada', 'retirada')),
            CONSTRAINT photo_events_reason CHECK (char_length(btrim(reason)) BETWEEN 3 AND 300)
        )
        """
    )
    _secure("photo_events", f"{_APPROVERS} AND actor = app_actor_user()")

    op.execute("ALTER TABLE creative_pieces ADD COLUMN design text NOT NULL DEFAULT ''")
    op.execute(
        "ALTER TABLE creative_pieces ADD COLUMN extra_photo_ids uuid[] NOT NULL DEFAULT '{}'"
    )
    op.execute(
        "ALTER TABLE creative_pieces ADD CONSTRAINT creative_design_len CHECK (char_length(design) <= 80)"
    )
    op.execute(
        "ALTER TABLE creative_pieces ADD CONSTRAINT creative_extra_photos CHECK (cardinality(extra_photo_ids) <= 4)"
    )
    op.execute("ALTER TABLE creative_pieces DROP CONSTRAINT creative_slide_key")
    op.execute(
        "ALTER TABLE creative_pieces ADD CONSTRAINT creative_slide_key "
        f"UNIQUE NULLS NOT DISTINCT ({_OLD_KEY}, design, extra_photo_ids)"
    )

    op.execute(
        """
        CREATE FUNCTION photos_blocked(ids uuid[]) RETURNS boolean LANGUAGE sql STABLE AS $$
            SELECT EXISTS (SELECT 1 FROM photo_events e WHERE e.photo_id = ANY (ids))
        $$
        """
    )
    op.execute(
        """
        CREATE FUNCTION creative_photos_usable() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF (TG_OP = 'INSERT' OR (NEW.status = 'aprobado' AND OLD.status <> 'aprobado'))
               AND photos_blocked(array_append(NEW.extra_photo_ids, NEW.photo_id)) THEN
                RAISE EXCEPTION 'photo_err:blocked';
            END IF;
            RETURN NEW;
        END $$
        """
    )
    op.execute(
        """
        CREATE FUNCTION publication_photos_usable() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF EXISTS (SELECT 1 FROM creative_pieces p WHERE p.render_id = NEW.render_id
                       AND photos_blocked(array_append(p.extra_photo_ids, p.photo_id))) THEN
                RAISE EXCEPTION 'photo_err:blocked';
            END IF;
            RETURN NEW;
        END $$
        """
    )
    # Read-only and subject to the caller's RLS: the application role needs it, directly and from
    # the triggers.
    op.execute("REVOKE ALL ON FUNCTION photos_blocked(uuid[]) FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION photos_blocked(uuid[]) TO mp_app")
    for function in ("creative_photos_usable", "publication_photos_usable"):
        op.execute(f"REVOKE ALL ON FUNCTION {function}() FROM PUBLIC")
    op.execute(
        "CREATE TRIGGER creative_photos_usable_trg BEFORE INSERT OR UPDATE ON creative_pieces "
        "FOR EACH ROW EXECUTE FUNCTION creative_photos_usable()"
    )
    op.execute(
        "CREATE TRIGGER publication_photos_usable_trg BEFORE INSERT ON publications "
        "FOR EACH ROW EXECUTE FUNCTION publication_photos_usable()"
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS publication_photos_usable_trg ON publications")
    op.execute("DROP TRIGGER IF EXISTS creative_photos_usable_trg ON creative_pieces")
    for function in (
        "publication_photos_usable()",
        "creative_photos_usable()",
        "photos_blocked(uuid[])",
    ):
        op.execute(f"DROP FUNCTION IF EXISTS {function}")
    op.execute("ALTER TABLE creative_pieces DROP CONSTRAINT creative_slide_key")
    # Pieces that only differ by design or extra photos cannot fit the old key.
    op.execute("ALTER TABLE creative_pieces NO FORCE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE creative_pieces DISABLE TRIGGER creative_pieces_guard_trg")
    op.execute("DELETE FROM creative_pieces WHERE design <> '' OR cardinality(extra_photo_ids) > 0")
    op.execute("ALTER TABLE creative_pieces ENABLE TRIGGER creative_pieces_guard_trg")
    op.execute("ALTER TABLE creative_pieces FORCE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE creative_pieces DROP COLUMN design")
    op.execute("ALTER TABLE creative_pieces DROP COLUMN extra_photo_ids")
    op.execute(
        f"ALTER TABLE creative_pieces ADD CONSTRAINT creative_slide_key UNIQUE NULLS NOT DISTINCT ({_OLD_KEY})"
    )
    op.execute("DROP TABLE IF EXISTS photo_events")
    op.execute("DROP TABLE IF EXISTS photo_details")
