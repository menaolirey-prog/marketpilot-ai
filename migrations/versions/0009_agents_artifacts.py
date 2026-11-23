"""Agentes (plan E6/E7): proveedores reales, cuota del proveedor, artefactos y verificación de afirmaciones.

Revision ID: 0009_agents_artifacts
Revises: 0008_campaigns

- tenant_llm_settings admite 'groq' y 'gemini' (además de 'mock'). La política de cada proveedor real
  (habilitado, nivel gratuito confirmado, límites) es configuración del operador, no de la empresa.
- llm_provider_usage: contadores GLOBALES por proveedor y ventana (la cuota real es de la clave del
  operador, compartida por todas las empresas). No contiene datos de clientes.
- campaign_artifacts: estrategia y contenido generados (o editados por una persona). El cuerpo es
  inmutable; solo cambian estado/aprobación. Cada artefacto fija la instantánea de KB usada.
- claim_checks: resultado del verificador determinista (solo anexado).
- La BD exige que VALIDATION_PASSED y APPROVE_CONTENT vayan precedidos, EN LA MISMA TRANSACCIÓN, de
  una verificación 'PASA' del último contenido (re-verificación al aprobar), y que APPROVE_STRATEGY
  tenga una estrategia que aprobar.
Sin SECURITY DEFINER.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0009_agents_artifacts"
down_revision: str | None = "0008_campaigns"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_CTX = "tenant_id = app_current_tenant()"
_READ = "(app_actor_has_role(ARRAY['viewer', 'editor', 'approver', 'admin', 'owner']) OR app_actor_is_system())"
_WRITE = (
    "(app_actor_has_role(ARRAY['editor', 'approver', 'admin', 'owner']) OR app_actor_is_system())"
)

_OLD_GUARD = """
        CREATE OR REPLACE FUNCTION campaign_events_guard() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE c campaigns%ROWTYPE;
        BEGIN
            SELECT * INTO c FROM campaigns WHERE tenant_id = NEW.tenant_id AND id = NEW.campaign_id FOR UPDATE;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'camp_err:not_found';
            END IF;
            IF NEW.from_state <> c.state OR NEW.row_version <> c.row_version + 1 THEN
                RAISE EXCEPTION 'camp_err:stale_state';
            END IF;
            IF NEW.command IN ('APPROVE_STRATEGY', 'APPROVE_CONTENT') THEN
                IF NEW.actor = 'user:' || c.created_by::text OR NEW.actor = 'user:' || COALESCE(c.submitted_by::text, '-') THEN
                    RAISE EXCEPTION 'camp_err:author_cannot_approve';
                END IF;
                IF EXISTS (SELECT 1 FROM campaign_stale_refs
                           WHERE tenant_id = NEW.tenant_id AND campaign_id = NEW.campaign_id AND reason IS NOT NULL) THEN
                    RAISE EXCEPTION 'camp_err:revalidation_required';
                END IF;
            END IF;
            IF NEW.command = 'SUBMIT_BRIEF' AND NOT EXISTS (
                   SELECT 1 FROM campaign_kb_refs WHERE tenant_id = NEW.tenant_id AND campaign_id = NEW.campaign_id) THEN
                RAISE EXCEPTION 'camp_err:kb_required';
            END IF;
            IF NEW.command = 'RETRY' AND (c.previous_state IS DISTINCT FROM NEW.to_state OR c.retry_count >= 3) THEN
                RAISE EXCEPTION 'camp_err:retry_not_allowed';
            END IF;
            __EXTRA__
            RETURN NEW;
        END $$
