/** ORDIUM Pending-decision queue: orders held before dispatch until the merchant decides. */
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { RefreshCw, ChevronLeft, ChevronRight, Clock, PhoneOff, Check, X, Undo2, Archive, Send, ClipboardCheck, Link2, Warehouse, PhoneCall, MessageCircle, Eye } from 'lucide-react';
import type { Order, PendingAction, PendingItem, PendingListResponse, PendingOrderLine, Product } from '../../lib/api/types';
import { shippingApi } from '../../lib/api/shipping';
import { inventoryApi } from '../../lib/api/inventory';
import { ordiumClient } from '../../lib/api/client';
import { Button } from '../common/Button';
import { EmptyState, LoadingState } from '../common/EmptyState';
import { Modal } from '../common/Modal';
import { OverflowMenu, type OverflowItem } from '../common/OverflowMenu';
import { ToastContainer, ToastMessage } from '../common/Toast';
import { OrderDetailDrawer } from './OrderDetailDrawer';
import { shippingErrorMessage } from './shippingErrors';
import { PendingLinkItems, PendingLinkDrawer, PendingStockLines, unlinkedLines } from './PendingLinkItems';
import { resolveWilaya } from './wilaya';
import { callUrl, whatsappUrl } from '../../lib/contact';
import type { DashboardRoute } from './DashboardLayout';
import { useLanguage } from '../../i18n/LanguageContext';
import { usePermissions } from '../../lib/permissions';

const TABS = ['review', 'stock', 'rejected'] as const;
type Tab = typeof TABS[number];
type Sort = 'oldest' | 'risk' | 'value';
const STALE_MS = 48 * 3600 * 1000;

interface Props {
  storeName?: string;
  onNavigate?: (route: DashboardRoute) => void;
  /** Inside «الشحن», whose tab already names the page: the heading is kept for screen readers only. */
  embedded?: boolean;
}

/** Tells the rail badge and the «الشحن» tab count that decisions changed. */
const announceShippingChange = () => window.dispatchEvent(new Event('ordium:shipping-updated'));

