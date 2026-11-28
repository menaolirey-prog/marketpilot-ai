"""Bootstrap idempotente de roles y privilegios de PostgreSQL (ADR-0002).

Se ejecuta con una credencial ADMINISTRATIVA que la API y el migrador nunca reciben.
Es seguro repetirlo y funciona sobre bases ya inicializadas (volúmenes existentes):
corrige atributos, membresías, propiedad de objetos y privilegios por defecto.

Uso:  python -m marketpilot.db.bootstrap
Entorno: MARKETPILOT_ADMIN_DATABASE_URL, MP_APP_PASSWORD, MP_MIGRATOR_PASSWORD,
         MP_AUTH_PASSWORD, MP_PROVISIONER_PASSWORD, MP_RENDERER_PASSWORD (opcional: sin ella, el
         rol del worker de renderizado existe pero NO puede iniciar sesión),
         MP_SCHEDULER_PASSWORD (opcional, igual: rol de la cola de publicaciones),
         MARKETPILOT_BOOTSTRAP_DATABASES (opcional, lista separada por comas).
"""

import logging
import os
import sys
from collections.abc import Sequence

import psycopg
from psycopg import sql
from sqlalchemy.engine import make_url

from marketpilot.db.roles import (
    APP_ROLE,
    AUTH_ROLE,
    MIGRATOR_ROLE,
    OWNER_ROLE,
    PROVISIONER_ROLE,
    RENDERER_ROLE,
    SCHEDULER_ROLE,
)

logger = logging.getLogger("marketpilot.bootstrap")

MIN_PASSWORD_LENGTH = 16
_FORBIDDEN_PASSWORD_MARKERS = ("REPLACE_ME", "change-me", "password")

_ROLE_ATTRS = "NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS NOINHERIT"


def _check_password(label: str, value: str) -> None:
    if len(value) < MIN_PASSWORD_LENGTH:
        raise ValueError(f"{label}: mínimo {MIN_PASSWORD_LENGTH} caracteres")
    lowered = value.lower()
    if any(marker.lower() in lowered for marker in _FORBIDDEN_PASSWORD_MARKERS):
        raise ValueError(f"{label}: contiene un marcador de posición o valor débil")


def _conninfo(admin_url: str, database: str | None = None) -> str:
    url = make_url(admin_url).set(drivername="postgresql")
    if database is not None:
        url = url.set(database=database)
    return url.render_as_string(hide_password=False)


def _ensure_role(cur: psycopg.Cursor[tuple[object, ...]], name: str, *, login: bool) -> None:
    cur.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (name,))
    verb = "ALTER" if cur.fetchone() else "CREATE"
    login_attr = "LOGIN" if login else "NOLOGIN"
    cur.execute(
        sql.SQL(f"{verb} ROLE {{}} {login_attr} {_ROLE_ATTRS}").format(sql.Identifier(name))
    )


def _set_password(cur: psycopg.Cursor[tuple[object, ...]], name: str, password: str) -> None:
    cur.execute(
        sql.SQL("ALTER ROLE {} PASSWORD {}").format(sql.Identifier(name), sql.Literal(password))
    )


def _bootstrap_cluster(
    conn: psycopg.Connection[tuple[object, ...]],
    app_password: str,
    migrator_password: str,
    auth_password: str,
    provisioner_password: str,
    renderer_password: str | None = None,
    scheduler_password: str | None = None,
) -> None:
    with conn.cursor() as cur:
        _ensure_role(cur, OWNER_ROLE, login=False)
        _ensure_role(cur, MIGRATOR_ROLE, login=True)
        _ensure_role(cur, APP_ROLE, login=True)
        _set_password(cur, MIGRATOR_ROLE, migrator_password)
        _set_password(cur, APP_ROLE, app_password)
        _ensure_role(cur, AUTH_ROLE, login=True)
        _ensure_role(cur, PROVISIONER_ROLE, login=True)
        _set_password(cur, AUTH_ROLE, auth_password)
        _set_password(cur, PROVISIONER_ROLE, provisioner_password)
        # Worker de renderizado: con login solo si el operador le dio credencial propia.
        _ensure_role(cur, RENDERER_ROLE, login=renderer_password is not None)
        if renderer_password is not None:
            _set_password(cur, RENDERER_ROLE, renderer_password)
        # Cola de publicaciones: igual que el renderizador, con login solo con credencial propia.
        _ensure_role(cur, SCHEDULER_ROLE, login=scheduler_password is not None)
        if scheduler_password is not None:
            _set_password(cur, SCHEDULER_ROLE, scheduler_password)
        # El migrador puede asumir mp_owner (SET ROLE) pero no hereda sus privilegios.
        cur.execute(
            sql.SQL("GRANT {} TO {} WITH INHERIT FALSE, SET TRUE").format(
                sql.Identifier(OWNER_ROLE), sql.Identifier(MIGRATOR_ROLE)
            )
        )
        # mp_app, mp_auth, mp_provisioner y mp_renderer no pertenecen a ningún rol: se revoca toda membresía.
        for role in (APP_ROLE, AUTH_ROLE, PROVISIONER_ROLE, RENDERER_ROLE, SCHEDULER_ROLE):
            cur.execute(
                "SELECT r.rolname FROM pg_auth_members m "
                "JOIN pg_roles r ON r.oid = m.roleid JOIN pg_roles u ON u.oid = m.member "
                "WHERE u.rolname = %s",
                (role,),
            )
            for (granted,) in cur.fetchall():
                cur.execute(
                    sql.SQL("REVOKE {} FROM {}").format(
                        sql.Identifier(str(granted)), sql.Identifier(role)
                    )
                )


