"""WhatsApp Business Cloud API inbox: the connected number and real (or simulated) conversations.

Revision ID: 0023_whatsapp
Revises: 0022_crm

Conversations now come from two channels: the synthetic sandbox and WhatsApp. A WhatsApp message is
received by a signed webhook (no user), so its conversation may have no creator. Each provider message
is stored once (deduplicated by its WhatsApp id). Replies stay drafts: nothing is sent from here.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0023_whatsapp"
down_revision: str | None = "0022_crm"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_CTX = "tenant_id = app_current_tenant()"
_READ = "(app_actor_has_role(ARRAY['viewer', 'editor', 'approver', 'admin', 'owner']) OR app_actor_is_system())"
_ADMINS = "app_actor_has_role(ARRAY['admin', 'owner'])"


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE whatsapp_accounts (
            tenant_id uuid PRIMARY KEY REFERENCES tenants (id) ON DELETE RESTRICT,
            phone_number_id text NOT NULL UNIQUE CHECK (phone_number_id ~ '^[0-9]{5,30}$'),
            display_phone text NOT NULL DEFAULT '' CHECK (char_length(display_phone) <= 30),
            mode text NOT NULL DEFAULT 'borrador' CHECK (mode = 'borrador'),
            active boolean NOT NULL DEFAULT true,
            created_by uuid NOT NULL REFERENCES users (id) ON DELETE RESTRICT,
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    op.execute("REVOKE ALL ON TABLE whatsapp_accounts FROM PUBLIC, mp_app")
    op.execute("GRANT SELECT, INSERT, UPDATE ON TABLE whatsapp_accounts TO mp_app")
    op.execute("ALTER TABLE whatsapp_accounts ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE whatsapp_accounts FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY whatsapp_accounts_select ON whatsapp_accounts FOR SELECT TO mp_app USING ({_CTX} AND {_READ})"
    )
    op.execute(
        "CREATE POLICY whatsapp_accounts_insert ON whatsapp_accounts FOR INSERT TO mp_app "
        f"WITH CHECK ({_CTX} AND {_ADMINS} AND created_by = app_actor_user())"
    )
    op.execute(
        "CREATE POLICY whatsapp_accounts_update ON whatsapp_accounts FOR UPDATE TO mp_app "
        f"USING ({_CTX} AND {_ADMINS}) WITH CHECK ({_CTX} AND {_ADMINS})"
    )
    # The webhook has no user: mp_scheduler may only learn which company owns an active number.
    op.execute("GRANT SELECT ON TABLE whatsapp_accounts TO mp_scheduler")
    op.execute(
        "CREATE POLICY whatsapp_accounts_route ON whatsapp_accounts FOR SELECT TO mp_scheduler USING (active)"
    )
    op.execute(
        "CREATE TRIGGER whatsapp_accounts_no_truncate BEFORE TRUNCATE ON whatsapp_accounts "
        "FOR EACH STATEMENT EXECUTE FUNCTION camp_reject_change()"
    )

    op.execute("ALTER TABLE sandbox_conversations DROP CONSTRAINT conversations_channel_valid")
    op.execute("ALTER TABLE sandbox_conversations DROP CONSTRAINT conversations_synthetic")
    op.execute("ALTER TABLE sandbox_conversations ALTER COLUMN created_by DROP NOT NULL")
    op.execute("ALTER TABLE sandbox_conversations ADD COLUMN wa_id text")
    op.execute("ALTER TABLE sandbox_conversations ADD COLUMN last_inbound_at timestamptz")
    op.execute(
        "ALTER TABLE sandbox_conversations ADD CONSTRAINT conversations_channel_valid "
        "CHECK (channel IN ('whatsapp_sandbox', 'whatsapp'))"
    )
    op.execute(
        "ALTER TABLE sandbox_conversations ADD CONSTRAINT conversations_origin CHECK ("
        "(channel = 'whatsapp_sandbox' AND synthetic AND created_by IS NOT NULL AND wa_id IS NULL) OR "
        "(channel = 'whatsapp' AND wa_id ~ '^[1-9][0-9]{7,14}$'))"
    )
    op.execute(
        "CREATE UNIQUE INDEX conversations_wa_id ON sandbox_conversations (tenant_id, wa_id) WHERE wa_id IS NOT NULL"
    )
    op.execute("ALTER TABLE sandbox_messages ADD COLUMN external_id text")
    op.execute("ALTER TABLE sandbox_messages ADD COLUMN media_type text")
    op.execute(
        "ALTER TABLE sandbox_messages ADD CONSTRAINT messages_external_len "
        "CHECK (external_id IS NULL OR char_length(external_id) BETWEEN 4 AND 200)"
    )
    op.execute(
        "ALTER TABLE sandbox_messages ADD CONSTRAINT messages_media_type "
        "CHECK (media_type IS NULL OR media_type IN ('image', 'audio', 'video', 'document', 'sticker', 'location', 'contacts', 'otro'))"
    )
    op.execute(
        "CREATE UNIQUE INDEX messages_external_key ON sandbox_messages (tenant_id, external_id) "
        "WHERE external_id IS NOT NULL"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS messages_external_key")
    op.execute("ALTER TABLE sandbox_messages DROP CONSTRAINT messages_media_type")
    op.execute("ALTER TABLE sandbox_messages DROP CONSTRAINT messages_external_len")
    op.execute("ALTER TABLE sandbox_messages DROP COLUMN media_type")
    op.execute("ALTER TABLE sandbox_messages DROP COLUMN external_id")
    op.execute("DROP INDEX IF EXISTS conversations_wa_id")
    op.execute("ALTER TABLE sandbox_conversations DROP CONSTRAINT conversations_origin")
    op.execute("ALTER TABLE sandbox_conversations DROP CONSTRAINT conversations_channel_valid")
    # WhatsApp conversations cannot fit the old shape; messages refer to them.
    for table in ("sandbox_messages", "sandbox_conversations"):
        op.execute(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE sandbox_messages DISABLE TRIGGER sandbox_messages_append_only")
    op.execute("ALTER TABLE sandbox_conversations DISABLE TRIGGER sandbox_conversations_guard_trg")
    op.execute(  # CRM contacts keep their data but lose the link to a removed WhatsApp conversation
        "DO $$ BEGIN IF to_regclass('crm_contacts') IS NOT NULL THEN "
        "ALTER TABLE crm_contacts NO FORCE ROW LEVEL SECURITY; "
        "UPDATE crm_contacts SET conversation_id = NULL WHERE conversation_id IN "
        "(SELECT id FROM sandbox_conversations WHERE channel = 'whatsapp'); "
        "ALTER TABLE crm_contacts FORCE ROW LEVEL SECURITY; END IF; END $$"
    )
    op.execute(
        "DELETE FROM sandbox_messages WHERE conversation_id IN "
        "(SELECT id FROM sandbox_conversations WHERE channel = 'whatsapp')"
    )
    op.execute("DELETE FROM sandbox_conversations WHERE channel = 'whatsapp'")
    op.execute("ALTER TABLE sandbox_conversations ENABLE TRIGGER sandbox_conversations_guard_trg")
    op.execute("ALTER TABLE sandbox_messages ENABLE TRIGGER sandbox_messages_append_only")
    for table in ("sandbox_messages", "sandbox_conversations"):
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE sandbox_conversations DROP COLUMN last_inbound_at")
    op.execute("ALTER TABLE sandbox_conversations DROP COLUMN wa_id")
    op.execute("ALTER TABLE sandbox_conversations ALTER COLUMN created_by SET NOT NULL")
    op.execute(
        "ALTER TABLE sandbox_conversations ADD CONSTRAINT conversations_synthetic CHECK (synthetic)"
    )
    op.execute(
        "ALTER TABLE sandbox_conversations ADD CONSTRAINT conversations_channel_valid "
        "CHECK (channel = 'whatsapp_sandbox')"
    )
    op.execute("REVOKE ALL ON TABLE whatsapp_accounts FROM mp_scheduler")
    op.execute("DROP TABLE IF EXISTS whatsapp_accounts")
