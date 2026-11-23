"""tenants, users, memberships y audit_log (E2.2-a).

Revision ID: 0003_tenants_memberships
Revises: 0002_rls_primitives

Se ejecuta como mp_migrator con SET ROLE mp_owner. Principios:
- mp_app recibe SOLO lectura sobre tenants/users/memberships y lectura+inserción sobre audit_log.
  Las escrituras de tenants, users y memberships quedan diferidas hasta que exista identidad
  autenticada (E2.3): hoy ninguna ruta de la API puede acreditar quién es el actor.
- Sin funciones SECURITY DEFINER y sin ninguna que modifique app.tenant_id.
- RLS ENABLE + FORCE con políticas explícitas por orden (no FOR ALL).
- audit_log es de solo anexado por 4 capas: privilegios, ausencia de políticas de UPDATE/DELETE,
  triggers (también para el dueño y TRUNCATE) y fijación de `at` en el servidor.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0003_tenants_memberships"
down_revision: str | None = "0002_rls_primitives"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLES = ("tenants", "users", "memberships", "audit_log")


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE tenants (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            name text NOT NULL,
            slug text NOT NULL,
            is_demo boolean NOT NULL DEFAULT false,
            status text NOT NULL DEFAULT 'active',
            created_at timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT tenants_name_len CHECK (char_length(btrim(name)) BETWEEN 1 AND 200),
            CONSTRAINT tenants_slug_format
                CHECK (slug ~ '^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$'),
            CONSTRAINT tenants_slug_key UNIQUE (slug),
            CONSTRAINT tenants_status_valid CHECK (status IN ('active', 'suspended', 'archived'))
        )
        """
    )
    op.execute(
        """
        CREATE TABLE users (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            idp_subject text NOT NULL,
            email text NOT NULL,
            status text NOT NULL DEFAULT 'active',
            created_at timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT users_idp_subject_len CHECK (char_length(idp_subject) BETWEEN 1 AND 255),
            CONSTRAINT users_idp_subject_key UNIQUE (idp_subject),
            CONSTRAINT users_email_format CHECK (
                char_length(email) BETWEEN 3 AND 320 AND email = lower(email)
                AND email ~ '^[^@[:space:]]+@[^@[:space:]]+$'
            ),
            CONSTRAINT users_status_valid CHECK (status IN ('active', 'disabled'))
        )
        """
    )
    op.execute(
        """
        CREATE TABLE memberships (
            tenant_id uuid NOT NULL REFERENCES tenants (id) ON DELETE RESTRICT,
            user_id uuid NOT NULL REFERENCES users (id) ON DELETE RESTRICT,
            role text NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (tenant_id, user_id),
            CONSTRAINT memberships_role_valid
                CHECK (role IN ('owner', 'admin', 'editor', 'approver', 'viewer'))
        )
        """
    )
    op.execute("CREATE INDEX memberships_user_id_idx ON memberships (user_id)")
    op.execute(
        """
        CREATE TABLE audit_log (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id uuid NOT NULL REFERENCES tenants (id) ON DELETE RESTRICT,
            actor text NOT NULL,
            action text NOT NULL,
            entity text NOT NULL,
            entity_id text,
            at timestamptz NOT NULL DEFAULT now(),
            ip inet,
            CONSTRAINT audit_log_actor_len CHECK (char_length(actor) BETWEEN 1 AND 255),
            CONSTRAINT audit_log_action_len CHECK (char_length(action) BETWEEN 1 AND 100),
            CONSTRAINT audit_log_entity_len CHECK (char_length(entity) BETWEEN 1 AND 100),
            CONSTRAINT audit_log_entity_id_len
                CHECK (entity_id IS NULL OR char_length(entity_id) BETWEEN 1 AND 255)
        )
        """
    )
    op.execute("CREATE INDEX audit_log_tenant_at_idx ON audit_log (tenant_id, at)")

    # --- Privilegios: partir de cero (los privilegios por defecto concederían DML completo).
    for table in _TABLES:
        op.execute(f"REVOKE ALL ON TABLE {table} FROM PUBLIC")
        op.execute(f"REVOKE ALL ON TABLE {table} FROM mp_app")
    op.execute("GRANT SELECT ON TABLE tenants, users, memberships TO mp_app")
    op.execute("GRANT SELECT, INSERT ON TABLE audit_log TO mp_app")

    # --- RLS con políticas explícitas por orden.
    for table in _TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenants_select ON tenants FOR SELECT USING (id = app_current_tenant())"
    )
    # Un usuario es visible solo mientras comparta membresía con el tenant actual. La subconsulta
    # se evalúa con las políticas de memberships del propio invocador (sin SECURITY DEFINER).
    op.execute(
        """
        CREATE POLICY users_select ON users FOR SELECT USING (
            EXISTS (
                SELECT 1 FROM memberships m
                WHERE m.user_id = users.id AND m.tenant_id = app_current_tenant()
            )
        )
        """
    )
    op.execute(
        "CREATE POLICY memberships_select ON memberships FOR SELECT "
        "USING (tenant_id = app_current_tenant())"
    )
    op.execute(
        "CREATE POLICY audit_log_select ON audit_log FOR SELECT "
        "USING (tenant_id = app_current_tenant())"
    )
    op.execute(
        "CREATE POLICY audit_log_insert ON audit_log FOR INSERT "
        "WITH CHECK (tenant_id = app_current_tenant())"
    )

    # --- Triggers (funciones SECURITY INVOKER; ninguna toca app.tenant_id).
    op.execute(
        """
        CREATE FUNCTION tenants_guard_immutable() RETURNS trigger
        LANGUAGE plpgsql
        AS $$
        BEGIN
            IF NEW.is_demo IS DISTINCT FROM OLD.is_demo THEN
                RAISE EXCEPTION 'tenants.is_demo es inmutable';
            END IF;
            IF NEW.id IS DISTINCT FROM OLD.id THEN
                RAISE EXCEPTION 'tenants.id es inmutable';
            END IF;
            RETURN NEW;
        END
        $$
        """
    )
    op.execute(
        "CREATE TRIGGER tenants_guard_immutable BEFORE UPDATE ON tenants "
        "FOR EACH ROW EXECUTE FUNCTION tenants_guard_immutable()"
    )
    op.execute(
        """
        CREATE FUNCTION audit_log_reject_change() RETURNS trigger
        LANGUAGE plpgsql
        AS $$
        BEGIN
            RAISE EXCEPTION 'audit_log es de solo anexado: % no permitido', TG_OP;
        END
        $$
        """
    )
    op.execute(
        "CREATE TRIGGER audit_log_no_update_delete BEFORE UPDATE OR DELETE ON audit_log "
        "FOR EACH ROW EXECUTE FUNCTION audit_log_reject_change()"
    )
    op.execute(
        "CREATE TRIGGER audit_log_no_truncate BEFORE TRUNCATE ON audit_log "
        "FOR EACH STATEMENT EXECUTE FUNCTION audit_log_reject_change()"
    )
    op.execute(
        """
        CREATE FUNCTION audit_log_set_server_time() RETURNS trigger
        LANGUAGE plpgsql
        AS $$
        BEGIN
            NEW.at := now();
            RETURN NEW;
        END
        $$
        """
    )
    op.execute(
        "CREATE TRIGGER audit_log_server_time BEFORE INSERT ON audit_log "
        "FOR EACH ROW EXECUTE FUNCTION audit_log_set_server_time()"
    )
    for fn in (
        "tenants_guard_immutable()",
        "audit_log_reject_change()",
        "audit_log_set_server_time()",
    ):
        op.execute(f"REVOKE ALL ON FUNCTION {fn} FROM PUBLIC")


def downgrade() -> None:
    # La política de users depende de memberships: se retira primero (sin CASCADE a ciegas).
    op.execute("DROP POLICY IF EXISTS users_select ON users")
    for table in reversed(_TABLES):
        op.execute(f"DROP TABLE IF EXISTS {table}")
    op.execute("DROP FUNCTION IF EXISTS audit_log_set_server_time()")
    op.execute("DROP FUNCTION IF EXISTS audit_log_reject_change()")
    op.execute("DROP FUNCTION IF EXISTS tenants_guard_immutable()")
