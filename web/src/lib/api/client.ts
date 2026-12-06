/**
 * ORDIUM authenticated API client.
 * The dashboard uses the session-bound API credential issued by Control Plane.
 * Demo/mock data is available only when VITE_ORDIUM_DEMO_MODE=true.
 */
import { CONTROL_PLANE_CONFIG } from './controlPlane';
import { notifyPermissionsStale, notifySessionExpired } from './sessionEvents';
import {
  ApiErrorResponse, ApiKey, CreateOrderRequest, Environment, IdentityGraphData,
  MetricsSummary, Order, OrderListQuery, OrderOutcome, RiskAssessment, RiskCategoryBreakdown, RiskSignal, DashboardNotification, NotificationPage, NotificationCategory, NotificationFilters, NotificationSummary,
  UsageQuota, BillingCatalog, BillingPayment, BillingCheckoutRequest, WebhookDeliveryLog, WebhookEndpoint, Store, IntegrationConnection, CreatedIntegrationConnection, RotatedIntegrationWebhookToken, IntegrationPlatform, OrderStatus, OrderConfirmationAttempt, OrderConfirmationHistory, OrderConfirmationMetrics, ConfirmationSettings,
  ConfirmationQueuePage, ConfirmationQueueScope, ConfirmationClaim, OrderEditPatch, OrderEditResult, GeoWilaya,
} from './types';
import { MockDatabase } from './mockDatabase';

const DEMO_MODE = typeof import.meta !== 'undefined' && !(import.meta as any).env?.PROD && (import.meta as any).env?.VITE_ORDIUM_DEMO_MODE === 'true';

const PLAN_MESSAGES: Record<string, Record<'ar' | 'fr' | 'en', string>> = {
  'plan_limit:stores': {
    ar: 'خطتك الحالية تسمح بمتجر واحد. رقِّ خطتك من الإعدادات ← الاستخدام والباقة لإضافة متاجر أخرى.',
    fr: 'Votre offre actuelle permet une seule boutique. Passez à une offre supérieure (Paramètres → Utilisation et offre) pour en ajouter.',
    en: 'Your current plan allows one store. Upgrade in Settings → Usage & plan to add more.',
  },
  'plan_limit:connections': {
    ar: 'خطتك الحالية تسمح بربط متجر واحد فقط. رقِّ خطتك من الإعدادات ← الاستخدام والباقة لربط متاجر أخرى.',
    fr: 'Votre offre actuelle permet de connecter une seule boutique. Passez à une offre supérieure pour en connecter d’autres.',
    en: 'Your current plan allows one store connection. Upgrade in Settings → Usage & plan to connect more.',
  },
  'plan_feature_unavailable:shipping': {
    ar: 'الشحن (التلقائي واليدوي) غير متاح في الخطة المجانية. اشترك في خطة مدفوعة من الإعدادات ← الاستخدام والباقة.',
    fr: 'L’expédition (automatique et manuelle) n’est pas incluse dans l’offre gratuite. Choisissez une offre payante dans Paramètres → Utilisation et offre.',
    en: 'Shipping (automatic and manual) is not included in the free plan. Choose a paid plan in Settings → Usage & plan.',
  },
};

function planMessage(code?: string): string {
  const lang = (typeof document !== 'undefined' ? document.documentElement.lang : 'ar') as 'ar' | 'fr' | 'en';
  const entry = PLAN_MESSAGES[code || ''];
  if (!entry) return code || 'Your current plan does not include this.';
  return entry[lang] || entry.ar;
}

function permissionMessage(): string {
  const lang = (typeof document !== 'undefined' ? document.documentElement.lang : 'ar') as 'ar' | 'fr' | 'en';
  return {
    ar: 'ليست لديك صلاحية لهذا الإجراء. اطلب من صاحب المتجر منحك إياها من الإعدادات ← الفريق.',
    fr: 'Vous n’avez pas la permission pour cette action. Demandez au propriétaire de la boutique de vous l’accorder (Paramètres → Équipe).',
    en: 'You do not have permission for this action. Ask the store owner to grant it in Settings → Team.',
  }[lang] || 'You do not have permission for this action.';
}

export class OrdiumApiError extends Error {
  public statusCode: number;
  public code: string;
  public requestId: string;
  public field?: string;
  /** Structured `detail` object (confirmation workspace: {code, message, ...}). */
  public detail?: Record<string, unknown>;
  constructor(statusCode: number, code: string, message: string, requestId: string, field?: string) {
    super(message); this.name = 'OrdiumApiError'; this.statusCode = statusCode; this.code = code; this.requestId = requestId; this.field = field;
  }
  /** Errors whose `detail` is an object such as `{code: 'claimed_by_other', message, claimed_by_name}`. */
  static fromDetail(status: number, detail: Record<string, unknown>, requestId?: string) {
    const code = String(detail.code);
    const message = typeof detail.message === 'string' && detail.message ? detail.message : OrdiumApiError.fromStatus(status).message;
    const error = new OrdiumApiError(status, code, message, requestId || '', typeof detail.field === 'string' ? detail.field : undefined);
    error.detail = detail;
    return error;
  }
  static fromStatus(status: number, customMessage?: string, field?: string, requestId?: string) {
    const reqId = requestId || '';
    const messages: Record<number, [string, string]> = {
      401: ['UNAUTHORIZED', 'Invalid or missing API credential.'],
      403: ['FORBIDDEN', 'Your API credential does not have permission for this resource.'],
      404: ['NOT_FOUND', 'Requested resource could not be found.'],
      409: ['CONFLICT', 'The request conflicts with the current ORDIUM state.'],
      422: ['UNPROCESSABLE_ENTITY', 'Validation failed for the submitted data.'],
      429: ['RATE_LIMITED', 'Rate limit exceeded. Please retry later.'],
    };
    if (status === 402) return new OrdiumApiError(402, customMessage || 'PLAN_REQUIRED', planMessage(customMessage), reqId, field);
    if (status === 403 && customMessage?.startsWith('permission_denied:')) {
      if (typeof window !== 'undefined') notifyPermissionsStale();
      return new OrdiumApiError(403, customMessage, permissionMessage(), reqId, field);
    }
    const [code, message] = messages[status] || ['INTERNAL_SERVER_ERROR', 'ORDIUM service error.'];
    return new OrdiumApiError(status, code, customMessage || message, reqId, field);
  }
}

