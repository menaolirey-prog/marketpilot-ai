"""identidad (issuer, subject), roles mp_auth/mp_provisioner y protección del último owner (E2.2-b).

Revision ID: 0004_identity_provisioning
Revises: 0003_tenants_memberships

Se ejecuta como mp_migrator con SET ROLE mp_owner. Sin funciones SECURITY DEFINER.
- users: la identidad es el par (idp_issuer, idp_subject); el correo NO identifica a nadie.
- mp_auth (solo lectura): resuelve únicamente al usuario cuyo (issuer, subject) esté fijado en la
  transacción y sus membresías. Es un componente de confianza: la sesión de PostgreSQL no prueba
  criptográficamente la identidad; solo la futura capa de autenticación puede usar esa credencial.
- mp_provisioner (solo INSERT): crea tenant + owner inicial + auditoría desde una CLI local.
- Las políticas de aislamiento de E2.2-a pasan a aplicarse únicamente a mp_app.
- memberships: un tenant nunca se queda sin owner (trigger diferido + bloqueo consultivo por tenant).
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0004_identity_provisioning"
down_revision: str | None = "0003_tenants_memberships"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_APP_POLICIES = (
    ("tenants_select", "tenants"),
    ("users_select", "users"),
    ("memberships_select", "memberships"),
    ("audit_log_select", "audit_log"),
    ("audit_log_insert", "audit_log"),
)


def upgrade() -> None:
    # FORCE RLS impide al dueño ver filas sin contexto: se suspende SOLO dentro de esta transacción
    # para comprobar de verdad que users está vacía (DDL transaccional: no queda efecto si falla).
    op.execute("ALTER TABLE users NO FORCE ROW LEVEL SECURITY")
    op.execute(
        """
        DO $$
        BEGIN
            IF (SELECT count(*) FROM pg_roles WHERE rolname IN ('mp_auth', 'mp_provisioner')) <> 2 THEN
                RAISE EXCEPTION 'Faltan mp_auth/mp_provisioner: ejecute python -m marketpilot.db.bootstrap';
            END IF;
            IF EXISTS (SELECT 1 FROM users) THEN
                RAISE EXCEPTION 'users no está vacía: asigne idp_issuer manualmente antes de migrar';
            END IF;
        END $$;
        """
    )
    op.execute("ALTER TABLE users FORCE ROW LEVEL SECURITY")

    # --- Identidad: (issuer, subject). Tabla vacía garantizada por la comprobación anterior.
    op.execute("ALTER TABLE users ADD COLUMN idp_issuer text NOT NULL")
    op.execute(
        "ALTER TABLE users ADD CONSTRAINT users_idp_issuer_format "
        "CHECK (char_length(idp_issuer) BETWEEN 9 AND 512 AND idp_issuer ~ '^https://[^[:space:]]+$')"
    )
    op.execute(
        "ALTER TABLE users ADD CONSTRAINT users_idp_subject_chars "
        "CHECK (idp_subject !~ '[[:cntrl:]]')"
    )
    op.execute("ALTER TABLE users DROP CONSTRAINT users_idp_subject_key")
    op.execute(
        "ALTER TABLE users ADD CONSTRAINT users_identity_key UNIQUE (idp_issuer, idp_subject)"
    )

    # --- Contexto de identidad (solo lo puede leer mp_auth; lo fija la capa de autenticación).
    for name, key in (
        ("app_auth_issuer", "app.auth_issuer"),
        ("app_auth_subject", "app.auth_subject"),
    ):
        op.execute(
            f"CREATE FUNCTION {name}() RETURNS text LANGUAGE sql STABLE "
            f"AS $$ SELECT NULLIF(current_setting('{key}', true), '') $$"
        )
        op.execute(f"REVOKE ALL ON FUNCTION {name}() FROM PUBLIC")
        op.execute(f"GRANT EXECUTE ON FUNCTION {name}() TO mp_auth")

    # --- Las políticas de aislamiento por tenant son exclusivas de mp_app.
    for policy, table in _APP_POLICIES:
        op.execute(f"ALTER POLICY {policy} ON {table} TO mp_app")

    # --- Privilegios mínimos de los nuevos roles (partir de cero).
    for table in ("tenants", "users", "memberships", "audit_log"):
        op.execute(f"REVOKE ALL ON TABLE {table} FROM mp_auth, mp_provisioner")
    op.execute("GRANT SELECT ON TABLE tenants, users, memberships TO mp_auth")
    op.execute("GRANT INSERT ON TABLE tenants, users, memberships, audit_log TO mp_provisioner")

    # --- mp_auth: solo la identidad fijada y lo que cuelga de ella (sin contexto = 0 filas).
    op.execute(
        "CREATE POLICY users_auth_select ON users FOR SELECT TO mp_auth "
        "USING (idp_issuer = app_auth_issuer() AND idp_subject = app_auth_subject())"
    )
    # Estas subconsultas se evalúan con las políticas de mp_auth: parten de users_auth_select.
    op.execute(
        "CREATE POLICY memberships_auth_select ON memberships FOR SELECT TO mp_auth "
        "USING (EXISTS (SELECT 1 FROM users u WHERE u.id = memberships.user_id))"
    )
    op.execute(
        "CREATE POLICY tenants_auth_select ON tenants FOR SELECT TO mp_auth "
        "USING (EXISTS (SELECT 1 FROM memberships m WHERE m.tenant_id = tenants.id))"
    )

    # --- mp_provisioner: solo INSERT, con condiciones mínimas en cada fila.
    op.execute(
        "CREATE POLICY tenants_prov_insert ON tenants FOR INSERT TO mp_provisioner "
        "WITH CHECK (status = 'active')"
    )
    op.execute(
        "CREATE POLICY users_prov_insert ON users FOR INSERT TO mp_provisioner "
        "WITH CHECK (status = 'active')"
    )
    op.execute(
        "CREATE POLICY memberships_prov_insert ON memberships FOR INSERT TO mp_provisioner "
        "WITH CHECK (role = 'owner')"
    )
    op.execute(
        "CREATE POLICY audit_log_prov_insert ON audit_log FOR INSERT TO mp_provisioner "
        "WITH CHECK (actor LIKE 'operator:_%')"
    )

    # --- Último owner: trigger diferido (permite intercambiar owners en una transacción).
    op.execute(
        """
        CREATE FUNCTION memberships_guard_last_owner() RETURNS trigger
        LANGUAGE plpgsql
        AS $$
        BEGIN
            IF OLD.role <> 'owner' THEN
                RETURN NULL;
            END IF;
            IF TG_OP = 'UPDATE' AND NEW.role = 'owner'
               AND NEW.tenant_id = OLD.tenant_id AND NEW.user_id = OLD.user_id THEN
                RETURN NULL;
            END IF;
            -- Con una instantánea fija (REPEATABLE READ/SERIALIZABLE) el recuento podría ser
            -- obsoleto tras esperar el bloqueo: se falla cerrado.
            IF current_setting('transaction_isolation') <> 'read committed' THEN
                RAISE EXCEPTION 'La protección del último owner exige READ COMMITTED'
                    USING ERRCODE = '25000';
            END IF;
            -- Un único bloqueo por tenant (serializa retiradas concurrentes de owners). El rol de la
            -- API solo ve un tenant por transacción (RLS), así que no adquiere varios bloqueos y
            -- no puede formar ciclos entre tenants.
            PERFORM pg_advisory_xact_lock(hashtextextended('marketpilot.owners:' || OLD.tenant_id::text, 0));
            IF NOT EXISTS (
                SELECT 1 FROM memberships WHERE tenant_id = OLD.tenant_id AND role = 'owner'
            ) THEN
                RAISE EXCEPTION 'El tenant % no puede quedarse sin owner', OLD.tenant_id;
            END IF;
            RETURN NULL;
        END
        $$
        """
    )
    op.execute("REVOKE ALL ON FUNCTION memberships_guard_last_owner() FROM PUBLIC")
    op.execute(
        "CREATE CONSTRAINT TRIGGER memberships_last_owner AFTER UPDATE OR DELETE ON memberships "
        "DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION memberships_guard_last_owner()"
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS memberships_last_owner ON memberships")
    op.execute("DROP FUNCTION IF EXISTS memberships_guard_last_owner()")
    for policy, table in (
        ("audit_log_prov_insert", "audit_log"),
        ("memberships_prov_insert", "memberships"),
        ("users_prov_insert", "users"),
        ("tenants_prov_insert", "tenants"),
        ("tenants_auth_select", "tenants"),
        ("memberships_auth_select", "memberships"),
        ("users_auth_select", "users"),
    ):
        op.execute(f"DROP POLICY IF EXISTS {policy} ON {table}")
    for table in ("tenants", "users", "memberships", "audit_log"):
        op.execute(f"REVOKE ALL ON TABLE {table} FROM mp_auth, mp_provisioner")
    for policy, table in _APP_POLICIES:
        op.execute(f"ALTER POLICY {policy} ON {table} TO PUBLIC")
    op.execute("DROP FUNCTION IF EXISTS app_auth_subject()")
    op.execute("DROP FUNCTION IF EXISTS app_auth_issuer()")
    op.execute("ALTER TABLE users DROP CONSTRAINT IF EXISTS users_identity_key")
    op.execute("ALTER TABLE users DROP CONSTRAINT IF EXISTS users_idp_subject_chars")
    op.execute("ALTER TABLE users DROP CONSTRAINT IF EXISTS users_idp_issuer_format")
    op.execute("ALTER TABLE users DROP COLUMN IF EXISTS idp_issuer")
    op.execute("ALTER TABLE users ADD CONSTRAINT users_idp_subject_key UNIQUE (idp_subject)")
