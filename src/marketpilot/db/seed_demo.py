"""Semilla DEMO: tenant de demostración con datos TOTALMENTE FICTICIOS (empresa educativa inventada).

Uso (operador, credencial administrativa; nunca la API):
    python -m marketpilot.db.seed_demo --issuer https://issuer.example
Entorno: MARKETPILOT_ADMIN_DATABASE_URL. Idempotente. Los registros nacen en estado DEMO (solo posible
en tenants is_demo). No usa ningún dato real: nombres, precios y fechas son inventados y marcados.
"""

import argparse
import json
import logging
import os
import sys
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import Connection, create_engine, text

from marketpilot.db.identity import IdentityRef

logger = logging.getLogger("marketpilot.seed_demo")

SLUG = "academia-aurora-demo"
PEOPLE = (  # (clave, rol)
    ("owner", "owner"),
    ("editor", "editor"),
    ("approver", "approver"),
    ("viewer", "viewer"),
)


def seed_demo(conn: Connection, issuer: str, subject_prefix: str = "demo") -> uuid.UUID:
    existing = conn.execute(
        text("SELECT id FROM tenants WHERE slug = :s"), {"s": SLUG}
    ).scalar_one_or_none()
    if existing is not None:
        return uuid.UUID(str(existing))
    tenant = uuid.uuid4()
    conn.execute(
        text(
            "INSERT INTO tenants (id, name, slug, is_demo) VALUES (:i, 'Academia Aurora (DEMO ficticia)', :s, true)"
        ),
        {"i": tenant, "s": SLUG},
    )
    users: dict[str, uuid.UUID] = {}
    for key, role in PEOPLE:
        ref = IdentityRef(issuer, f"{subject_prefix}-{key}")
        users[key] = uuid.uuid4()
        conn.execute(
            text(
                "INSERT INTO users (id, idp_issuer, idp_subject, email) VALUES (:i, :iss, :sub, :e)"
            ),
            {
                "i": users[key],
                "iss": ref.issuer,
                "sub": ref.subject,
                "e": f"{subject_prefix}-{key}@example.invalid",
            },
        )
        conn.execute(
            text("INSERT INTO memberships (tenant_id, user_id, role) VALUES (:t, :u, :r)"),
            {"t": tenant, "u": users[key], "r": role},
        )
    now = datetime.now(UTC)
    author = users["editor"]

    def entry(
        kind: str,
        key: str,
        title: str,
        description: str,
        content: dict[str, object],
        price: str | None,
    ) -> None:
        entry_id = uuid.uuid4()
        conn.execute(
            text(
                "INSERT INTO kb_entries (id, tenant_id, kind, key, created_by) VALUES (:i, :t, :k, :key, :u)"
            ),
            {"i": entry_id, "t": tenant, "k": kind, "key": key, "u": author},
        )
        conn.execute(
            text(
                "INSERT INTO kb_entry_versions (tenant_id, entry_id, version_no, status, title, description, content, "
                "price_amount, price_currency, valid_from, valid_until, review_due_at, created_by, last_edited_by, source_kind) "
                "VALUES (:t, :e, 1, 'DEMO', :title, :d, CAST(:c AS jsonb), :p, :cur, :vf, :vu, :rd, :u, :u, 'seed')"
            ),
            {
                "t": tenant, "e": entry_id, "title": title, "d": description, "c": json.dumps(content, ensure_ascii=False),
                "p": price, "cur": "USD" if price else None, "vf": now - timedelta(days=1),
                "vu": now + timedelta(days=90) if price else None, "rd": now + timedelta(days=60) if price else None, "u": author,
            },
        )  # fmt: skip

    entry("business_profile", "profile", "Academia Aurora (ficticia)", "Escuela inventada para demostraciones del producto.",
          {"target_audience": "Adultos ficticios que quieren aprender a programar", "value_proposition": "Aprender haciendo proyectos inventados",
           "tone": "cercano, claro y sin promesas exageradas", "authorized_links": ["https://aurora.example.invalid"],
           "commercial_restrictions": ["No prometer empleo garantizado (ficticio)"]}, None)  # fmt: skip
    entry("product", "curso-python-ficticio", "Curso ficticio de Python", "Curso inventado de introducción a Python.",
          {"features": ["8 semanas ficticias", "Proyecto final inventado"], "conditions": "Condiciones inventadas: cupo ficticio."}, "111.11")  # fmt: skip
    entry("service", "tutoria-ficticia", "Tutoría ficticia individual", "Servicio inventado de acompañamiento.",
          {"features": ["Sesiones ficticias de 45 minutos"], "conditions": "Condiciones inventadas."}, "22.22")  # fmt: skip
    _ensure_llm(conn, tenant, subject_prefix)
    return tenant


DEMO_MODEL = "mock-deterministic-1"


def _ensure_llm(conn: Connection, tenant: uuid.UUID, subject_prefix: str) -> None:
    """Configuración LLM SIMULADA del tenant demo: tarifa FICTICIA, un presupuesto y el proveedor `mock`."""
    conn.execute(
        text(
            "INSERT INTO price_book (model, version, currency, unit_price_in, unit_price_out, effective_from) "
            "VALUES (:m, 1, 'USD', 0.001, 0.002, now() - interval '1 day') ON CONFLICT (model, version) DO NOTHING"
        ),
        {"m": DEMO_MODEL},
    )
    owner = conn.execute(
        text("SELECT id FROM users WHERE idp_subject = :s"), {"s": f"{subject_prefix}-owner"}
    ).scalar_one()
    conn.execute(
        text(
            "INSERT INTO tenant_llm_settings (tenant_id, provider, model, max_tokens, timeout_seconds, max_retries, updated_by) "
            "VALUES (:t, 'mock', :m, 4096, 30, 1, :u) ON CONFLICT (tenant_id) DO NOTHING"
        ),
        {"t": tenant, "m": DEMO_MODEL, "u": owner},
    )
    conn.execute(
        text(
            "INSERT INTO usage_budgets (tenant_id, period, limit_tokens, limit_amount, currency, hard_stop) "
            "VALUES (:t, to_char(now() AT TIME ZONE 'UTC', 'YYYY-MM'), 200000, 5, 'USD', true) "
            "ON CONFLICT (tenant_id, period) DO NOTHING"
        ),
        {"t": tenant},
    )


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    parser = argparse.ArgumentParser(description="Crea el tenant DEMO con datos ficticios.")
    parser.add_argument(
        "--issuer", required=True, help="emisor https de las identidades de demostración"
    )
    parser.add_argument("--subject-prefix", default="demo")
    args = parser.parse_args(argv)
    url = os.environ.get("MARKETPILOT_ADMIN_DATABASE_URL", "")
    if not url:
        logger.error("Falta MARKETPILOT_ADMIN_DATABASE_URL")
        return 2
    engine = create_engine(url)
    try:
        with engine.begin() as conn:
            tenant = seed_demo(conn, args.issuer, args.subject_prefix)
    except Exception as exc:
        logger.error("Semilla fallida: %s", type(exc).__name__)
        return 1
    finally:
        engine.dispose()
    logger.info("tenant_id=%s (demo)", tenant)
    return 0


if __name__ == "__main__":
    sys.exit(main())