/** The confirmation workspace opts in to structured errors and the strict queue rules (D12). */
const WORKSPACE_HEADERS = { 'X-Ordium-Workspace': 'queue' };

/** The environment and store a request belongs to (a claim, an open call screen). */
export type RequestScope = { environment: Environment; storeId: string | null };

/**
 * Store id and headers for a request pinned to `scope` (the dashboard may have switched
 * store or environment since); the current ones when no scope is given.
 */
function scoped(scope: RequestScope | undefined, extra: Record<string, string> = {}): { storeId: string | null; headers: Record<string, string> } {
  const headers: Record<string, string> = { ...extra };
  if (!scope) return { storeId: activeStoreId, headers };
  headers['X-Ordium-Environment'] = scope.environment === 'live' ? 'live' : 'test';
  if (scope.storeId) headers['X-Ordium-Store-ID'] = scope.storeId;
  return { storeId: scope.storeId, headers };
}

export const API_CONFIG = {
  baseUrl: CONTROL_PLANE_CONFIG.baseUrl,
  version: 'v1',
};

export async function ordiumFetch<T>(endpoint: string, options: RequestInit = {}): Promise<T> {
  const response = await ordiumFetchResponse(endpoint, options);
  if (response.status === 204) return undefined as T;
  return response.json() as Promise<T>;
}

/** Same auth, environment and store headers as ordiumFetch, but returns the raw
    Response (for downloads such as the CSV export). Throws on non-2xx. */
export async function ordiumFetchResponse(endpoint: string, options: RequestInit = {}): Promise<Response> {
  if (!CONTROL_PLANE_CONFIG.baseUrl) throw OrdiumApiError.fromStatus(503, 'Account service is not configured.');
  const dashboardPath = 'api/v1/dashboard' + endpoint;
  // In production, keep the browser session cookie on the Web origin and proxy
  // dashboard requests to Control Plane server-side. /api/account is auth-only.
  const url = (import.meta as any).env?.DEV
    ? `${CONTROL_PLANE_CONFIG.baseUrl}/api/v1/dashboard${endpoint}`
    : `/api/dashboard?path=${encodeURIComponent(dashboardPath)}`;
  const headers = new Headers(options.headers || {});
  headers.set('Content-Type', 'application/json');
  headers.set('X-Ordium-Client-Version', '1.5.2-web');
  if (!headers.has('X-Ordium-Environment')) headers.set('X-Ordium-Environment', activeEnvironmentForRequest === 'live' ? 'live' : 'test');
  if (!headers.has('X-Ordium-Store-ID') && activeStoreId) headers.set('X-Ordium-Store-ID', activeStoreId);
  const response = await fetch(url, { ...options, headers, credentials: 'include' });
  if (response.status === 401) notifySessionExpired();
  if (!response.ok) {
    let payload: ApiErrorResponse | null = null;
    try { payload = await response.json(); } catch { /* ignore */ }
    const detail = (payload as any)?.detail;
    if (detail && typeof detail === 'object' && !Array.isArray(detail) && typeof detail.code === 'string') {
      throw OrdiumApiError.fromDetail(response.status, detail, response.headers.get('X-Request-ID') || undefined);
    }
    throw OrdiumApiError.fromStatus(response.status, payload?.error?.message || (payload as any)?.detail, (payload as any)?.error?.field, response.headers.get('X-Request-ID') || undefined);
  }
  return response;
}

function normalizeEnvironment(env?: Environment): 'live' | 'test' { return env === 'live' ? 'live' : 'test'; }

