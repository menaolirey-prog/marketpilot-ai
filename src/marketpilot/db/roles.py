"""Nombres de roles de PostgreSQL y verificación del rol con el que corre la API (ADR-0002)."""

from sqlalchemy import Connection, text

OWNER_ROLE = "mp_owner"
MIGRATOR_ROLE = "mp_migrator"
APP_ROLE = "mp_app"

_ATTRIBUTES_SQL = text(
    "SELECT rolsuper, rolbypassrls, rolcreaterole, rolcreatedb, rolreplication "
    "FROM pg_roles WHERE rolname = current_user"
)
_MEMBERSHIP_SQL = text(
    "SELECT coalesce(bool_or(pg_has_role(current_user, oid, 'member')), false) "
    "FROM pg_roles WHERE rolname IN (:owner, :migrator)"
)


def runtime_role_problems(conn: Connection) -> list[str]:
    """Devuelve los motivos por los que el rol actual NO es seguro para la API (vacío = seguro).

    Un rol que ignora RLS (superusuario o BYPASSRLS) o que puede asumir al dueño/migrador
    invalida todo el aislamiento multiempresa.
    """
    attrs = conn.execute(_ATTRIBUTES_SQL).one()
    problems: list[str] = []
    if attrs.rolsuper:
        problems.append("rol superusuario")
    if attrs.rolbypassrls:
        problems.append("rol con BYPASSRLS")
    if attrs.rolcreaterole:
        problems.append("rol con CREATEROLE")
    if attrs.rolcreatedb:
        problems.append("rol con CREATEDB")
    if attrs.rolreplication:
        problems.append("rol con REPLICATION")
    if conn.execute(_MEMBERSHIP_SQL, {"owner": OWNER_ROLE, "migrator": MIGRATOR_ROLE}).scalar_one():
        problems.append("rol miembro de mp_owner o mp_migrator")
    return problems
