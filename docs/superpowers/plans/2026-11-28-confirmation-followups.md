# Confirmation follow-ups Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development. Steps use checkbox (`- [ ]`) syntax.

**Goal:** Close the three follow-ups left by the confirmation workspace: exact customer history on the call screen, the customer's own address text, and an automated test harness for the dashboard's pure logic.

**Architecture:** Additive API fields only (no behaviour change for existing clients); one additive nullable column; web tests with Vitest on pure modules, wired into `npm test` and CI.

**Tech Stack:** FastAPI + SQLAlchemy + Alembic, React + Vite + TypeScript, Vitest.

**Spec:** docs/superpowers/plans/2026-11-26-confirmation-workspace.md (decisions D1–D20) and its ledger `.superpowers/sdd/2026-11-26-confirmation-workspace/progress.md` (deferred items: "real customer history needs an API field", "street shown folded/unpunctuated", "no web unit tests").

## Global Constraints

- Same execution rules as the confirmation workspace: `.superpowers/sdd/2026-11-26-confirmation-workspace/context.md` (tests in throwaway containers; never touch `ordium-*-1` or `:ec2`; no git commits — user postponed git).
- Only real numbers (PRODUCT.md principle 5): a count that cannot be computed exactly is shown as «—», never estimated.
- ar/fr/en for every string; logo palette only.
- Migrations: additive, nullable, no backfill of large tables, PostgreSQL `SET LOCAL lock_timeout = '5s'` in upgrade and downgrade, single head after `d4a7b2e6c1f8`.

## Review Focus

1. A phone shared by two different customers: history counts by phone, labelled as such — never presented as "this customer".
2. The current order must not count in its own history.
3. Orders from another merchant or the other environment must never be counted (isolation).
4. Orders created before the new address column exist: the response falls back to the normalized street, never crashes or shows "None".
5. Timezone tests must pass whatever TZ the CI machine runs in (`TZ=America/Los_Angeles` and `TZ=Asia/Tokyo` both).

---

### Task 1: Exact customer history on the order response

**Files:**
- Create: `api/app/services/customer_history.py`
- Modify: `api/app/schemas/order.py`, `api/app/api/v1/orders.py` (GET /orders/{id} only — not the list), web `lib/api/types.ts`, `client.ts` mapping, `confirmation/CallScreen.tsx` (history card), `OrderDetailDrawer.tsx` if it shows history
- Test: `api/tests/test_customer_history.py`

**Interfaces:**
- Produces: `customer_history(db, order) -> CustomerHistory` with `scope: "phone"`, `previous_orders: int`, `delivered: int`, `returned: int`, `cancelled: int`, `open: int` — counted over orders with the same `phone_identifier_id`, same `merchant_id` and `environment`, excluding the order itself. Delivered/returned/cancelled from the order status and `OrderOutcome` (an order counts once, in its final state). GET /orders/{id} gains `customer_history` (null when the order has no phone identifier).
- The call screen history card shows these numbers with the label «طلبيات سابقة بنفس الرقم» (fr/en), replacing the risk-derived figures; «—» only when `customer_history` is null.

- [ ] Tests: `test_history_counts_by_phone_excluding_current`, `test_history_isolated_by_merchant_and_environment`, `test_history_uses_final_state_once`, `test_history_null_without_phone`; one query (no N+1: a single GROUP BY).
- [ ] Implement, run focused + full api suite; web lint + validate:web; QA screenshot `shots/f1-history-ar-1280.png`.

### Task 2: Keep the customer's address text

**Files:**
- Create: `api/migrations/versions/<new>_order_address_text.py`
- Modify: `api/app/models/order.py` (`address_text: String(500) | None`), `api/app/services/order_service.py` (store `data.address.strip()` at creation), `api/app/services/order_edit_service.py` (store the agent's typed street on edit), `api/app/api/v1/orders.py` response `address` = `address_text` if set else `street_line(...)`
- Test: `api/tests/test_order_address_text.py`

**Interfaces:**
- Produces: `Order.address_text`; response field `address` unchanged in name and type.

- [ ] Tests: `test_new_order_keeps_typed_address`, `test_edit_street_updates_address_text`, `test_old_order_falls_back_to_normalized_street`, `test_address_text_isolated_from_identity_matching` (identity hashing still uses the normalized form).
- [ ] Migration up/down/up on throwaway postgres:16-alpine and SQLite (reconstructed table if the full chain cannot run on SQLite).
- [ ] Implement, full api suite.

### Task 3: Web test harness

**Files:**
- Modify: `web/package.json` (devDependency `vitest` pinned exact; script `"test": "vitest run"`), `.github/workflows/ordium-validation.yml` (run `npm test` in the web job after install)
- Create: `web/src/**/*.test.ts` next to: `components/dashboard/confirmation/callTime.ts`, `components/dashboard/confirmation/queueFormat.ts`, `components/dashboard/DashboardLayout.tsx` route helpers (export `parseRoute`/`LEGACY_ROUTES` from a small `lib/routes.ts` if they are not importable without React), `lib/permissions.tsx` (`defaultTabFor`, `canOpenRoute`)

**Interfaces:**
- Produces: `npm test` (Vitest, node environment, no DOM).

- [ ] Tests: callTime (`nextCallWindow` across 21:00/08:00 and midnight, "morning" before/after 08:00, `toAlgiersIso` always `+01:00`) run under two TZ values; legacy routes incl. `#/toString`; defaultTabFor per preset; queue ordering/format helpers.
- [ ] `npm test` green, `npm run lint` + `validate:web` green; build unaffected (test files excluded from the bundle).
