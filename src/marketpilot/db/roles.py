"""Nombres de roles de PostgreSQL y verificación del rol con el que corre la API (ADR-0002)."""

from sqlalchemy import Connection, text

OWNER_ROLE = "mp_owner"
MIGRATOR_ROLE = "mp_migrator"
APP_ROLE = "mp_app"
AUTH_ROLE = "mp_auth"
PROVISIONER_ROLE = "mp_provisioner"
# Worker de renderizado: lee SUS trabajos (RLS por empresa) y escribe archivos generados. Sin claves LLM.
RENDERER_ROLE = "mp_renderer"
# Cola de publicaciones: solo ve filas pendientes para saber qué empresa tiene trabajo.
SCHEDULER_ROLE = "mp_scheduler"

_ATTRIBUTES_SQL = text(
    "SELECT rolsuper, rolbypassrls, rolcreaterole, rolcreatedb, rolreplication "
    "FROM pg_roles WHERE rolname = current_user"
)
_MEMBERSHIP_SQL = text(
    "SELECT coalesce(bool_or(pg_has_role(current_user, oid, 'member')), false) "
    "FROM pg_roles WHERE rolname IN (:owner, :migrator)"
)
# Roles de confianza con su propia credencial: la conexión principal de la API nunca debe usarlos.
_NON_API_ROLES = (AUTH_ROLE, PROVISIONER_ROLE, RENDERER_ROLE, SCHEDULER_ROLE)


def auth_role_problems(conn: Connection) -> list[str]:
    """La conexión de la capa de autenticación debe ser exactamente mp_auth, sin atributos de poder."""
    attrs = conn.execute(_ATTRIBUTES_SQL).one()
    problems: list[str] = []
    if conn.execute(text("SELECT current_user")).scalar_one() != AUTH_ROLE:
        problems.append("la conexión de autenticación no usa mp_auth")
    if attrs.rolsuper or attrs.rolbypassrls or attrs.rolcreaterole or attrs.rolcreatedb:
        problems.append("rol de autenticación con atributos privilegiados")
    return problems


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
    if conn.execute(text("SELECT current_user")).scalar_one() in _NON_API_ROLES:
        problems.append("rol de autenticación o aprovisionamiento usado como rol de la API")
    return problems
