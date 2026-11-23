"""Business Knowledge Base (plan E4): kb_entries, kb_entry_versions, kb_evidence, kb_events.

Revision ID: 0006_business_knowledge_base
Revises: 0005_membership_writes

Reglas de ARQUITECTURA §8 aplicadas en la BASE DE DATOS (la API es solo una primera barrera):
- Estados almacenados DEMO/PENDIENTE/APROBADO; VENCIDO se deriva (vista kb_authorized).
- DEMO solo en tenants demo y solo por carga de semillas (la API/mp_app solo crea PENDIENTE).
- Aprobar exige evidencia verificable, vigencia (y revisión en tipos críticos) y que el aprobador no
  sea autor, último editor ni quien envió. Rige para cualquier rol (también owner).
- Una versión aprobada o enviada nunca se edita en sitio; editar un registro aprobado crea otra
  versión PENDIENTE y la aprobada sigue vigente hasta aprobar la nueva (una sola versión abierta).
- Aprobar una versión sustituye (superseded_at) a las anteriores: revocar la última NO resucita
  versiones antiguas (p. ej. un precio viejo).
- Historial inmutable: sin DELETE, kb_events de solo anexado y generado por trigger (0 cambios de
  estado sin evento).
Sin SECURITY DEFINER: todo se ejecuta con los privilegios y RLS del invocador.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0006_business_knowledge_base"
down_revision: str | None = "0005_membership_writes"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLES = ("kb_entries", "kb_entry_versions", "kb_evidence", "kb_events")
_CONTENT_NEW = (
    "(NEW.title, NEW.description, NEW.content, NEW.price_amount, NEW.price_currency, NEW.key_dates, "
    "NEW.valid_from, NEW.valid_until, NEW.review_due_at, NEW.source_kind)"
)
_CONTENT_OLD = _CONTENT_NEW.replace("NEW.", "OLD.")


def upgrade() -> None:
    # ------------------------------------------------------------------ tablas
    op.execute(
        """
        CREATE TABLE kb_entries (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id uuid NOT NULL REFERENCES tenants (id) ON DELETE RESTRICT,
            kind text NOT NULL,
            key text NOT NULL,
            created_by uuid NOT NULL REFERENCES users (id) ON DELETE RESTRICT,
            created_at timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT kb_entries_kind_valid CHECK (kind IN ('business_profile', 'product', 'service')),
            CONSTRAINT kb_entries_key_format CHECK (key ~ '^[a-z0-9]([a-z0-9-]{0,78}[a-z0-9])?$'),
            CONSTRAINT kb_entries_profile_key CHECK (kind <> 'business_profile' OR key = 'profile'),
            CONSTRAINT kb_entries_tenant_id_key UNIQUE (tenant_id, id),
            CONSTRAINT kb_entries_logical_key UNIQUE (tenant_id, kind, key)
        )
        """
    )
    op.execute(
        """
        CREATE TABLE kb_entry_versions (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id uuid NOT NULL,
            entry_id uuid NOT NULL,
            version_no integer NOT NULL,
            status text NOT NULL,
            title text NOT NULL,
            description text NOT NULL DEFAULT '',
            content jsonb NOT NULL DEFAULT '{}'::jsonb,
            price_amount numeric(14, 2),
            price_currency text,
            key_dates jsonb NOT NULL DEFAULT '[]'::jsonb,
            valid_from timestamptz,
            valid_until timestamptz,
            review_due_at timestamptz,
            source_kind text NOT NULL DEFAULT 'manual',
            created_by uuid NOT NULL REFERENCES users (id) ON DELETE RESTRICT,
            last_edited_by uuid NOT NULL REFERENCES users (id) ON DELETE RESTRICT,
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now(),
            submitted_at timestamptz,
            submitted_by uuid REFERENCES users (id) ON DELETE RESTRICT,
            approved_by uuid REFERENCES users (id) ON DELETE RESTRICT,
            approved_at timestamptz,
            review_note text,
            superseded_at timestamptz,
            rev integer NOT NULL DEFAULT 0,
            FOREIGN KEY (tenant_id, entry_id) REFERENCES kb_entries (tenant_id, id) ON DELETE RESTRICT,
            CONSTRAINT kb_versions_tenant_id_key UNIQUE (tenant_id, id),
            CONSTRAINT kb_versions_number_key UNIQUE (tenant_id, entry_id, version_no),
            CONSTRAINT kb_versions_no_positive CHECK (version_no >= 1),
            CONSTRAINT kb_versions_status_valid CHECK (status IN ('DEMO', 'PENDIENTE', 'APROBADO')),
            CONSTRAINT kb_versions_title_len CHECK (char_length(btrim(title)) BETWEEN 1 AND 200),
            CONSTRAINT kb_versions_description_len CHECK (char_length(description) <= 5000),
            CONSTRAINT kb_versions_content_object CHECK (jsonb_typeof(content) = 'object'),
            CONSTRAINT kb_versions_dates_array CHECK (jsonb_typeof(key_dates) = 'array'),
            CONSTRAINT kb_versions_price_valid CHECK (price_amount IS NULL OR price_amount >= 0),
            CONSTRAINT kb_versions_currency_valid CHECK (price_currency IS NULL OR price_currency ~ '^[A-Z]{3}$'),
            CONSTRAINT kb_versions_price_pair CHECK ((price_amount IS NULL) = (price_currency IS NULL)),
            CONSTRAINT kb_versions_validity_order CHECK (valid_until IS NULL OR valid_from IS NULL OR valid_until > valid_from),
            CONSTRAINT kb_versions_review_order CHECK (review_due_at IS NULL OR valid_until IS NULL OR review_due_at <= valid_until),
            CONSTRAINT kb_versions_source_valid CHECK (source_kind IN ('manual', 'import', 'agent_suggested', 'seed')),
            CONSTRAINT kb_versions_note_len CHECK (review_note IS NULL OR char_length(review_note) <= 2000),
            CONSTRAINT kb_versions_demo_unapproved CHECK (status <> 'DEMO' OR (approved_by IS NULL AND approved_at IS NULL)),
            CONSTRAINT kb_versions_approved_fields CHECK (
                (status = 'APROBADO') = (approved_by IS NOT NULL AND approved_at IS NOT NULL)
            ),
            CONSTRAINT kb_versions_approved_requirements CHECK (
                status <> 'APROBADO' OR (
                    submitted_at IS NOT NULL AND valid_from IS NOT NULL
                    AND approved_by <> created_by AND approved_by <> last_edited_by
                    AND approved_by IS DISTINCT FROM submitted_by
                    AND source_kind <> 'agent_suggested'
                )
            ),
            CONSTRAINT kb_versions_critical_needs_dates CHECK (
                status <> 'APROBADO'
                OR NOT (price_amount IS NOT NULL OR jsonb_array_length(key_dates) > 0)
                OR (valid_until IS NOT NULL AND review_due_at IS NOT NULL)
            ),
            CONSTRAINT kb_versions_submitted_pair CHECK ((submitted_at IS NULL) = (submitted_by IS NULL))
        )
        """
    )
    # Una sola versión abierta (PENDIENTE) por registro: serializa ediciones concurrentes.
    op.execute(
        "CREATE UNIQUE INDEX kb_one_open_version ON kb_entry_versions (tenant_id, entry_id) "
        "WHERE status = 'PENDIENTE'"
    )
    op.execute(
        "CREATE INDEX kb_versions_entry_idx ON kb_entry_versions (tenant_id, entry_id, version_no)"
    )
    op.execute(
        """
        CREATE TABLE kb_evidence (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id uuid NOT NULL,
            version_id uuid NOT NULL,
            evidence_type text NOT NULL,
            reference text NOT NULL,
            captured_at timestamptz,
            checksum text,
            note text,
            registered_by uuid NOT NULL REFERENCES users (id) ON DELETE RESTRICT,
            created_at timestamptz NOT NULL DEFAULT now(),
            FOREIGN KEY (tenant_id, version_id) REFERENCES kb_entry_versions (tenant_id, id) ON DELETE RESTRICT,
            CONSTRAINT kb_evidence_type_valid CHECK (evidence_type IN ('documento', 'url', 'declaracion_firmada', 'otro')),
            CONSTRAINT kb_evidence_reference_len CHECK (char_length(btrim(reference)) BETWEEN 1 AND 2000),
            CONSTRAINT kb_evidence_checksum_format CHECK (checksum IS NULL OR checksum ~ '^[0-9a-f]{64}$'),
            CONSTRAINT kb_evidence_note_len CHECK (note IS NULL OR char_length(note) <= 2000)
        )
        """
    )
    op.execute("CREATE INDEX kb_evidence_version_idx ON kb_evidence (tenant_id, version_id)")
    op.execute(
        """
        CREATE TABLE kb_events (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id uuid NOT NULL,
            entry_id uuid NOT NULL,
            version_id uuid NOT NULL,
            actor text NOT NULL,
            action text NOT NULL,
            from_status text,
            to_status text,
            note text,
            at timestamptz NOT NULL DEFAULT now(),
            FOREIGN KEY (tenant_id, entry_id) REFERENCES kb_entries (tenant_id, id) ON DELETE RESTRICT,
            FOREIGN KEY (tenant_id, version_id) REFERENCES kb_entry_versions (tenant_id, id) ON DELETE RESTRICT,
            CONSTRAINT kb_events_action_valid CHECK (action IN (
                'CREATED', 'VERSION_CREATED', 'EDITED', 'EVIDENCE_ADDED', 'EVIDENCE_REMOVED',
                'SUBMITTED', 'APPROVED', 'REJECTED', 'REVOKED', 'SUPERSEDED')),
            CONSTRAINT kb_events_actor_len CHECK (char_length(actor) BETWEEN 1 AND 255)
        )
        """
    )
    op.execute("CREATE INDEX kb_events_entry_idx ON kb_events (tenant_id, entry_id, at)")

    # ------------------------------------------------------------------ funciones de apoyo
    op.execute(
        "CREATE FUNCTION kb_is_critical(price numeric, dates jsonb) RETURNS boolean "
        "LANGUAGE sql IMMUTABLE AS $$ SELECT price IS NOT NULL OR jsonb_array_length(dates) > 0 $$"
    )
    for name, roles in (
        ("app_actor_can_write_kb", "('editor', 'approver', 'admin', 'owner')"),
        ("app_actor_can_approve_kb", "('approver', 'owner')"),
        ("app_actor_reads_drafts", "('editor', 'approver', 'admin', 'owner')"),
    ):
        op.execute(
            f"CREATE FUNCTION {name}() RETURNS boolean LANGUAGE plpgsql STABLE "
            f"AS $$ BEGIN RETURN app_actor_verified() AND app_actor_role() IN {roles}; END $$"
        )
    for fn in (
        "kb_is_critical(numeric, jsonb)",
        "app_actor_can_write_kb()",
        "app_actor_can_approve_kb()",
        "app_actor_reads_drafts()",
    ):
        op.execute(f"REVOKE ALL ON FUNCTION {fn} FROM PUBLIC")
        op.execute(f"GRANT EXECUTE ON FUNCTION {fn} TO mp_app")

    # ------------------------------------------------------------------ privilegios y RLS
    for table in _TABLES:
        op.execute(f"REVOKE ALL ON TABLE {table} FROM PUBLIC")
        op.execute(f"REVOKE ALL ON TABLE {table} FROM mp_app")
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
    op.execute("GRANT SELECT, INSERT ON TABLE kb_entries TO mp_app")
    op.execute("GRANT SELECT, INSERT, UPDATE ON TABLE kb_entry_versions TO mp_app")
    op.execute("GRANT SELECT, INSERT, DELETE ON TABLE kb_evidence TO mp_app")
    op.execute("GRANT SELECT, INSERT ON TABLE kb_events TO mp_app")

    ctx = "tenant_id = app_current_tenant()"
    op.execute(f"CREATE POLICY kb_entries_select ON kb_entries FOR SELECT TO mp_app USING ({ctx})")
    op.execute(
        f"CREATE POLICY kb_entries_insert ON kb_entries FOR INSERT TO mp_app WITH CHECK ("
        f"{ctx} AND created_by = app_actor_user() AND app_actor_can_write_kb())"
    )
    op.execute(
        f"CREATE POLICY kb_versions_select ON kb_entry_versions FOR SELECT TO mp_app USING ("
        f"{ctx} AND (status IN ('APROBADO', 'DEMO') OR app_actor_reads_drafts()))"
    )
    op.execute(
        f"CREATE POLICY kb_versions_insert ON kb_entry_versions FOR INSERT TO mp_app WITH CHECK ("
        f"{ctx} AND status = 'PENDIENTE' AND submitted_at IS NULL AND approved_by IS NULL "
        f"AND superseded_at IS NULL AND created_by = app_actor_user() AND last_edited_by = created_by "
        f"AND app_actor_can_write_kb())"
    )
    op.execute(
        f"CREATE POLICY kb_versions_update ON kb_entry_versions FOR UPDATE TO mp_app "
        f"USING ({ctx} AND app_actor_can_write_kb()) WITH CHECK ({ctx} AND app_actor_can_write_kb())"
    )
    op.execute(
        f"CREATE POLICY kb_evidence_select ON kb_evidence FOR SELECT TO mp_app USING ("
        f"{ctx} AND app_actor_reads_drafts())"
    )
    op.execute(
        f"CREATE POLICY kb_evidence_insert ON kb_evidence FOR INSERT TO mp_app WITH CHECK ("
        f"{ctx} AND registered_by = app_actor_user() AND app_actor_can_write_kb())"
    )
    op.execute(
        f"CREATE POLICY kb_evidence_delete ON kb_evidence FOR DELETE TO mp_app USING ("
        f"{ctx} AND app_actor_can_write_kb())"
    )
    op.execute(
        f"CREATE POLICY kb_events_select ON kb_events FOR SELECT TO mp_app USING ("
        f"{ctx} AND app_actor_reads_drafts())"
    )
    op.execute(
        f"CREATE POLICY kb_events_insert ON kb_events FOR INSERT TO mp_app WITH CHECK ("
        f"{ctx} AND actor = 'user:' || app_actor_user()::text AND app_actor_can_write_kb())"
    )

    # ------------------------------------------------------------------ triggers
    op.execute(
        """
        CREATE FUNCTION kb_versions_before_insert() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.status NOT IN ('PENDIENTE', 'DEMO') THEN
                RAISE EXCEPTION 'kb_err:invalid_initial_status';
            END IF;
            IF NEW.status = 'DEMO' AND NOT COALESCE(
                (SELECT is_demo FROM tenants WHERE id = NEW.tenant_id), false) THEN
                RAISE EXCEPTION 'kb_err:demo_only_in_demo_tenants';
            END IF;
            IF app_actor_user() IS NOT NULL AND NEW.created_by IS DISTINCT FROM app_actor_user() THEN
                RAISE EXCEPTION 'kb_err:author_mismatch';
            END IF;
            NEW.rev := 0;
            NEW.updated_at := now();
            RETURN NEW;
        END $$
        """
    )
    op.execute(
        f"""
        CREATE FUNCTION kb_versions_before_update() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE
            acting boolean := app_actor_user() IS NOT NULL;
            same_content boolean := {_CONTENT_NEW} IS NOT DISTINCT FROM {_CONTENT_OLD};
        BEGIN
            IF NEW.id <> OLD.id OR NEW.tenant_id <> OLD.tenant_id OR NEW.entry_id <> OLD.entry_id
               OR NEW.version_no <> OLD.version_no OR NEW.created_by <> OLD.created_by
               OR NEW.created_at <> OLD.created_at THEN
                RAISE EXCEPTION 'kb_err:immutable_identity';
            END IF;
            NEW.rev := OLD.rev + 1;
            NEW.updated_at := now();

            -- Sustitución de versiones anteriores (solo se marca superseded_at).
            IF NEW.status = OLD.status AND OLD.status IN ('APROBADO', 'DEMO')
               AND OLD.superseded_at IS NULL AND NEW.superseded_at IS NOT NULL THEN
                IF NOT same_content OR NEW.approved_by IS DISTINCT FROM OLD.approved_by
                   OR NEW.submitted_at IS DISTINCT FROM OLD.submitted_at THEN
                    RAISE EXCEPTION 'kb_err:approved_is_immutable';
                END IF;
                RETURN NEW;
            END IF;

            IF OLD.status = 'PENDIENTE' AND NEW.status = 'PENDIENTE' THEN
                IF OLD.submitted_at IS NULL AND NEW.submitted_at IS NULL THEN  -- edición de borrador
                    IF acting AND NEW.last_edited_by IS DISTINCT FROM app_actor_user() THEN
                        RAISE EXCEPTION 'kb_err:editor_mismatch';
                    END IF;
                    IF NEW.approved_by IS NOT NULL OR NEW.superseded_at IS DISTINCT FROM OLD.superseded_at THEN
                        RAISE EXCEPTION 'kb_err:invalid_transition';
                    END IF;
                    RETURN NEW;
                ELSIF OLD.submitted_at IS NULL AND NEW.submitted_at IS NOT NULL THEN  -- enviar
                    IF NOT same_content OR NEW.last_edited_by <> OLD.last_edited_by THEN
                        RAISE EXCEPTION 'kb_err:submit_cannot_change_content';
                    END IF;
                    IF acting AND NEW.submitted_by IS DISTINCT FROM app_actor_user() THEN
                        RAISE EXCEPTION 'kb_err:submitter_mismatch';
                    END IF;
                    RETURN NEW;
                ELSIF OLD.submitted_at IS NOT NULL AND NEW.submitted_at IS NULL THEN  -- rechazar
                    IF acting AND NOT app_actor_can_approve_kb() THEN
                        RAISE EXCEPTION 'kb_err:approver_role_required';
                    END IF;
                    IF NOT same_content OR NEW.last_edited_by <> OLD.last_edited_by
                       OR NEW.review_note IS NULL OR btrim(NEW.review_note) = '' THEN
                        RAISE EXCEPTION 'kb_err:reject_requires_note';
                    END IF;
                    NEW.submitted_by := NULL;
                    RETURN NEW;
                END IF;
                RAISE EXCEPTION 'kb_err:awaiting_review_is_frozen';
            END IF;

            IF OLD.status = 'PENDIENTE' AND NEW.status = 'APROBADO' THEN  -- aprobar
                IF OLD.submitted_at IS NULL THEN
                    RAISE EXCEPTION 'kb_err:not_submitted';
                END IF;
                IF acting AND NOT app_actor_can_approve_kb() THEN
                    RAISE EXCEPTION 'kb_err:approver_role_required';
                END IF;
                IF acting AND NEW.approved_by IS DISTINCT FROM app_actor_user() THEN
                    RAISE EXCEPTION 'kb_err:approver_mismatch';
                END IF;
                IF NOT same_content OR NEW.submitted_at IS DISTINCT FROM OLD.submitted_at THEN
                    RAISE EXCEPTION 'kb_err:approve_cannot_change_content';
                END IF;
                IF NEW.approved_by IN (OLD.created_by, OLD.last_edited_by)
                   OR NEW.approved_by IS NOT DISTINCT FROM OLD.submitted_by THEN
                    RAISE EXCEPTION 'kb_err:author_cannot_approve';
                END IF;
                IF NOT EXISTS (
                    SELECT 1 FROM kb_evidence e
                    WHERE e.tenant_id = NEW.tenant_id AND e.version_id = NEW.id AND (
                        e.evidence_type = 'documento'
                        OR (e.evidence_type = 'url' AND e.captured_at IS NOT NULL AND e.checksum IS NOT NULL)
                        OR (e.evidence_type = 'declaracion_firmada' AND btrim(COALESCE(e.note, '')) <> ''))
                ) THEN
                    RAISE EXCEPTION 'kb_err:evidence_required';
                END IF;
                IF NEW.valid_from IS NULL THEN
                    RAISE EXCEPTION 'kb_err:validity_required';
                END IF;
                IF kb_is_critical(NEW.price_amount, NEW.key_dates)
                   AND (NEW.valid_until IS NULL OR NEW.review_due_at IS NULL) THEN
                    RAISE EXCEPTION 'kb_err:validity_required';
                END IF;
                NEW.approved_at := now();
                NEW.review_note := NULL;
                -- Las versiones anteriores quedan sustituidas de forma permanente.
                UPDATE kb_entry_versions SET superseded_at = now()
                WHERE tenant_id = NEW.tenant_id AND entry_id = NEW.entry_id AND id <> NEW.id
                  AND status IN ('APROBADO', 'DEMO') AND superseded_at IS NULL;
                RETURN NEW;
            END IF;

            IF OLD.status = 'APROBADO' AND NEW.status = 'PENDIENTE' THEN  -- revocar
                IF acting AND NOT app_actor_can_approve_kb() THEN
                    RAISE EXCEPTION 'kb_err:approver_role_required';
                END IF;
                IF NOT same_content OR NEW.review_note IS NULL OR btrim(NEW.review_note) = ''
                   OR NEW.approved_by IS NOT NULL OR NEW.submitted_at IS NOT NULL
                   OR NEW.superseded_at IS DISTINCT FROM OLD.superseded_at THEN
                    RAISE EXCEPTION 'kb_err:revoke_requires_note';
                END IF;
                NEW.submitted_by := NULL;
                RETURN NEW;
            END IF;

            IF OLD.status IN ('APROBADO', 'DEMO') AND NEW.status = OLD.status THEN
                RAISE EXCEPTION 'kb_err:approved_is_immutable';
            END IF;
            RAISE EXCEPTION 'kb_err:invalid_transition';
        END $$
        """
    )
    op.execute(
        """
        CREATE FUNCTION kb_versions_log_event() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE
            act text;
            who text := CASE WHEN app_actor_user() IS NOT NULL
                             THEN 'user:' || app_actor_user()::text ELSE 'system' END;
            note_text text := NULL;
        BEGIN
            IF TG_OP = 'INSERT' THEN
                act := CASE WHEN NEW.version_no = 1 THEN 'CREATED' ELSE 'VERSION_CREATED' END;
            ELSIF OLD.status = 'PENDIENTE' AND NEW.status = 'APROBADO' THEN act := 'APPROVED';
            ELSIF OLD.status = 'APROBADO' AND NEW.status = 'PENDIENTE' THEN
                act := 'REVOKED'; note_text := NEW.review_note;
            ELSIF OLD.submitted_at IS NULL AND NEW.submitted_at IS NOT NULL THEN act := 'SUBMITTED';
            ELSIF OLD.submitted_at IS NOT NULL AND NEW.submitted_at IS NULL THEN
                act := 'REJECTED'; note_text := NEW.review_note;
            ELSIF OLD.superseded_at IS NULL AND NEW.superseded_at IS NOT NULL THEN act := 'SUPERSEDED';
            ELSE act := 'EDITED';
            END IF;
            INSERT INTO kb_events (tenant_id, entry_id, version_id, actor, action, from_status, to_status, note)
            VALUES (NEW.tenant_id, NEW.entry_id, NEW.id, who, act,
                    CASE WHEN TG_OP = 'INSERT' THEN NULL ELSE OLD.status END, NEW.status, note_text);
            RETURN NULL;
        END $$
        """
    )
    op.execute(
        """
        CREATE FUNCTION kb_evidence_guard() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE v kb_entry_versions%ROWTYPE;
        BEGIN
            IF TG_OP = 'UPDATE' THEN
                RAISE EXCEPTION 'kb_err:evidence_is_immutable';
            END IF;
            IF TG_OP = 'INSERT' THEN
                SELECT * INTO v FROM kb_entry_versions
                WHERE tenant_id = NEW.tenant_id AND id = NEW.version_id;
            ELSE
                SELECT * INTO v FROM kb_entry_versions
                WHERE tenant_id = OLD.tenant_id AND id = OLD.version_id;
            END IF;
            IF NOT FOUND OR v.status <> 'PENDIENTE' OR v.submitted_at IS NOT NULL THEN
                RAISE EXCEPTION 'kb_err:evidence_only_on_drafts';
            END IF;
            IF TG_OP = 'INSERT' THEN
                IF app_actor_user() IS NOT NULL AND NEW.registered_by IS DISTINCT FROM app_actor_user() THEN
                    RAISE EXCEPTION 'kb_err:registrar_mismatch';
                END IF;
                RETURN NEW;
            END IF;
            RETURN OLD;
        END $$
        """
    )
    op.execute(
        """
        CREATE FUNCTION kb_evidence_log_event() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE
            who text := CASE WHEN app_actor_user() IS NOT NULL
                             THEN 'user:' || app_actor_user()::text ELSE 'system' END;
            tid uuid;
            vid uuid;
            etype text;
        BEGIN
            IF TG_OP = 'INSERT' THEN
                tid := NEW.tenant_id; vid := NEW.version_id; etype := NEW.evidence_type;
            ELSE
                tid := OLD.tenant_id; vid := OLD.version_id; etype := OLD.evidence_type;
            END IF;
            INSERT INTO kb_events (tenant_id, entry_id, version_id, actor, action, note)
            SELECT v.tenant_id, v.entry_id, v.id, who,
                   CASE WHEN TG_OP = 'INSERT' THEN 'EVIDENCE_ADDED' ELSE 'EVIDENCE_REMOVED' END,
                   etype
            FROM kb_entry_versions v WHERE v.tenant_id = tid AND v.id = vid;
            RETURN NULL;
        END $$
        """
    )
    op.execute(
        "CREATE FUNCTION kb_reject_change() RETURNS trigger LANGUAGE plpgsql AS $$ "
        "BEGIN RAISE EXCEPTION 'kb_err:append_only'; END $$"
    )
    for fn in (
        "kb_versions_before_insert()",
        "kb_versions_before_update()",
        "kb_versions_log_event()",
        "kb_evidence_guard()",
        "kb_evidence_log_event()",
        "kb_reject_change()",
    ):
        op.execute(f"REVOKE ALL ON FUNCTION {fn} FROM PUBLIC")
    op.execute(
        "CREATE TRIGGER kb_versions_ins BEFORE INSERT ON kb_entry_versions "
        "FOR EACH ROW EXECUTE FUNCTION kb_versions_before_insert()"
    )
    op.execute(
        "CREATE TRIGGER kb_versions_upd BEFORE UPDATE ON kb_entry_versions "
        "FOR EACH ROW EXECUTE FUNCTION kb_versions_before_update()"
    )
    op.execute(
        "CREATE TRIGGER kb_versions_no_delete BEFORE DELETE ON kb_entry_versions "
        "FOR EACH ROW EXECUTE FUNCTION kb_reject_change()"
    )
    op.execute(
        "CREATE TRIGGER kb_versions_no_truncate BEFORE TRUNCATE ON kb_entry_versions "
        "FOR EACH STATEMENT EXECUTE FUNCTION kb_reject_change()"
    )
    op.execute(
        "CREATE TRIGGER kb_versions_events AFTER INSERT OR UPDATE ON kb_entry_versions "
        "FOR EACH ROW EXECUTE FUNCTION kb_versions_log_event()"
    )
    op.execute(
        "CREATE TRIGGER kb_evidence_guard_trg BEFORE INSERT OR UPDATE OR DELETE ON kb_evidence "
        "FOR EACH ROW EXECUTE FUNCTION kb_evidence_guard()"
    )
    op.execute(
        "CREATE TRIGGER kb_evidence_events AFTER INSERT OR DELETE ON kb_evidence "
        "FOR EACH ROW EXECUTE FUNCTION kb_evidence_log_event()"
    )
    for table in ("kb_entries", "kb_events"):
        op.execute(
            f"CREATE TRIGGER {table}_no_change BEFORE UPDATE OR DELETE ON {table} "
            f"FOR EACH ROW EXECUTE FUNCTION kb_reject_change()"
        )
        op.execute(
            f"CREATE TRIGGER {table}_no_truncate BEFORE TRUNCATE ON {table} "
            f"FOR EACH STATEMENT EXECUTE FUNCTION kb_reject_change()"
        )
    op.execute(
        "CREATE TRIGGER kb_evidence_no_truncate BEFORE TRUNCATE ON kb_evidence "
        "FOR EACH STATEMENT EXECUTE FUNCTION kb_reject_change()"
    )

    # ------------------------------------------------------------------ información vigente
    op.execute(
        """
        CREATE VIEW kb_authorized WITH (security_invoker = true) AS
        SELECT v.id AS version_id, v.tenant_id, v.entry_id, e.kind, e.key, v.version_no, v.status,
               v.title, v.description, v.content, v.price_amount, v.price_currency, v.key_dates,
               v.valid_from, v.valid_until, v.review_due_at, v.approved_at
        FROM kb_entry_versions v
        JOIN kb_entries e ON e.tenant_id = v.tenant_id AND e.id = v.entry_id
        WHERE v.superseded_at IS NULL AND (
            (v.status = 'APROBADO' AND v.valid_from <= now()
             AND (v.valid_until IS NULL OR v.valid_until > now())
             AND (NOT kb_is_critical(v.price_amount, v.key_dates)
                  OR (v.review_due_at IS NOT NULL AND v.review_due_at > now())))
            OR (v.status = 'DEMO' AND EXISTS (
                SELECT 1 FROM tenants t WHERE t.id = v.tenant_id AND t.is_demo))
        )
        """
    )
    op.execute("REVOKE ALL ON TABLE kb_authorized FROM PUBLIC, mp_app")
    op.execute("GRANT SELECT ON TABLE kb_authorized TO mp_app")


def downgrade() -> None:
    op.execute("DROP VIEW IF EXISTS kb_authorized")
    for table in ("kb_events", "kb_evidence", "kb_entry_versions", "kb_entries"):
        op.execute(f"DROP TABLE IF EXISTS {table}")
    for fn in (
        "kb_reject_change()",
        "kb_evidence_log_event()",
        "kb_evidence_guard()",
        "kb_versions_log_event()",
        "kb_versions_before_update()",
        "kb_versions_before_insert()",
        "app_actor_reads_drafts()",
        "app_actor_can_approve_kb()",
        "app_actor_can_write_kb()",
        "kb_is_critical(numeric, jsonb)",
    ):
        op.execute(f"DROP FUNCTION IF EXISTS {fn}")
