/** Store analytics report client. All numbers come from GET /analytics/report. */
import { ordiumFetch } from './client';

export type AnalyticsSection = 'overview' | 'orders' | 'confirmation' | 'shipping' | 'risk' | 'customers' | 'products' | 'inventory' | 'geography' | 'insights';
export type AnalyticsPreset = 'today' | 'yesterday' | 'last_7_days' | 'last_30_days' | 'last_90_days' | 'this_month' | 'previous_month' | 'custom';
export type Granularity = 'auto' | 'hour' | 'day' | 'week' | 'month';

export interface AnalyticsFilters {
  preset: AnalyticsPreset;
  from?: string;
  to?: string;
  granularity: Granularity;
  storeId: string | null; // null = all stores of the merchant (same environment)
  status?: string;
  source?: string;
  riskDecision?: string;
  carrierAccountId?: string;
  product?: string;
}

export interface Money { currency: string; amount: number }
export interface CountMetric { value: number | null; previous: number | null; change_pct: number | null }
export interface RateMetric { value: number | null; previous: number | null; change_pp: number | null; sample?: number }
export type Point = { bucket: string } & Record<string, number | string | null>;

export interface AnalyticsMeta {
  environment: 'live' | 'test';
  store_id: string | null;
  store_name: string | null;
  all_stores: boolean;
  timezone: string;
  granularity: Exclude<Granularity, 'auto'>;
  period: { start: string; end: string; start_local: string; end_local: string };
  previous_period: { start: string; end: string; start_local: string; end_local: string };
  generated_at: string;
  definitions: Record<string, string>;
  unavailable: Record<string, string>;
  min_sample: number;
}

export interface AnalyticsInsight {
  id: string;
  severity: 'warning' | 'positive' | 'info';
  metric: string;
  comparison: string;
  params: Record<string, any>;
  drilldown: { tab: string; status?: string; decision?: string };
}

export interface AnalyticsReport {
  meta: AnalyticsMeta;
  overview?: any;
  orders?: any;
  confirmation?: any;
  shipping?: any;
  risk?: any;
  customers?: any;
  products?: any;
  inventory?: any;
  geography?: any;
  insights?: AnalyticsInsight[];
}

export async function fetchAnalyticsReport(sections: AnalyticsSection[], filters: AnalyticsFilters): Promise<AnalyticsReport> {
  const qs = new URLSearchParams({ sections: sections.join(','), preset: filters.preset, granularity: filters.granularity });
  // Stores have no timezone setting yet; ORDIUM reports in Algeria's time (the API default).
  qs.set('tz', 'Africa/Algiers');
  if (filters.preset === 'custom' && filters.from && filters.to) { qs.set('from', filters.from); qs.set('to', filters.to); }
  if (filters.storeId) qs.set('store_id', filters.storeId);
  if (filters.status) qs.set('status', filters.status);
  if (filters.source) qs.set('source', filters.source);
  if (filters.riskDecision) qs.set('risk_decision', filters.riskDecision);
  if (filters.carrierAccountId) qs.set('carrier_account_id', filters.carrierAccountId);
  if (filters.product) qs.set('product', filters.product);
  // An explicit store_id (or none for the all-stores view) is sent; the header must not override it.
  return ordiumFetch<AnalyticsReport>(`/analytics/report?${qs.toString()}`, { headers: { 'X-Ordium-Store-ID': filters.storeId ?? '' } });
}

/** Drill-down hand-off from analytics to the orders list (consumed once). */
export interface OrdersDrilldown { status?: string; decision?: string; source?: string; createdFrom?: string; createdTo?: string; label: string }
let pendingDrilldown: OrdersDrilldown | null = null;
export const setOrdersDrilldown = (value: OrdersDrilldown | null) => { pendingDrilldown = value; };
export const takeOrdersDrilldown = (): OrdersDrilldown | null => { const value = pendingDrilldown; pendingDrilldown = null; return value; };

/** One actor's confirmation work in the period (D19). `api` and `whatsapp` are system rows. */
export interface ConfirmationAgentRow {
  actor_id: string;
  actor_name: string | null;
  calls: number;
  confirmed: number;
  cancelled: number;
  /** confirmed / (confirmed + cancelled) over attempts, not distinct orders; 0–1, null when nothing was resolved. */
  confirm_rate: number | null;
  /** Share delivered among confirmed orders that already have an outcome; 0–1, null when none has one. */
  delivered_of_confirmed_rate: number | null;
  upsell_total: number;
  avg_handle_seconds: number | null;
}

export interface CancelReasonsReport { data: Record<string, number>; total: number }

/** Period and store query shared by the confirmation analytics endpoints (same rules as the report). */
const periodQuery = (filters: AnalyticsFilters) => {
  const qs = new URLSearchParams({ preset: filters.preset, tz: 'Africa/Algiers' });
  if (filters.preset === 'custom' && filters.from && filters.to) { qs.set('from', filters.from); qs.set('to', filters.to); }
  if (filters.storeId) qs.set('store_id', filters.storeId);
  return qs.toString();
};

export const fetchConfirmationAgents = (filters: AnalyticsFilters) =>
  ordiumFetch<{ data: ConfirmationAgentRow[] }>(`/order-confirmations/agents?${periodQuery(filters)}`, { headers: { 'X-Ordium-Store-ID': filters.storeId ?? '' } });

export const fetchCancelReasons = (filters: AnalyticsFilters) =>
  ordiumFetch<CancelReasonsReport>(`/order-confirmations/cancel-reasons?${periodQuery(filters)}`, { headers: { 'X-Ordium-Store-ID': filters.storeId ?? '' } });
