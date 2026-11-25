# Onboarding a real company

Operator-only (tenant creation needs the provisioner role, never the API).

1. Write a JSON package: `company` {name, slug}, `entries` (`kind`: business_profile|product|service, `fields` as in the KB API, at least one `evidence`), `pending_confirmation` (printed, never stored). `--check` validates it.
2. Run `python -m marketpilot.db.onboard package.json --owner-issuer ... --owner-subject ... --owner-email ...` with `MARKETPILOT_PROVISIONER_DATABASE_URL` and `MARKETPILOT_DATABASE_URL`. The owner must be an identity of an authorised OIDC issuer. Add `--owner-user-id` when that person is already registered (their identity is verified before anything is written).
3. In the UI: complete validity and review dates, submit, and have a DIFFERENT person approve (add them in Members). Only approved, current records reach agents and ads.

No LLM provider or budget is configured for a new company. Demo companies (`is_demo`) show a discreet "Demo" badge and are refused by this tool.