def _bootstrap_database(admin_url: str, database: str) -> None:
    with psycopg.connect(_conninfo(admin_url), autocommit=True) as conn, conn.cursor() as cur:
        db = sql.Identifier(database)
        cur.execute(sql.SQL("REVOKE ALL ON DATABASE {} FROM PUBLIC").format(db))
        cur.execute(
            sql.SQL("GRANT CONNECT ON DATABASE {} TO {}, {}, {}, {}, {}, {}").format(
                db,
                sql.Identifier(APP_ROLE),
                sql.Identifier(MIGRATOR_ROLE),
                sql.Identifier(AUTH_ROLE),
                sql.Identifier(PROVISIONER_ROLE),
                sql.Identifier(RENDERER_ROLE),
                sql.Identifier(SCHEDULER_ROLE),
            )
        )

    with (
        psycopg.connect(_conninfo(admin_url, database), autocommit=True) as conn,
        conn.cursor() as cur,
    ):
        owner = sql.Identifier(OWNER_ROLE)
        app = sql.Identifier(APP_ROLE)
        cur.execute(sql.SQL("ALTER SCHEMA public OWNER TO {}").format(owner))
        cur.execute("REVOKE ALL ON SCHEMA public FROM PUBLIC")
        cur.execute(sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(app))
        for role in (AUTH_ROLE, PROVISIONER_ROLE, RENDERER_ROLE, SCHEDULER_ROLE):
            cur.execute(sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(sql.Identifier(role)))

        # Bases ya inicializadas: pasar a mp_owner los objetos que no sean de extensiones.
        cur.execute(
            "SELECT c.oid::regclass::text, c.relkind FROM pg_class c "
            "JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = 'public' AND c.relkind IN ('r','p','v','m','f') "
            "AND pg_get_userbyid(c.relowner) <> %s "
            "AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.objid = c.oid AND d.deptype = 'e')",
            (OWNER_ROLE,),
        )
        for name, kind in cur.fetchall():
            noun = {"v": "VIEW", "m": "MATERIALIZED VIEW", "f": "FOREIGN TABLE"}.get(
                str(kind), "TABLE"
            )
            cur.execute(
                sql.SQL(f"ALTER {noun} {{}} OWNER TO {{}}").format(sql.SQL(str(name)), owner)
            )
        cur.execute(
            "SELECT c.oid::regclass::text FROM pg_class c "
            "JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = 'public' AND c.relkind = 'S' "
            "AND pg_get_userbyid(c.relowner) <> %s "
            "AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.objid = c.oid "
            "AND d.deptype IN ('e','a'))",
            (OWNER_ROLE,),
        )
        for (name,) in cur.fetchall():
            cur.execute(sql.SQL("ALTER SEQUENCE {} OWNER TO {}").format(sql.SQL(str(name)), owner))
        cur.execute(
            "SELECT p.oid::regprocedure::text FROM pg_proc p "
            "JOIN pg_namespace n ON n.oid = p.pronamespace "
            "WHERE n.nspname = 'public' AND p.prokind IN ('f','p') "
            "AND pg_get_userbyid(p.proowner) <> %s "
            "AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.objid = p.oid AND d.deptype = 'e')",
            (OWNER_ROLE,),
        )
        for (name,) in cur.fetchall():
            cur.execute(sql.SQL("ALTER ROUTINE {} OWNER TO {}").format(sql.SQL(str(name)), owner))

        # Privilegios mínimos por defecto para lo que cree mp_owner (las migraciones).
        cur.execute(
            sql.SQL(
                "ALTER DEFAULT PRIVILEGES FOR ROLE {} IN SCHEMA public "
                "GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO {}"
            ).format(owner, app)
        )
        cur.execute(
            sql.SQL(
                "ALTER DEFAULT PRIVILEGES FOR ROLE {} IN SCHEMA public "
                "GRANT USAGE, SELECT ON SEQUENCES TO {}"
            ).format(owner, app)
        )
        cur.execute(
            sql.SQL(
                "ALTER DEFAULT PRIVILEGES FOR ROLE {} REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC"
            ).format(owner)
        )

        # La tabla de versiones de Alembic nunca es accesible para la API.
        cur.execute("SELECT to_regclass('public.alembic_version') IS NOT NULL")
        row = cur.fetchone()
        if row is not None and row[0]:
            for role in (APP_ROLE, AUTH_ROLE, PROVISIONER_ROLE, RENDERER_ROLE, SCHEDULER_ROLE):
                cur.execute(
                    sql.SQL("REVOKE ALL ON TABLE public.alembic_version FROM {}").format(
                        sql.Identifier(role)
                    )
                )


