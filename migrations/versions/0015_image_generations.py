"""Registry and limits of AI image generations (Cloudflare Workers AI, free allocation only).

Revision ID: 0015_image_generations
Revises: 0014_editorial_calendar

One row per request, written BEFORE calling the provider. Only a hash of the prompt is kept. The
image itself is stored as a draft brand photo (same four-eyes approval and download).
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0015_image_generations"
down_revision: str | None = "0014_editorial_calendar"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_CTX = "tenant_id = app_current_tenant()"
_READ = "app_actor_has_role(ARRAY['viewer', 'editor', 'approver', 'admin', 'owner'])"
_WRITE = "app_actor_has_role(ARRAY['editor', 'approver', 'admin', 'owner'])"


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE image_generations (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id uuid NOT NULL,
            campaign_id uuid NOT NULL,
            piece_ref text NOT NULL,
            variant text NOT NULL,
            model text NOT NULL,
            prompt_sha256 text NOT NULL,
            neurons_estimate integer NOT NULL,
            status text NOT NULL DEFAULT 'iniciada',
            error_code text,
            photo_id uuid,
            created_by uuid NOT NULL REFERENCES users (id) ON DELETE RESTRICT,
            created_at timestamptz NOT NULL DEFAULT now(),
            finished_at timestamptz,
            FOREIGN KEY (tenant_id, campaign_id) REFERENCES campaigns (tenant_id, id) ON DELETE RESTRICT,
            FOREIGN KEY (tenant_id, photo_id) REFERENCES brand_photos (tenant_id, id) ON DELETE RESTRICT,
            CONSTRAINT image_generations_variant CHECK (variant IN ('a', 'b')),
            CONSTRAINT image_generations_status CHECK (status IN ('iniciada', 'ok', 'error')),
            CONSTRAINT image_generations_ok CHECK ((status = 'ok') = (photo_id IS NOT NULL)),
            CONSTRAINT image_generations_sha CHECK (prompt_sha256 ~ '^[0-9a-f]{64}$'),
            CONSTRAINT image_generations_error_len CHECK (char_length(coalesce(error_code, '')) <= 60)
        )
        """
    )
    op.execute("REVOKE ALL ON TABLE image_generations FROM PUBLIC, mp_app")
    op.execute("GRANT SELECT, INSERT, UPDATE ON TABLE image_generations TO mp_app")
    op.execute("ALTER TABLE image_generations ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE image_generations FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY image_generations_select ON image_generations FOR SELECT TO mp_app USING ({_CTX} AND {_READ})"
    )
    op.execute(
        f"CREATE POLICY image_generations_insert ON image_generations FOR INSERT TO mp_app WITH CHECK "
        f"({_CTX} AND {_WRITE} AND created_by = app_actor_user() AND status = 'iniciada')"
    )
    op.execute(
        f"CREATE POLICY image_generations_update ON image_generations FOR UPDATE TO mp_app "
        f"USING ({_CTX} AND {_WRITE}) WITH CHECK ({_CTX} AND {_WRITE})"
    )
    op.execute(
        """
        CREATE FUNCTION image_generations_guard() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP = 'DELETE' OR OLD.status <> 'iniciada'
               OR (to_jsonb(NEW) - ARRAY['status', 'error_code', 'photo_id', 'finished_at'])
                  IS DISTINCT FROM (to_jsonb(OLD) - ARRAY['status', 'error_code', 'photo_id', 'finished_at']) THEN
                RAISE EXCEPTION 'image_err:immutable';
            END IF;
            RETURN NEW;
        END $$
        """
    )
    op.execute("REVOKE ALL ON FUNCTION image_generations_guard() FROM PUBLIC")
    op.execute(
        "CREATE TRIGGER image_generations_guard_trg BEFORE UPDATE OR DELETE ON image_generations "
        "FOR EACH ROW EXECUTE FUNCTION image_generations_guard()"
    )
    op.execute(
        "CREATE TRIGGER image_generations_no_truncate BEFORE TRUNCATE ON image_generations "
        "FOR EACH STATEMENT EXECUTE FUNCTION camp_reject_change()"
    )
    # The account-wide daily counter reuses the provider quota table.
    op.execute("ALTER TABLE llm_provider_usage DROP CONSTRAINT provider_usage_provider_valid")
    op.execute(
        "ALTER TABLE llm_provider_usage ADD CONSTRAINT provider_usage_provider_valid "
        "CHECK (provider IN ('groq', 'gemini', 'cloudflare'))"
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS image_generations")
    op.execute("DROP FUNCTION IF EXISTS image_generations_guard()")
    op.execute("DELETE FROM llm_provider_usage WHERE provider = 'cloudflare'")
    op.execute("ALTER TABLE llm_provider_usage DROP CONSTRAINT provider_usage_provider_valid")
    op.execute(
        "ALTER TABLE llm_provider_usage ADD CONSTRAINT provider_usage_provider_valid "
        "CHECK (provider IN ('groq', 'gemini'))"
    )
