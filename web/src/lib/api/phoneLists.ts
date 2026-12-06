/** Merchant phone block/trust lists (GET/POST/DELETE /phone-lists) and the orders CSV export. */
import { ordiumFetch, ordiumFetchResponse } from './client';

export type PhoneListType = 'block' | 'trust';

export interface PhoneListEntry {
  id: string;
  phone: string;
  list_type: PhoneListType;
  note: string | null;
  created_at: string;
  updated_at: string;
}

export async function listPhoneEntries(query: { listType?: PhoneListType; search?: string; limit?: number } = {}): Promise<{ data: PhoneListEntry[]; total: number }> {
  const qs = new URLSearchParams();
  if (query.listType) qs.set('list_type', query.listType);
  if (query.search?.trim()) qs.set('search', query.search.trim());
  qs.set('limit', String(query.limit ?? 200));
  return ordiumFetch(`/phone-lists?${qs.toString()}`);
}

export async function lookupPhoneEntry(phone: string): Promise<PhoneListEntry | null> {
  return ordiumFetch(`/phone-lists/lookup?phone=${encodeURIComponent(phone)}`);
}

export async function savePhoneEntry(phone: string, listType: PhoneListType, note?: string): Promise<PhoneListEntry> {
  return ordiumFetch('/phone-lists', { method: 'POST', body: JSON.stringify({ phone, list_type: listType, note: note?.trim() || null }) });
}

export async function deletePhoneEntry(id: string): Promise<void> {
  await ordiumFetch(`/phone-lists/${encodeURIComponent(id)}`, { method: 'DELETE' });
}

export interface OrdersExportQuery {
  decision?: string;
  status?: string;
  search?: string;
  createdFrom?: string;
  createdTo?: string;
  source?: string;
  storeId?: string | null;
}

/** Downloads the filtered orders as CSV. Returns the row count and whether the
    server capped the file (it exports at most 5000 orders). */
export async function downloadOrdersCsv(query: OrdersExportQuery): Promise<{ rows: number; truncated: boolean }> {
  const qs = new URLSearchParams();
  if (query.decision && query.decision !== 'all' && query.decision !== 'ALL') qs.set('decision', query.decision.toLowerCase());
  if (query.status && query.status !== 'all') qs.set('status', query.status);
  if (query.search?.trim()) qs.set('search', query.search.trim());
  if (query.createdFrom) qs.set('created_from', query.createdFrom);
  if (query.createdTo) qs.set('created_to', query.createdTo);
  if (query.source) qs.set('source', query.source);
  if (query.storeId) qs.set('store_id', query.storeId);
  const response = await ordiumFetchResponse(`/orders/export?${qs.toString()}`);
  const blob = await response.blob();
  const stamp = new Date().toISOString().slice(0, 16).replace(/[-:T]/g, '');
  const url = URL.createObjectURL(blob);
  try {
    const link = document.createElement('a');
    link.href = url;
    link.download = `ordium-orders-${stamp}.csv`;
    document.body.appendChild(link);
    link.click();
    link.remove();
  } finally {
    window.setTimeout(() => URL.revokeObjectURL(url), 1000);
  }
  return {
    rows: Number(response.headers.get('X-Ordium-Export-Rows') || 0),
    truncated: response.headers.get('X-Ordium-Export-Truncated') === 'true',
  };
}
