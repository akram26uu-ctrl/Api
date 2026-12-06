# ORDIUM Release Runbook

## Release gate

Do not copy test counts into this file; they go stale. The gate is CI
(`.github/workflows/ordium-validation.yml`), which must be green:
- API tests (`cd api && python -m pytest`). The optional PostgreSQL integration test is skipped without `TEST_POSTGRES_DATABASE_URL`.
- Control Plane tests (`cd control-plane && python -m pytest`).
- Autonomous agent safety tests (`python -m unittest discover -s ops/ordium-agent -p 'test_*.py'`).
- Migration chains: both services upgrade from an empty temporary PostgreSQL to a single head, then downgrade/upgrade the newest revision. API heads: one. Control Plane: `0001 -> 0002 -> 0003 -> 0004 -> 0005`. API migrations are PostgreSQL-only (older revisions use ALTER CONSTRAINT, which SQLite does not support).
- Frontend: `npm run lint` (tsc), proxy tests and `npm run build`.

Known schema drift (pre-existing, reported by `alembic check`, not auto-fixed because it changes production constraints): API `api_keys.store_id` / `notifications.store_id` foreign keys are `SET NULL` in the database but `CASCADE` in the models, plus several index differences; Control Plane models omit `password_reset_tokens` and declare unique indexes where migrations created unique constraints. Resolve each deliberately with a reviewed migration.

## Production configuration

### API
Required production settings:
- `ENVIRONMENT=production`
- `DEBUG=false`
- PostgreSQL `DATABASE_URL`
- `SECRET_KEY` (32+ random characters; rotate any previously exposed value)
- `ALLOWED_HOSTS` with explicit API hostnames
- `CORS_ALLOWED_ORIGINS` with explicit web origin(s)
- `ORDIUM_INTERNAL_SHARED_SECRET` shared only with Control Plane
- `ENABLE_DOCS=false`
- `NETWORK_INTELLIGENCE_PROVIDER=ipqs` plus a valid `IPQS_API_KEY` (or another production provider implementation)

Run:
```bash
cd api
alembic upgrade head
uvicorn app.main:app --host 127.0.0.1 --port 8000
```

### Control Plane
Required production settings:
- `ENVIRONMENT=production`
- `DEBUG=false`
- PostgreSQL `WEB_DATABASE_URL`
- `COOKIE_SECURE=true`
- `REQUIRE_EMAIL_VERIFICATION=true`
- `PUBLIC_BASE_URL=https://<web-domain>`
- SMTP host/port/username/password/from
- `ORDIUM_API_URL=https://<api-internal-or-public-host>`
- the same `ORDIUM_INTERNAL_SHARED_SECRET` as API

Run:
```bash
cd control-plane
alembic upgrade head
uvicorn app.main:app --host 127.0.0.1 --port 8010
```

## Frontend
Create `web/.env` from `.env.example` with the real HTTPS origins, then install dependencies from the lockfile and build:
```bash
cd web
npm install
npx tsc --noEmit
npm run build
```

If using Bun, use the repository's `bun.lock` consistently instead of mixing package managers.

## Mandatory smoke test

1. Open `/healthz` for API and Control Plane.
2. Open API `/readyz` and confirm HTTP 200.
3. Register a new account.
4. Receive and consume the email verification link.
5. Confirm login creates a browser session.
6. Open `/dashboard` directly and confirm the session is accepted without manually entering a dashboard API key.
7. Switch TEST/LIVE and confirm the correct environment key is used.
8. Create a TEST order from the simulator.
9. Confirm risk decision, order detail, metrics, audit log, and customer/identity views use real API data.
10. Create a webhook using a public HTTPS endpoint and confirm the endpoint is stored.
11. Run the webhook dispatcher worker and confirm signed delivery plus retry behavior.
12. Create/rotate/revoke an API key and verify old credentials stop working.
13. Self-service password reset is not implemented (deliberately deferred; the login page states that recovery is handled by the ORDIUM administrator). The `password_reset_tokens` table from migration `0003` is unused. Recovery is manual: an administrator verifies the account owner out of band, sets a new password hash, and revokes the user's web sessions. Do not mark this step as passed until a reset flow exists.
14. Logout and verify the old browser session/API credentials no longer work.
15. Run `alembic current` in both services and verify each database is at its expected head.

## Webhook worker

