"""Registro e infraestructura LLM (plan E3): price_book, tenant_llm_settings, usage_budgets, llm_runs.

Revision ID: 0007_llm_registry
Revises: 0006_business_knowledge_base

- price_book es GLOBAL (sin tenant_id), versionada e inmutable: la carga el operador (no hay valores en el diseño).
- tenant_llm_settings: configuración por empresa; solo guarda `secret_ref` (puntero), nunca la clave.
  Solo admin/owner leen y escriben; el modelo debe existir en price_book (lista permitida).
- usage_budgets: límites (tokens/importe) y contadores. La reserva atómica de cuota la hace el servicio
  con un UPDATE condicional (sin exceso bajo concurrencia). Los LÍMITES los cambia admin/owner; los
  CONTADORES solo el contexto de sistema (servicio LLM).
- llm_runs: una fila ANTES de la llamada (iniciado) y se completa después. Sin prompts ni respuestas:
  solo input_hash, tokens, costo estimado (cost_estimate) y costo real del proveedor (cost_actual, si lo informa).
  Inmutable una vez terminada; sin DELETE.
Sin SECURITY DEFINER.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0007_llm_registry"
down_revision: str | None = "0006_business_knowledge_base"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TENANT_TABLES = ("tenant_llm_settings", "usage_budgets", "llm_runs")
_CTX = "tenant_id = app_current_tenant()"
_ADMIN = "app_actor_has_role(ARRAY['admin', 'owner'])"
_VIEW = "app_actor_has_role(ARRAY['approver', 'admin', 'owner'])"


def upgrade() -> None:
    op.execute(
        "CREATE FUNCTION app_actor_is_system() RETURNS boolean LANGUAGE sql STABLE "
        "AS $$ SELECT app_actor_role() = 'system' AND app_actor_user() IS NULL $$"
    )
    op.execute(
        """
        CREATE FUNCTION app_actor_has_role(roles text[]) RETURNS boolean
        LANGUAGE plpgsql STABLE
        AS $$ BEGIN RETURN app_actor_verified() AND app_actor_role() = ANY (roles); END $$
        """
    )
    for fn in ("app_actor_is_system()", "app_actor_has_role(text[])"):
        op.execute(f"REVOKE ALL ON FUNCTION {fn} FROM PUBLIC")
        op.execute(f"GRANT EXECUTE ON FUNCTION {fn} TO mp_app")

    # ------------------------------------------------------------------ price_book (global)
    op.execute(
        """
        CREATE TABLE price_book (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            model text NOT NULL,
            version integer NOT NULL,
            currency text NOT NULL,
            unit_price_in numeric(18, 8) NOT NULL,
            unit_price_out numeric(18, 8) NOT NULL,
            effective_from timestamptz NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT price_book_model_format CHECK (model ~ '^[A-Za-z0-9][A-Za-z0-9._:/-]{0,99}$'),
            CONSTRAINT price_book_version_positive CHECK (version >= 1),
            CONSTRAINT price_book_currency_format CHECK (currency ~ '^[A-Z]{3}$'),
            CONSTRAINT price_book_prices_nonneg CHECK (unit_price_in >= 0 AND unit_price_out >= 0),
            CONSTRAINT price_book_model_version_key UNIQUE (model, version)
        )
        """
    )
    op.execute(
        "COMMENT ON TABLE price_book IS 'Tarifas por 1.000 tokens; las carga el operador. Inmutable: nueva versión para cambiar.'"
    )
    op.execute(
        "CREATE FUNCTION llm_reject_change() RETURNS trigger LANGUAGE plpgsql AS $$ "
        "BEGIN RAISE EXCEPTION 'llm_err:immutable'; END $$"
    )
    op.execute(
        "CREATE TRIGGER price_book_immutable BEFORE UPDATE OR DELETE ON price_book "
        "FOR EACH ROW EXECUTE FUNCTION llm_reject_change()"
    )
    op.execute(
        "CREATE TRIGGER price_book_no_truncate BEFORE TRUNCATE ON price_book "
        "FOR EACH STATEMENT EXECUTE FUNCTION llm_reject_change()"
    )
    op.execute("REVOKE ALL ON TABLE price_book FROM PUBLIC, mp_app")
    op.execute("GRANT SELECT ON TABLE price_book TO mp_app")

    # ------------------------------------------------------------------ tablas por tenant
    op.execute(
        """
        CREATE TABLE tenant_llm_settings (
            tenant_id uuid PRIMARY KEY REFERENCES tenants (id) ON DELETE RESTRICT,
            provider text NOT NULL,
            model text NOT NULL,
            endpoint text,
            secret_ref text,
            max_tokens integer NOT NULL DEFAULT 1024,
            timeout_seconds integer NOT NULL DEFAULT 30,
            max_retries integer NOT NULL DEFAULT 2,
            updated_by uuid REFERENCES users (id) ON DELETE RESTRICT,
            updated_at timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT llm_settings_provider_valid CHECK (provider IN ('mock')),
            CONSTRAINT llm_settings_model_format CHECK (model ~ '^[A-Za-z0-9][A-Za-z0-9._:/-]{0,99}$'),
            CONSTRAINT llm_settings_endpoint_https CHECK (endpoint IS NULL OR endpoint ~ '^https://[^[:space:]]{1,500}$'),
            CONSTRAINT llm_settings_secret_ref_format CHECK (secret_ref IS NULL OR secret_ref ~ '^[A-Za-z0-9_.:/-]{1,200}$'),
            CONSTRAINT llm_settings_max_tokens CHECK (max_tokens BETWEEN 1 AND 100000),
            CONSTRAINT llm_settings_timeout CHECK (timeout_seconds BETWEEN 1 AND 300),
            CONSTRAINT llm_settings_retries CHECK (max_retries BETWEEN 0 AND 5)
        )
        """
    )
    op.execute(
        """
        CREATE TABLE usage_budgets (
            tenant_id uuid NOT NULL REFERENCES tenants (id) ON DELETE RESTRICT,
            period text NOT NULL,
            limit_tokens bigint,
            limit_amount numeric(18, 4),
            currency text,
            hard_stop boolean NOT NULL DEFAULT true,
            used_tokens bigint NOT NULL DEFAULT 0,
            reserved_tokens bigint NOT NULL DEFAULT 0,
            used_amount numeric(18, 6) NOT NULL DEFAULT 0,
            reserved_amount numeric(18, 6) NOT NULL DEFAULT 0,
            updated_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (tenant_id, period),
            CONSTRAINT usage_budgets_period_format CHECK (period ~ '^[0-9]{4}-(0[1-9]|1[0-2])$'),
            CONSTRAINT usage_budgets_limits_nonneg CHECK (
                (limit_tokens IS NULL OR limit_tokens >= 0) AND (limit_amount IS NULL OR limit_amount >= 0)),
            CONSTRAINT usage_budgets_counters_nonneg CHECK (used_tokens >= 0 AND reserved_tokens >= 0 AND used_amount >= 0 AND reserved_amount >= 0),
            CONSTRAINT usage_budgets_currency_format CHECK (currency IS NULL OR currency ~ '^[A-Z]{3}$'),
            CONSTRAINT usage_budgets_amount_needs_currency CHECK (limit_amount IS NULL OR currency IS NOT NULL)
        )
        """
    )
    op.execute(
        """
        CREATE TABLE llm_runs (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id uuid NOT NULL REFERENCES tenants (id) ON DELETE RESTRICT,
            campaign_id uuid,
            agent text NOT NULL,
            prompt_template text NOT NULL,
            provider text NOT NULL,
            model text NOT NULL,
            idempotency_key text,
            input_hash text NOT NULL,
            status text NOT NULL DEFAULT 'iniciado',
            error_code text,
            tokens_in integer NOT NULL DEFAULT 0,
            tokens_out integer NOT NULL DEFAULT 0,
            reserved_tokens bigint NOT NULL DEFAULT 0,
            reserved_amount numeric(18, 6) NOT NULL DEFAULT 0,
            price_book_version integer,
            cost_estimate numeric(18, 6) NOT NULL DEFAULT 0,
            cost_actual numeric(18, 6),
            currency text,
            latency_ms integer,
            attempts integer NOT NULL DEFAULT 0,
            created_by uuid REFERENCES users (id) ON DELETE RESTRICT,
            created_at timestamptz NOT NULL DEFAULT now(),
            finished_at timestamptz,
            CONSTRAINT llm_runs_tenant_id_key UNIQUE (tenant_id, id),
            CONSTRAINT llm_runs_status_valid CHECK (status IN ('iniciado', 'ok', 'error', 'timeout', 'budget_rejected')),
            CONSTRAINT llm_runs_hash_format CHECK (input_hash ~ '^[0-9a-f]{64}$'),
            CONSTRAINT llm_runs_agent_len CHECK (char_length(agent) BETWEEN 1 AND 100),
            CONSTRAINT llm_runs_error_code_format CHECK (error_code IS NULL OR error_code ~ '^[A-Z0-9_]{1,60}$'),
            CONSTRAINT llm_runs_counters_nonneg CHECK (tokens_in >= 0 AND tokens_out >= 0 AND reserved_tokens >= 0
                                                        AND cost_estimate >= 0 AND attempts >= 0),
            CONSTRAINT llm_runs_finished_pair CHECK ((status = 'iniciado') = (finished_at IS NULL))
        )
        """
    )
    op.execute(
        "CREATE UNIQUE INDEX llm_runs_idempotency_key ON llm_runs (tenant_id, idempotency_key) "
        "WHERE idempotency_key IS NOT NULL"
    )
    op.execute("CREATE INDEX llm_runs_tenant_created_idx ON llm_runs (tenant_id, created_at DESC)")

    for table in _TENANT_TABLES:
        op.execute(f"REVOKE ALL ON TABLE {table} FROM PUBLIC, mp_app")
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
    op.execute("GRANT SELECT, INSERT, UPDATE ON TABLE tenant_llm_settings TO mp_app")
    op.execute("GRANT SELECT, INSERT, UPDATE ON TABLE usage_budgets TO mp_app")
    op.execute("GRANT SELECT, INSERT, UPDATE ON TABLE llm_runs TO mp_app")

    sys_or_admin = f"({_ADMIN} OR app_actor_is_system())"
    op.execute(
        f"CREATE POLICY llm_settings_select ON tenant_llm_settings FOR SELECT TO mp_app USING ({_CTX} AND {sys_or_admin})"
    )
    op.execute(
        f"CREATE POLICY llm_settings_insert ON tenant_llm_settings FOR INSERT TO mp_app WITH CHECK ("
        f"{_CTX} AND {_ADMIN} AND updated_by = app_actor_user())"
    )
    op.execute(
        f"CREATE POLICY llm_settings_update ON tenant_llm_settings FOR UPDATE TO mp_app "
        f"USING ({_CTX} AND {_ADMIN}) WITH CHECK ({_CTX} AND {_ADMIN} AND updated_by = app_actor_user())"
    )
    op.execute(
        f"CREATE POLICY usage_budgets_select ON usage_budgets FOR SELECT TO mp_app USING ({_CTX} AND ({_VIEW} OR app_actor_is_system()))"
    )
    op.execute(
        f"CREATE POLICY usage_budgets_insert ON usage_budgets FOR INSERT TO mp_app WITH CHECK ("
        f"{_CTX} AND {_ADMIN} AND used_tokens = 0 AND reserved_tokens = 0 AND used_amount = 0 AND reserved_amount = 0)"
    )
    op.execute(
        f"CREATE POLICY usage_budgets_update ON usage_budgets FOR UPDATE TO mp_app "
        f"USING ({_CTX} AND {sys_or_admin}) WITH CHECK ({_CTX} AND {sys_or_admin})"
    )
    op.execute(
        f"CREATE POLICY llm_runs_select ON llm_runs FOR SELECT TO mp_app USING ({_CTX} AND ({_VIEW} OR app_actor_is_system()))"
    )
    op.execute(
        f"CREATE POLICY llm_runs_insert ON llm_runs FOR INSERT TO mp_app WITH CHECK ({_CTX} AND app_actor_is_system())"
    )
    op.execute(
        f"CREATE POLICY llm_runs_update ON llm_runs FOR UPDATE TO mp_app "
        f"USING ({_CTX} AND app_actor_is_system()) WITH CHECK ({_CTX} AND app_actor_is_system())"
    )

    # ------------------------------------------------------------------ triggers
    op.execute(
        """
        CREATE FUNCTION llm_settings_guard() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM price_book WHERE model = NEW.model) THEN
                RAISE EXCEPTION 'llm_err:model_not_allowed';
            END IF;
            NEW.updated_at := now();
            RETURN NEW;
        END $$
        """
    )
    op.execute(
        "CREATE TRIGGER llm_settings_guard_trg BEFORE INSERT OR UPDATE ON tenant_llm_settings "
        "FOR EACH ROW EXECUTE FUNCTION llm_settings_guard()"
    )
    op.execute(
        """
        CREATE FUNCTION usage_budgets_guard() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE ctx boolean := app_actor_role() IS NOT NULL;
        BEGIN
            IF NEW.tenant_id <> OLD.tenant_id OR NEW.period <> OLD.period THEN
                RAISE EXCEPTION 'llm_err:immutable_identity';
            END IF;
            IF ctx AND (NEW.limit_tokens IS DISTINCT FROM OLD.limit_tokens
                        OR NEW.limit_amount IS DISTINCT FROM OLD.limit_amount
                        OR NEW.currency IS DISTINCT FROM OLD.currency
                        OR NEW.hard_stop IS DISTINCT FROM OLD.hard_stop)
               AND NOT app_actor_has_role(ARRAY['admin', 'owner']) THEN
                RAISE EXCEPTION 'llm_err:limits_need_admin';
            END IF;
            IF ctx AND (NEW.used_tokens IS DISTINCT FROM OLD.used_tokens
                        OR NEW.reserved_tokens IS DISTINCT FROM OLD.reserved_tokens
                        OR NEW.used_amount IS DISTINCT FROM OLD.used_amount
                        OR NEW.reserved_amount IS DISTINCT FROM OLD.reserved_amount)
               AND NOT app_actor_is_system() THEN
                RAISE EXCEPTION 'llm_err:counters_are_system_only';
            END IF;
            NEW.updated_at := now();
            RETURN NEW;
        END $$
        """
    )
    op.execute(
        "CREATE TRIGGER usage_budgets_guard_trg BEFORE UPDATE ON usage_budgets "
        "FOR EACH ROW EXECUTE FUNCTION usage_budgets_guard()"
    )
    op.execute(
        """
        CREATE FUNCTION llm_runs_guard() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP = 'DELETE' THEN
                RAISE EXCEPTION 'llm_err:immutable';
            END IF;
            IF OLD.status <> 'iniciado' THEN
                RAISE EXCEPTION 'llm_err:finished_run_is_immutable';
            END IF;
            IF NEW.id <> OLD.id OR NEW.tenant_id <> OLD.tenant_id OR NEW.input_hash <> OLD.input_hash
               OR NEW.model <> OLD.model OR NEW.provider <> OLD.provider OR NEW.agent <> OLD.agent
               OR NEW.created_at <> OLD.created_at THEN
                RAISE EXCEPTION 'llm_err:immutable_identity';
            END IF;
            RETURN NEW;
        END $$
        """
    )
    op.execute(
        "CREATE TRIGGER llm_runs_guard_trg BEFORE UPDATE OR DELETE ON llm_runs "
        "FOR EACH ROW EXECUTE FUNCTION llm_runs_guard()"
    )
    op.execute(
        "CREATE TRIGGER llm_runs_no_truncate BEFORE TRUNCATE ON llm_runs "
        "FOR EACH STATEMENT EXECUTE FUNCTION llm_reject_change()"
    )
    for fn in (
        "llm_reject_change()",
        "llm_settings_guard()",
        "usage_budgets_guard()",
        "llm_runs_guard()",
    ):
        op.execute(f"REVOKE ALL ON FUNCTION {fn} FROM PUBLIC")


def downgrade() -> None:
    for table in ("llm_runs", "usage_budgets", "tenant_llm_settings", "price_book"):
        op.execute(f"DROP TABLE IF EXISTS {table}")
    for fn in (
        "llm_runs_guard()",
        "usage_budgets_guard()",
        "llm_settings_guard()",
        "llm_reject_change()",
        "app_actor_has_role(text[])",
        "app_actor_is_system()",
    ):
        op.execute(f"DROP FUNCTION IF EXISTS {fn}")
