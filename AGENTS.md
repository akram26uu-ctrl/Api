# ORDIUM agent guide

## Components / boundaries
- `api/` (FastAPI, risk/data plane, `DATABASE_URL`) and `control-plane/` (FastAPI, auth/orgs/sessions/provisioning, `WEB_DATABASE_URL`) use separate PostgreSQL databases and separate Alembic histories. Never point both services at the same DB.
- `web/` (Vite React + Node/Express in `server.mjs`) talks to Control Plane only through same-origin proxy routes (`/api/account`, `/api/dashboard`); browser must not talk to DBs or use raw Control Plane/API URLs in production.
- Control Plane provisions/activates merchants and dashboard API keys in API via internal routes protected by `ORDIUM_INTERNAL_SHARED_SECRET` (same value in both services). Internal API routes live under `api/app/api/internal/`.
- `compose.ec2.yaml` is the EC2 stack: `api`, `control-plane`, `web`, required `webhook-worker`, `ops-watch`, optional `risk-model-trainer` profile. Compose does not run migrations.

## Commands (run from component dir unless noted)
- API tests: `cd api && python -m pip install -e ".[test]" && python -m pytest` (single: `python -m pytest tests/test_x.py -k name`).
- Control Plane tests: `cd control-plane && python -m pip install -e ".[test]" && python -m pytest`.
- Web: `cd web && npm install && npm run lint && npm test && npm run build`. `lint` is `tsc --noEmit`; build runs Vite, SSR prerender, and precompress. CI also runs `npm run test:tz`, `node --test proxy-utils.test.mjs`, `node --check server.mjs`.
- Agent safety tests: `python -m unittest discover -s ops/ordium-agent -p 'test_*.py'` (repo root).
- Migrations: `cd api && alembic upgrade head`; `cd control-plane && alembic upgrade head`. Run separately; API migrations are PostgreSQL-oriented. CI requires one Alembic head per service and upgrade/downgrade-1/upgrade on empty Postgres.
- Compose validation: `docker compose --env-file deploy/ec2/env.example -f compose.ec2.yaml config --quiet`.

## Repo-specific gotchas
- Tests force isolated DB/env in `api/tests/conftest.py` and `control-plane/tests/conftest.py`; never use real `DATABASE_URL`/`WEB_DATABASE_URL` in tests. API pytest defaults disable some risk/plan-limit behavior unless marked (`first_order_checks`, `plan_limits`).
- `webhook-worker` is required in production and runs dispatch/sync loops (`dispatch_webhooks`, `dispatch_whatsapp`, `dispatch_ai_reviews`, `dispatch_shipments`, `retry_store_backlog`, `send_merchant_emails`, periodic `sync_shipments`, `sync_inventory`). Do not run a second dispatcher against the same DB.
- Web dashboard requests in production go through `/api/dashboard?path=...` and `/api/account?path=...`; path allowlists are enforced in `web/proxy-utils.mjs` and server handlers. Keep proxy/security behavior aligned with tests.
- Production config is strict (`app/core/config.py` in each service): production requires non-debug, explicit hosts/origins, HTTPS/public settings as applicable, strong secrets, and non-SQLite DBs.
- Do not commit secrets or env files (`.env*`, `.env.ec2`, `secret.txt` ignored). Use `deploy/ec2/env.example` as placeholder only.
- For releases/deploy safety, follow `RELEASE_RUNBOOK.md` and `deploy/ec2/README.md`; Compose startup must not auto-run migrations.