def bootstrap_roles(
    admin_url: str,
    app_password: str,
    migrator_password: str,
    auth_password: str,
    provisioner_password: str,
    databases: Sequence[str] | None = None,
    *,
    renderer_password: str | None = None,
    scheduler_password: str | None = None,
) -> None:
    """Crea o corrige roles y privilegios. Idempotente. Cada rol tiene su propia credencial."""
    passwords = {
        "MP_APP_PASSWORD": app_password,
        "MP_MIGRATOR_PASSWORD": migrator_password,
        "MP_AUTH_PASSWORD": auth_password,
        "MP_PROVISIONER_PASSWORD": provisioner_password,
    }
    if renderer_password is not None:
        passwords["MP_RENDERER_PASSWORD"] = renderer_password
    if scheduler_password is not None:
        passwords["MP_SCHEDULER_PASSWORD"] = scheduler_password
    for label, value in passwords.items():
        _check_password(label, value)
    if len(set(passwords.values())) != len(passwords):
        raise ValueError("Las contraseñas de los roles con login deben ser distintas")
    targets = list(databases) if databases else []
    if not targets:
        default_db = make_url(admin_url).database
        if not default_db:
            raise ValueError("La URL administrativa debe indicar una base de datos")
        targets = [default_db]

    with psycopg.connect(_conninfo(admin_url), autocommit=True) as conn:
        _bootstrap_cluster(
            conn,
            app_password,
            migrator_password,
            auth_password,
            provisioner_password,
            renderer_password,
            scheduler_password,
        )
    for database in targets:
        _bootstrap_database(admin_url, database)
    logger.info("Bootstrap de roles completado en %d base(s) de datos", len(targets))


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    admin_url = os.environ.get("MARKETPILOT_ADMIN_DATABASE_URL", "")
    app_pw = os.environ.get("MP_APP_PASSWORD", "")
    migrator_pw = os.environ.get("MP_MIGRATOR_PASSWORD", "")
    auth_pw = os.environ.get("MP_AUTH_PASSWORD", "")
    provisioner_pw = os.environ.get("MP_PROVISIONER_PASSWORD", "")
    renderer_pw = os.environ.get("MP_RENDERER_PASSWORD") or None
    scheduler_pw = os.environ.get("MP_SCHEDULER_PASSWORD") or None
    if not admin_url:
        logger.error("Falta MARKETPILOT_ADMIN_DATABASE_URL")
        return 2
    databases = [
        d.strip() for d in os.environ.get("MARKETPILOT_BOOTSTRAP_DATABASES", "").split(",")
    ]
    try:
        bootstrap_roles(
            admin_url,
            app_pw,
            migrator_pw,
            auth_pw,
            provisioner_pw,
            [d for d in databases if d],
            renderer_password=renderer_pw,
            scheduler_password=scheduler_pw,
        )
    except (ValueError, psycopg.Error) as exc:
        # No se imprime la URL ni las contraseñas.
        logger.error("Bootstrap fallido: %s", type(exc).__name__)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