function mapRisk(raw: any): RiskAssessment {
  const events = (raw?.events || []).map((event: any, index: number) => {
    const impact = Number(event?.score_impact ?? 0);
    return {
      id: `${raw.assessment_id}-${index}`,
      timestamp: raw.evaluated_at || new Date().toISOString(),
      type: event.event_type,
      description: event.event_type,
      metadata: event.event_data || {},
      scoreImpact: impact,
    };
  });

  const categoryForEvent = (eventType: string): RiskSignal['category'] => {
    if (/frequency|velocity|burst|repeated/i.test(eventType)) return 'velocity';
    if (/vpn|proxy|tor|ip_|ip_reputation|bot|network/i.test(eventType)) return 'network';
    if (/cancel|unusual_order|duplicate/i.test(eventType)) return 'behavioral';
    if (/phone|device|address|customer|identity/i.test(eventType)) return 'identity';
    return 'historical';
  };

  const signals = events.map((event: any) => {
    const category = categoryForEvent(event.type);
    const impact = Number(event.scoreImpact || 0);
    return {
      id: event.id,
      code: event.type,
      name: event.type,
      category,
      severity: impact >= 30 ? 'high' as const : impact >= 10 ? 'medium' as const : 'low' as const,
      weight: impact,
      description: event.description,
      value: event.metadata,
    };
  });

  const buildCategory = (category: RiskSignal['category']): RiskCategoryBreakdown => {
    const categorySignals = signals.filter(signal => signal.category === category);
    const score = Math.max(0, Math.min(100, categorySignals.reduce((sum, signal) => sum + Math.max(0, Number(signal.weight) || 0), 0)));
    const status = score >= 75 ? 'critical' : score >= 50 ? 'elevated' : score >= 20 ? 'moderate' : 'safe';
    return { score, weight: categorySignals.length ? score / Math.max(1, Number(raw.score || 0)) : 0, status, signals: categorySignals };
  };

  const explanation = raw?.explanation || {};
  return {
    id: raw.assessment_id,
    order_id: raw.order_id || '',
    score: Number(raw.score || 0),
    decision: String(raw.decision || '').toUpperCase() as any,
    evaluated_at: raw.evaluated_at || new Date().toISOString(),
    execution_time_ms: raw.execution_time_ms != null ? Number(raw.execution_time_ms) : null,
    rules_version: raw.rules_version || 'unknown',
    confidence: explanation.identity_confidence != null ? Math.max(0, Math.min(100, Number(explanation.identity_confidence))) / 100 : null,
    categories: {
      identity: buildCategory('identity'),
      network: buildCategory('network'),
      behavioral: buildCategory('behavioral'),
      velocity: buildCategory('velocity'),
      historical: buildCategory('historical'),
    },
    signals,
    // scoreImpact is kept: the drawer's "why this decision" and the overview's top signals read it.
    events,
  };
}

const OUTCOME_STATUS_MAP: Record<string, OrderOutcome> = {
  delivered: 'legitimate',
  cancelled: 'cancelled_fraud',
  returned: 'return_abusive',
};

function mapOrder(raw: any): Order {
  const [first, last] = [raw.first_name || 'Customer', raw.last_name || 'Customer'];
  const risk = mapRisk(raw.risk || {});
  risk.order_id = raw.order_id;
  return {
    id: raw.order_id,
    order_number: raw.external_order_id,
    amount: Number(raw.total_amount || 0),
    currency: raw.currency || 'DZD',
    created_at: raw.created_at || new Date().toISOString(),
    environment: raw.environment,
    status: raw.status as OrderStatus,
    customer: { id: '', name: `${first} ${last}`.trim(), email: '', phone: raw.phone || '', ip_address: raw.ip_address || '', user_agent: raw.user_agent, device_id: '', total_orders: undefined },
    // Algerian COD address: commune (city), wilaya (state) and the stored street line (normalized); no postcode.
    shipping_address: { street1: raw.address || '', city: raw.commune || '', state: raw.wilaya || '', postal_code: '', country: 'DZ' },
    items: (raw.items || []).map((item: any) => ({ id: item.id, name: item.product_name, sku: item.sku || '', price: Number(item.unit_price), quantity: item.quantity, category: item.product_category || undefined })),
    risk,
    outcome: OUTCOME_STATUS_MAP[raw.outcome_status] ?? 'pending',
    // Absent on API versions that predate the work-queue summary: leave undefined so the UI hides it
    // instead of claiming "not contacted yet".
    confirmation_attempts: raw.confirmation_attempts == null ? undefined : Number(raw.confirmation_attempts),
    last_confirmation_outcome: raw.confirmation_attempts == null ? undefined : (raw.last_confirmation_outcome ?? null),
    source: raw.source || undefined,
    first_name: raw.first_name ?? undefined,
    last_name: raw.last_name ?? undefined,
    delivery_type: raw.delivery_type ?? null,
    stop_desk_id: raw.stop_desk_id ?? null,
    edited_after_scoring: Boolean(raw.edited_after_scoring),
    customer_history: raw.customer_history ? {
      scope: 'phone', previous_orders: Number(raw.customer_history.previous_orders) || 0, delivered: Number(raw.customer_history.delivered) || 0,
      returned: Number(raw.customer_history.returned) || 0, cancelled: Number(raw.customer_history.cancelled) || 0, open: Number(raw.customer_history.open) || 0,
    } : null,
  };
}

let geoWilayas: Promise<GeoWilaya[]> | null = null;

let activeEnvironmentForRequest: Environment = 'live';
let activeStoreId: string | null = null;

class OrdiumClientService {
  private activeEnvironment: Environment = 'live';
  getEnvironment() { return this.activeEnvironment; }
  setEnvironment(env: Environment) { this.activeEnvironment = env === 'live' ? 'live' : 'test'; activeEnvironmentForRequest = this.activeEnvironment; }
  getStoreId() { return activeStoreId; }
  setStoreId(storeId: string | null) { activeStoreId = storeId; }

  async getStores(): Promise<Store[]> {
    return ordiumFetch<Store[]>('/stores');
  }

  async createStore(name: string, slug?: string, productCategories?: string[]): Promise<Store> {
    return ordiumFetch<Store>('/stores', { method: 'POST', body: JSON.stringify({ name, slug: slug || undefined, product_categories: productCategories }) });
  }

