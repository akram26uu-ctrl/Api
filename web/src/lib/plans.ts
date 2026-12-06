/**
 * Public plan catalog for the pricing page (no login, so no API call).
 * Keep in sync with api/app/core/billing_plans.py, which is what is charged.
 */
export interface PublicPlan {
  code: 'free' | 'starter' | 'pro' | 'business';
  name: string;
  monthly: number;
  yearly: number | null;
  annualDiscount: number;
  orders: number;
  unlimitedStores: boolean;
  shipping: boolean;
}

export const PUBLIC_PLANS: PublicPlan[] = [
  { code: 'free', name: 'Free', monthly: 0, yearly: null, annualDiscount: 0, orders: 20, unlimitedStores: false, shipping: false },
  { code: 'starter', name: 'Starter', monthly: 2900, yearly: 27800, annualDiscount: 20, orders: 1000, unlimitedStores: false, shipping: true },
  { code: 'pro', name: 'Pro', monthly: 6900, yearly: 66200, annualDiscount: 20, orders: 3000, unlimitedStores: true, shipping: true },
  { code: 'business', name: 'Business', monthly: 19900, yearly: 203000, annualDiscount: 15, orders: 10000, unlimitedStores: true, shipping: true },
];

export const PUBLIC_CREDIT_PACKS = [
  { orders: 250, price: 1000 },
  { orders: 1000, price: 3500 },
  { orders: 3000, price: 9000 },
];

export const CREDIT_VALIDITY_MONTHS = 12;

export type PlanCode = PublicPlan['code'];
/** true = included, false = not included, 'soon' = built, not switched on yet, string = a figure. */
export type FeatureValue = boolean | 'soon' | string;

export interface PlanFeature {
  id: string;
  group: 'volume' | 'risk' | 'confirmation' | 'shipping' | 'stores' | 'tools';
  values: Record<PlanCode, FeatureValue>;
}

const all = (value: FeatureValue): Record<PlanCode, FeatureValue> => ({ free: value, starter: value, pro: value, business: value });
const paidOnly = (value: FeatureValue): Record<PlanCode, FeatureValue> => ({ free: false, starter: value, pro: value, business: value });

/**
 * Every line here must match what the product does today (see PRODUCT.md:
 * "Only real numbers"). Titles and details live in i18n under plans.features.<id>.
 */
export const PLAN_FEATURES: PlanFeature[] = [
  { id: 'orders', group: 'volume', values: { free: '20', starter: '1,000', pro: '3,000', business: '10,000' } },
  { id: 'credits', group: 'volume', values: all(true) },
  { id: 'test_free', group: 'volume', values: all(true) },

  { id: 'ai_review', group: 'risk', values: all('soon') },
  { id: 'signals', group: 'risk', values: all('35') },
  { id: 'explained', group: 'risk', values: all(true) },
  { id: 'thresholds', group: 'risk', values: all(true) },
  { id: 'shadow', group: 'risk', values: all(true) },
  { id: 'network', group: 'risk', values: all(true) },
  { id: 'identity', group: 'risk', values: all(true) },
  { id: 'reputation', group: 'risk', values: all(true) },
  { id: 'phone_lists', group: 'risk', values: all(true) },

  { id: 'manual_confirmation', group: 'confirmation', values: all(true) },
  { id: 'whatsapp', group: 'confirmation', values: all('soon') },

  { id: 'auto_dispatch', group: 'shipping', values: paidOnly(true) },
  { id: 'pending_queue', group: 'shipping', values: paidOnly(true) },
  { id: 'tracking', group: 'shipping', values: paidOnly(true) },
  { id: 'inventory', group: 'shipping', values: all(true) },

  { id: 'stores', group: 'stores', values: { free: '1', starter: '1', pro: 'unlimited', business: 'unlimited' } },
  { id: 'connections', group: 'stores', values: { free: '1', starter: '1', pro: 'unlimited', business: 'unlimited' } },

  { id: 'analytics', group: 'tools', values: all(true) },
  { id: 'api', group: 'tools', values: all(true) },
  { id: 'audit', group: 'tools', values: all(true) },
];

export const FEATURE_GROUPS: PlanFeature['group'][] = ['volume', 'risk', 'confirmation', 'shipping', 'stores', 'tools'];