The API persists webhook events in an outbox table. A worker/scheduled process must execute:
```bash
cd api
python -m scripts.dispatch_webhooks
```
Use a supervised process or scheduler in production. Do not rely on a developer shell.

On EC2 this is the `webhook-worker` service in `compose.ec2.yaml`. It is part of the default stack (no profile), restarts `unless-stopped`, and has a heartbeat healthcheck. It also runs WhatsApp confirmations, shipment dispatch and tracking sync, store backlog retries and inventory sync, so it must always run, exactly once per database. Start everything with `docker compose --env-file .env.ec2 -f compose.ec2.yaml up -d` and confirm `docker compose ... ps webhook-worker` shows `healthy`.

`WHATSAPP_UNREACHABLE_TEMPLATE` (default empty = disabled) names the Meta-approved template (`ordium_unreachable`, same 4 body parameters and Confirm/Cancel buttons as the confirmation template) sent once per order after the first manual no-answer when the merchant has WhatsApp enabled. Leave it empty until Meta approves the template; the migration `d4a7b2e6c1f8` (adds `whatsapp_messages.kind`) must be applied first.

## Pending migrations in this release

- API `a9d4e2c7b130`: adds `idempotency_records.store_id`, backfills it from the linked order, and makes idempotency keys unique per (merchant, environment, store, key).
- API `b3e8f1d2c4a7`: unique `(carrier_account_id, external_product_id)` on `product_carrier_links`. If duplicates already exist it logs a warning and does not create the index; nothing is deleted. Find them with `SELECT carrier_account_id, external_product_id, count(*) FROM product_carrier_links GROUP BY 1,2 HAVING count(*) > 1;`, fix them manually, then create the index `uq_product_carrier_links_account_external`.

Take a backup before applying them, and apply them to staging first.

## Encryption key rotation

Encrypted columns and the key each one uses:
- API `webhook_endpoints.signing_secret_encrypted`, `carrier_accounts.credentials_encrypted`: derived from `SECRET_KEY`.
- API store integration webhook secrets: derived from `SECRET_KEY` + `:store-integrations:v1`.
- Control Plane `web_sessions.ordium_api_key_encrypted` / `ordium_live_api_key_encrypted`: derived from `SESSION_ENCRYPTION_KEY`.

Changing one of these variables on its own makes the existing rows undecryptable. To rotate:
1. Put the new value in `SECRET_KEY` (or `SESSION_ENCRYPTION_KEY`) and the old value in `SECRET_KEY_PREVIOUS` (or `SESSION_ENCRYPTION_KEY_PREVIOUS`). Separate several old values with commas, newest first. New writes use the new key; reads try every key.
2. API: re-encrypt every row with `MultiFernet.rotate` (`app.core.secret_crypto.fernet()` / `integration_fernet()`) in a reviewed maintenance job, then remove the old value from `SECRET_KEY_PREVIOUS`.
3. Control Plane: dashboard credentials live only as long as sessions do. Keep the previous key until existing sessions expire, or revoke all sessions so users log in again and get new dashboard keys. Then remove the previous key.

## Shared (TEST + LIVE) settings

The risk profile (merchant-wide), confirmation settings (merchant-wide) and shipping settings (per store) apply to both environments. The API accepts writes to them only from LIVE keys (TEST keys get `403 shared_setting_requires_live_key`). Responses carry `X-Ordium-Config-Scope: merchant|store`. The dashboard proxy always writes them with the session's LIVE key.

## Account endpoint throttling

Control Plane sign-in lockout (per account + client IP, plus a per-account ceiling across IPs) and the per-IP account-endpoint limits are kept in process memory. That works for the current single-worker Control Plane, but the counters reset on restart and are not shared between instances. Before running more than one Control Plane worker or instance, move them to a shared store (for example a table in the Control Plane database or Redis) and keep reverse-proxy rate limiting on `/api/v1/auth/*`. Resend-verification throttling is already stored in the database.

## Security before public launch

- Rotate any real credentials that were previously exposed during development or chat/debugging.
- Use HTTPS everywhere in production.
- Keep API and Control Plane databases separate.
- Do not commit `.env` files.
- Configure reverse-proxy rate limiting for account endpoints and API abuse protection.
- Configure database backups and test restoration.
- Configure monitoring for `/healthz`, `/readyz`, 5xx rate, latency, database failures, and webhook failures.
- Keep the internal merchant provisioning route inaccessible from the public internet except through the intended service boundary.