  async updateStore(id: string, payload: { name: string; is_active: boolean; product_categories?: string[] }): Promise<Store> {
    return ordiumFetch<Store>(`/stores/${encodeURIComponent(id)}`, { method: 'PATCH', body: JSON.stringify(payload) });
  }

  async getIntegrationConnections(): Promise<IntegrationConnection[]> {
    return ordiumFetch<IntegrationConnection[]>('/integrations/connections');
  }

  async createIntegrationConnection(payload: {
    store_id: string;
    platform: IntegrationPlatform;
    external_store_id: string;
    display_name: string;
    webhook_secret?: string;
  }): Promise<CreatedIntegrationConnection> {
    return ordiumFetch<CreatedIntegrationConnection>('/integrations/connections', {
      method: 'POST',
      body: JSON.stringify(payload),
    });
  }

  /** Save the signing secret issued by Shopify/YouCan for an existing connection. */
  async setIntegrationSigningSecret(id: string, webhookSecret: string): Promise<IntegrationConnection> {
    return ordiumFetch<IntegrationConnection>(`/integrations/connections/${encodeURIComponent(id)}`, {
      method: 'PATCH',
      body: JSON.stringify({ webhook_secret: webhookSecret }),
    });
  }

  /** Generate a new Ayor webhook URL; the previous token is invalidated immediately. */
  async rotateAyorWebhookToken(id: string): Promise<RotatedIntegrationWebhookToken> {
    return ordiumFetch<RotatedIntegrationWebhookToken>(
      `/integrations/connections/${encodeURIComponent(id)}/rotate-webhook-token`,
      { method: 'POST' },
    );
  }

  async setIntegrationConnectionActive(id: string, active: boolean): Promise<IntegrationConnection> {
    return ordiumFetch<IntegrationConnection>(
      `/integrations/connections/${encodeURIComponent(id)}?active=${String(active)}`,
      { method: 'PATCH' },
    );
  }

  async deleteIntegrationConnection(id: string): Promise<boolean> {
    await ordiumFetch<void>(`/integrations/connections/${encodeURIComponent(id)}`, { method: 'DELETE' });
    return true;
  }

  async getOrders(query: OrderListQuery & { status?: string } = {}): Promise<Order[]> {
    if (DEMO_MODE) return MockDatabase.getOrders(normalizeEnvironment(query.environment));
    const qs = new URLSearchParams({ page: String(query.page || 1), limit: String(query.limit || 100), });
    if (query.decision && query.decision !== 'ALL') qs.set('decision', String(query.decision).toLowerCase());
    const env = normalizeEnvironment(query.environment || this.activeEnvironment);
    // Environment is carried by the dashboard API credential, not a user-controlled query parameter.
    void env;
    if (query.search) qs.set('search', query.search);
    if (query.status && query.status !== 'all') qs.set('status', query.status);
    if (activeStoreId) qs.set('store_id', activeStoreId);
    const response = await ordiumFetch<{ data: any[]; pagination: any }>(`/orders?${qs.toString()}`);
    return response.data.map(mapOrder);
  }

  async listOrders(query: OrderListQuery & { status?: string; sort?: 'newest' | 'risk'; createdFrom?: string; createdTo?: string; source?: string } = {}): Promise<{data: Order[]; pagination: {total:number; page:number; limit:number; total_pages:number}}> {
    if (DEMO_MODE) { const data = MockDatabase.getOrders(normalizeEnvironment(query.environment || this.activeEnvironment)); return { data, pagination: { total: data.length, page: query.page || 1, limit: query.limit || 20, total_pages: Math.max(1, Math.ceil(data.length / (query.limit || 20))) } }; }
    const qs = new URLSearchParams({ page: String(query.page || 1), limit: String(query.limit || 20) });
    if (query.decision && query.decision !== 'ALL') qs.set('decision', String(query.decision).toLowerCase());
    if (query.status && query.status !== 'all') qs.set('status', query.status);
    if (query.search?.trim()) qs.set('search', query.search.trim());
    if ((query as any).sort) qs.set('sort', String((query as any).sort));
    if (query.createdFrom) qs.set('created_from', query.createdFrom);
    if (query.createdTo) qs.set('created_to', query.createdTo);
    if (query.source) qs.set('source', query.source);
    if (activeStoreId) qs.set('store_id', activeStoreId);
    const response = await ordiumFetch<{ data: any[]; pagination: any }>(`/orders?${qs.toString()}`);
    return { data: response.data.map(mapOrder), pagination: response.pagination };
  }

  async getOrder(id: string): Promise<Order> {
    if (DEMO_MODE) { const order = MockDatabase.getOrderById(id); if (!order) throw OrdiumApiError.fromStatus(404); return order; }
    return mapOrder(await ordiumFetch<any>(`/orders/${encodeURIComponent(id)}${activeStoreId ? `?store_id=${encodeURIComponent(activeStoreId)}` : ''}`));
  }

