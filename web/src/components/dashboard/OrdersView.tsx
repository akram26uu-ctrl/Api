/** ORDIUM Orders & Risk Ingestion View */
import React, { useCallback, useEffect, useRef, useState } from 'react';
import { Order, OrderStatus, RiskDecision } from '../../lib/api/types';
import { ordiumClient, OrdiumApiError } from '../../lib/api/client';
import { RiskBadge } from '../common/RiskBadge';
import { Button } from '../common/Button';
import { EmptyState, LoadingState } from '../common/EmptyState';
import { OrderDetailDrawer } from './OrderDetailDrawer';
import { OrderConfirmationMetrics } from './OrderConfirmationMetrics';
import { useLanguage } from '../../i18n/LanguageContext';
import { usePermissions } from '../../lib/permissions';
import { Search, RefreshCw, Eye, ChevronLeft, ChevronRight, X, Download, BellRing, PhoneCall, MessageCircle } from 'lucide-react';
import { ConfirmationChip } from './ConfirmationChip';
import { callUrl, whatsappUrl } from '../../lib/contact';
import { CONFIRMATION_TEMPLATES, renderTemplate, getDefaultTemplateId } from '../../lib/confirmationTemplates';
import { OrderConfirmationAttempt } from '../../lib/api/types';
import { OrdersDrilldown, takeOrdersDrilldown } from '../../lib/api/analytics';
import { downloadOrdersCsv } from '../../lib/api/phoneLists';

/** How often the queue checks for orders that arrived since it was loaded. */
const NEW_ORDERS_POLL_MS = 30_000;

interface OrdersViewProps { onOpenSimulator: () => void; storeName?: string; onOpenConfirmation?: () => void; }

