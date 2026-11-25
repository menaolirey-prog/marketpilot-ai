"""Creative kit (block 2.1): versioned brand kits and PNG ad pieces, with independent approval.

Revision ID: 0011_creative_kit
Revises: 0010_ai_core

Images are stored in the database (size-capped bytea) so tenant isolation is the same forced RLS as
the rest of the data. Rows are immutable except status/approval; the approver is never the author.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0011_creative_kit"
down_revision: str | None = "0010_ai_core"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_CTX = "tenant_id = app_current_tenant()"
_READ = "app_actor_has_role(ARRAY['viewer', 'editor', 'approver', 'admin', 'owner'])"
_WRITE = "app_actor_has_role(ARRAY['editor', 'approver', 'admin', 'owner'])"
_TABLES = ("brand_kits", "creative_pieces")
_HEX = "'^#[0-9a-f]{6}$'"


def upgrade() -> None:
    op.execute(
        f"""
        CREATE TABLE brand_kits (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id uuid NOT NULL REFERENCES tenants (id) ON DELETE RESTRICT,
            version_no integer NOT NULL,
            status text NOT NULL DEFAULT 'borrador',
            brand_name text NOT NULL,
            background text NOT NULL,
            text_color text NOT NULL,
            accent text NOT NULL,
            font text NOT NULL,
            logo bytea,
            created_by uuid NOT NULL REFERENCES users (id) ON DELETE RESTRICT,
            created_at timestamptz NOT NULL DEFAULT now(),
            approved_by uuid REFERENCES users (id) ON DELETE RESTRICT,
            approved_at timestamptz,
            CONSTRAINT brand_kits_tenant_id_key UNIQUE (tenant_id, id),
            CONSTRAINT brand_kits_version_key UNIQUE (tenant_id, version_no),
            CONSTRAINT brand_kits_status_valid CHECK (status IN ('borrador', 'aprobado', 'reemplazado')),
            CONSTRAINT brand_kits_name_len CHECK (char_length(btrim(brand_name)) BETWEEN 1 AND 60),
            CONSTRAINT brand_kits_colors CHECK (background ~ {_HEX} AND text_color ~ {_HEX} AND accent ~ {_HEX}),
            CONSTRAINT brand_kits_font_valid CHECK (font IN ('inter', 'montserrat', 'poppins', 'lora', 'playfairdisplay')),
            CONSTRAINT brand_kits_logo_size CHECK (logo IS NULL OR octet_length(logo) <= 1048576),
            CONSTRAINT brand_kits_four_eyes CHECK (approved_by IS NULL OR approved_by <> created_by),
            CONSTRAINT brand_kits_approved CHECK (status <> 'aprobado' OR approved_by IS NOT NULL)
        )
        """
    )
    op.execute(
        """
        CREATE TABLE creative_pieces (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id uuid NOT NULL,
            campaign_id uuid NOT NULL,
            artifact_id uuid NOT NULL,
            brand_kit_id uuid NOT NULL,
            render_id uuid NOT NULL,
            format text NOT NULL,
            template text NOT NULL,
            piece_ref text NOT NULL,
            slide_no integer NOT NULL,
            width integer NOT NULL,
            height integer NOT NULL,
            png bytea NOT NULL,
            sha256 text NOT NULL,
            status text NOT NULL DEFAULT 'borrador',
            created_by uuid NOT NULL REFERENCES users (id) ON DELETE RESTRICT,
            created_at timestamptz NOT NULL DEFAULT now(),
            approved_by uuid REFERENCES users (id) ON DELETE RESTRICT,
            approved_at timestamptz,
            FOREIGN KEY (tenant_id, campaign_id) REFERENCES campaigns (tenant_id, id) ON DELETE RESTRICT,
            FOREIGN KEY (tenant_id, artifact_id) REFERENCES campaign_artifacts (tenant_id, id) ON DELETE RESTRICT,
            FOREIGN KEY (tenant_id, brand_kit_id) REFERENCES brand_kits (tenant_id, id) ON DELETE RESTRICT,
            CONSTRAINT creative_slide_key UNIQUE (tenant_id, artifact_id, brand_kit_id, format, template, piece_ref, slide_no),
            CONSTRAINT creative_format_valid CHECK (format IN ('post_cuadrado', 'post_vertical', 'anuncio_horizontal', 'carrusel')),
            CONSTRAINT creative_status_valid CHECK (status IN ('borrador', 'aprobado')),
            CONSTRAINT creative_slide_range CHECK (slide_no BETWEEN 1 AND 5),
            CONSTRAINT creative_png_size CHECK (octet_length(png) BETWEEN 100 AND 3145728),
            CONSTRAINT creative_sha_format CHECK (sha256 ~ '^[0-9a-f]{64}$'),
            CONSTRAINT creative_four_eyes CHECK (approved_by IS NULL OR approved_by <> created_by),
            CONSTRAINT creative_approved CHECK ((status = 'aprobado') = (approved_by IS NOT NULL))
        )
        """
    )
    for table in _TABLES:
        op.execute(f"REVOKE ALL ON TABLE {table} FROM PUBLIC, mp_app")
        op.execute(f"GRANT SELECT, INSERT, UPDATE ON TABLE {table} TO mp_app")
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY {table}_select ON {table} FOR SELECT TO mp_app USING ({_CTX} AND {_READ})"
        )
        op.execute(
            f"CREATE POLICY {table}_insert ON {table} FOR INSERT TO mp_app WITH CHECK "
            f"({_CTX} AND {_WRITE} AND created_by = app_actor_user() AND status = 'borrador' AND approved_by IS NULL)"
        )
        op.execute(
            f"CREATE POLICY {table}_update ON {table} FOR UPDATE TO mp_app USING ({_CTX} AND {_WRITE}) "
            f"WITH CHECK ({_CTX} AND {_WRITE})"
        )
        op.execute(
            f"CREATE TRIGGER {table}_no_truncate BEFORE TRUNCATE ON {table} "
            "FOR EACH STATEMENT EXECUTE FUNCTION camp_reject_change()"
        )
    # Only status/approval may change; approval needs an approver role and is the current user.
    op.execute(
        """
        CREATE FUNCTION creative_guard() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP = 'DELETE' THEN
                RAISE EXCEPTION 'creative_err:append_only';
            END IF;
            IF (to_jsonb(NEW) - ARRAY['status', 'approved_by', 'approved_at'])
               IS DISTINCT FROM (to_jsonb(OLD) - ARRAY['status', 'approved_by', 'approved_at']) THEN
                RAISE EXCEPTION 'creative_err:immutable';
            END IF;
            IF OLD.status = 'borrador' AND NEW.status = 'aprobado' THEN
                IF NOT app_actor_has_role(ARRAY['approver', 'owner']) OR NEW.approved_by IS DISTINCT FROM app_actor_user() THEN
                    RAISE EXCEPTION 'creative_err:approver_required';
                END IF;
                NEW.approved_at := now();
            ELSIF NOT (OLD.status = 'aprobado' AND NEW.status = 'reemplazado'
                       AND NEW.approved_by IS NOT DISTINCT FROM OLD.approved_by) THEN
                RAISE EXCEPTION 'creative_err:invalid_transition';
            END IF;
            RETURN NEW;
        END $$
        """
    )
    op.execute("REVOKE ALL ON FUNCTION creative_guard() FROM PUBLIC")
    for table in _TABLES:
        op.execute(
            f"CREATE TRIGGER {table}_guard_trg BEFORE UPDATE OR DELETE ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION creative_guard()"
        )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS creative_pieces")
    op.execute("DROP TABLE IF EXISTS brand_kits")
    op.execute("DROP FUNCTION IF EXISTS creative_guard()")