  async createOrder(payload: CreateOrderRequest, options: { simulation?: boolean; storeId?: string | null } = {}): Promise<Order> {
    if (!options.simulation && activeEnvironmentForRequest === 'test') throw OrdiumApiError.fromStatus(403, 'The live dashboard cannot submit orders from TEST mode.');
    if (DEMO_MODE) return MockDatabase.evaluateAndCreateOrder({ ...payload, environment: normalizeEnvironment(payload.environment) });
    const [first_name, ...lastParts] = payload.customer.name.trim().split(/\s+/);
    const last_name = lastParts.join(' ') || first_name || 'Customer';
    const address = payload.shipping_address;
    if (!address) throw OrdiumApiError.fromStatus(422, 'Shipping address is required.', 'shipping_address');
    const body = {
      external_order_id: payload.order_number,
      first_name: first_name || 'Customer', last_name,
      phone: payload.customer.phone, wilaya: address.state || 'Algiers', commune: address.city || 'Algiers', address: address.street1,
      total_amount: payload.amount, currency: String(payload.currency || 'DZD').trim().toUpperCase(),
      items: (payload.items || []).map(item => ({ product_name: item.name, sku: item.sku || null, product_category: item.category || null, quantity: item.quantity, unit_price: item.price })),
    };
    const storeQuery = options.storeId ? `?store_id=${encodeURIComponent(options.storeId)}` : '';
    const raw = await ordiumFetch<any>(`/orders${storeQuery}`, { method: 'POST', headers: { 'Idempotency-Key': options.simulation ? `sim_${crypto.randomUUID()}` : payload.order_number, 'X-Device-Fingerprint': payload.customer.device_id, ...(options.simulation ? { 'X-Ordium-Environment': 'test', 'X-Simulation-IP': payload.customer.ip_address } : {}), ...(options.storeId ? { 'X-Ordium-Store-ID': options.storeId } : {}) }, body: JSON.stringify(body) });
    return mapOrder({ ...raw, first_name: body.first_name, last_name: body.last_name, phone: body.phone, ip_address: payload.customer.ip_address, currency: body.currency, total_amount: body.total_amount, created_at: new Date().toISOString() });
  }

  async getOrderConfirmationMetrics(): Promise<OrderConfirmationMetrics> {
    if (DEMO_MODE) {
      const orders = MockDatabase.getOrders(normalizeEnvironment(this.activeEnvironment));
      const confirmed = orders.filter(order => order.status === 'confirmed').length;
      const attempted = confirmed;
      return { attempted_orders: attempted, confirmed_orders: confirmed, cancelled_orders: orders.filter(order => order.status === 'cancelled').length, in_progress_orders: 0, unstarted_pending_orders: orders.filter(order => order.status === 'pending').length, total_attempts: attempted, confirmation_rate: attempted ? 100 : 0, average_attempts_per_order: attempted ? 1 : 0, rate_denominator: 'unique_orders_with_confirmation_activity' };
    }
    return ordiumFetch<OrderConfirmationMetrics>(`/order-confirmations/metrics${activeStoreId ? `?store_id=${encodeURIComponent(activeStoreId)}` : ''}`);
  }

  async getConfirmationAttempts(orderId: string): Promise<OrderConfirmationHistory> {
    if (DEMO_MODE) return { status: 'pending', data: [] };
    return ordiumFetch<OrderConfirmationHistory>(`/orders/${encodeURIComponent(orderId)}/confirmation-attempts${activeStoreId ? `?store_id=${encodeURIComponent(activeStoreId)}` : ''}`);
  }

  async getConfirmationSettings(): Promise<ConfirmationSettings> {
    if (DEMO_MODE) return { whatsapp_enabled: false, decisions: ['allow', 'review'], auto_update_status: true, provider_configured: false };
    return ordiumFetch<ConfirmationSettings>('/confirmation-settings');
  }

  /** The WhatsApp fields are required; the call-rule fields (D6–D9) are optional and left unchanged when omitted. */
  async updateConfirmationSettings(payload: Pick<ConfirmationSettings, 'whatsapp_enabled' | 'decisions' | 'auto_update_status'> & Partial<Pick<ConfirmationSettings, 'max_attempts' | 'retry_interval_minutes' | 'call_hours_start' | 'call_hours_end' | 'on_max_attempts'>>): Promise<ConfirmationSettings> {
    if (DEMO_MODE) return { ...payload, provider_configured: false };
    return ordiumFetch<ConfirmationSettings>('/confirmation-settings', { method: 'PUT', body: JSON.stringify(payload) });
  }

  async getConfirmationQueue(scope: ConfirmationQueueScope = 'all', limit = 50): Promise<ConfirmationQueuePage> {
    if (DEMO_MODE) return { data: [], counts: { due: 0, scheduled: 0, unreachable: 0, mine: 0 } };
    const qs = new URLSearchParams({ scope, limit: String(limit) });
    if (activeStoreId) qs.set('store_id', activeStoreId);
    return ordiumFetch<ConfirmationQueuePage>(`/confirmation/queue?${qs.toString()}`, { headers: WORKSPACE_HEADERS });
  }

  /**
   * Claim the next due order for the signed-in member; null when nothing is due (204).
   * `exclude` skips orders for this pick only (the one just finished, max 20).
   */
  async claimNext(exclude: string[] = []): Promise<ConfirmationClaim | null> {
    if (DEMO_MODE) return null;
    const body = exclude.length ? JSON.stringify({ exclude: exclude.slice(0, 20) }) : undefined;
    const result = await ordiumFetch<ConfirmationClaim | undefined>(`/confirmation/queue/next${activeStoreId ? `?store_id=${encodeURIComponent(activeStoreId)}` : ''}`, { method: 'POST', headers: WORKSPACE_HEADERS, body });
    return result ?? null;
  }

  /** Claim one order (10 minutes, D12). 409 `claimed_by_other` / `already_resolved` otherwise. */
  async claimOrder(orderId: string): Promise<ConfirmationClaim> {
    return ordiumFetch<ConfirmationClaim>(`/orders/${encodeURIComponent(orderId)}/claim${activeStoreId ? `?store_id=${encodeURIComponent(activeStoreId)}` : ''}`, { method: 'POST', headers: WORKSPACE_HEADERS });
  }

