"""rls primitives: app_current_tenant() y mp_enable_tenant_rls().

Revision ID: 0002_rls_primitives
Revises: 0001_baseline

Se ejecuta como mp_migrator con SET ROLE mp_owner (ver migrations/env.py); las funciones
quedan propiedad de mp_owner. Requiere que el bootstrap de roles se haya ejecutado.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0002_rls_primitives"
down_revision: str | None = "0001_baseline"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        DO $$
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'mp_app') THEN
                RAISE EXCEPTION 'Falta el rol mp_app: ejecute primero python -m marketpilot.db.bootstrap';
            END IF;
        END $$;
        """
    )
    # En una base nueva, Alembic crea alembic_version con los privilegios por defecto de mp_owner
    # (DML para mp_app). La API nunca debe poder leer ni alterar el estado de las migraciones.
    op.execute("REVOKE ALL ON TABLE alembic_version FROM mp_app")
    # Falla cerrada: sin contexto (o vacío) devuelve NULL, y `tenant_id = NULL` nunca es verdadero.
    op.execute(
        """
        CREATE FUNCTION app_current_tenant() RETURNS uuid
        LANGUAGE sql STABLE
        AS $$ SELECT NULLIF(current_setting('app.tenant_id', true), '')::uuid $$
        """
    )
    op.execute("REVOKE ALL ON FUNCTION app_current_tenant() FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION app_current_tenant() TO mp_app")

    op.execute(
        """
        CREATE FUNCTION mp_enable_tenant_rls(tbl regclass) RETURNS void
        LANGUAGE plpgsql
        AS $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM pg_attribute
                WHERE attrelid = tbl AND attname = 'tenant_id' AND NOT attisdropped
                  AND attnotnull AND atttypid = 'uuid'::regtype
            ) THEN
                RAISE EXCEPTION 'La tabla % necesita la columna tenant_id uuid NOT NULL', tbl;
            END IF;
            IF (SELECT pg_get_userbyid(relowner) FROM pg_class WHERE oid = tbl) <> 'mp_owner' THEN
                RAISE EXCEPTION 'La tabla % debe pertenecer a mp_owner', tbl;
            END IF;
            EXECUTE format('ALTER TABLE %s ENABLE ROW LEVEL SECURITY', tbl);
            EXECUTE format('ALTER TABLE %s FORCE ROW LEVEL SECURITY', tbl);
            EXECUTE format('DROP POLICY IF EXISTS tenant_isolation ON %s', tbl);
            EXECUTE format(
                'CREATE POLICY tenant_isolation ON %s FOR ALL '
                'USING (tenant_id = app_current_tenant()) '
                'WITH CHECK (tenant_id = app_current_tenant())', tbl);
        END
        $$
        """
    )
    op.execute("REVOKE ALL ON FUNCTION mp_enable_tenant_rls(regclass) FROM PUBLIC")


def downgrade() -> None:
    op.execute("DROP FUNCTION IF EXISTS mp_enable_tenant_rls(regclass)")
    op.execute("DROP FUNCTION IF EXISTS app_current_tenant()")
