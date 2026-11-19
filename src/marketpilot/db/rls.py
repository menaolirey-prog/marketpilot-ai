"""Ayudante para migraciones: habilita RLS forzada con la política estándar de tenant."""

from alembic import op


def apply_tenant_rls(table: str) -> None:
    """Usar en una migración DESPUÉS de crear la tabla (con `tenant_id uuid NOT NULL`).

    Delegamos en la función SQL `mp_enable_tenant_rls` (migración 0002), que verifica la columna
    y el propietario, y aplica ENABLE + FORCE ROW LEVEL SECURITY y la política `tenant_isolation`.
    """
    op.execute(f"SELECT mp_enable_tenant_rls('{table}'::regclass)")
