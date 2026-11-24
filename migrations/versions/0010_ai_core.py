"""AI core (Portfolio Edition, block 1): agent traces, tool calls, sales sandbox and research.

Revision ID: 0010_ai_core
Revises: 0009_agents_artifacts

- agent_runs / agent_steps: structured traces (agent, mode LIVE|DEMO, provider, model, tokens, latency,
  errors, retries, validations). Never prompts, raw responses or model reasoning.
- tool_calls: every tool call proposed by a model and decided by the server-side executor (append-only,
  idempotency key unique per tenant: a repeated write returns the stored outcome).
- sandbox_conversations / sandbox_messages: SYNTHETIC conversations (no real messaging).
- research_sources / research_reports: user-provided sources and grounded reports.
All tenant tables: forced RLS, per-command policies for mp_app only, no SECURITY DEFINER.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0010_ai_core"
down_revision: str | None = "0009_agents_artifacts"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_CTX = "tenant_id = app_current_tenant()"
_READ = "(app_actor_has_role(ARRAY['viewer', 'editor', 'approver', 'admin', 'owner']) OR app_actor_is_system())"
_WRITE = (
    "(app_actor_has_role(ARRAY['editor', 'approver', 'admin', 'owner']) OR app_actor_is_system())"
)

_TABLES: dict[str, str] = {
    "agent_runs": """
        CREATE TABLE agent_runs (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id uuid NOT NULL REFERENCES tenants (id) ON DELETE RESTRICT,
            agent text NOT NULL,
            mode text NOT NULL,
            provider text NOT NULL,
            model text,
            status text NOT NULL DEFAULT 'en_curso',
            error_code text,
            subject_type text NOT NULL,
            subject_id uuid,
            llm_calls integer NOT NULL DEFAULT 0,
            tool_calls integer NOT NULL DEFAULT 0,
            retries integer NOT NULL DEFAULT 0,
            tokens_in integer NOT NULL DEFAULT 0,
            tokens_out integer NOT NULL DEFAULT 0,
            latency_ms integer NOT NULL DEFAULT 0,
            started_by uuid REFERENCES users (id) ON DELETE RESTRICT,
            started_at timestamptz NOT NULL DEFAULT now(),
            finished_at timestamptz,
            CONSTRAINT agent_runs_tenant_id_key UNIQUE (tenant_id, id),
            CONSTRAINT agent_runs_agent_valid CHECK (agent IN ('sales', 'research', 'strategy', 'content')),
            CONSTRAINT agent_runs_mode_valid CHECK (mode IN ('LIVE', 'DEMO')),
            CONSTRAINT agent_runs_status_valid CHECK (status IN ('en_curso', 'ok', 'bloqueado', 'error')),
            CONSTRAINT agent_runs_subject_valid CHECK (subject_type IN ('conversation', 'research', 'campaign')),
            CONSTRAINT agent_runs_error_format CHECK (error_code IS NULL OR error_code ~ '^[A-Za-z0-9_]{1,60}$'),
            CONSTRAINT agent_runs_counters CHECK (llm_calls >= 0 AND tool_calls >= 0 AND retries >= 0
                AND tokens_in >= 0 AND tokens_out >= 0 AND latency_ms >= 0),
            CONSTRAINT agent_runs_finished CHECK ((status = 'en_curso') = (finished_at IS NULL))
        )""",
    "agent_steps": """
        CREATE TABLE agent_steps (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id uuid NOT NULL,
            run_id uuid NOT NULL,
            seq integer NOT NULL,
            kind text NOT NULL,
            name text NOT NULL,
            status text NOT NULL,
            latency_ms integer NOT NULL DEFAULT 0,
            tokens_in integer NOT NULL DEFAULT 0,
            tokens_out integer NOT NULL DEFAULT 0,
            llm_run_id uuid,
            detail jsonb NOT NULL DEFAULT '{}'::jsonb,
            created_at timestamptz NOT NULL DEFAULT now(),
            FOREIGN KEY (tenant_id, run_id) REFERENCES agent_runs (tenant_id, id) ON DELETE RESTRICT,
            FOREIGN KEY (tenant_id, llm_run_id) REFERENCES llm_runs (tenant_id, id) ON DELETE RESTRICT,
            CONSTRAINT agent_steps_seq_key UNIQUE (tenant_id, run_id, seq),
            CONSTRAINT agent_steps_kind_valid CHECK (kind IN ('llm', 'tool', 'validation', 'retry', 'result', 'error')),
            CONSTRAINT agent_steps_name_len CHECK (char_length(name) BETWEEN 1 AND 80),
            CONSTRAINT agent_steps_status_len CHECK (char_length(status) BETWEEN 1 AND 40),
            CONSTRAINT agent_steps_detail_object CHECK (jsonb_typeof(detail) = 'object'),
            CONSTRAINT agent_steps_detail_size CHECK (octet_length(detail::text) <= 8192),
            CONSTRAINT agent_steps_counters CHECK (seq >= 1 AND latency_ms >= 0 AND tokens_in >= 0 AND tokens_out >= 0)
        )""",
    "tool_calls": """
        CREATE TABLE tool_calls (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id uuid NOT NULL,
            run_id uuid NOT NULL,
            tool text NOT NULL,
            effect text NOT NULL,
            arguments jsonb NOT NULL,
            args_sha256 text NOT NULL,
            idempotency_key text NOT NULL,
            outcome text NOT NULL,
            result jsonb NOT NULL DEFAULT '{}'::jsonb,
            latency_ms integer NOT NULL DEFAULT 0,
            created_by uuid REFERENCES users (id) ON DELETE RESTRICT,
            created_at timestamptz NOT NULL DEFAULT now(),
            FOREIGN KEY (tenant_id, run_id) REFERENCES agent_runs (tenant_id, id) ON DELETE RESTRICT,
            CONSTRAINT tool_calls_idempotency UNIQUE (tenant_id, idempotency_key),
            CONSTRAINT tool_calls_tool_format CHECK (tool ~ '^[a-z][a-z0-9_]{0,47}$'),
            CONSTRAINT tool_calls_effect_valid CHECK (effect IN ('read', 'write', 'none')),
            CONSTRAINT tool_calls_outcome_valid CHECK (outcome IN ('ok', 'unknown_tool', 'not_allowed',
                'invalid_arguments', 'forbidden', 'limit_exceeded', 'timeout', 'result_too_large', 'tool_error')),
            CONSTRAINT tool_calls_hash_format CHECK (args_sha256 ~ '^[0-9a-f]{64}$'),
            CONSTRAINT tool_calls_key_len CHECK (char_length(idempotency_key) BETWEEN 1 AND 200),
            CONSTRAINT tool_calls_arguments_size CHECK (octet_length(arguments::text) <= 4096),
            CONSTRAINT tool_calls_result_size CHECK (octet_length(result::text) <= 16384),
            CONSTRAINT tool_calls_latency CHECK (latency_ms >= 0)
        )""",
    "sandbox_conversations": """
        CREATE TABLE sandbox_conversations (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id uuid NOT NULL REFERENCES tenants (id) ON DELETE RESTRICT,
            channel text NOT NULL DEFAULT 'whatsapp_sandbox',
            contact_name text NOT NULL,
            status text NOT NULL DEFAULT 'abierta',
            handoff_reason text,
            synthetic boolean NOT NULL DEFAULT true,
            created_by uuid NOT NULL REFERENCES users (id) ON DELETE RESTRICT,
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT conversations_tenant_id_key UNIQUE (tenant_id, id),
            CONSTRAINT conversations_channel_valid CHECK (channel = 'whatsapp_sandbox'),
            CONSTRAINT conversations_synthetic CHECK (synthetic),
            CONSTRAINT conversations_contact_len CHECK (char_length(btrim(contact_name)) BETWEEN 1 AND 80),
            CONSTRAINT conversations_status_valid CHECK (status IN ('abierta', 'derivada', 'cerrada')),
            CONSTRAINT conversations_handoff CHECK ((status = 'derivada') = (handoff_reason IS NOT NULL)),
            CONSTRAINT conversations_reason_valid CHECK (handoff_reason IS NULL OR handoff_reason IN (
                'solicitud_cliente', 'precio_o_negociacion', 'queja', 'fuera_de_alcance', 'afirmacion_no_verificable'))
        )""",
    "sandbox_messages": """
        CREATE TABLE sandbox_messages (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id uuid NOT NULL,
            conversation_id uuid NOT NULL,
            role text NOT NULL,
            body text NOT NULL,
            run_id uuid,
            client_message_id text,
            created_by uuid REFERENCES users (id) ON DELETE RESTRICT,
            created_at timestamptz NOT NULL DEFAULT now(),
            FOREIGN KEY (tenant_id, conversation_id) REFERENCES sandbox_conversations (tenant_id, id) ON DELETE RESTRICT,
            FOREIGN KEY (tenant_id, run_id) REFERENCES agent_runs (tenant_id, id) ON DELETE RESTRICT,
            CONSTRAINT messages_role_valid CHECK (role IN ('cliente', 'agente', 'operador', 'sistema')),
            CONSTRAINT messages_body_len CHECK (char_length(btrim(body)) BETWEEN 1 AND 2000),
            CONSTRAINT messages_client_id_len CHECK (client_message_id IS NULL OR char_length(client_message_id) BETWEEN 1 AND 80)
        )""",
    "research_sources": """
        CREATE TABLE research_sources (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id uuid NOT NULL REFERENCES tenants (id) ON DELETE RESTRICT,
            title text NOT NULL,
            competitor text,
            source_kind text NOT NULL,
            reference text,
            provenance text NOT NULL,
            content text NOT NULL,
            synthetic boolean NOT NULL,
            created_by uuid NOT NULL REFERENCES users (id) ON DELETE RESTRICT,
            created_at timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT research_sources_tenant_id_key UNIQUE (tenant_id, id),
            CONSTRAINT research_sources_title_len CHECK (char_length(btrim(title)) BETWEEN 1 AND 200),
            CONSTRAINT research_sources_competitor_len CHECK (competitor IS NULL OR char_length(btrim(competitor)) BETWEEN 1 AND 120),
            CONSTRAINT research_sources_kind_valid CHECK (source_kind IN ('competidor', 'mercado', 'nota')),
            CONSTRAINT research_sources_reference_len CHECK (reference IS NULL OR char_length(reference) <= 500),
            CONSTRAINT research_sources_provenance_len CHECK (char_length(btrim(provenance)) BETWEEN 1 AND 300),
            CONSTRAINT research_sources_content_len CHECK (char_length(btrim(content)) BETWEEN 1 AND 20000)
        )""",
    "research_reports": """
        CREATE TABLE research_reports (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id uuid NOT NULL,
            run_id uuid NOT NULL,
            title text NOT NULL,
            status text NOT NULL,
            body jsonb NOT NULL,
            source_ids uuid[] NOT NULL,
            created_by uuid REFERENCES users (id) ON DELETE RESTRICT,
            created_at timestamptz NOT NULL DEFAULT now(),
            FOREIGN KEY (tenant_id, run_id) REFERENCES agent_runs (tenant_id, id) ON DELETE RESTRICT,
            CONSTRAINT research_reports_title_len CHECK (char_length(btrim(title)) BETWEEN 1 AND 200),
            CONSTRAINT research_reports_status_valid CHECK (status IN ('generado', 'bloqueado')),
            CONSTRAINT research_reports_body_object CHECK (jsonb_typeof(body) = 'object'),
            CONSTRAINT research_reports_body_size CHECK (octet_length(body::text) <= 65536),
            CONSTRAINT research_reports_sources CHECK (cardinality(source_ids) BETWEEN 1 AND 20)
        )""",
}
_APPEND_ONLY = (
    "agent_steps",
    "tool_calls",
    "sandbox_messages",
    "research_sources",
    "research_reports",
)
_UPDATABLE = ("agent_runs", "sandbox_conversations")


def upgrade() -> None:
    for ddl in _TABLES.values():
        op.execute(ddl)
    op.execute("CREATE INDEX agent_runs_recent_idx ON agent_runs (tenant_id, started_at DESC)")
    op.execute("CREATE INDEX agent_steps_run_idx ON agent_steps (tenant_id, run_id, seq)")
    op.execute("CREATE INDEX tool_calls_run_idx ON tool_calls (tenant_id, run_id, created_at)")
    op.execute(
        "CREATE INDEX messages_conversation_idx ON sandbox_messages (tenant_id, conversation_id, created_at)"
    )
    op.execute(
        "CREATE UNIQUE INDEX messages_client_id_key ON sandbox_messages (tenant_id, conversation_id, client_message_id) "
        "WHERE client_message_id IS NOT NULL"
    )

    for table in _TABLES:
        op.execute(f"REVOKE ALL ON TABLE {table} FROM PUBLIC, mp_app")
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY {table}_select ON {table} FOR SELECT TO mp_app USING ({_CTX} AND {_READ})"
        )
        op.execute(
            f"CREATE POLICY {table}_insert ON {table} FOR INSERT TO mp_app WITH CHECK ({_CTX} AND {_WRITE})"
        )
        op.execute(
            f"CREATE TRIGGER {table}_no_truncate BEFORE TRUNCATE ON {table} "
            "FOR EACH STATEMENT EXECUTE FUNCTION camp_reject_change()"
        )
    for table in _APPEND_ONLY:
        op.execute(f"GRANT SELECT, INSERT ON TABLE {table} TO mp_app")
        op.execute(
            f"CREATE TRIGGER {table}_append_only BEFORE UPDATE OR DELETE ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION camp_reject_change()"
        )
    for table in _UPDATABLE:
        op.execute(f"GRANT SELECT, INSERT, UPDATE ON TABLE {table} TO mp_app")
        op.execute(
            f"CREATE POLICY {table}_update ON {table} FOR UPDATE TO mp_app USING ({_CTX} AND {_WRITE}) "
            f"WITH CHECK ({_CTX} AND {_WRITE})"
        )

    # Un run solo se cierra una vez; su identidad nunca cambia.
    op.execute(
        """
        CREATE FUNCTION agent_runs_guard() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP = 'DELETE' THEN
                RAISE EXCEPTION 'ai_err:append_only';
            END IF;
            IF (NEW.id, NEW.tenant_id, NEW.agent, NEW.mode, NEW.provider, NEW.model, NEW.subject_type,
                NEW.subject_id, NEW.started_by, NEW.started_at)
               IS DISTINCT FROM
               (OLD.id, OLD.tenant_id, OLD.agent, OLD.mode, OLD.provider, OLD.model, OLD.subject_type,
                OLD.subject_id, OLD.started_by, OLD.started_at) THEN
                RAISE EXCEPTION 'ai_err:run_is_immutable';
            END IF;
            IF OLD.status <> 'en_curso' THEN
                RAISE EXCEPTION 'ai_err:run_already_finished';
            END IF;
            RETURN NEW;
        END $$
        """
    )
    op.execute(
        """
        CREATE FUNCTION conversations_guard() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP = 'DELETE' THEN
                RAISE EXCEPTION 'ai_err:append_only';
            END IF;
            IF (NEW.id, NEW.tenant_id, NEW.channel, NEW.contact_name, NEW.synthetic, NEW.created_by, NEW.created_at)
               IS DISTINCT FROM
               (OLD.id, OLD.tenant_id, OLD.channel, OLD.contact_name, OLD.synthetic, OLD.created_by, OLD.created_at) THEN
                RAISE EXCEPTION 'ai_err:conversation_is_immutable';
            END IF;
            IF OLD.status = 'cerrada' AND NEW.status <> 'cerrada' THEN
                RAISE EXCEPTION 'ai_err:conversation_closed';
            END IF;
            NEW.updated_at := now();
            RETURN NEW;
        END $$
        """
    )
    for fn, table in (
        ("agent_runs_guard", "agent_runs"),
        ("conversations_guard", "sandbox_conversations"),
    ):
        op.execute(f"REVOKE ALL ON FUNCTION {fn}() FROM PUBLIC")
        op.execute(
            f"CREATE TRIGGER {table}_guard_trg BEFORE UPDATE OR DELETE ON {table} "
            f"FOR EACH ROW EXECUTE FUNCTION {fn}()"
        )


def downgrade() -> None:
    for table in reversed(list(_TABLES)):
        op.execute(f"DROP TABLE IF EXISTS {table}")
    op.execute("DROP FUNCTION IF EXISTS conversations_guard()")
    op.execute("DROP FUNCTION IF EXISTS agent_runs_guard()")