"""

_EXTRA = """
            IF NEW.command = 'APPROVE_STRATEGY' AND NOT EXISTS (
                   SELECT 1 FROM campaign_artifacts a WHERE a.tenant_id = NEW.tenant_id AND a.campaign_id = NEW.campaign_id
                   AND a.kind = 'strategy' AND a.status = 'borrador') THEN
                RAISE EXCEPTION 'camp_err:no_strategy_artifact';
            END IF;
            IF NEW.command IN ('VALIDATION_PASSED', 'APPROVE_CONTENT') AND NOT EXISTS (
                   SELECT 1 FROM claim_checks k
                   WHERE k.tenant_id = NEW.tenant_id AND k.campaign_id = NEW.campaign_id AND k.result = 'PASA'
                     AND k.checked_at = now()
                     AND k.artifact_id = (
                         SELECT a.id FROM campaign_artifacts a
                         WHERE a.tenant_id = NEW.tenant_id AND a.campaign_id = NEW.campaign_id AND a.kind = 'content'
                         ORDER BY a.version_no DESC LIMIT 1)) THEN
                RAISE EXCEPTION 'camp_err:claims_not_verified';
            END IF;
"""


def upgrade() -> None:
    op.execute("ALTER TABLE tenant_llm_settings DROP CONSTRAINT llm_settings_provider_valid")
    op.execute(
        "ALTER TABLE tenant_llm_settings ADD CONSTRAINT llm_settings_provider_valid "
        "CHECK (provider IN ('mock', 'groq', 'gemini'))"
    )

    # ------------------------------------------------------------------ cuota del proveedor (global)
    op.execute(
        """
        CREATE TABLE llm_provider_usage (
            provider text NOT NULL,
            window_kind text NOT NULL,
            window_start timestamptz NOT NULL,
            requests integer NOT NULL DEFAULT 0,
            tokens bigint NOT NULL DEFAULT 0,
            PRIMARY KEY (provider, window_kind, window_start),
            CONSTRAINT provider_usage_provider_valid CHECK (provider IN ('groq', 'gemini')),
            CONSTRAINT provider_usage_window_valid CHECK (window_kind IN ('minute', 'day')),
            CONSTRAINT provider_usage_nonneg CHECK (requests >= 0 AND tokens >= 0)
        )
        """
    )
    op.execute("REVOKE ALL ON TABLE llm_provider_usage FROM PUBLIC, mp_app")
    op.execute("GRANT SELECT, INSERT, UPDATE ON TABLE llm_provider_usage TO mp_app")

    # ------------------------------------------------------------------ artefactos
    op.execute(
        """
        CREATE TABLE campaign_artifacts (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id uuid NOT NULL,
            campaign_id uuid NOT NULL,
            kind text NOT NULL,
            version_no integer NOT NULL,
            status text NOT NULL DEFAULT 'borrador',
            source text NOT NULL,
            schema_version text NOT NULL,
            body jsonb NOT NULL,
            llm_run_id uuid,
            provider text,
            model text,
            kb_snapshot_no integer NOT NULL,
            created_by uuid REFERENCES users (id) ON DELETE RESTRICT,
            approved_by uuid REFERENCES users (id) ON DELETE RESTRICT,
            approved_at timestamptz,
            created_at timestamptz NOT NULL DEFAULT now(),
            FOREIGN KEY (tenant_id, campaign_id) REFERENCES campaigns (tenant_id, id) ON DELETE RESTRICT,
            FOREIGN KEY (tenant_id, llm_run_id) REFERENCES llm_runs (tenant_id, id) ON DELETE RESTRICT,
            CONSTRAINT artifacts_tenant_id_key UNIQUE (tenant_id, id),
            CONSTRAINT artifacts_version_key UNIQUE (tenant_id, campaign_id, kind, version_no),
            CONSTRAINT artifacts_kind_valid CHECK (kind IN ('strategy', 'content')),
            CONSTRAINT artifacts_status_valid CHECK (status IN ('borrador', 'aprobado', 'reemplazado')),
            CONSTRAINT artifacts_source_valid CHECK (source IN ('agent', 'human_edit')),
            CONSTRAINT artifacts_body_object CHECK (jsonb_typeof(body) = 'object'),
            CONSTRAINT artifacts_agent_has_run CHECK (source <> 'agent' OR llm_run_id IS NOT NULL),
            CONSTRAINT artifacts_human_has_author CHECK (source <> 'human_edit' OR created_by IS NOT NULL),
            CONSTRAINT artifacts_approved_pair CHECK ((approved_by IS NULL) = (approved_at IS NULL)
                AND (status <> 'aprobado' OR approved_by IS NOT NULL) AND (status <> 'borrador' OR approved_by IS NULL)),
            CONSTRAINT artifacts_approver_not_editor CHECK (approved_by IS NULL OR approved_by IS DISTINCT FROM created_by)
        )
        """
    )
    op.execute(
        """
        CREATE TABLE claim_checks (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id uuid NOT NULL,
            campaign_id uuid NOT NULL,
            artifact_id uuid NOT NULL,
            result text NOT NULL,
            reason text NOT NULL,
            findings jsonb NOT NULL DEFAULT '[]'::jsonb,
            verifier_version text NOT NULL,
            checked_at timestamptz NOT NULL DEFAULT now(),
            FOREIGN KEY (tenant_id, campaign_id) REFERENCES campaigns (tenant_id, id) ON DELETE RESTRICT,
            FOREIGN KEY (tenant_id, artifact_id) REFERENCES campaign_artifacts (tenant_id, id) ON DELETE RESTRICT,
            CONSTRAINT claim_checks_result_valid CHECK (result IN ('PASA', 'BLOQUEA')),
            CONSTRAINT claim_checks_reason_valid CHECK (reason IN ('validation', 'approval', 'manual')),
            CONSTRAINT claim_checks_findings_array CHECK (jsonb_typeof(findings) = 'array')
        )
        """
    )
    op.execute(
        "CREATE INDEX claim_checks_artifact_idx ON claim_checks (tenant_id, artifact_id, checked_at)"
    )
    for table in ("campaign_artifacts", "claim_checks"):
        op.execute(f"REVOKE ALL ON TABLE {table} FROM PUBLIC, mp_app")
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
    op.execute("GRANT SELECT, INSERT, UPDATE ON TABLE campaign_artifacts TO mp_app")
    op.execute("GRANT SELECT, INSERT ON TABLE claim_checks TO mp_app")
    op.execute(
        f"CREATE POLICY artifacts_select ON campaign_artifacts FOR SELECT TO mp_app USING ({_CTX} AND {_READ})"
    )
    op.execute(
        f"CREATE POLICY artifacts_insert ON campaign_artifacts FOR INSERT TO mp_app WITH CHECK ({_CTX} AND ("
        f"(source = 'agent' AND app_actor_is_system()) OR "
        f"(source = 'human_edit' AND created_by = app_actor_user() "
        f"AND app_actor_has_role(ARRAY['editor', 'approver', 'admin', 'owner']))) AND status = 'borrador')"
    )
    op.execute(
        f"CREATE POLICY artifacts_update ON campaign_artifacts FOR UPDATE TO mp_app USING ({_CTX} AND {_WRITE}) "
        f"WITH CHECK ({_CTX} AND {_WRITE})"
    )
    op.execute(
        f"CREATE POLICY claim_checks_select ON claim_checks FOR SELECT TO mp_app USING ({_CTX} AND {_READ})"
    )
    op.execute(
        f"CREATE POLICY claim_checks_insert ON claim_checks FOR INSERT TO mp_app WITH CHECK ({_CTX} AND {_WRITE})"
    )

    op.execute(
        """
        CREATE FUNCTION artifacts_guard() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP = 'DELETE' THEN
                RAISE EXCEPTION 'camp_err:append_only';
            END IF;
            IF (NEW.id, NEW.tenant_id, NEW.campaign_id, NEW.kind, NEW.version_no, NEW.source, NEW.schema_version,
                NEW.body, NEW.llm_run_id, NEW.provider, NEW.model, NEW.kb_snapshot_no, NEW.created_by, NEW.created_at)
               IS DISTINCT FROM
               (OLD.id, OLD.tenant_id, OLD.campaign_id, OLD.kind, OLD.version_no, OLD.source, OLD.schema_version,
                OLD.body, OLD.llm_run_id, OLD.provider, OLD.model, OLD.kb_snapshot_no, OLD.created_by, OLD.created_at) THEN
                RAISE EXCEPTION 'camp_err:artifact_is_immutable';
            END IF;
            IF NOT ((OLD.status = 'borrador' AND NEW.status IN ('aprobado', 'reemplazado'))
                    OR (OLD.status = 'aprobado' AND NEW.status = 'reemplazado')
                    OR (OLD.status = NEW.status AND NEW.approved_by IS NOT DISTINCT FROM OLD.approved_by)) THEN
                RAISE EXCEPTION 'camp_err:artifact_invalid_transition';
            END IF;
            IF NOT (OLD.status = 'borrador' AND NEW.status = 'aprobado')
               AND (NEW.approved_by, NEW.approved_at) IS DISTINCT FROM (OLD.approved_by, OLD.approved_at) THEN
                RAISE EXCEPTION 'camp_err:artifact_is_immutable';
            END IF;
            IF NEW.status = 'aprobado' AND OLD.status = 'borrador' THEN
                IF app_actor_user() IS NOT NULL AND NEW.approved_by IS DISTINCT FROM app_actor_user() THEN
                    RAISE EXCEPTION 'camp_err:approver_mismatch';
                END IF;
                NEW.approved_at := now();
            END IF;
            RETURN NEW;
        END $$
        """
    )
    op.execute("REVOKE ALL ON FUNCTION artifacts_guard() FROM PUBLIC")
    op.execute(
        "CREATE TRIGGER artifacts_guard_trg BEFORE UPDATE OR DELETE ON campaign_artifacts "
        "FOR EACH ROW EXECUTE FUNCTION artifacts_guard()"
    )
    for table in ("campaign_artifacts", "claim_checks"):
        op.execute(
            f"CREATE TRIGGER {table}_no_truncate BEFORE TRUNCATE ON {table} FOR EACH STATEMENT EXECUTE FUNCTION camp_reject_change()"
        )
    op.execute(
        "CREATE TRIGGER claim_checks_immutable BEFORE UPDATE OR DELETE ON claim_checks FOR EACH ROW EXECUTE FUNCTION camp_reject_change()"
    )

    # Artefactos que dependen de fuentes que ya no valen (revocadas, vencidas, sustituidas).
    op.execute(
        """
        CREATE VIEW artifact_stale_refs WITH (security_invoker = true) AS
        SELECT a.tenant_id, a.campaign_id, a.id AS artifact_id, r.version_id,
               CASE
                   WHEN v.id IS NULL THEN 'unavailable'
                   WHEN v.superseded_at IS NOT NULL THEN 'superseded'
                   WHEN v.status = 'PENDIENTE' THEN 'revoked'
                   WHEN v.status = 'APROBADO' AND v.valid_from > now() THEN 'not_yet_valid'
                   WHEN v.status = 'APROBADO' AND (v.valid_until <= now() OR (
                        kb_is_critical(v.price_amount, v.key_dates)
                        AND (v.review_due_at IS NULL OR v.review_due_at <= now()))) THEN 'expired'
                   ELSE NULL
               END AS reason
        FROM campaign_artifacts a
        JOIN campaign_kb_refs r ON r.tenant_id = a.tenant_id AND r.campaign_id = a.campaign_id
             AND r.snapshot_no = a.kb_snapshot_no
        LEFT JOIN kb_entry_versions v ON v.tenant_id = r.tenant_id AND v.id = r.version_id
        """
    )
    op.execute("REVOKE ALL ON TABLE artifact_stale_refs FROM PUBLIC, mp_app")
    op.execute("GRANT SELECT ON TABLE artifact_stale_refs TO mp_app")

    op.execute(_OLD_GUARD.replace("__EXTRA__", _EXTRA))


def downgrade() -> None:
    op.execute(_OLD_GUARD.replace("__EXTRA__", ""))
    op.execute("DROP VIEW IF EXISTS artifact_stale_refs")
    op.execute("DROP TABLE IF EXISTS claim_checks")
    op.execute("DROP TABLE IF EXISTS campaign_artifacts")
    op.execute("DROP FUNCTION IF EXISTS artifacts_guard()")
    op.execute("DROP TABLE IF EXISTS llm_provider_usage")
    op.execute("ALTER TABLE tenant_llm_settings DROP CONSTRAINT llm_settings_provider_valid")
    op.execute(
        "ALTER TABLE tenant_llm_settings ADD CONSTRAINT llm_settings_provider_valid CHECK (provider IN ('mock'))"
    )