export const OrdersView: React.FC<OrdersViewProps> = ({ onOpenSimulator, storeName, onOpenConfirmation }) => {
  const { t } = useLanguage();
  const access = usePermissions();
  const [orders, setOrders] = useState<Order[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [searchQuery, setSearchQuery] = useState('');
  // Opened from an analytics metric: start on the full list with that metric's filters.
  const [drilldown, setDrilldown] = useState<OrdersDrilldown | null>(() => takeOrdersDrilldown());
  const [statusFilter, setStatusFilter] = useState(drilldown?.status || 'all');
  const [decisionFilter, setDecisionFilter] = useState(drilldown?.decision ? drilldown.decision.toUpperCase() : 'all');
  const [page, setPage] = useState(1);
  const [totalPages, setTotalPages] = useState(1);
  const [total, setTotal] = useState(0);
  const [selectedOrder, setSelectedOrder] = useState<Order | null>(null);
  // Default view is every order, newest first; "needs action" is the agent's work queue.
  const [queue, setQueue] = useState<'needs_action' | 'all'>('all');

  // The filters every request of this view shares: list, new-order check and CSV export.
  const currentFilters = () => ({
    search: searchQuery.trim() || undefined,
    status: queue === 'needs_action' ? 'pending' as OrderStatus : statusFilter !== 'all' ? statusFilter as OrderStatus : undefined,
    decision: decisionFilter !== 'all' ? decisionFilter as RiskDecision : 'ALL' as RiskDecision,
    createdFrom: drilldown?.createdFrom, createdTo: drilldown?.createdTo, source: drilldown?.source,
  });

  // Newest matching order when the list was loaded; anything created after it is "new".
  const newestSeen = useRef<string | null>(null);
  const [newCount, setNewCount] = useState(0);
  const [exporting, setExporting] = useState(false);
  const [exportNote, setExportNote] = useState<{ tone: 'ok' | 'warn' | 'error'; text: string } | null>(null);

  // Only the latest request may update the list: a slow response for an older
  // filter or page must not overwrite the newer one.
  const requestSeq = useRef(0);
  const fetchOrders = async () => {
    const seq = ++requestSeq.current;
    setLoading(true); setError(null); setNewCount(0);
    try {
      const filters = currentFilters();
      const [response, newest] = await Promise.all([
        ordiumClient.listOrders({ ...filters, page, limit: 20, sort: queue === 'needs_action' ? 'risk' : 'newest' }),
        ordiumClient.listOrders({ ...filters, page: 1, limit: 1, sort: 'newest' }).catch(() => null),
      ]);
      if (seq !== requestSeq.current) return;
      newestSeen.current = newest?.data[0]?.created_at ?? (newest ? new Date(0).toISOString() : null);
      setOrders(response.data); setTotalPages(response.pagination.total_pages); setTotal(response.pagination.total);
    } catch (err) {
      if (seq !== requestSeq.current) return;
      const e = err as OrdiumApiError;
      setOrders([]); setError(e.message || t('common.error', 'Unable to load orders.'));
    } finally { if (seq === requestSeq.current) setLoading(false); }
  };

  useEffect(() => { const timer = window.setTimeout(() => { void fetchOrders(); }, 300); return () => window.clearTimeout(timer); }, [page, statusFilter, decisionFilter, searchQuery, queue, drilldown]);

  // Check for new orders without reloading the list under the agent's hands:
  // a bar offers to show them. Paused while the tab is hidden.
  const checkForNewOrders = useCallback(async () => {
    const seen = newestSeen.current;
    if (!seen || document.visibilityState !== 'visible') return;
    const filters = currentFilters();
    // A drill-down window that already ended can never receive new orders.
    if (filters.createdTo && new Date(filters.createdTo).getTime() < Date.now()) return;
    const after = new Date(new Date(seen).getTime() + 1).toISOString();
    try {
      const result = await ordiumClient.listOrders({ ...filters, page: 1, limit: 1, sort: 'newest', createdFrom: after });
      setNewCount(result.pagination.total);
    } catch { /* a failed background check is retried on the next tick */ }
  }, [statusFilter, decisionFilter, searchQuery, queue, drilldown]);

  useEffect(() => {
    const timer = window.setInterval(() => { void checkForNewOrders(); }, NEW_ORDERS_POLL_MS);
    const onVisible = () => { if (document.visibilityState === 'visible') void checkForNewOrders(); };
    document.addEventListener('visibilitychange', onVisible);
    return () => { window.clearInterval(timer); document.removeEventListener('visibilitychange', onVisible); };
  }, [checkForNewOrders]);

  const showNewOrders = () => { if (page !== 1) setPage(1); else void fetchOrders(); };

  const exportCsv = async () => {
    setExporting(true); setExportNote(null);
    try {
      const { rows, truncated } = await downloadOrdersCsv(currentFilters());
      setExportNote(truncated
        ? { tone: 'warn', text: t('dashboard.orders.export_truncated', 'صُدّرت أحدث {count} طلبية فقط. ضيّق الفلاتر لتصدير الباقي.').replace('{count}', rows.toLocaleString()) }
        : { tone: 'ok', text: t('dashboard.orders.export_done', 'صُدّرت {count} طلبية.').replace('{count}', rows.toLocaleString()) });
    } catch (err) {
      setExportNote({ tone: 'error', text: (err as Error)?.message || t('dashboard.orders.export_error', 'تعذر تصدير الطلبات.') });
    } finally { setExporting(false); }
  };

  const selectedIndex = selectedOrder ? orders.findIndex(o => o.id === selectedOrder.id) : -1;
  const updateFilter = (setter: React.Dispatch<React.SetStateAction<string>>, value: string) => { setter(value); setPage(1); };
  const handleOutcomeUpdated = (orderId: string, outcome: any) => setOrders(prev => prev.map(o => o.id === orderId ? { ...o, outcome } : o));
  // A recorded contact updates its row in place (no reload, no reshuffle): the agent sees
  // their progress, and confirmed/cancelled rows dim instead of vanishing so J/K stays stable.
  const handleConfirmationRecorded = (orderId: string, outcome: OrderConfirmationAttempt['outcome']) => setOrders(prev => prev.map(o => o.id !== orderId ? o : {
    ...o,
    confirmation_attempts: o.confirmation_attempts === undefined ? undefined : o.confirmation_attempts + 1,
    last_confirmation_outcome: outcome,
    status: outcome === 'confirmed' ? 'confirmed' as OrderStatus : outcome === 'cancelled' ? 'cancelled' as OrderStatus : o.status,
  }));
  // Older API versions send no confirmation summary: drop the column rather than fill it with dashes.
  const hasConfirmationSummary = orders.some(order => order.confirmation_attempts !== undefined);
  const isHandled = (order: Order) => order.status === 'confirmed' || order.status === 'cancelled' || order.last_confirmation_outcome === 'confirmed' || order.last_confirmation_outcome === 'cancelled';
  // Contacting straight from the list: log the attempt like the drawer does, then let the link open.
  const logContact = (order: Order, channel: 'whatsapp' | 'manual_call') => {
    ordiumClient.recordConfirmationAttempt(order.id, { channel, outcome: 'contact_started' })
      .then(() => handleConfirmationRecorded(order.id, 'contact_started'))
      .catch(() => { /* the call itself still goes through; the drawer shows the history */ });
  };
  const whatsappMessage = (order: Order) => {
    const template = CONFIRMATION_TEMPLATES.find(item => item.id === getDefaultTemplateId()) || CONFIRMATION_TEMPLATES[0];
    return renderTemplate(template, { customer_name: order.customer.name || '—', order_number: order.order_number, amount: `${order.amount.toFixed(2)} ${order.currency}`, store_name: storeName || t('dashboard.confirmation.default_store_name', 'متجرك') });
  };

  return (
    <div className="dashboard-content space-y-6 sm:space-y-8">
      <OrderConfirmationMetrics compact onOpenDetails={onOpenConfirmation} />
      {drilldown && (
        <div className="settings-note flex flex-wrap items-center justify-between gap-2" role="status">
          <span>{t('analytics.drilldown.active', 'معروض من التحليلات:')} <strong className="text-white">{drilldown.label}</strong></span>
          <button type="button" onClick={() => { setDrilldown(null); setStatusFilter('all'); setDecisionFilter('all'); setPage(1); }} className="min-h-11 inline-flex items-center gap-1 text-[var(--ordium-signal)] hover:underline"><X className="w-3.5 h-3.5" />{t('analytics.drilldown.clear', 'إزالة الفلتر')}</button>
        </div>
      )}
      <div role="tablist" aria-label={t('dashboard.orders.queue_label', 'عرض الطلبات')} className="inline-flex rounded-xl border border-white/10 bg-[var(--ordium-surface)] p-1">
        {(['all', 'needs_action'] as const).map(key => (
          <button key={key} type="button" role="tab" aria-selected={queue === key} onClick={() => { setQueue(key); setPage(1); }} className={`min-h-11 px-4 rounded-lg text-sm font-semibold ${queue === key ? 'bg-[var(--ordium-surface-raised)] text-white' : 'text-[var(--ordium-muted)] hover:text-white'}`}>
            {key === 'needs_action' ? t('dashboard.orders.queue_needs_action', 'تحتاج إجراء') : t('dashboard.orders.queue_all', 'كل الطلبات')}
          </button>
        ))}
      </div>
      <div className="flex flex-col md:flex-row items-start md:items-center justify-between gap-4">
        <div className="relative flex-1 max-w-md w-full">
          <Search className="w-4 h-4 text-[var(--ordium-muted)] absolute start-3.5 top-1/2 -translate-y-1/2" />
          <input aria-label={t('dashboard.orders.search_placeholder','البحث في الطلبات')} value={searchQuery} onChange={e => { setSearchQuery(e.target.value); setPage(1); }} placeholder={t('dashboard.orders.search_placeholder','ابحث برقم الطلب أو اسم العميل أو الهاتف…')} className="w-full bg-[var(--ordium-surface-raised)] border border-white/[0.12] rounded-xl ps-10 pe-4 py-3 text-sm text-white placeholder-[var(--ordium-muted)] focus:outline-none focus:border-[var(--ordium-signal)] focus:ring-2 focus:ring-[var(--ordium-signal)]/15 font-mono" />
        </div>
        <div className="flex flex-wrap items-center gap-3 w-full md:w-auto">
          <select aria-label={t('dashboard.orders.decision_filter', 'القرار')} value={decisionFilter} onChange={e => updateFilter(setDecisionFilter, e.target.value)} className="min-h-11 bg-[var(--ordium-surface)] border border-white/10 rounded-xl px-3 py-2 text-sm text-white">
            <option value="all">{t('dashboard.orders.all_decisions','كل القرارات')}</option><option value="ALLOW">{t('dashboard.decision.allow','مقبولة')}</option><option value="REVIEW">{t('dashboard.decision.review','مراجعة')}</option><option value="REJECT">{t('dashboard.decision.reject','مرفوضة')}</option>
          </select>
          {queue === 'all' && <select aria-label={t('dashboard.orders.status_filter', 'حالة الطلبية')} value={statusFilter} onChange={e => updateFilter(setStatusFilter, e.target.value)} className="min-h-11 bg-[var(--ordium-surface)] border border-white/10 rounded-xl px-3 py-2 text-sm text-white">
            <option value="all">{t('dashboard.orders.all_statuses','كل الحالات')}</option>{['pending','confirmed','shipped','delivered','cancelled','returned'].map(s => <option key={s} value={s}>{t(`dashboard.orders.status.${s}`, s)}</option>)}
          </select>}
          <Button variant="outline" size="sm" onClick={() => void fetchOrders()} leftIcon={<RefreshCw className="w-3.5 h-3.5" />}>{t('dashboard.orders.refresh','تحديث')}</Button>
          {access.has('orders.export') && <Button variant="outline" size="sm" isLoading={exporting} disabled={total === 0} onClick={() => void exportCsv()} leftIcon={<Download className="w-3.5 h-3.5" />} title={t('dashboard.orders.export_hint', 'تصدير الطلبات المطابقة للفلاتر الحالية')}>{t('dashboard.orders.export','تصدير CSV')}</Button>}
        </div>
      </div>
      {exportNote && (
        <p role={exportNote.tone === 'error' ? 'alert' : 'status'} className={`text-sm ${exportNote.tone === 'ok' ? 'text-[var(--ordium-success)]' : exportNote.tone === 'warn' ? 'text-[var(--ordium-warning)]' : 'text-red-300'}`}>{exportNote.text}</p>
      )}
      {newCount > 0 && !loading && (
        <div role="status" className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-[var(--ordium-signal)]/25 bg-[var(--ordium-signal)]/[0.06] px-4 py-2.5">
          <span className="inline-flex items-center gap-2 text-sm text-white"><BellRing className="w-4 h-4 text-[var(--ordium-signal)]" aria-hidden="true" />{newCount === 1 ? t('dashboard.orders.new_one', 'وصلت طلبية جديدة') : t('dashboard.orders.new_many', 'وصلت {count} طلبيات جديدة').replace('{count}', newCount.toLocaleString())}</span>
          <button type="button" onClick={showNewOrders} className="min-h-11 px-2 text-sm font-semibold text-[var(--ordium-signal)] hover:underline underline-offset-4">{t('dashboard.orders.new_show', 'عرضها')}</button>
        </div>
      )}

      {error ? (
        <div className="rounded-2xl border border-red-500/20 bg-red-500/5 p-8 text-center">
          <h3 className="text-sm font-semibold text-white">{t('dashboard.orders.load_error','تعذر تحميل الطلبات')}</h3><p className="text-xs text-[var(--ordium-muted)] mt-2">{error}</p>
          <Button className="mt-4" variant="outline" size="sm" onClick={() => void fetchOrders()}>{t('common.retry','إعادة المحاولة')}</Button>
        </div>
      ) : loading ? <LoadingState message={t('dashboard.orders.loading', 'جارٍ تحميل الطلبات…')} /> : orders.length === 0 ? (
        <EmptyState title={t('dashboard.orders.empty_title','لا توجد طلبات')} description={t('dashboard.orders.empty_desc','لا توجد طلبات تطابق الفلاتر الحالية لهذا المتجر.')} actionText={access.has('developers.manage') ? t('dashboard.orders.open_simulator','تجربة طلب') : undefined} onAction={access.has('developers.manage') ? onOpenSimulator : undefined} />
      ) : (
        <div className="dashboard-panel overflow-hidden">
          <div className="px-4 py-3 border-b border-white/5 text-xs font-mono text-[var(--ordium-subtle)]">{total.toLocaleString()} {t('dashboard.orders.results_label', 'طلب')} · {t('dashboard.orders.page_label', 'صفحة')} {page} / {totalPages}</div>
          {/* Phones: one tappable card per order instead of a 7-column table that needs sideways scrolling. */}
          <ul className="md:hidden divide-y divide-white/5">
            {orders.map(order => (
              <li key={order.id} className={isHandled(order) ? 'opacity-60' : undefined}>
                <button
                  type="button"
                  onClick={() => setSelectedOrder(order)}
                  aria-label={`${t('dashboard.orders.inspect', 'فحص')} ${order.order_number}`}
                  className="w-full px-4 py-3.5 text-start active:bg-white/[0.04] transition-colors"
                >
                  <div className="flex items-start justify-between gap-3">
                    <div className="min-w-0">
                      <div className="truncate text-sm font-semibold text-white"><span dir="ltr">{order.order_number}</span>{order.source && order.source !== 'api' && <span className="ms-2 inline-flex items-center rounded-full border border-white/10 bg-white/[0.04] px-2 py-0.5 align-middle text-xs font-medium text-[#C1CCDA]">{t(`dashboard.orders.sources.${order.source}`, order.source)}</span>}</div>
                      <div className="mt-0.5 truncate text-sm text-[var(--ordium-muted)]">{order.customer.name}</div>
                      {order.customer.phone && <div className="mt-0.5 text-xs text-[var(--ordium-subtle)]" dir="ltr">{order.customer.phone}</div>}
                    </div>
                    <div className="shrink-0 text-end">
                      <RiskBadge decision={order.risk?.decision} size="sm" />
                      <div className="mt-1.5 text-xs text-[var(--ordium-subtle)]">{t('dashboard.orders.col_score', 'الدرجة')}: <span className="font-semibold text-white">{order.risk?.score ?? '—'}</span></div>
                    </div>
                  </div>
                  <div className="mt-2.5 flex items-center justify-between gap-3 text-sm">
                    <span className="min-w-0 truncate text-[#C1CCDA]">
                      {order.items?.length
                        ? order.items.slice(0, 2).map(item => `${item.name} ×${item.quantity}`).join('، ') + ((order.items.length > 2) ? ` +${order.items.length - 2}` : '')
                        : t('dashboard.orders.product_unavailable', 'اسم المنتج غير متوفر')}
                    </span>
                    <span className="shrink-0 font-semibold text-white tabular-nums" dir="ltr">{order.amount.toFixed(2)} <span className="text-xs text-[var(--ordium-subtle)]">{order.currency}</span></span>
                  </div>
                  {order.confirmation_attempts !== undefined && <div className="mt-2.5"><ConfirmationChip outcome={order.last_confirmation_outcome} attempts={order.confirmation_attempts} /></div>}
                </button>
                {/* Contact without opening the order: the most common step of the agent's day. */}
                {!isHandled(order) && callUrl(order.customer.phone) && (
                  <div className="flex gap-2 px-4 pb-3.5">
                    <a href={callUrl(order.customer.phone)} onClick={() => logContact(order, 'manual_call')} className="inline-flex min-h-11 flex-1 items-center justify-center gap-2 rounded-xl border border-white/10 bg-white/[0.03] text-sm font-semibold text-white active:bg-white/[0.08]">
                      <PhoneCall className="w-4 h-4 text-[var(--ordium-signal)]" aria-hidden="true" />{t('dashboard.orders.quick_call', 'اتصال')}
                    </a>
                    <a href={whatsappUrl(order.customer.phone, whatsappMessage(order))} target="_blank" rel="noopener noreferrer" onClick={() => logContact(order, 'whatsapp')} className="inline-flex min-h-11 flex-1 items-center justify-center gap-2 rounded-xl border border-white/10 bg-white/[0.03] text-sm font-semibold text-white active:bg-white/[0.08]">
                      <MessageCircle className="w-4 h-4 text-[var(--ordium-success)]" aria-hidden="true" />{t('dashboard.orders.quick_whatsapp', 'واتساب')}
                    </a>
                  </div>
                )}
              </li>
            ))}
          </ul>
          <div className="hidden md:block overflow-x-auto"><table className="w-full text-start border-collapse"><thead><tr className="border-b border-white/5 bg-[var(--ordium-canvas)]/60 text-xs font-mono text-[var(--ordium-muted)] uppercase"><th className="py-3.5 px-4 text-start">{t('dashboard.orders.col_order','الطلب')}</th><th className="py-3.5 px-4 text-start">{t('dashboard.orders.col_product','المنتج')}</th><th className="py-3.5 px-4 text-start">{t('dashboard.orders.col_customer','العميل')}</th><th className="py-3.5 px-4 text-start">{t('dashboard.orders.col_amount','المبلغ')}</th><th className="py-3.5 px-4 text-start">{t('dashboard.orders.col_decision','القرار')}</th><th className="py-3.5 px-4 text-start">{t('dashboard.orders.col_score','الدرجة')}</th>{hasConfirmationSummary && <th className="py-3.5 px-4 text-start">{t('dashboard.orders.col_confirmation','التأكيد')}</th>}<th className="py-3.5 px-4 text-end">{t('dashboard.orders.col_actions','الإجراء')}</th></tr></thead>
          <tbody className="divide-y divide-white/5">{orders.map(order => <tr key={order.id} onClick={() => setSelectedOrder(order)} className={`hover:bg-white/[0.03] transition-colors cursor-pointer ${isHandled(order) ? 'opacity-60' : ''}`}><td className="py-3 px-4 font-bold text-white"><div><span dir="ltr">{order.order_number}</span></div>{order.source && order.source !== 'api' && <div className="mt-1"><span className="inline-flex items-center rounded-full border border-white/10 bg-white/[0.04] px-2 py-0.5 text-xs font-medium text-[#C1CCDA]">{t(`dashboard.orders.sources.${order.source}`, order.source)}</span></div>}</td><td className="py-3 px-4 text-white"><div className="max-w-[260px]">{order.items?.length ? order.items.slice(0, 2).map((item, idx) => <div key={item.id || `${item.name}-${idx}`} className="truncate" title={item.name}>{item.name} <span className="text-[var(--ordium-subtle)]">×{item.quantity}</span></div>) : <span className="text-[var(--ordium-subtle)]">{t('dashboard.orders.product_unavailable','اسم المنتج غير متوفر')}</span>}{(order.items?.length || 0) > 2 && <div className="text-xs text-[var(--ordium-subtle)]">+{order.items!.length - 2} {t('dashboard.orders.more_products','منتجات أخرى')}</div>}</div></td><td className="py-3 px-4 text-[var(--ordium-muted)]"><div>{order.customer.name}</div>{order.customer.phone && <div className="text-xs mt-1 tabular-nums"><span dir="ltr">{order.customer.phone}</span></div>}</td><td className="py-3 px-4 font-bold text-white">{order.amount.toFixed(2)} <span className="text-xs text-[var(--ordium-muted)]">{order.currency}</span></td><td className="py-3 px-4"><RiskBadge decision={order.risk?.decision} size="sm" /></td><td className="py-3 px-4 font-bold text-white tabular-nums">{order.risk?.score ?? '—'}</td>{hasConfirmationSummary && <td className="py-3 px-4">{order.confirmation_attempts !== undefined && <ConfirmationChip outcome={order.last_confirmation_outcome} attempts={order.confirmation_attempts} />}</td>}<td className="py-3 px-4 text-end"><button type="button" className="inline-flex min-w-11 min-h-11 items-center justify-center rounded-lg hover:bg-white/5" aria-label={`${t('dashboard.orders.inspect','فحص')} ${order.order_number}`} onClick={() => setSelectedOrder(order)}><Eye aria-hidden="true" className="w-4 h-4 text-[var(--ordium-muted)] hover:text-[var(--ordium-signal)]" /></button></td></tr>)}</tbody></table></div>
          <div className="flex items-center justify-between px-4 py-3 border-t border-white/5"><Button variant="outline" size="sm" disabled={page <= 1} onClick={() => setPage(p => p - 1)} leftIcon={<ChevronLeft aria-hidden="true" className="w-3.5 h-3.5 rtl:-scale-x-100" />}>{t('dashboard.orders.previous_page', 'السابق')}</Button><span className="text-xs font-mono text-[var(--ordium-subtle)]">{page} / {totalPages}</span><Button variant="outline" size="sm" disabled={page >= totalPages} onClick={() => setPage(p => p + 1)} rightIcon={<ChevronRight aria-hidden="true" className="w-3.5 h-3.5 rtl:-scale-x-100" />}>{t('dashboard.orders.next_page', 'التالي')}</Button></div>
        </div>
      )}
      <OrderDetailDrawer order={selectedOrder} isOpen={Boolean(selectedOrder)} onClose={() => setSelectedOrder(null)} storeName={storeName} onUpdateOutcome={handleOutcomeUpdated} onConfirmationRecorded={handleConfirmationRecorded} onOrderEdited={saved => setOrders(prev => prev.map(o => (o.id === saved.id ? saved : o)))} onPrevious={selectedIndex > 0 ? () => setSelectedOrder(orders[selectedIndex - 1]) : undefined} onNext={selectedIndex >= 0 && selectedIndex < orders.length - 1 ? () => setSelectedOrder(orders[selectedIndex + 1]) : undefined} positionLabel={selectedIndex >= 0 ? `${selectedIndex + 1} / ${orders.length}` : undefined} />
    </div>
  );
};
