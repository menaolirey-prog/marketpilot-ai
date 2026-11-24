"""Generate a LOCAL-ONLY Dex OIDC profile for MarketPilot development.

Standard library only (bcrypt via `crypt`, available on Linux glibc). Run it inside the existing API
image so no new dependency is installed on the host (see docs/dev-oidc.md):

    docker compose run --rm --no-deps -T \
      -v "$PWD/scripts/dev_oidc:/tool:ro" -v "$PWD/frontend/nginx.conf:/nginx.conf:ro" \
      -v "$PWD/.dev-oidc:/out" --entrypoint python api -W ignore /tool/generate.py --out /out

Security properties:
- Fictitious identities only (`@example.invalid`), random passwords generated locally and written ONLY
  to the git-ignored output folder. Nothing secret is versioned.
- Loopback origin only (`http://127.0.0.1:<port>`); refuses to run with MARKETPILOT_ENV=production.
  The API itself also rejects http endpoints outside loopback and in production.
- Public PKCE client, authorization-code flow only, 1 h tokens, in-memory Dex storage.
- Refuses to overwrite an existing profile.
"""

import argparse
import base64
import crypt  # deprecated in 3.12, still available; the API image runs 3.12
import json
import os
import secrets
import sys
import uuid
from pathlib import Path
from urllib.parse import urlparse

ISSUER = "https://dev-idp.marketpilot.localhost/dex"  # identifier only (https required by the API)
CLIENT_ID = "marketpilot-spa"
DEX_PORT = 5556
USERS = (  # username, display name, role, company
    ("aurora-owner", "Olga Owner (fictitious)", "owner", "aurora"),
    ("aurora-editor", "Elena Editor (fictitious)", "editor", "aurora"),
    ("aurora-approver", "Andres Approver (fictitious)", "approver", "aurora"),
    ("company-b-owner", "Bruno Owner B (fictitious)", "owner", "company-b"),
)


def dex_subject(user_id: str, connector: str = "local") -> str:
    """Dex `sub`: protobuf {1: user_id, 2: connector_id}, base64url without padding."""
    uid, conn = user_id.encode(), connector.encode()
    raw = b"\x0a" + bytes([len(uid)]) + uid + b"\x12" + bytes([len(conn)]) + conn
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def bcrypt_hash(password: str) -> str:
    if crypt.METHOD_BLOWFISH not in crypt.methods:
        sys.exit("bcrypt is not available here: run the command inside the API image (see docs)")
    # METHOD_BLOWFISH is bcrypt ($2b$), the hash format Dex requires: not a weak hash.
    return crypt.crypt(password, crypt.mksalt(crypt.METHOD_BLOWFISH, rounds=1 << 10))  # noqa: S324


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--origin", default="http://127.0.0.1:5173")
    parser.add_argument("--nginx", default="/nginx.conf", type=Path)
    args = parser.parse_args(argv)
    if os.environ.get("MARKETPILOT_ENV", "").lower() == "production":
        sys.exit("refusing to generate a development identity provider in production")
    origin = urlparse(args.origin)
    if origin.scheme != "http" or origin.hostname != "127.0.0.1" or origin.path not in ("", "/"):
        sys.exit("--origin must be http://127.0.0.1:<port> (loopback only)")
    out: Path = args.out
    if (out / "identities.json").exists():
        sys.exit(f"{out} already contains a profile: refusing to overwrite (delete it manually)")
    out.mkdir(parents=True, exist_ok=True)
    origin_url = f"http://127.0.0.1:{origin.port or 80}"

    identities, static, credentials = [], [], []
    for username, name, role, company in USERS:
        user_id = str(uuid.uuid4())
        password = secrets.token_urlsafe(15)
        email = f"{username}@example.invalid"
        static.append(
            {"email": email, "hash": bcrypt_hash(password), "username": name, "userID": user_id}
        )
        identities.append(
            {
                "username": username,
                "email": email,
                "role": role,
                "company": company,
                "issuer": ISSUER,
                "subject": dex_subject(user_id),
            }
        )
        credentials.append(f"{email}  {password}  ({role}, {company})")

    dex = {
        "issuer": ISSUER,
        "storage": {"type": "memory"},
        "web": {"http": f"0.0.0.0:{DEX_PORT}"},
        "logger": {"level": "info"},
        "frontend": {"issuer": "MarketPilot DEV (fictitious identities)"},
        "expiry": {"idTokens": "1h"},
        "oauth2": {"responseTypes": ["code"], "skipApprovalScreen": True},
        "enablePasswordDB": True,
        "staticPasswords": static,
        "staticClients": [
            {
                "id": CLIENT_ID,
                "name": "MarketPilot (local development)",
                "public": True,
                "redirectURIs": [f"{origin_url}/auth/callback"],
            }
        ],
    }
    issuers = [
        {
            "issuer": ISSUER,
            "audience": CLIENT_ID,
            "jwks_uri": f"http://127.0.0.1:{DEX_PORT}/dex/keys",  # loopback: Dex shares the API netns
            "client_id": CLIENT_ID,
            "authorization_endpoint": f"{origin_url}/dex/auth",
            "token_endpoint": f"{origin_url}/dex/token",
            "scope": "openid profile email",
        }
    ]
    nginx = args.nginx.read_text(encoding="utf-8")
    marker = "    location /api/ {"
    if nginx.count(marker) != 1:
        sys.exit("unexpected frontend/nginx.conf layout: cannot add the /dex/ proxy")
    proxy = (
        "    # LOCAL DEVELOPMENT ONLY: Dex runs in the API network namespace (not published).\n"
        "    location /dex/ {\n"
        f"        proxy_pass http://api:{DEX_PORT};\n"
        "        proxy_set_header Host $host;\n"
        "    }\n\n"
    )

    def write(name: str, content: str) -> None:
        (out / name).write_bytes(content.encode("utf-8"))

    write("dex.yaml", json.dumps(dex, indent=1, ensure_ascii=False))  # JSON is valid YAML
    write("identities.json", json.dumps(identities, indent=1, ensure_ascii=False))
    write("oidc-issuers.json", json.dumps(issuers, separators=(",", ":")))
    write("nginx-dev.conf", nginx.replace(marker, proxy + marker))
    write(
        "CREDENTIALS.txt",
        "Local development only ("
        + origin_url
        + "). FICTITIOUS identities. Do not reuse.\n"
        + "\n".join(credentials)
        + "\n",
    )
    print(f"Dex development profile written to {out} (passwords only in CREDENTIALS.txt)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
