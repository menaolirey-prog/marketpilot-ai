"""Bind the local Dex identities to the DEMO companies (development only).

Reuses the existing mechanisms: `seed_demo` (Academia Aurora, fictitious KB) and `provision`
(users and a second demo company for isolation checks). Memberships for the Aurora identities are
granted with an operator statement, exactly as `seed_demo` does for its own users. Idempotent.

    MARKETPILOT_ADMIN_DATABASE_URL=...  MARKETPILOT_PROVISIONER_DATABASE_URL=... \
      uv run python scripts/dev_oidc/seed_identities.py .dev-oidc/identities.json

Refuses non-loopback databases and MARKETPILOT_ENV=production. Credentials come only from the
environment and are never printed.
"""

import json
import os
import sys
from pathlib import Path

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from marketpilot.db import provision
from marketpilot.db.identity import IdentityRef
from marketpilot.db.seed_demo import seed_demo

_LOOPBACK = {"127.0.0.1", "localhost", "::1"}


def _local_url(name: str) -> str:
    url = os.environ.get(name, "")
    if not url:
        sys.exit(f"missing {name}")
    if make_url(url).host not in _LOOPBACK:
        sys.exit(f"{name} must point to a loopback database (development only)")
    return url


def main(argv: list[str]) -> int:
    if os.environ.get("MARKETPILOT_ENV", "").lower() == "production":
        sys.exit("refusing to seed development identities in production")
    if len(argv) != 1:
        sys.exit("usage: seed_identities.py <path to identities.json>")
    identities = json.loads(Path(argv[0]).read_text(encoding="utf-8"))
    admin = create_engine(_local_url("MARKETPILOT_ADMIN_DATABASE_URL"))
    prov = create_engine(_local_url("MARKETPILOT_PROVISIONER_DATABASE_URL"))
    try:
        issuer = identities[0]["issuer"]
        with admin.begin() as conn:
            aurora = seed_demo(conn, issuer, "demo")
        print("Academia Aurora (DEMO):", aurora)

        def user_id(identity: dict[str, str]) -> str:
            with admin.connect() as conn:
                found = conn.execute(
                    text("SELECT id FROM users WHERE idp_issuer = :i AND idp_subject = :s"),
                    {"i": identity["issuer"], "s": identity["subject"]},
                ).scalar_one_or_none()
            if found is not None:
                return str(found)
            ref = IdentityRef(identity["issuer"], identity["subject"])
            return str(provision.provision_user(prov, owner=ref, email=identity["email"]))

        for identity in (i for i in identities if i["company"] == "aurora"):
            uid = user_id(identity)
            with admin.begin() as conn:
                conn.execute(
                    text(
                        "INSERT INTO memberships (tenant_id, user_id, role) VALUES (:t, :u, :r) "
                        "ON CONFLICT DO NOTHING"
                    ),
                    {"t": aurora, "u": uid, "r": identity["role"]},
                )
            print(f"  {identity['email']}: {identity['role']}")

        other = next(i for i in identities if i["company"] == "company-b")
        with admin.connect() as conn:
            exists = conn.execute(
                text("SELECT id FROM tenants WHERE slug = 'demo-company-b'")
            ).scalar_one_or_none()
        if exists is None:
            result = provision.provision_tenant(
                prov,
                name="Demo Company B (fictitious)",
                slug="demo-company-b",
                owner=IdentityRef(other["issuer"], other["subject"]),
                owner_email=other["email"],
                operator="dev-oidc",
                is_demo=True,
            )
            exists = result.tenant_id
        print("Demo Company B (isolation checks):", exists)
    finally:
        admin.dispose()
        prov.dispose()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