export const PendingView: React.FC<Props> = ({ storeName, embedded = false }) => {
  const { t, language } = useLanguage();
  const canShip = usePermissions().has('shipping.manage');
  const locale = language === 'ar' ? 'ar-DZ' : language === 'fr' ? 'fr-DZ' : 'en-GB';
  const [tab, setTab] = useState<Tab>('review');
  const [sort, setSort] = useState<Sort>('oldest');
  const [page, setPage] = useState(1);
  const [data, setData] = useState<PendingListResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [warehouse, setWarehouse] = useState<Record<string, string>>({});
  const [confirm, setConfirm] = useState<{ item: PendingItem; action: 'approve' | 'approve_unlinked' | 'reject' | 'archive' | 'cancel_stock' } | null>(null);
  const [order, setOrder] = useState<Order | null>(null);
  const [toasts, setToasts] = useState<ToastMessage[]>([]);
  const [products, setProducts] = useState<Product[] | null>(null);
  const [linkTarget, setLinkTarget] = useState<{ item: PendingItem; line: PendingOrderLine } | null>(null);
  const [whOpen, setWhOpen] = useState<string | null>(null);
  const confirmRef = useRef<HTMLDivElement>(null);
  // Keep focus on the confirm button so Enter confirms (the modal focuses its first button by default).
  useEffect(() => {
    if (!confirm) return;
    const id = window.setTimeout(() => confirmRef.current?.querySelector<HTMLButtonElement>('[data-confirm]')?.focus(), 30);
    return () => window.clearTimeout(id);
  }, [confirm]);

  const notify = useCallback((type: ToastMessage['type'], title: string, message?: string) => {
    const id = `${Date.now()}-${Math.random()}`;
    setToasts(prev => [...prev, { id, type, title, message }]);
    window.setTimeout(() => setToasts(prev => prev.filter(x => x.id !== id)), 6000);
  }, []);

  const load = useCallback(async () => {
    setLoading(true); setError(null);
    try { setData(await shippingApi.listPending({ reason: tab, page, limit: 20 })); }
    catch (err) { setData(null); setError(shippingErrorMessage(err, t)); }
    finally { setLoading(false); }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tab, page]);
  useEffect(() => { void load(); }, [load]);

  const items = data?.data ?? [];
  const needsProducts = items.some(i => i.hold_reason === 'unmapped_product');
  useEffect(() => {
    if (!needsProducts || products !== null) return;
    inventoryApi.listProducts().then(setProducts).catch(() => setProducts([]));
  }, [needsProducts, products]);
  const counts = data?.counts;
  const pagination = data?.pagination;
  const stale = useMemo(() => items.filter(i => Date.now() - new Date(i.created_at).getTime() > STALE_MS).length, [items]);
  const rows = useMemo(() => {
    const list = [...items];
    if (sort === 'oldest') list.sort((a, b) => new Date(a.created_at).getTime() - new Date(b.created_at).getTime());
    else if (sort === 'risk') list.sort((a, b) => (b.risk_score ?? -1) - (a.risk_score ?? -1));
    else list.sort((a, b) => (b.cod_amount ?? -1) - (a.cod_amount ?? -1));
    return list;
  }, [items, sort]);

  const age = (v: string) => {
    const h = Math.max(0, Math.floor((Date.now() - new Date(v).getTime()) / 3600000));
    return h < 48 ? `${h} ${t('pending.hours', 'س')}` : `${Math.floor(h / 24)} ${t('pending.days', 'يوم')}`;
  };
  const money = (i: PendingItem) => i.cod_amount == null ? '—' : `${i.cod_amount.toLocaleString(locale)} ${i.currency ?? ''}`.trim();
  const isStale = (i: PendingItem) => Date.now() - new Date(i.created_at).getTime() > STALE_MS;

  const run = async (item: PendingItem, action: PendingAction, doneKey: string) => {
    setBusy(item.shipment_id);
    try {
      let body: { warehouse_id: string } | undefined;
      if (action === 'dispatch-from') {
        const warehouseId = warehouse[item.shipment_id] ?? item.available_warehouses[0]?.id;
        if (!warehouseId) { notify('error', t('pending.no_warehouse', 'اختر مستودعًا به مخزون أولًا')); return; }
        body = { warehouse_id: warehouseId };
      }
      await shippingApi.pendingAction(item.shipment_id, action, body);
      notify('success', t(`pending.done.${doneKey}`, t('pending.done.generic', 'تم تنفيذ الإجراء')));
      setConfirm(null);
      announceShippingChange();
      await load();
    } catch (err) { notify('error', t('pending.action_failed', 'تعذر تنفيذ الإجراء'), shippingErrorMessage(err, t)); setConfirm(null); }
    finally { setBusy(null); }
  };
  const noAnswer = async (item: PendingItem) => {
    setBusy(item.shipment_id);
    try {
      await ordiumClient.recordConfirmationAttempt(item.order_id, { channel: 'manual_call', outcome: 'no_answer' });
      notify('success', t('pending.done.no_answer', 'سُجّلت محاولة اتصال بلا رد'));
      announceShippingChange();
      await load();
    } catch (err) { notify('error', t('pending.action_failed', 'تعذر تنفيذ الإجراء'), shippingErrorMessage(err, t)); }
    finally { setBusy(null); }
  };
  const linkLine = async (item: PendingItem, line: PendingOrderLine, choice: { product_id?: string; create?: boolean }): Promise<boolean> => {
    setBusy(item.shipment_id);
    try {
      const updated = await shippingApi.linkPendingItem(item.shipment_id, { item_id: line.id, ...choice });
      if (choice.create) setProducts(null);  // reload the picker list with the new product
      notify('success', updated.hold_reason === 'unmapped_product'
        ? t('pending.link.done_partial', 'رُبط المنتج. بقيت منتجات أخرى في هذا الطلب.')
        : t('pending.link.done', 'رُبط المنتج، وتحرّر الطلب من هذا الإيقاف.'));
      announceShippingChange();
      await load();
      return true;
    } catch (err) { notify('error', t('pending.action_failed', 'تعذر تنفيذ الإجراء'), shippingErrorMessage(err, t)); return false; }
    finally { setBusy(null); }
  };
  const sendNow = async (item: PendingItem) => {
    setBusy(item.shipment_id);
    try {
      const res = await shippingApi.dispatchOrder(item.order_id);
      notify(res.outcome === 'failed' ? 'error' : 'success', t(`shipping.outcome.${res.outcome}`, res.outcome));
      announceShippingChange();
      await load();
    } catch (err) { notify('error', t('pending.action_failed', 'تعذر تنفيذ الإجراء'), shippingErrorMessage(err, t)); }
    finally { setBusy(null); }
  };
  const openOrder = async (item: PendingItem) => {
    try { setOrder(await ordiumClient.getOrder(item.order_id)); }
    catch (err) { notify('error', t('pending.order_failed', 'تعذر فتح الطلب'), shippingErrorMessage(err, t)); }
  };

  const primary = (i: PendingItem, disabled: boolean) => {
    const full = 'flex-1 lg:flex-none';
    // Without shipping.manage the queue is read-only: only opening the order remains.
    if (!canShip) return <Button className={full} variant="outline" size="md" onClick={() => void openOrder(i)} leftIcon={<Eye className="w-3.5 h-3.5" aria-hidden="true" />}>{t('pending.open_order', 'فتح الطلب')}</Button>;
    const whs = i.available_warehouses;
    if (tab === 'review' && (i.hold_reason === 'review' || i.hold_reason === 'no_answer'))
      return <Button className={full} variant="primary" size="md" disabled={disabled} onClick={() => setConfirm({ item: i, action: 'approve' })} leftIcon={<Check className="w-3.5 h-3.5" aria-hidden="true" />}>{t('pending.approve', 'قبول وإرسال')}</Button>;
    if (tab === 'rejected') return <Button className={full} variant="outline" size="md" disabled={disabled} onClick={() => void run(i, 'restore', 'restore')} leftIcon={<Undo2 className="w-3.5 h-3.5" aria-hidden="true" />}>{t('pending.restore', 'استعادة')}</Button>;
    if (i.hold_reason === 'unmapped_product') {
      const lines = unlinkedLines(i);
      // Accept ships it from the merchant's own stock, untracked; linking keeps stock exact.
      // Several unlinked lines each have their own "Link" button above, so only Accept here.
      const first = lines.length === 1 ? lines[0] : null;
      return <>
        <Button className={full} variant="primary" size="md" disabled={disabled} onClick={() => setConfirm({ item: i, action: 'approve_unlinked' })} leftIcon={<Check className="w-3.5 h-3.5" aria-hidden="true" />}>{t('pending.approve', 'قبول وإرسال')}</Button>
        {first && <Button className={full} variant="outline" size="md" disabled={disabled} onClick={() => setLinkTarget({ item: i, line: first })} leftIcon={<Link2 className="w-3.5 h-3.5" aria-hidden="true" />}>{t('pending.link.row_btn', 'ربط')}</Button>}
      </>;
    }
    if (tab === 'stock' && i.hold_reason === 'out_of_stock') {
      if (whs.length > 0) return <Button className={full} variant="primary" size="md" disabled={disabled} onClick={() => void run(i, 'dispatch-from', 'dispatch')} leftIcon={<Warehouse className="w-3.5 h-3.5" aria-hidden="true" />}>{t('pending.dispatch_from_named', 'إرسال من')} {(whs.find(w => w.id === (warehouse[i.shipment_id] ?? whs[0].id)) ?? whs[0]).name}</Button>;
      return <Button className={full} variant="primary" size="md" disabled={disabled} onClick={() => void sendNow(i)} leftIcon={<Send className="w-3.5 h-3.5 rtl:-scale-x-100" aria-hidden="true" />}>{t('pending.send_now', 'أرسل الآن')}</Button>;
    }
    // Other holds (e.g. mixed source): look at the order first; Reject stays in "More".
    return <Button className={full} variant="outline" size="md" disabled={disabled} onClick={() => void openOrder(i)} leftIcon={<Eye className="w-3.5 h-3.5" aria-hidden="true" />}>{t('pending.open_order', 'فتح الطلب')}</Button>;
  };
  const moreItems = (i: PendingItem, disabled: boolean): OverflowItem[] => {
    const ic = (n: React.ReactNode) => n;
    const items: OverflowItem[] = [];
    if (!canShip) return items;
    // Rejecting is reversible (Restore in the Rejected tab), so it acts at once without a dialog.
    const reject: OverflowItem = { key: 'reject', label: t('pending.reject', 'رفض'), icon: ic(<X />), danger: true, disabled, onSelect: () => void run(i, 'reject', 'reject') };
    if (tab === 'review') {
      if (i.hold_reason === 'review' || i.hold_reason === 'no_answer')
        items.push({ key: 'no_answer', label: t('pending.no_answer', 'لم يرد'), icon: ic(<PhoneOff />), disabled, onSelect: () => void noAnswer(i) });
      items.push(reject);
    } else if (tab === 'stock') {
      if (i.hold_reason === 'out_of_stock') {
        if (i.available_warehouses.length > 0) {
          items.push({ key: 'send_now', label: t('pending.send_now', 'أرسل الآن'), icon: ic(<Send className="rtl:-scale-x-100" />), disabled, onSelect: () => void sendNow(i) });
          items.push({ key: 'other_wh', label: t('pending.send_other_wh', 'إرسال من مستودع آخر'), icon: ic(<Warehouse />), disabled, onSelect: () => setWhOpen(i.shipment_id) });
        }
        items.push({ key: 'cancel', label: t('pending.cancel_order', 'إلغاء الطلب (نفاد المخزون)'), icon: ic(<X />), danger: true, disabled, onSelect: () => setConfirm({ item: i, action: 'cancel_stock' }) });
      } else items.push(reject);
    } else if (tab === 'rejected') {
      items.push({ key: 'archive', label: t('pending.archive', 'أرشفة'), icon: ic(<Archive />), disabled, onSelect: () => setConfirm({ item: i, action: 'archive' }) });
    }
    // unmapped_product in the review tab: primary is "link"; reject stays in More (added above).
    return items;
  };

  const reasonLines = (i: PendingItem) => i.reasons.length > 0 && i.hold_reason === 'review' ? i.reasons : [t(`pending.reason.${i.hold_reason}`, i.hold_reason), ...i.reasons];
  const selectCls = 'bg-[var(--ordium-surface)] border border-white/10 rounded-xl px-3 min-h-11 text-xs font-mono text-white';
  const tabCount = (k: Tab) => counts?.[k] ?? 0;

  return (
    <div className="dashboard-content space-y-6 sm:space-y-8">
      <div className={embedded ? 'sr-only' : 'dashboard-page-heading is-stacked min-w-0'}>
        <h2 className="text-xl font-bold text-white">{t('pending.title', 'بانتظار القرار')}</h2>
        <p className="text-sm text-[var(--ordium-muted)] mt-1 leading-relaxed max-w-2xl">{t('pending.description', 'طلبات أوقفناها قبل الإرسال إلى أن تقرر أنت. لا يُشحن أي طلب منها دون موافقتك.')}</p>
      </div>

      <div role="tablist" aria-label={t('pending.tabs_label', 'سبب الإيقاف')} className="flex flex-wrap gap-1 rounded-xl border border-white/10 bg-[var(--ordium-surface)] p-1 w-full md:w-fit">
        {TABS.map(key => (
          <button key={key} type="button" role="tab" aria-selected={tab === key} onClick={() => { setTab(key); setPage(1); }} className={`min-h-11 px-3.5 rounded-lg text-sm font-semibold inline-flex items-center gap-2 ${tab === key ? 'bg-[var(--ordium-surface-raised)] text-white' : 'text-[var(--ordium-muted)] hover:text-white'}`}>
            {t(`pending.tab.${key}`, key)}<span className="text-xs tabular-nums text-[var(--ordium-subtle)]">{tabCount(key)}</span>
          </button>
        ))}
      </div>

      <div className="flex flex-wrap items-center justify-between gap-3">
        <p className="text-sm text-[var(--ordium-muted)] inline-flex items-center gap-2"><Clock className="w-4 h-4 text-[var(--ordium-signal)]" aria-hidden="true" />{t('pending.older_than_48', 'أقدم من 48 ساعة')}: <span className={`font-bold tabular-nums ${stale > 0 ? 'text-[var(--ordium-danger)]' : 'text-white'}`}>{stale}</span></p>
        <div className="flex flex-wrap items-center gap-3">
          <select aria-label={t('pending.sort', 'ترتيب')} value={sort} onChange={e => setSort(e.target.value as Sort)} className={selectCls}>
            <option value="oldest">{t('pending.sort_oldest', 'الأقدم أولًا')}</option>
            <option value="risk">{t('pending.sort_risk', 'الأعلى خطورة')}</option>
            <option value="value">{t('pending.sort_value', 'الأعلى قيمة')}</option>
          </select>
          <Button variant="outline" size="md" onClick={() => void load()} leftIcon={<RefreshCw className="w-3.5 h-3.5" aria-hidden="true" />}>{t('pending.refresh', 'تحديث')}</Button>
        </div>
      </div>

      {error ? (
        <div className="rounded-2xl border border-red-500/20 bg-red-500/5 p-8 text-center">
          <h3 className="text-sm font-semibold text-white">{t('pending.load_error', 'تعذر تحميل الطلبات الموقوفة')}</h3><p className="text-xs text-[var(--ordium-muted)] mt-2">{error}</p>
          <Button className="mt-4" variant="outline" size="md" onClick={() => void load()}>{t('common.retry', 'إعادة المحاولة')}</Button>
        </div>
      ) : loading && !data ? <LoadingState message={t('pending.loading', 'جارٍ تحميل الطلبات الموقوفة…')} />
      : rows.length === 0 ? (
        <EmptyState icon={<ClipboardCheck className="w-8 h-8" />} title={t('pending.empty.title', 'لا شيء بانتظار قرارك')} description={t(`pending.empty.${tab}`, '')} />
      ) : (
        <div className={`dashboard-panel overflow-hidden transition-opacity ${loading ? 'opacity-60' : ''}`} aria-busy={loading}>
          <ul className="divide-y divide-white/5">
            {rows.map(i => {
              const disabled = busy === i.shipment_id;
              const whs = i.available_warehouses;
              return (
                <li key={i.shipment_id} className="p-4 flex flex-col lg:flex-row lg:flex-wrap lg:items-center gap-3 lg:gap-4 text-start">
                  <div className="shrink-0 w-14 h-14 rounded-xl border border-white/10 bg-[var(--ordium-surface-raised)] flex flex-col items-center justify-center" aria-label={i.hold_reason === 'out_of_stock' ? t('pending.warehouses_with_stock', 'مستودعات بها مخزون') : t('pending.risk_score', 'درجة الخطورة')}>
                    <span className="text-lg font-bold text-white tabular-nums">{i.hold_reason === 'out_of_stock' ? whs.length : (i.risk_score ?? '—')}</span>
                    <span className="text-xs text-[var(--ordium-subtle)]">{i.hold_reason === 'out_of_stock' ? t('pending.box_stock', 'مخزون') : t('pending.box_risk', 'خطورة')}</span>
                  </div>
                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
                      <span className="text-sm font-semibold text-white" dir="auto">{i.customer_name ?? '—'}</span>
                      <button type="button" onClick={() => void openOrder(i)} className="min-h-11 lg:min-h-0 text-xs font-mono text-[var(--ordium-signal)] hover:underline focus-visible:outline-2 focus-visible:outline-[var(--ordium-signal)]" dir="ltr" aria-label={`${t('pending.open_order', 'فتح الطلب')} ${i.external_order_id ?? i.order_id}`}>{i.external_order_id ?? i.order_id.slice(0, 8)}</button>
                    </div>
                    <div className="text-xs text-[var(--ordium-muted)] mt-1 flex flex-wrap gap-x-2">
                      <span dir="auto">{resolveWilaya(i.wilaya, language) ?? '—'}</span><span aria-hidden="true">·</span>
                      <span className="tabular-nums" dir="ltr">{money(i)}</span><span aria-hidden="true">·</span>
                      <span className={isStale(i) ? 'text-[var(--ordium-danger)]' : ''}>{age(i.created_at)}</span>
                    </div>
                    <ul className="mt-2 space-y-0.5">{reasonLines(i).map((r, idx) => <li key={idx} className="text-xs text-[var(--ordium-muted)]" dir="auto">{r}</li>)}</ul>
                    {i.hold_reason === 'out_of_stock' && <PendingStockLines item={i} />}
                    {i.hold_reason === 'unmapped_product' && <PendingLinkItems item={i} busy={disabled} onPick={(it, l) => setLinkTarget({ item: it, line: l })} />}
                  </div>
                  <div className="flex flex-wrap items-center gap-2 lg:flex-nowrap lg:justify-end">
                    {(i.hold_reason === 'review' || i.hold_reason === 'no_answer') && callUrl(i.customer_phone) && <>
                      {/* Reaching the customer is the first step of a review: one tap, logged like on the orders page. */}
                      <a href={callUrl(i.customer_phone)} onClick={() => void ordiumClient.recordConfirmationAttempt(i.order_id, { channel: 'manual_call', outcome: 'contact_started' }).catch(() => undefined)}
                        aria-label={`${t('dashboard.orders.quick_call', 'اتصال')} ${i.customer_name ?? ''}`}
                        className="inline-flex min-h-11 min-w-11 items-center justify-center rounded-lg border border-white/15 text-[var(--ordium-text)] hover:bg-white/5 focus-visible:outline-2 focus-visible:outline-[var(--ordium-signal)]"><PhoneCall className="w-4 h-4" aria-hidden="true" /></a>
                      <a href={whatsappUrl(i.customer_phone)} target="_blank" rel="noopener noreferrer" onClick={() => void ordiumClient.recordConfirmationAttempt(i.order_id, { channel: 'whatsapp', outcome: 'contact_started' }).catch(() => undefined)}
                        aria-label={`${t('dashboard.orders.quick_whatsapp', 'واتساب')} ${i.customer_name ?? ''}`}
                        className="inline-flex min-h-11 min-w-11 items-center justify-center rounded-lg border border-white/15 text-[var(--ordium-success)] hover:bg-white/5 focus-visible:outline-2 focus-visible:outline-[var(--ordium-signal)]"><MessageCircle className="w-4 h-4" aria-hidden="true" /></a>
                    </>}
                    {primary(i, disabled)}
                    {(() => {
                      const more = moreItems(i, disabled);
                      if (more.length === 0) return null;
                      // A single extra action is shown as its own button (e.g. "Reject"), not hidden behind "More".
                      if (more.length === 1) {
                        const only = more[0];
                        return <Button className="flex-1 lg:flex-none" variant={only.danger ? 'danger' : 'outline'} size="md" disabled={only.disabled} onClick={only.onSelect} leftIcon={only.icon ? <span aria-hidden="true" className="inline-flex w-3.5 h-3.5 [&>svg]:w-3.5 [&>svg]:h-3.5">{only.icon}</span> : undefined}>{only.label}</Button>;
                      }
                      return <OverflowMenu label={t('pending.more_actions', 'المزيد من الإجراءات')} text={t('pending.more', 'المزيد')} items={more} />;
                    })()}
                  </div>
                  {whOpen === i.shipment_id && whs.length > 0 && (
                    <div className="flex items-center gap-2 lg:col-span-full">
                      <select aria-label={t('pending.warehouse', 'المستودع')} value={warehouse[i.shipment_id] ?? whs[0].id} onChange={e => setWarehouse(p => ({ ...p, [i.shipment_id]: e.target.value }))} className={`${selectCls} min-w-0 flex-1`}>
                        {whs.map(w => <option key={w.id} value={w.id}>{w.name}</option>)}
                      </select>
                      <Button variant="primary" size="md" disabled={disabled} onClick={() => { setWhOpen(null); void run(i, 'dispatch-from', 'dispatch'); }} leftIcon={<Send className="w-3.5 h-3.5 rtl:-scale-x-100" aria-hidden="true" />}>{t('pending.dispatch_from', 'إرسال من هذا المستودع')}</Button>
                    </div>
                  )}
                </li>
              );
            })}
          </ul>
          <div className="flex items-center justify-between px-4 py-3 border-t border-white/5">
            <Button variant="outline" size="md" disabled={page <= 1} onClick={() => setPage(p => p - 1)} leftIcon={<ChevronLeft aria-hidden="true" className="w-3.5 h-3.5 rtl:-scale-x-100" />}>{t('shipping.prev_page', 'السابق')}</Button>
            <span className="text-xs font-mono text-[var(--ordium-subtle)]">{page} / {pagination?.total_pages ?? 1}</span>
            <Button variant="outline" size="md" disabled={page >= (pagination?.total_pages ?? 1)} onClick={() => setPage(p => p + 1)} rightIcon={<ChevronRight aria-hidden="true" className="w-3.5 h-3.5 rtl:-scale-x-100" />}>{t('shipping.next_page', 'التالي')}</Button>
          </div>
        </div>
      )}

      <Modal isOpen={Boolean(confirm)} onClose={() => setConfirm(null)} title={t(`pending.confirm_${confirm?.action ?? 'reject'}.title`, 'تأكيد الإجراء')} description={t(`pending.confirm_${confirm?.action ?? 'reject'}.desc`, '')}>
        <div ref={confirmRef} className="flex flex-wrap justify-end gap-2">
          {/* "Back" rather than "Cancel": next to "Cancel order" the two read as the same word. */}
          <Button type="button" variant="outline" size="md" onClick={() => setConfirm(null)}>{t('pending.keep', 'تراجع')}</Button>
          <Button type="button" data-confirm="" variant={confirm?.action === 'approve' || confirm?.action === 'approve_unlinked' ? 'primary' : 'danger'} size="md" isLoading={Boolean(confirm && busy === confirm.item.shipment_id)} onClick={() => confirm && void run(confirm.item, confirm.action === 'cancel_stock' ? 'reject' : confirm.action === 'approve_unlinked' ? 'approve' : confirm.action, confirm.action === 'approve_unlinked' ? 'approve' : confirm.action)}>{confirm?.action === 'approve' || confirm?.action === 'approve_unlinked' ? t('pending.approve', 'قبول وإرسال') : confirm?.action === 'archive' ? t('pending.archive', 'أرشفة') : confirm?.action === 'cancel_stock' ? t('pending.cancel_order', 'إلغاء الطلب (نفاد المخزون)') : t('pending.reject', 'رفض')}</Button>
        </div>
      </Modal>
      <PendingLinkDrawer target={linkTarget} products={products} busy={Boolean(linkTarget && busy === linkTarget.item.shipment_id)} onClose={() => setLinkTarget(null)} onLink={linkLine} />
      <OrderDetailDrawer order={order} isOpen={Boolean(order)} onClose={() => setOrder(null)} storeName={storeName} />
      <ToastContainer toasts={toasts} onDismiss={id => setToasts(prev => prev.filter(x => x.id !== id))} />
    </div>
  );
};
