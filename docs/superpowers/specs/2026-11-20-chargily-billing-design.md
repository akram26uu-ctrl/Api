# Ordium billing with Chargily Pay — design

## Intent
Merchants pay Ordium for live-order capacity. There are two ways to buy: a monthly or
annual plan, or prepaid credits (pay as you go). Payment goes through Chargily Pay V2,
which supports EDAHABIA and CIB. Chargily has no recurring charges, so every purchase
is a one-off checkout.

## Prices (DZD)
| Plan | Monthly | Annual (discount) | Live orders / month | Stores and connections | Shipping |
|---|---|---|---|---|---|
| Free | 0 | — | 20 | 1 and 1 | no |
| Starter | 2,900 | 27,800 (−20%) | 1,000 | 1 and 1 | yes |
| Pro | 6,900 | 66,200 (−20%) | 3,000 | unlimited | yes |
| Business | 19,900 | 203,000 (−15%, thinnest margin) | 10,000 | unlimited | yes |

Annual prices are rounded to the nearest 100 DZD.

Beta mode is gone. The migration drops `merchants.beta_access` and moves every free
merchant to 20 orders per month.

Plan limits (`api/app/services/entitlements.py`, refused with HTTP 402):
- New stores and new connections are refused above the plan's limit, including
  reactivating a disabled one.
- Shipping is off on the free plan:
  - Every shipping write except winding down is refused. Cancel, refresh, disable,
    delete, reject, archive and restore stay allowed.
  - Free merchants get no shipments and no shipping queue.
  - A shipment queued before a plan ended is held as `plan_no_shipping` and
    released when a plan with shipping is paid.

Credit packs: 250 orders for 1,000, 1,000 orders for 3,500, 3,000 orders for 9,000.
Credits stay valid for 365 days.

Variable cost is about 0.005 USD per order, almost all of it one WhatsApp template
message. AI review costs close to nothing at the stated rate.

## Rules
- One live order counts as one evaluation. TEST orders and re-evaluations are free.
  WhatsApp is included in the price.
- The plan's monthly quota is used first. After that, each live order spends one
  credit, taken from the lot that expires first. With neither left, the order is
  refused (HTTP 429), as before. Store orders that were refused are queued in the
  backlog and retried, so they go through after a top-up.
- A paid plan's monthly cycles start on the day the plan was bought. The free plan
  uses calendar months.
- Renewing the same plan extends its end date and keeps its cycle start.
- Upgrading starts the new plan now, with a fresh quota. Any time left on the old
  plan is lost. The UI must say so.
- Downgrading is refused (409) while a higher plan is active.
- When a plan ends, the merchant falls back to the free plan, lazily, on the next
  usage read or order. The merchant gets a reminder 3 days before the end, in the
  notification centre.
- Alerts: quota at 80%, quota reached, credits now in use, credits at 10% or less,
  credits used up.

## Approaches considered
- **A — billing in the Risk API, next to merchants and the quota (chosen).** The
  credit is spent in the same transaction and under the same merchant row lock as
  the order, so there is one source of truth.
- **B — billing in the control plane, which pushes limits to the API.** Rejected:
  credits must be spent per order in the API anyway, so the balance would live in
  two places and need syncing.
- **Chargily subscriptions.** Not available.

## Implementation
- Catalog in code: `api/app/core/billing_plans.py`. Each payment row stores the
  amount it was charged at.
- Data:
  - New columns on `merchants`: `plan_interval`, `plan_started_at`, `plan_expires_at`.
  - New tables `billing_payments` and `credit_lots`.
  - Migration `e9b4c1a7d3f2`.
- Chargily client: `api/app/services/billing/chargily.py`.
  - Each checkout is a plain amount with `currency=dzd`, `payment_method`,
    `locale`, `webhook_endpoint`, `metadata` and `chargily_pay_fees_allocation`.
  - Webhook signature: HMAC-SHA256 of the raw body, keyed with the secret key,
    sent in the `signature` header.
- Fulfilment: `api/app/services/billing/service.py`.
  - The merchant row and then the payment row are locked. A row that is already
    paid is left alone.
  - Amount, currency, livemode and checkout id must match the payment. On any
    mismatch nothing is granted and the error is recorded.
  - The return page asks Chargily for the checkout status (retrieve), so a slow
    webhook does not leave the payment hanging.
- Endpoints, under `/api/v1/billing`:
  - `GET /catalog` and `GET /payments[/{id}]` need scope metrics:read.
  - `POST /checkout` needs scope keys:manage.
  - All three need a LIVE key.
  - `POST /chargily/webhook` is public and checked by its signature.
- The control-plane dashboard proxy allows `/billing/...` and always uses the
  session's LIVE key.
- Config:
  - Required to enable billing: `BILLING_ENABLED`, `CHARGILY_MODE`,
    `CHARGILY_SECRET_KEY`, `PUBLIC_API_BASE_URL`, `PUBLIC_WEB_BASE_URL`.
  - Optional: `CHARGILY_FEES_ALLOCATION` (default merchant).
- Return URL: `/dashboard?billing_payment=<id>&billing_result=success|failure`.

## Open
- The real Chargily fee percentage, and which USD rate costs are paid at. Both
  affect the Business margin.
- Done (not yet launched, so no notice to merchants is needed): the terms, the privacy
  policy (which now lists Chargily as a provider) and the public pricing page describe
  the plans. Refunds are not covered in the terms yet.
- Any dashboard member can buy. There is no role check in the proxy.
- The webhook field name (`webhook_endpoint` vs `webhook_url`) needs checking in
  Chargily test mode.
- The dashboard billing UI is built: BillingPanel inside Settings → Usage, and
  PlanLockNotice on the shipping screens.
