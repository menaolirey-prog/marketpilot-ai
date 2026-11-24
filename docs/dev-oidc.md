# Local development login (Dex)

MarketPilot never manages passwords: it delegates sign-in to an OIDC provider (Authorization Code +
PKCE). For local development and portfolio demos it ships a **local-only** Dex profile with
**fictitious** identities. Nothing secret is versioned: the profile (including random passwords) is
generated on your machine into the git-ignored `.dev-oidc/` folder.

## Security properties

| Property | How |
|---|---|
| No real accounts or secrets in Git | Identities use `@example.invalid`; passwords are random and live only in `.dev-oidc/CREDENTIALS.txt` |
| Same validation as production | The API still validates issuer, audience, RS256 signature and expiry; PKCE (S256) in the SPA |
| Loopback only | Dex shares the API network namespace and is **not** published to the host; the browser reaches it via `/dex/` on `http://127.0.0.1:5173` |
| Cannot leak into production | The API rejects `http` OIDC endpoints outside loopback and in `production`; the generator and seeder refuse `MARKETPILOT_ENV=production` and non-loopback databases |
| Minimal Dex | In-memory storage, public client, code flow only, 1 h tokens, read-only container, all capabilities dropped |

## Setup (once)

1. Generate the profile inside the existing API image (no host dependencies, stdlib bcrypt):

   ```bash
   mkdir -p .dev-oidc
   docker compose run --rm --no-deps -T \
     -v "$PWD/scripts/dev_oidc:/tool:ro" -v "$PWD/frontend/nginx.conf:/nginx.conf:ro" \
     -v "$PWD/.dev-oidc:/out" --entrypoint python api -W ignore /tool/generate.py --out /out
   ```

2. Add the issuer to your local `.env` (single quotes; the value is public configuration, not a secret):

   ```bash
   echo "MARKETPILOT_OIDC_ISSUERS='$(cat .dev-oidc/oidc-issuers.json)'" >> .env
   ```

3. Start the stack with the development overlay:

   ```bash
   docker compose -f docker-compose.yml -f docker-compose.dev-oidc.yml up -d --wait
   ```

4. Bind the identities to the demo companies (Academia Aurora + Demo Company B), using your local
   admin and provisioner database URLs from the environment (never printed):

   ```bash
   uv run python scripts/dev_oidc/seed_identities.py .dev-oidc/identities.json
   ```

## Sign in

Open **http://127.0.0.1:5173** (not `localhost`: the CSP only allows the token request on that exact
origin), click **Sign in**, and use an account from `.dev-oidc/CREDENTIALS.txt`:

| Account | Role | Company |
|---|---|---|
| `aurora-owner@example.invalid` | owner | Academia Aurora (DEMO) |
| `aurora-editor@example.invalid` | editor | Academia Aurora (DEMO) |
| `aurora-approver@example.invalid` | approver | Academia Aurora (DEMO) |
| `company-b-owner@example.invalid` | owner | Demo Company B (isolation checks) |

Approvals require a different person than the author (enforced by the database). The session lives
only in memory: reloading the page asks you to sign in again.

## Known limitations

- The generator relies on Python's `crypt` module (deprecated in 3.12, removed in 3.13). It runs in the
  API image (Python 3.12). Replace it before upgrading that image.
- Dex uses in-memory storage: restarting Dex invalidates active sessions (identities persist in the
  generated config).