  /** The environment and store requests go to right now (a claim belongs to them). */
  requestScope(): RequestScope {
    return { environment: activeEnvironmentForRequest, storeId: activeStoreId };
  }

  /**
   * Release this member's claim. `scope` pins the environment/store the claim was taken in
   * (the dashboard may already have switched); `keepalive` lets it outlive the page (pagehide).
   */
  async releaseOrder(orderId: string, options: { keepalive?: boolean; scope?: RequestScope } = {}): Promise<void> {
    if (DEMO_MODE) return;
    const { storeId, headers } = scoped(options.scope, WORKSPACE_HEADERS);
    await ordiumFetch<void>(`/orders/${encodeURIComponent(orderId)}/claim${storeId ? `?store_id=${encodeURIComponent(storeId)}` : ''}`, { method: 'DELETE', headers, keepalive: options.keepalive });
  }

  /**
   * Edit an order (D14). Always opts in to the workspace rules: structured 409s
   * (`not_editable` with `reason`, `claimed_by_other`) and 422s naming the `field`.
   */
  async editOrder(orderId: string, patch: OrderEditPatch, options: { scope?: RequestScope } = {}): Promise<OrderEditResult> {
    const { storeId, headers } = scoped(options.scope, WORKSPACE_HEADERS);
    const raw = await ordiumFetch<any>(`/orders/${encodeURIComponent(orderId)}${storeId ? `?store_id=${encodeURIComponent(storeId)}` : ''}`, { method: 'PATCH', headers, body: JSON.stringify(patch) });
    if (typeof window !== 'undefined') window.dispatchEvent(new Event('ordium:confirmation-updated'));
    return { order: mapOrder(raw), flags: Array.isArray(raw?.flags) ? raw.flags : [] };
  }

  /** Official wilayas with their communes (loaded once per page). */
  async getGeoWilayas(): Promise<GeoWilaya[]> {
    if (!geoWilayas) {
      geoWilayas = ordiumFetch<{ data: GeoWilaya[] }>('/geo/wilayas?include_communes=true').then(result => result.data || []);
      geoWilayas.catch(() => { geoWilayas = null; });
    }
    return geoWilayas;
  }

  /** Assign an order to a team member id (or 'owner'); null clears it. */
  async assignOrder(orderId: string, assignedTo: string | null): Promise<{ order_id: string; assigned_to: string | null }> {
    return ordiumFetch(`/orders/${encodeURIComponent(orderId)}/assignee${activeStoreId ? `?store_id=${encodeURIComponent(activeStoreId)}` : ''}`, { method: 'PUT', headers: WORKSPACE_HEADERS, body: JSON.stringify({ assigned_to: assignedTo }) });
  }

  /**
   * Record a contact outcome. `workspace` (the call screen) opts in to the queue rules:
   * structured 409s (`claimed_by_other`, `already_resolved`) and a required cancel reason.
   * `callback_at` must carry its timezone offset; `keepalive` lets the save outlive the page.
   */
  async recordConfirmationAttempt(
    orderId: string,
    payload: {
      channel: 'whatsapp' | 'manual_call';
      outcome: OrderConfirmationAttempt['outcome'];
      notes?: string;
      reason_code?: string;
      callback_at?: string;
      handle_seconds?: number;
    },
    options: { workspace?: boolean; keepalive?: boolean; scope?: RequestScope } = {},
  ): Promise<OrderConfirmationAttempt> {
    const { storeId, headers } = scoped(options.scope, options.workspace ? WORKSPACE_HEADERS : {});
    const result = DEMO_MODE
      ? { id: `demo-${Date.now()}`, order_id: orderId, channel: payload.channel, outcome: payload.outcome, notes: payload.notes || null, created_at: new Date().toISOString() } as OrderConfirmationAttempt
      : await ordiumFetch<OrderConfirmationAttempt>(`/orders/${encodeURIComponent(orderId)}/confirmation-attempts${storeId ? `?store_id=${encodeURIComponent(storeId)}` : ''}`, { method: 'POST', body: JSON.stringify(payload), headers, keepalive: options.keepalive });
    if (typeof window !== 'undefined') window.dispatchEvent(new Event('ordium:confirmation-updated'));
    return result;
  }

  async updateOrderOutcome(orderId: string, outcome: OrderOutcome, reason?: string): Promise<Order> {
    if (DEMO_MODE) { const updated = MockDatabase.updateOrderOutcome(orderId, outcome); if (!updated) throw OrdiumApiError.fromStatus(404); return updated; }
    const statusMap: Record<string, string> = { legitimate: 'delivered', chargeback: 'cancelled', false_positive: 'returned', delivered: 'delivered', cancelled: 'cancelled', returned: 'returned', cancelled_fraud: 'cancelled', return_abusive: 'returned' };
    const outcomeStatus = statusMap[outcome] || 'returned';
    const basePath = `/orders/${encodeURIComponent(orderId)}/outcome${activeStoreId ? `?store_id=${encodeURIComponent(activeStoreId)}` : ''}`;
    try {
      await ordiumFetch(basePath, { method: 'POST', body: JSON.stringify({ outcome_status: outcomeStatus, source: 'dashboard', ...(reason ? { reason } : {}) }) });
    } catch (error) {
      if (!(error instanceof OrdiumApiError) || error.statusCode !== 409) throw error;
      await ordiumFetch(basePath, { method: 'PUT', body: JSON.stringify({ outcome_status: outcomeStatus, source: 'dashboard', reason: reason ?? null }) });
    }
    return this.getOrder(orderId);
  }

