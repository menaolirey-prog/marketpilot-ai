"""CRM: contacts, opportunities (pipeline) and an append-only activity history.

Revision ID: 0022_crm
Revises: 0021_trends

One contact per phone and per e-mail inside a company; one OPEN opportunity per contact and title.
A lost opportunity needs a reason. History is append-only. Synthetic records are labelled as such.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0022_crm"
down_revision: str | None = "0021_trends"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_CTX = "tenant_id = app_current_tenant()"
_READ = "(app_actor_has_role(ARRAY['viewer', 'editor', 'approver', 'admin', 'owner']) OR app_actor_is_system())"
_WRITERS = "app_actor_has_role(ARRAY['editor', 'approver', 'admin', 'owner'])"
STAGES = "'nuevo', 'calificado', 'propuesta', 'negociacion', 'ganado', 'perdido'"


def _policies(table: str, update: bool) -> None:
    grants = "SELECT, INSERT, UPDATE" if update else "SELECT, INSERT"
    op.execute(f"REVOKE ALL ON TABLE {table} FROM PUBLIC, mp_app")
    op.execute(f"GRANT {grants} ON TABLE {table} TO mp_app")
    op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY {table}_select ON {table} FOR SELECT TO mp_app USING ({_CTX} AND {_READ})"
    )
    op.execute(
        f"CREATE POLICY {table}_insert ON {table} FOR INSERT TO mp_app "
        f"WITH CHECK ({_CTX} AND {_WRITERS} AND created_by = app_actor_user())"
    )
    if update:
        op.execute(
            f"CREATE POLICY {table}_update ON {table} FOR UPDATE TO mp_app "
            f"USING ({_CTX} AND {_WRITERS}) WITH CHECK ({_CTX} AND {_WRITERS})"
        )
    op.execute(
        f"CREATE TRIGGER {table}_no_truncate BEFORE TRUNCATE ON {table} "
        "FOR EACH STATEMENT EXECUTE FUNCTION camp_reject_change()"
    )


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE crm_contacts (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id uuid NOT NULL REFERENCES tenants (id) ON DELETE RESTRICT,
            name text NOT NULL CHECK (char_length(btrim(name)) BETWEEN 1 AND 120),
            email text CHECK (email IS NULL OR (char_length(email) <= 200 AND email LIKE '%_@_%.__%')),
            phone text CHECK (phone IS NULL OR phone ~ '^\\+[1-9][0-9]{7,14}$'),
            organization text NOT NULL DEFAULT '' CHECK (char_length(organization) <= 160),
            source text NOT NULL CHECK (source IN ('manual', 'whatsapp', 'sandbox', 'importacion', 'campana')),
            campaign_id uuid,
            consent text NOT NULL DEFAULT 'desconocido' CHECK (consent IN ('desconocido', 'otorgado', 'rechazado')),
            synthetic boolean NOT NULL DEFAULT false,
            conversation_id uuid,
            created_by uuid NOT NULL REFERENCES users (id) ON DELETE RESTRICT,
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now(),
            UNIQUE (tenant_id, id),
            FOREIGN KEY (tenant_id, campaign_id) REFERENCES campaigns (tenant_id, id) ON DELETE RESTRICT,
            FOREIGN KEY (tenant_id, conversation_id) REFERENCES sandbox_conversations (tenant_id, id) ON DELETE RESTRICT
        )
        """
    )
    op.execute(
        "CREATE UNIQUE INDEX crm_contacts_phone ON crm_contacts (tenant_id, phone) WHERE phone IS NOT NULL"
    )
    op.execute(
        "CREATE UNIQUE INDEX crm_contacts_email ON crm_contacts (tenant_id, lower(email)) WHERE email IS NOT NULL"
    )
    op.execute(
        "CREATE UNIQUE INDEX crm_contacts_conversation ON crm_contacts (tenant_id, conversation_id) "
        "WHERE conversation_id IS NOT NULL"
    )
    _policies("crm_contacts", update=True)
    op.execute(
        f"""
        CREATE TABLE crm_opportunities (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id uuid NOT NULL,
            contact_id uuid NOT NULL,
            title text NOT NULL CHECK (char_length(btrim(title)) BETWEEN 2 AND 160),
            stage text NOT NULL DEFAULT 'nuevo' CHECK (stage IN ({STAGES})),
            offer text NOT NULL DEFAULT '' CHECK (char_length(offer) <= 200),
            value_amount numeric(14, 2) CHECK (value_amount IS NULL OR value_amount >= 0),
            value_currency text CHECK (value_currency IS NULL OR value_currency ~ '^[A-Z]{{3}}$'),
            owner_id uuid REFERENCES users (id) ON DELETE RESTRICT,
            lost_reason text CHECK (lost_reason IS NULL OR char_length(btrim(lost_reason)) BETWEEN 3 AND 300),
            campaign_id uuid,
            synthetic boolean NOT NULL DEFAULT false,
            created_by uuid NOT NULL REFERENCES users (id) ON DELETE RESTRICT,
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now(),
            closed_at timestamptz,
            UNIQUE (tenant_id, id),
            FOREIGN KEY (tenant_id, contact_id) REFERENCES crm_contacts (tenant_id, id) ON DELETE RESTRICT,
            FOREIGN KEY (tenant_id, campaign_id) REFERENCES campaigns (tenant_id, id) ON DELETE RESTRICT,
            CONSTRAINT crm_lost_reason CHECK ((stage = 'perdido') = (lost_reason IS NOT NULL)),
            CONSTRAINT crm_value_currency CHECK ((value_amount IS NULL) = (value_currency IS NULL)),
            CONSTRAINT crm_closed CHECK ((stage IN ('ganado', 'perdido')) = (closed_at IS NOT NULL))
        )
        """
    )
    op.execute(
        "CREATE UNIQUE INDEX crm_opportunities_open ON crm_opportunities (tenant_id, contact_id, lower(title)) "
        "WHERE stage NOT IN ('ganado', 'perdido')"
    )
    _policies("crm_opportunities", update=True)
    op.execute(
        """
        CREATE TABLE crm_activities (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id uuid NOT NULL,
            contact_id uuid NOT NULL,
            opportunity_id uuid,
            kind text NOT NULL CHECK (kind IN ('nota', 'llamada', 'reunion', 'mensaje', 'seguimiento',
                                               'seguimiento_hecho', 'cambio_etapa', 'sistema')),
            body text NOT NULL CHECK (char_length(btrim(body)) BETWEEN 1 AND 2000),
            due_at timestamptz,
            ref_id uuid,
            created_by uuid NOT NULL REFERENCES users (id) ON DELETE RESTRICT,
            created_at timestamptz NOT NULL DEFAULT now(),
            FOREIGN KEY (tenant_id, contact_id) REFERENCES crm_contacts (tenant_id, id) ON DELETE RESTRICT,
            FOREIGN KEY (tenant_id, opportunity_id) REFERENCES crm_opportunities (tenant_id, id) ON DELETE RESTRICT,
            CONSTRAINT crm_followup_due CHECK ((kind = 'seguimiento') = (due_at IS NOT NULL)),
            CONSTRAINT crm_done_ref CHECK ((kind = 'seguimiento_hecho') = (ref_id IS NOT NULL))
        )
        """
    )
    op.execute(
        "CREATE INDEX crm_activities_contact ON crm_activities (contact_id, created_at DESC)"
    )
    _policies("crm_activities", update=False)
    op.execute(
        "CREATE TRIGGER crm_activities_append_only BEFORE UPDATE OR DELETE ON crm_activities "
        "FOR EACH ROW EXECUTE FUNCTION camp_reject_change()"
    )
    for table in ("crm_contacts", "crm_opportunities"):
        op.execute(
            f"CREATE TRIGGER {table}_no_delete BEFORE DELETE ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION camp_reject_change()"
        )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS crm_activities")
    op.execute("DROP TABLE IF EXISTS crm_opportunities")
    op.execute("DROP TABLE IF EXISTS crm_contacts")
