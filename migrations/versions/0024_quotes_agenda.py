"""Quotes (versioned, PDF rendered on demand from the immutable row, four eyes, never sent by the system) and an internal agenda.

Revision ID: 0024_quotes_agenda
Revises: 0023_whatsapp

A quote version is immutable once created (sha256 = hash of its canonical content): only its status moves. A new version of the same number
replaces the previous one. Approving needs a different person with the approver or owner role.
«enviada» only records that a PERSON sent it outside MarketPilot. The agenda is internal: nothing is
created in external calendars.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0024_quotes_agenda"
down_revision: str | None = "0023_whatsapp"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_CTX = "tenant_id = app_current_tenant()"
_READ = "app_actor_has_role(ARRAY['viewer', 'editor', 'approver', 'admin', 'owner'])"
_WRITERS = "app_actor_has_role(ARRAY['editor', 'approver', 'admin', 'owner'])"
_STATUS = "'borrador', 'aprobada', 'enviada', 'aceptada', 'rechazada', 'reemplazada'"


def _policies(table: str) -> None:
    op.execute(f"REVOKE ALL ON TABLE {table} FROM PUBLIC, mp_app")
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON TABLE {table} TO mp_app")
    op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY {table}_select ON {table} FOR SELECT TO mp_app USING ({_CTX} AND {_READ})"
    )
    op.execute(
        f"CREATE POLICY {table}_insert ON {table} FOR INSERT TO mp_app "
        f"WITH CHECK ({_CTX} AND {_WRITERS} AND created_by = app_actor_user())"
    )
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
        f"""
        CREATE TABLE crm_quotes (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id uuid NOT NULL REFERENCES tenants (id) ON DELETE RESTRICT,
            opportunity_id uuid NOT NULL,
            contact_id uuid NOT NULL,
            number integer NOT NULL CHECK (number >= 1),
            version integer NOT NULL CHECK (version >= 1),
            status text NOT NULL DEFAULT 'borrador' CHECK (status IN ({_STATUS})),
            currency text NOT NULL CHECK (currency ~ '^[A-Z]{{3}}$'),
            items jsonb NOT NULL CHECK (jsonb_typeof(items) = 'array' AND jsonb_array_length(items) BETWEEN 1 AND 30),
            subtotal numeric(14, 2) NOT NULL CHECK (subtotal >= 0),
            tax_rate numeric(5, 2) CHECK (tax_rate IS NULL OR tax_rate BETWEEN 0 AND 100),
            tax numeric(14, 2) NOT NULL CHECK (tax >= 0),
            total numeric(14, 2) NOT NULL CHECK (total = subtotal + tax),
            valid_until date NOT NULL,
            notes text NOT NULL DEFAULT '' CHECK (char_length(notes) <= 2000),
            manual_prices boolean NOT NULL,
            synthetic boolean NOT NULL DEFAULT false,
            sha256 text NOT NULL CHECK (sha256 ~ '^[0-9a-f]{{64}}$'),
            created_by uuid NOT NULL REFERENCES users (id) ON DELETE RESTRICT,
            created_at timestamptz NOT NULL DEFAULT now(),
            approved_by uuid REFERENCES users (id) ON DELETE RESTRICT,
            approved_at timestamptz,
            sent_by uuid REFERENCES users (id) ON DELETE RESTRICT,
            sent_at timestamptz,
            decided_at timestamptz,
            UNIQUE (tenant_id, id),
            UNIQUE (tenant_id, number, version),
            FOREIGN KEY (tenant_id, opportunity_id) REFERENCES crm_opportunities (tenant_id, id) ON DELETE RESTRICT,
            FOREIGN KEY (tenant_id, contact_id) REFERENCES crm_contacts (tenant_id, id) ON DELETE RESTRICT,
            CONSTRAINT quotes_four_eyes CHECK (approved_by IS NULL OR approved_by <> created_by),
            CONSTRAINT quotes_approved CHECK ((status IN ('aprobada', 'enviada', 'aceptada', 'rechazada')) <= (approved_by IS NOT NULL)),
            CONSTRAINT quotes_sent CHECK ((status IN ('enviada', 'aceptada', 'rechazada')) = (sent_at IS NOT NULL) OR status = 'reemplazada')
        )
        """
    )
    op.execute(
        "CREATE UNIQUE INDEX crm_quotes_current ON crm_quotes (tenant_id, number) WHERE status <> 'reemplazada'"
    )
    op.execute(
        """
        CREATE FUNCTION crm_quote_guard() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE
            moving text[] := ARRAY['status', 'approved_by', 'approved_at', 'sent_by', 'sent_at', 'decided_at'];
        BEGIN
            IF TG_OP = 'DELETE' THEN
                RAISE EXCEPTION 'quote_err:append_only';
            END IF;
            IF (to_jsonb(NEW) - moving) IS DISTINCT FROM (to_jsonb(OLD) - moving) THEN
                RAISE EXCEPTION 'quote_err:immutable';
            END IF;
            IF OLD.status = 'borrador' AND NEW.status = 'aprobada' THEN
                IF NOT app_actor_has_role(ARRAY['approver', 'owner'])
                   OR NEW.approved_by IS DISTINCT FROM app_actor_user() THEN
                    RAISE EXCEPTION 'quote_err:approver_required';
                END IF;
                NEW.approved_at := now();
            ELSIF OLD.status = 'aprobada' AND NEW.status = 'enviada' THEN
                IF NEW.sent_by IS DISTINCT FROM app_actor_user() THEN
                    RAISE EXCEPTION 'quote_err:sender_required';
                END IF;
                NEW.sent_at := now();
            ELSIF OLD.status = 'enviada' AND NEW.status IN ('aceptada', 'rechazada') THEN
                NEW.decided_at := now();
            ELSIF OLD.status IN ('borrador', 'aprobada', 'enviada') AND NEW.status = 'reemplazada' THEN
                NULL;
            ELSE
                RAISE EXCEPTION 'quote_err:invalid_transition';
            END IF;
            RETURN NEW;
        END $$
        """
    )
    op.execute("REVOKE ALL ON FUNCTION crm_quote_guard() FROM PUBLIC")
    _policies("crm_quotes")
    op.execute(
        "CREATE TRIGGER crm_quotes_guard_trg BEFORE UPDATE OR DELETE ON crm_quotes "
        "FOR EACH ROW EXECUTE FUNCTION crm_quote_guard()"
    )

    op.execute(
        """
        CREATE TABLE crm_appointments (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id uuid NOT NULL REFERENCES tenants (id) ON DELETE RESTRICT,
            contact_id uuid NOT NULL,
            opportunity_id uuid,
            title text NOT NULL CHECK (char_length(btrim(title)) BETWEEN 2 AND 160),
            kind text NOT NULL CHECK (kind IN ('llamada', 'videollamada', 'reunion', 'visita')),
            starts_at timestamptz NOT NULL,
            ends_at timestamptz NOT NULL,
            location text NOT NULL DEFAULT '' CHECK (char_length(location) <= 300),
            notes text NOT NULL DEFAULT '' CHECK (char_length(notes) <= 2000),
            assigned_to uuid NOT NULL REFERENCES users (id) ON DELETE RESTRICT,
            status text NOT NULL DEFAULT 'programada' CHECK (status IN ('programada', 'realizada', 'cancelada', 'no_asistio')),
            outcome text CHECK (outcome IS NULL OR char_length(btrim(outcome)) BETWEEN 2 AND 1000),
            synthetic boolean NOT NULL DEFAULT false,
            created_by uuid NOT NULL REFERENCES users (id) ON DELETE RESTRICT,
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now(),
            UNIQUE (tenant_id, id),
            FOREIGN KEY (tenant_id, contact_id) REFERENCES crm_contacts (tenant_id, id) ON DELETE RESTRICT,
            FOREIGN KEY (tenant_id, opportunity_id) REFERENCES crm_opportunities (tenant_id, id) ON DELETE RESTRICT,
            CONSTRAINT appointments_range CHECK (ends_at > starts_at AND ends_at - starts_at <= interval '8 hours'),
            CONSTRAINT appointments_outcome CHECK ((status IN ('realizada', 'no_asistio')) = (outcome IS NOT NULL))
        )
        """
    )
    op.execute(
        "CREATE INDEX crm_appointments_when ON crm_appointments (tenant_id, assigned_to, starts_at)"
    )
    _policies("crm_appointments")
    op.execute(
        "CREATE TRIGGER crm_appointments_no_delete BEFORE DELETE ON crm_appointments "
        "FOR EACH ROW EXECUTE FUNCTION camp_reject_change()"
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS crm_appointments")
    op.execute("DROP TABLE IF EXISTS crm_quotes")
    op.execute("DROP FUNCTION IF EXISTS crm_quote_guard()")