  async evaluateRisk(orderId: string): Promise<RiskAssessment> { return (await this.getOrder(orderId)).risk!; }

  async getMetrics(): Promise<MetricsSummary> {
    if (DEMO_MODE) return MockDatabase.getMetrics(normalizeEnvironment(this.activeEnvironment));
    return ordiumFetch<MetricsSummary>(activeStoreId ? `/metrics/summary?store_id=${encodeURIComponent(activeStoreId)}` : '/metrics/summary');
  }

  async getIdentityGraph(): Promise<IdentityGraphData> {
    if (DEMO_MODE) return MockDatabase.getIdentityGraph(normalizeEnvironment(this.activeEnvironment));
    return ordiumFetch<IdentityGraphData>(`/identity-graph?limit=500${activeStoreId ? `&store_id=${encodeURIComponent(activeStoreId)}` : ''}`);
  }

  async getNotifications(limit = 25, filters: NotificationFilters = {}): Promise<NotificationPage> {
    if (DEMO_MODE) return { data: [], unread_count: 0, pagination: { total: 0, limit, has_more: false, next_cursor: null } };
    const params = new URLSearchParams({ limit: String(Math.min(Math.max(limit, 1), 100)) });
    if (filters.category) params.set('category', filters.category);
    if (filters.severity) params.set('severity', filters.severity);
    if (filters.unreadOnly) params.set('unread_only', 'true');
    if (filters.cursor) params.set('cursor', filters.cursor);
    if (activeStoreId) params.set('store_id', activeStoreId);
    return ordiumFetch<NotificationPage>(`/notifications?${params.toString()}`);
  }

  async getNotificationSummary(): Promise<NotificationSummary> {
    if (DEMO_MODE) return { unread_count: 0, actionable_unread: 0, by_category: {}, latest: null };
    return ordiumFetch<NotificationSummary>(`/notifications/summary${activeStoreId ? `?store_id=${encodeURIComponent(activeStoreId)}` : ''}`);
  }

  async markNotificationRead(id: string): Promise<DashboardNotification> {
    return ordiumFetch<DashboardNotification>(`/notifications/${encodeURIComponent(id)}/read${activeStoreId ? `?store_id=${encodeURIComponent(activeStoreId)}` : ''}`, { method: 'POST' });
  }

  async markAllNotificationsRead(category?: NotificationCategory): Promise<{ updated: number }> {
    const params = new URLSearchParams();
    if (category) params.set('category', category);
    if (activeStoreId) params.set('store_id', activeStoreId);
    const query = params.toString();
    return ordiumFetch<{ updated: number }>(`/notifications/read-all${query ? `?${query}` : ''}`, { method: 'POST' });
  }

  async getUsage(): Promise<UsageQuota> {
    if (DEMO_MODE) { const raw = MockDatabase.getUsage(normalizeEnvironment(this.activeEnvironment)); const now = new Date(); const periodEnd = new Date(now.getFullYear(), now.getMonth() + 1, 1); const limit = raw.orders_quota; const used = raw.orders_used; return { plan_code: 'demo', plan_name: 'ORDIUM Demo', period_start: new Date(now.getFullYear(), now.getMonth(), 1).toISOString(), period_end: periodEnd.toISOString(), evaluations_used: used, evaluations_limit: limit, evaluations_remaining: Math.max(0, limit - used), percent_used: limit ? Math.min(100, Number(((used / limit) * 100).toFixed(1))) : 100, rate_limit_per_min: Math.round(raw.rate_limit_rps * 60), billing_cycle_resets_in_days: Math.max(0, Math.ceil((periodEnd.getTime() - now.getTime()) / 86400000)), source: 'live' }; }
    return ordiumFetch<UsageQuota>('/usage');
  }

  // Billing is account-wide: the control plane always sends these with the LIVE credential.
  async getBillingCatalog(): Promise<BillingCatalog> {
    return ordiumFetch<BillingCatalog>('/billing/catalog');
  }

  async listBillingPayments(): Promise<BillingPayment[]> {
    const page = await ordiumFetch<{ items: BillingPayment[] }>('/billing/payments');
    return page.items;
  }

  async getBillingPayment(paymentId: string): Promise<BillingPayment> {
    return ordiumFetch<BillingPayment>(`/billing/payments/${encodeURIComponent(paymentId)}`);
  }

  async createBillingCheckout(request: BillingCheckoutRequest): Promise<{ payment_id: string; checkout_url: string }> {
    return ordiumFetch('/billing/checkout', { method: 'POST', body: JSON.stringify(request) });
  }

  async getRiskProfile(): Promise<any> {
    if (DEMO_MODE) return {};
    return ordiumFetch<any>('/risk-profile');
  }

  async updateRiskProfile(payload: Record<string, number>): Promise<any> {
    if (DEMO_MODE) return payload;
    return ordiumFetch<any>('/risk-profile', { method: 'PATCH', body: JSON.stringify(payload) });
  }

