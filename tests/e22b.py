"""Utilidades compartidas por las pruebas de E2.2-b (datos sintéticos, limpieza garantizada)."""

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field

import pytest
from sqlalchemy import Connection, Engine, create_engine, text
from sqlalchemy.exc import DBAPIError

from .pg import PgUrls

ISSUER_1 = "https://issuer-1.example.invalid"
ISSUER_2 = "https://issuer-2.example.invalid"


def sqlstate(exc: DBAPIError) -> str | None:
    return getattr(exc.orig, "sqlstate", None)


def message(exc: DBAPIError) -> str:
    return str(exc.orig)


def assert_permission_denied(exc: DBAPIError) -> None:
    assert sqlstate(exc) == "42501" and "permission denied" in message(exc), message(exc)


def assert_rls_denied(exc: DBAPIError) -> None:
    assert sqlstate(exc) == "42501" and "row-level security" in message(exc), message(exc)


@contextmanager
def rolled_back(engine: Engine) -> Iterator[Connection]:
    """Transacción del superusuario de pruebas que SIEMPRE se revierte (mutaciones de control)."""
    with engine.connect() as conn:
        tx = conn.begin()
        try:
            yield conn
        finally:
            tx.rollback()


@dataclass
class Seeder:
    """Crea datos sintéticos como superusuario de pruebas y los limpia al terminar."""

    admin: Engine
    tenants: list[uuid.UUID] = field(default_factory=list)
    users: list[uuid.UUID] = field(default_factory=list)

    def tenant(self, conn: Connection | None = None, *, status: str = "active") -> uuid.UUID:
        tid = uuid.uuid4()
        self.tenants.append(tid)
        sql = text("INSERT INTO tenants (id, name, slug, status) VALUES (:i, 'Sintético', :s, :st)")
        params = {"i": tid, "s": f"s-{tid.hex[:14]}", "st": status}
        if conn is not None:
            conn.execute(sql, params)
        else:
            with self.admin.begin() as c:
                c.execute(sql, params)
        return tid

    def user(
        self, *, issuer: str = ISSUER_1, subject: str | None = None, email: str | None = None
    ) -> uuid.UUID:
        uid = uuid.uuid4()
        self.users.append(uid)
        with self.admin.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO users (id, idp_issuer, idp_subject, email) "
                    "VALUES (:i, :iss, :s, :e)"
                ),
                {
                    "i": uid,
                    "iss": issuer,
                    "s": subject or f"sub-{uid.hex}",
                    "e": email or f"u-{uid.hex[:10]}@example.invalid",
                },
            )
        return uid

    def member(self, tenant: uuid.UUID, user: uuid.UUID, role: str) -> None:
        with self.admin.begin() as conn:
            conn.execute(
                text("INSERT INTO memberships (tenant_id, user_id, role) VALUES (:t, :u, :r)"),
                {"t": tenant, "u": user, "r": role},
            )

    def tenant_with_owners(self, owners: int, others: int = 0) -> tuple[uuid.UUID, list[uuid.UUID]]:
        tenant = self.tenant()
        ids = []
        for i in range(owners + others):
            uid = self.user()
            self.member(tenant, uid, "owner" if i < owners else "viewer")
            ids.append(uid)
        return tenant, ids

    def cleanup(self) -> None:
        with self.admin.begin() as conn:
            # Se desactivan triggers (solo un superusuario puede): audit_log es de solo anexado y
            # memberships protege al último owner.
            conn.execute(text("SET LOCAL session_replication_role = replica"))
            extra = conn.execute(
                text("SELECT user_id FROM memberships WHERE tenant_id = ANY(:t)"),
                {"t": self.tenants},
            ).scalars()
            users = list({*self.users, *extra})
            for kb_table in ("kb_events", "kb_evidence", "kb_entry_versions", "kb_entries"):
                conn.execute(
                    text(f"DELETE FROM {kb_table} WHERE tenant_id = ANY(:t)"), {"t": self.tenants}
                )
            conn.execute(
                text("DELETE FROM audit_log WHERE tenant_id = ANY(:t)"), {"t": self.tenants}
            )
            conn.execute(
                text("DELETE FROM memberships WHERE tenant_id = ANY(:t)"), {"t": self.tenants}
            )
            conn.execute(text("DELETE FROM users WHERE id = ANY(:u)"), {"u": users})
            conn.execute(text("DELETE FROM tenants WHERE id = ANY(:t)"), {"t": self.tenants})


@pytest.fixture
def seeder(pg: PgUrls) -> Iterator[Seeder]:
    admin = create_engine(pg.admin)
    s = Seeder(admin)
    try:
        yield s
    finally:
        s.cleanup()
        admin.dispose()
