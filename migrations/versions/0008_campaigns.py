"""Campañas (plan E5): campaigns, campaign_events, campaign_kb_refs, reglas de transición y revalidación.

Revision ID: 0008_campaigns
Revises: 0007_llm_registry

- El estado SOLO cambia con un evento válido: la inserción en campaign_events exige una regla de
  campaign_transition_rules (comando, desde, hacia), el rol/actor correspondientes y la versión esperada
  (bloqueo optimista + un solo evento por versión). El trigger de campaigns rechaza cambios de estado sin
  ese evento. Los eventos son de solo anexado; todo cambio de estado deja un evento.
- Aprobar exige un aprobador distinto del autor del brief y de quien lo envió, y que ninguna fuente KB
  usada esté revocada, vencida o sustituida (requiere revalidación).
- El snapshot de la KB usada (campaign_kb_refs) registra QUÉ versiones autorizadas se utilizaron.
Sin SECURITY DEFINER.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0008_campaigns"
down_revision: str | None = "0007_llm_registry"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Instantánea versionada de la tabla de transiciones (marketpilot.campaigns.machine.RULES).
RULES = (
    (
        "SUBMIT_BRIEF",
        "BORRADOR",
        "GENERANDO_ESTRATEGIA",
        "user",
        ["admin", "approver", "editor", "owner"],
    ),
    ("STRATEGY_READY", "GENERANDO_ESTRATEGIA", "ESTRATEGIA_EN_REVISION", "system", ["system"]),
    ("GENERATION_FAILED", "GENERANDO_ESTRATEGIA", "FALLIDA", "system", ["system"]),
    ("GENERATION_FAILED", "GENERANDO_CONTENIDO", "FALLIDA", "system", ["system"]),
    ("GENERATION_FAILED", "VALIDANDO_AFIRMACIONES", "FALLIDA", "system", ["system"]),
    (
        "REQUEST_STRATEGY_CHANGES",
        "ESTRATEGIA_EN_REVISION",
        "GENERANDO_ESTRATEGIA",
        "user",
        ["admin", "approver", "editor", "owner"],
    ),
    (
        "APPROVE_STRATEGY",
        "ESTRATEGIA_EN_REVISION",
        "ESTRATEGIA_APROBADA",
        "user",
        ["approver", "owner"],
    ),
    (
        "START_CONTENT",
        "ESTRATEGIA_APROBADA",
        "GENERANDO_CONTENIDO",
        "user",
        ["admin", "approver", "editor", "owner"],
    ),
    ("CONTENT_READY", "GENERANDO_CONTENIDO", "VALIDANDO_AFIRMACIONES", "system", ["system"]),
    ("VALIDATION_PASSED", "VALIDANDO_AFIRMACIONES", "CONTENIDO_EN_REVISION", "system", ["system"]),
    ("VALIDATION_BLOCKED", "VALIDANDO_AFIRMACIONES", "CONTENIDO_BLOQUEADO", "system", ["system"]),
    (
        "REVALIDATE",
        "CONTENIDO_BLOQUEADO",
        "VALIDANDO_AFIRMACIONES",
        "user",
        ["admin", "approver", "editor", "owner"],
    ),
    (
        "REGENERATE_CONTENT",
        "CONTENIDO_BLOQUEADO",
        "GENERANDO_CONTENIDO",
        "user",
        ["admin", "approver", "editor", "owner"],
    ),
    (
        "REQUEST_CONTENT_CHANGES",
        "CONTENIDO_EN_REVISION",
        "GENERANDO_CONTENIDO",
        "user",
        ["admin", "approver", "editor", "owner"],
    ),
    (
        "APPROVE_CONTENT",
        "CONTENIDO_EN_REVISION",
        "CONTENIDO_APROBADO",
        "user",
        ["approver", "owner"],
    ),
    (
        "REOPEN_STRATEGY",
        "ESTRATEGIA_APROBADA",
        "ESTRATEGIA_EN_REVISION",
        "user",
        ["approver", "owner"],
    ),
    (
        "REOPEN_STRATEGY",
        "CONTENIDO_BLOQUEADO",
        "ESTRATEGIA_EN_REVISION",
        "user",
        ["approver", "owner"],
    ),
    (
        "REOPEN_STRATEGY",
        "CONTENIDO_EN_REVISION",
        "ESTRATEGIA_EN_REVISION",
        "user",
        ["approver", "owner"],
    ),
    (
        "REOPEN_STRATEGY",
        "CONTENIDO_APROBADO",
        "ESTRATEGIA_EN_REVISION",
        "user",
        ["approver", "owner"],
    ),
    ("RETRY", "FALLIDA", "GENERANDO_ESTRATEGIA", "user", ["admin", "approver", "editor", "owner"]),
    ("RETRY", "FALLIDA", "GENERANDO_CONTENIDO", "user", ["admin", "approver", "editor", "owner"]),
    ("CANCEL", "BORRADOR", "CANCELADA", "user", ["admin", "owner"]),
    ("CANCEL", "GENERANDO_ESTRATEGIA", "CANCELADA", "user", ["admin", "owner"]),
    ("CANCEL", "ESTRATEGIA_EN_REVISION", "CANCELADA", "user", ["admin", "owner"]),
    ("CANCEL", "ESTRATEGIA_APROBADA", "CANCELADA", "user", ["admin", "owner"]),
    ("CANCEL", "GENERANDO_CONTENIDO", "CANCELADA", "user", ["admin", "owner"]),
    ("CANCEL", "VALIDANDO_AFIRMACIONES", "CANCELADA", "user", ["admin", "owner"]),
    ("CANCEL", "CONTENIDO_BLOQUEADO", "CANCELADA", "user", ["admin", "owner"]),
    ("CANCEL", "CONTENIDO_EN_REVISION", "CANCELADA", "user", ["admin", "owner"]),
    ("CANCEL", "FALLIDA", "CANCELADA", "user", ["admin", "owner"]),
)
_STATES = (
    "BORRADOR", "GENERANDO_ESTRATEGIA", "ESTRATEGIA_EN_REVISION", "ESTRATEGIA_APROBADA", "GENERANDO_CONTENIDO",
    "VALIDANDO_AFIRMACIONES", "CONTENIDO_BLOQUEADO", "CONTENIDO_EN_REVISION", "CONTENIDO_APROBADO", "FALLIDA", "CANCELADA",
)  # fmt: skip
_TABLES = ("campaigns", "campaign_events", "campaign_kb_refs")
_CTX = "tenant_id = app_current_tenant()"
_READ = "(app_actor_has_role(ARRAY['viewer', 'editor', 'approver', 'admin', 'owner']) OR app_actor_is_system())"
_WRITE = (
    "(app_actor_has_role(ARRAY['editor', 'approver', 'admin', 'owner']) OR app_actor_is_system())"
)


def _in(values: Sequence[str]) -> str:
    return ", ".join(f"'{v}'" for v in values)


def upgrade() -> None:
    op.execute(
        f"""
        CREATE TABLE campaign_transition_rules (
            command text NOT NULL,
            from_state text NOT NULL,
            to_state text NOT NULL,
            kind text NOT NULL,
            roles text[] NOT NULL,
            PRIMARY KEY (command, from_state, to_state),
            CONSTRAINT campaign_rules_states_valid CHECK (from_state IN ({_in(_STATES)}) AND to_state IN ({_in(_STATES)})),
            CONSTRAINT campaign_rules_kind_valid CHECK (kind IN ('user', 'system'))
        )
        """
    )
    for command, from_state, to_state, kind, roles in RULES:
        roles_sql = "ARRAY[" + ", ".join(f"'{r}'" for r in roles) + "]"
        op.execute(
            f"INSERT INTO campaign_transition_rules VALUES ('{command}', '{from_state}', '{to_state}', '{kind}', {roles_sql})"
        )
    op.execute(
        f"""
        CREATE TABLE campaigns (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id uuid NOT NULL REFERENCES tenants (id) ON DELETE RESTRICT,
            name text NOT NULL,
            objective text NOT NULL DEFAULT '',
            audience text NOT NULL DEFAULT '',
            channels text[] NOT NULL,
            budget_amount numeric(14, 2),
            budget_currency text,
            state text NOT NULL DEFAULT 'BORRADOR',
            previous_state text,
            retry_count integer NOT NULL DEFAULT 0,
            row_version integer NOT NULL DEFAULT 0,
            created_by uuid NOT NULL REFERENCES users (id) ON DELETE RESTRICT,
            submitted_by uuid REFERENCES users (id) ON DELETE RESTRICT,
            creation_key text,
            last_error_code text,
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now(),
            state_changed_at timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT campaigns_tenant_id_key UNIQUE (tenant_id, id),
            CONSTRAINT campaigns_creation_key_key UNIQUE (tenant_id, creation_key),
            CONSTRAINT campaigns_name_len CHECK (char_length(btrim(name)) BETWEEN 1 AND 200),
            CONSTRAINT campaigns_text_len CHECK (char_length(objective) <= 2000 AND char_length(audience) <= 2000),
            CONSTRAINT campaigns_channels_valid CHECK (
                cardinality(channels) BETWEEN 1 AND 7
                AND channels <@ ARRAY['email', 'instagram', 'facebook', 'linkedin', 'whatsapp', 'sitio_web', 'anuncios']),
            CONSTRAINT campaigns_budget_valid CHECK (budget_amount IS NULL OR budget_amount >= 0),
            CONSTRAINT campaigns_budget_pair CHECK ((budget_amount IS NULL) = (budget_currency IS NULL)),
            CONSTRAINT campaigns_currency_format CHECK (budget_currency IS NULL OR budget_currency ~ '^[A-Z]{{3}}$'),
            CONSTRAINT campaigns_state_valid CHECK (state IN ({_in(_STATES)})),
            CONSTRAINT campaigns_previous_valid CHECK (
                previous_state IS NULL OR previous_state IN ('GENERANDO_ESTRATEGIA', 'GENERANDO_CONTENIDO')),
            CONSTRAINT campaigns_retries_valid CHECK (retry_count BETWEEN 0 AND 3),
            CONSTRAINT campaigns_error_code_format CHECK (last_error_code IS NULL OR last_error_code ~ '^[A-Z0-9_]{{1,60}}$'),
            CONSTRAINT campaigns_version_nonneg CHECK (row_version >= 0)
        )
        """
    )
    op.execute(
        """
        CREATE TABLE campaign_events (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id uuid NOT NULL,
            campaign_id uuid NOT NULL,
            command text NOT NULL,
            from_state text NOT NULL,
            to_state text NOT NULL,
            actor text NOT NULL,
            idempotency_key text,
            row_version integer NOT NULL,
            payload jsonb NOT NULL DEFAULT '{}'::jsonb,
            at timestamptz NOT NULL DEFAULT now(),
            FOREIGN KEY (tenant_id, campaign_id) REFERENCES campaigns (tenant_id, id) ON DELETE RESTRICT,
            CONSTRAINT campaign_events_actor_format CHECK (actor = 'system:orchestrator' OR actor ~ '^user:[0-9a-f-]{36}$'),
            CONSTRAINT campaign_events_payload_object CHECK (jsonb_typeof(payload) = 'object'),
            CONSTRAINT campaign_events_version_key UNIQUE (tenant_id, campaign_id, row_version)
        )
        """
    )
    op.execute(
        "CREATE UNIQUE INDEX campaign_events_idempotency ON campaign_events (tenant_id, campaign_id, idempotency_key) "
        "WHERE idempotency_key IS NOT NULL"
    )
    op.execute(
        """
        CREATE TABLE campaign_kb_refs (
            tenant_id uuid NOT NULL,
            campaign_id uuid NOT NULL,
            snapshot_no integer NOT NULL,
            version_id uuid NOT NULL,
            entry_id uuid NOT NULL,
            kind text NOT NULL,
            key text NOT NULL,
            version_no integer NOT NULL,
            captured_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (tenant_id, campaign_id, snapshot_no, version_id),
            FOREIGN KEY (tenant_id, campaign_id) REFERENCES campaigns (tenant_id, id) ON DELETE RESTRICT,
            FOREIGN KEY (tenant_id, version_id) REFERENCES kb_entry_versions (tenant_id, id) ON DELETE RESTRICT,
            CONSTRAINT campaign_refs_snapshot_positive CHECK (snapshot_no >= 1)
        )
        """
    )
    op.execute(
        "ALTER TABLE llm_runs ADD CONSTRAINT llm_runs_campaign_fk FOREIGN KEY (tenant_id, campaign_id) "
        "REFERENCES campaigns (tenant_id, id) ON DELETE RESTRICT"
    )

    # ------------------------------------------------------------------ privilegios y RLS
    op.execute("REVOKE ALL ON TABLE campaign_transition_rules FROM PUBLIC, mp_app")
    op.execute("GRANT SELECT ON TABLE campaign_transition_rules TO mp_app")
    for table in _TABLES:
        op.execute(f"REVOKE ALL ON TABLE {table} FROM PUBLIC, mp_app")
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
    op.execute("GRANT SELECT, INSERT, UPDATE ON TABLE campaigns TO mp_app")
    op.execute("GRANT SELECT, INSERT ON TABLE campaign_events, campaign_kb_refs TO mp_app")

    op.execute(
        """
        CREATE FUNCTION campaign_event_allowed(cmd text, from_s text, to_s text, who text) RETURNS boolean
        LANGUAGE plpgsql STABLE
        AS $$
        DECLARE r campaign_transition_rules%ROWTYPE;
        BEGIN
            SELECT * INTO r FROM campaign_transition_rules
            WHERE command = cmd AND from_state = from_s AND to_state = to_s;
            IF NOT FOUND THEN
                RETURN false;
            END IF;
            IF r.kind = 'system' THEN
                RETURN who = 'system:orchestrator' AND app_actor_is_system();
            END IF;
            RETURN app_actor_user() IS NOT NULL AND who = 'user:' || app_actor_user()::text
                   AND app_actor_has_role(r.roles);
        END $$
        """
    )
    op.execute("REVOKE ALL ON FUNCTION campaign_event_allowed(text, text, text, text) FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION campaign_event_allowed(text, text, text, text) TO mp_app")

    op.execute(
        f"CREATE POLICY campaigns_select ON campaigns FOR SELECT TO mp_app USING ({_CTX} AND {_READ})"
    )
    op.execute(
        f"CREATE POLICY campaigns_insert ON campaigns FOR INSERT TO mp_app WITH CHECK ({_CTX} AND "
        f"app_actor_has_role(ARRAY['editor', 'approver', 'admin', 'owner']) AND created_by = app_actor_user() "
        f"AND state = 'BORRADOR' AND row_version = 0 AND retry_count = 0 AND previous_state IS NULL "
        f"AND submitted_by IS NULL)"
    )
    op.execute(
        f"CREATE POLICY campaigns_update ON campaigns FOR UPDATE TO mp_app USING ({_CTX} AND {_WRITE}) "
        f"WITH CHECK ({_CTX} AND {_WRITE})"
    )
    op.execute(
        f"CREATE POLICY campaign_events_select ON campaign_events FOR SELECT TO mp_app USING ({_CTX} AND {_READ})"
    )
    op.execute(
        f"CREATE POLICY campaign_events_insert ON campaign_events FOR INSERT TO mp_app WITH CHECK ("
        f"{_CTX} AND campaign_event_allowed(command, from_state, to_state, actor))"
    )
    op.execute(
        f"CREATE POLICY campaign_refs_select ON campaign_kb_refs FOR SELECT TO mp_app USING ({_CTX} AND {_READ})"
    )
    op.execute(
        f"CREATE POLICY campaign_refs_insert ON campaign_kb_refs FOR INSERT TO mp_app WITH CHECK ({_CTX} AND {_WRITE})"
    )

    # ------------------------------------------------------------------ revalidación (vista del invocador)
    op.execute(
        """
        CREATE VIEW campaign_stale_refs WITH (security_invoker = true) AS
        SELECT r.tenant_id, r.campaign_id, r.version_id, r.snapshot_no,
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
        FROM campaign_kb_refs r
        LEFT JOIN kb_entry_versions v ON v.tenant_id = r.tenant_id AND v.id = r.version_id
        WHERE r.snapshot_no = (
            SELECT max(r2.snapshot_no) FROM campaign_kb_refs r2
            WHERE r2.tenant_id = r.tenant_id AND r2.campaign_id = r.campaign_id)
        """
    )
    op.execute("REVOKE ALL ON TABLE campaign_stale_refs FROM PUBLIC, mp_app")
    op.execute("GRANT SELECT ON TABLE campaign_stale_refs TO mp_app")

    # ------------------------------------------------------------------ triggers
    op.execute(
        """
        CREATE FUNCTION campaign_events_guard() RETURNS trigger LANGUAGE plpgsql AS $$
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
            RETURN NEW;
        END $$
        """
    )
    op.execute(
        """
        CREATE FUNCTION campaigns_guard() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.id <> OLD.id OR NEW.tenant_id <> OLD.tenant_id OR NEW.created_by <> OLD.created_by
               OR NEW.created_at <> OLD.created_at OR NEW.creation_key IS DISTINCT FROM OLD.creation_key THEN
                RAISE EXCEPTION 'camp_err:immutable_identity';
            END IF;
            IF NEW.row_version <> OLD.row_version + 1 THEN
                RAISE EXCEPTION 'camp_err:stale_state';
            END IF;
            IF NEW.state <> OLD.state THEN
                IF NOT EXISTS (
                    SELECT 1 FROM campaign_events
                    WHERE tenant_id = NEW.tenant_id AND campaign_id = NEW.id AND from_state = OLD.state
                      AND to_state = NEW.state AND row_version = NEW.row_version) THEN
                    RAISE EXCEPTION 'camp_err:transition_without_event';
                END IF;
                NEW.state_changed_at := now();
            ELSIF OLD.state <> 'BORRADOR' AND (
                    NEW.name <> OLD.name OR NEW.objective <> OLD.objective OR NEW.audience <> OLD.audience
                    OR NEW.channels <> OLD.channels OR NEW.budget_amount IS DISTINCT FROM OLD.budget_amount
                    OR NEW.budget_currency IS DISTINCT FROM OLD.budget_currency) THEN
                RAISE EXCEPTION 'camp_err:brief_frozen';
            END IF;
            NEW.updated_at := now();
            RETURN NEW;
        END $$
        """
    )
    op.execute(
        "CREATE FUNCTION camp_reject_change() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN RAISE EXCEPTION 'camp_err:append_only'; END $$"
    )
    for fn in ("campaign_events_guard()", "campaigns_guard()", "camp_reject_change()"):
        op.execute(f"REVOKE ALL ON FUNCTION {fn} FROM PUBLIC")
    op.execute(
        "CREATE TRIGGER campaign_events_guard_trg BEFORE INSERT ON campaign_events FOR EACH ROW EXECUTE FUNCTION campaign_events_guard()"
    )
    op.execute(
        "CREATE TRIGGER campaigns_guard_trg BEFORE UPDATE ON campaigns FOR EACH ROW EXECUTE FUNCTION campaigns_guard()"
    )
    for table in ("campaigns", "campaign_events", "campaign_kb_refs", "campaign_transition_rules"):
        op.execute(
            f"CREATE TRIGGER {table}_no_truncate BEFORE TRUNCATE ON {table} FOR EACH STATEMENT EXECUTE FUNCTION camp_reject_change()"
        )
    for table in ("campaign_events", "campaign_kb_refs", "campaign_transition_rules"):
        op.execute(
            f"CREATE TRIGGER {table}_immutable BEFORE UPDATE OR DELETE ON {table} FOR EACH ROW EXECUTE FUNCTION camp_reject_change()"
        )
    op.execute(
        "CREATE TRIGGER campaigns_no_delete BEFORE DELETE ON campaigns FOR EACH ROW EXECUTE FUNCTION camp_reject_change()"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE llm_runs DROP CONSTRAINT IF EXISTS llm_runs_campaign_fk")
    op.execute("DROP VIEW IF EXISTS campaign_stale_refs")
    for table in ("campaign_kb_refs", "campaign_events", "campaigns", "campaign_transition_rules"):
        op.execute(f"DROP TABLE IF EXISTS {table}")
    for fn in (
        "camp_reject_change()",
        "campaigns_guard()",
        "campaign_events_guard()",
        "campaign_event_allowed(text, text, text, text)",
    ):
        op.execute(f"DROP FUNCTION IF EXISTS {fn}")
