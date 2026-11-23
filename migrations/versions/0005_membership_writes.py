"""escrituras de membresías y auditoría con actor autenticado (E2.3).

Revision ID: 0005_membership_writes
Revises: 0004_identity_provisioning

Antes de E2.3 mp_app no podía escribir memberships porque no existía identidad autenticada. Ahora
la capa de autenticación fija, por transacción, app.actor_user_id y app.actor_role. La base de datos
NO se fía de ese rol: lo verifica contra la fila real de memberships (app_actor_verified) y aplica
la matriz de asignación por rol:
  - owner puede asignar cualquier rol; admin solo editor/approver/viewer;
  - nadie modifica ni revoca su propia membresía;
  - solo owner/admin escriben (cualquier otro rol o sin actor: denegado).
Sin SECURITY DEFINER: las funciones se ejecutan con los privilegios y RLS del invocador.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0005_membership_writes"
down_revision: str | None = "0004_identity_provisioning"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_ACTOR_OK = "tenant_id = app_current_tenant() AND user_id IS DISTINCT FROM app_actor_user() AND app_actor_can_assign(role)"


def upgrade() -> None:
    op.execute(
        "CREATE FUNCTION app_actor_user() RETURNS uuid LANGUAGE sql STABLE "
        "AS $$ SELECT NULLIF(current_setting('app.actor_user_id', true), '')::uuid $$"
    )
    op.execute(
        "CREATE FUNCTION app_actor_role() RETURNS text LANGUAGE sql STABLE "
        "AS $$ SELECT NULLIF(current_setting('app.actor_role', true), '') $$"
    )
    # plpgsql (no se inserta en la política): evita la recursión de políticas sobre memberships.
    op.execute(
        """
        CREATE FUNCTION app_actor_verified() RETURNS boolean
        LANGUAGE plpgsql STABLE
        AS $$
        BEGIN
            RETURN EXISTS (
                SELECT 1 FROM memberships
                WHERE tenant_id = app_current_tenant()
                  AND user_id = app_actor_user()
                  AND role = app_actor_role()
            );
        END
        $$
        """
    )
    op.execute(
        """
        CREATE FUNCTION app_actor_can_assign(target_role text) RETURNS boolean
        LANGUAGE plpgsql STABLE
        AS $$
        BEGIN
            IF NOT app_actor_verified() THEN
                RETURN false;
            END IF;
            RETURN CASE app_actor_role()
                WHEN 'owner' THEN true
                WHEN 'admin' THEN target_role IN ('editor', 'approver', 'viewer')
                ELSE false
            END;
        END
        $$
        """
    )
    for fn in (
        "app_actor_user()",
        "app_actor_role()",
        "app_actor_verified()",
        "app_actor_can_assign(text)",
    ):
        op.execute(f"REVOKE ALL ON FUNCTION {fn} FROM PUBLIC")
        op.execute(f"GRANT EXECUTE ON FUNCTION {fn} TO mp_app")

    op.execute("GRANT INSERT, UPDATE, DELETE ON TABLE memberships TO mp_app")
    op.execute(
        f"CREATE POLICY memberships_insert ON memberships FOR INSERT TO mp_app WITH CHECK ({_ACTOR_OK})"
    )
    op.execute(
        f"CREATE POLICY memberships_update ON memberships FOR UPDATE TO mp_app "
        f"USING ({_ACTOR_OK}) WITH CHECK ({_ACTOR_OK})"
    )
    op.execute(
        f"CREATE POLICY memberships_delete ON memberships FOR DELETE TO mp_app USING ({_ACTOR_OK})"
    )

    # La clave de una membresía no cambia nunca (para otra persona/empresa se crea otra fila).
    op.execute(
        """
        CREATE FUNCTION memberships_guard_keys() RETURNS trigger
        LANGUAGE plpgsql
        AS $$
        BEGIN
            IF NEW.tenant_id IS DISTINCT FROM OLD.tenant_id
               OR NEW.user_id IS DISTINCT FROM OLD.user_id
               OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
                RAISE EXCEPTION 'memberships: tenant_id, user_id y created_at son inmutables';
            END IF;
            RETURN NEW;
        END
        $$
        """
    )
    op.execute("REVOKE ALL ON FUNCTION memberships_guard_keys() FROM PUBLIC")
    op.execute(
        "CREATE TRIGGER memberships_immutable_keys BEFORE UPDATE ON memberships "
        "FOR EACH ROW EXECUTE FUNCTION memberships_guard_keys()"
    )

    # La auditoría desde la API solo acepta como actor al usuario autenticado y verificado.
    op.execute("DROP POLICY audit_log_insert ON audit_log")
    op.execute(
        "CREATE POLICY audit_log_insert ON audit_log FOR INSERT TO mp_app WITH CHECK ("
        "tenant_id = app_current_tenant() AND app_actor_user() IS NOT NULL "
        "AND actor = 'user:' || app_actor_user()::text AND app_actor_verified())"
    )


def downgrade() -> None:
    op.execute("DROP POLICY IF EXISTS audit_log_insert ON audit_log")
    op.execute(
        "CREATE POLICY audit_log_insert ON audit_log FOR INSERT TO mp_app "
        "WITH CHECK (tenant_id = app_current_tenant())"
    )
    op.execute("DROP TRIGGER IF EXISTS memberships_immutable_keys ON memberships")
    op.execute("DROP FUNCTION IF EXISTS memberships_guard_keys()")
    for policy in ("memberships_delete", "memberships_update", "memberships_insert"):
        op.execute(f"DROP POLICY IF EXISTS {policy} ON memberships")
    op.execute("REVOKE INSERT, UPDATE, DELETE ON TABLE memberships FROM mp_app")
    for fn in (
        "app_actor_can_assign(text)",
        "app_actor_verified()",
        "app_actor_role()",
        "app_actor_user()",
    ):
        op.execute(f"DROP FUNCTION IF EXISTS {fn}")