  async getApiKeys(): Promise<ApiKey[]> {
    if (DEMO_MODE) return MockDatabase.getApiKeys(normalizeEnvironment(this.activeEnvironment));
    const raw = await ordiumFetch<any[]>(activeStoreId ? `/api-keys?store_id=${encodeURIComponent(activeStoreId)}` : '/api-keys');
    return raw.map(key => ({ id: key.id, name: key.name, key_prefix: `ordium_${key.environment}_`, environment: key.environment, scopes: key.scopes || [], created_at: key.created_at, last_used_at: key.last_used_at, status: key.is_active ? 'active' : 'revoked', store_id: key.store_id || null }));
  }

  async createApiKey(name: string, env: Environment, scopes: string[] = ['orders:read', 'orders:write', 'outcomes:write']): Promise<ApiKey & { secret?: string }> {
    if (DEMO_MODE) { const res = MockDatabase.createApiKey(name, normalizeEnvironment(env), scopes); return { ...res.apiKey, secret: res.rawSecret }; }
    if (env !== 'live') throw OrdiumApiError.fromStatus(403, 'Customer API keys can only be created for live traffic.');
    const raw = await ordiumFetch<any>('/api-keys', { method: 'POST', body: JSON.stringify({ name, environment: 'live', scopes, store_id: activeStoreId }) });
    return { id: raw.id, name: raw.name, key_prefix: `ordium_${raw.environment}_`, environment: raw.environment, scopes: raw.scopes, created_at: new Date().toISOString(), last_used_at: null, status: 'active', secret: raw.api_key, store_id: raw.store_id || activeStoreId };
  }

  async revokeApiKey(id: string): Promise<boolean> {
    if (DEMO_MODE) return MockDatabase.revokeApiKey(id);
    await ordiumFetch(`/api-keys/${encodeURIComponent(id)}/revoke${activeStoreId ? `?store_id=${encodeURIComponent(activeStoreId)}` : ''}`, { method: 'POST' }); return true;
  }

  async rotateApiKey(id: string): Promise<ApiKey & { secret?: string }> {
    if (DEMO_MODE) { const res = MockDatabase.rotateApiKey(id); if (!res) throw OrdiumApiError.fromStatus(404); return { ...res.apiKey, secret: res.rawSecret }; }
    const raw = await ordiumFetch<any>(`/api-keys/${encodeURIComponent(id)}/rotate${activeStoreId ? `?store_id=${encodeURIComponent(activeStoreId)}` : ''}`, { method: 'POST' });
    return { id: raw.id, name: raw.name, key_prefix: `ordium_${raw.environment}_`, environment: raw.environment, scopes: raw.scopes, created_at: new Date().toISOString(), last_used_at: null, status: 'active', secret: raw.api_key, store_id: raw.store_id || activeStoreId };
  }

  async getWebhooks(): Promise<WebhookEndpoint[]> {
    if (DEMO_MODE) return MockDatabase.getWebhooks(normalizeEnvironment(this.activeEnvironment));
    const raw = await ordiumFetch<any[]>(activeStoreId ? `/webhooks?store_id=${encodeURIComponent(activeStoreId)}` : '/webhooks');
    return raw.map(item => ({ id: item.id, url: item.url, description: 'ORDIUM webhook endpoint', environment: item.environment, events: item.events || [], status: item.is_active ? 'active' : 'disabled', created_at: item.created_at, store_id: item.store_id || null, failure_rate: Number(item.failure_rate || 0) }));
  }

  async createWebhook(payload: { url: string; events: string[]; description?: string }): Promise<WebhookEndpoint & { secret?: string }> {
    if (DEMO_MODE) { const res = MockDatabase.createWebhook(payload.url, payload.description || '', normalizeEnvironment(this.activeEnvironment), payload.events); return { ...res.webhook, secret: res.rawSecret }; }
    const raw = await ordiumFetch<any>('/webhooks', { method: 'POST', body: JSON.stringify({ url: payload.url, events: payload.events, store_id: activeStoreId }) });
    return { id: raw.id, url: raw.url, description: payload.description || 'ORDIUM webhook endpoint', environment: raw.environment, events: raw.events, status: 'active', created_at: new Date().toISOString(), store_id: raw.store_id || activeStoreId, secret: raw.signing_secret, failure_rate: 0 };
  }

  async testWebhook(id: string): Promise<WebhookDeliveryLog> {
    if (DEMO_MODE) return { id: `test-${Date.now()}`, webhook_id: id, event: 'webhook.test', status_code: 200, timestamp: new Date().toISOString(), duration_ms: 0, request_id: `req_${Date.now()}`, success: true, payload_summary: 'Demo webhook test' };
    const raw = await ordiumFetch<any>(`/webhooks/${encodeURIComponent(id)}/test${activeStoreId ? `?store_id=${encodeURIComponent(activeStoreId)}` : ''}`, { method: 'POST' });
    return { id: raw.delivery_id, webhook_id: id, event: 'webhook.test', status_code: raw.status_code || 0, timestamp: new Date().toISOString(), duration_ms: raw.duration_ms || 0, request_id: '', success: Boolean(raw.success), payload_summary: raw.error || 'Test webhook delivery' };
  }
  async deleteWebhook(id: string): Promise<boolean> {
    if (DEMO_MODE) return MockDatabase.deleteWebhook(id);
    await ordiumFetch(`/webhooks/${encodeURIComponent(id)}/disable${activeStoreId ? `?store_id=${encodeURIComponent(activeStoreId)}` : ''}`, { method: 'POST' }); return true;
  }
}

export const ordiumClient = new OrdiumClientService();
