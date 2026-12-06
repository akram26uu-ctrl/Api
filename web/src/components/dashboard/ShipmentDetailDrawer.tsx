/** ORDIUM Shipment Detail Drawer: stages, courier data, money, tracking log, parcel facts, Ordium decision and actions. */
import React, { useCallback, useEffect, useRef, useState } from 'react';
import { RefreshCw, Printer, Ban, RotateCcw, Check, AlertTriangle, Copy, Phone, MapPin, ChevronDown } from 'lucide-react';
import type { Shipment, ShipmentStatus, PaymentStage } from '../../lib/api/types';
import { shippingApi } from '../../lib/api/shipping';
import { Drawer } from '../common/Drawer';
import { Modal } from '../common/Modal';
import { Button } from '../common/Button';
import { OverflowMenu } from '../common/OverflowMenu';
import { LoadingState } from '../common/EmptyState';
import { ShipmentStatusBadge } from './ShipmentStatusBadge';
import { shippingErrorMessage } from './shippingErrors';
import { useLanguage } from '../../i18n/LanguageContext';
import { safeHttpsUrl } from '../../lib/format';

const STAGES: { key: string; statuses: ShipmentStatus[]; ret?: boolean }[] = [
  { key: 'created', statuses: ['pending_dispatch'] },
  { key: 'accepted', statuses: ['accepted'] },
  { key: 'picked_up', statuses: ['picked_up'] },
  { key: 'in_transit', statuses: ['in_transit'] },
  { key: 'out_for_delivery', statuses: ['out_for_delivery', 'delivery_attempt_failed'] },
  { key: 'delivered', statuses: ['delivered'] },
];
const RETURN_STAGES: typeof STAGES = [
  ...STAGES.slice(0, 5),
  { key: 'returning', statuses: ['returning'], ret: true },
  { key: 'returned', statuses: ['returned'], ret: true },
];
const stageIndexIn = (list: typeof STAGES, status: ShipmentStatus) => list.findIndex(s => s.statuses.includes(status));
const CANCELLABLE: ShipmentStatus[] = ['pending_dispatch', 'dispatch_failed', 'accepted'];
const MONEY_STAGES: { key: PaymentStage; label: string; fallback: string }[] = [
  { key: 'delivered', label: 'shipping.money.stage_delivered', fallback: 'تم التسليم' },
  { key: 'collected', label: 'shipping.money.stage_collected', fallback: 'حصّلت الشركة المبلغ' },
  { key: 'payout_ready', label: 'shipping.money.stage_payout_ready', fallback: 'الدفع جاهز' },
  { key: 'paid', label: 'shipping.money.stage_paid', fallback: 'دُفع لك' },
];
const num = (v: string | number | null | undefined): number | null => {
  if (v == null || v === '') return null;
  const n = Number(v);
  return Number.isFinite(n) ? n : null;
};

export type ToastFn = (type: 'success' | 'error' | 'info', title: string, message?: string) => void;

interface Props {
  shipment: Shipment | null;
  isOpen: boolean;
  onClose: () => void;
  onChanged: (shipment: Shipment) => void;
  notify: ToastFn;
}

export const ShipmentDetailDrawer: React.FC<Props> = ({ shipment, isOpen, onClose, onChanged, notify }) => {
  const { t, language } = useLanguage();
  const [detail, setDetail] = useState<Shipment | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [refreshError, setRefreshError] = useState<string | null>(null);
  const [busy, setBusy] = useState<'refresh' | 'cancel' | 'retry' | null>(null);
  const [confirmCancel, setConfirmCancel] = useState(false);
  const [copied, setCopied] = useState(false);
  const [showOrdium, setShowOrdium] = useState(false);
  const [showAllRemarks, setShowAllRemarks] = useState(false);
  const copyTimer = useRef<number | undefined>(undefined);
  const id = shipment?.id;
  const locale = language === 'ar' ? 'ar-DZ' : language === 'fr' ? 'fr-DZ' : 'en-GB';
  const fmt = (value: string | null | undefined) => value ? new Date(value).toLocaleString(locale, { dateStyle: 'medium', timeStyle: 'short' }) : '—';
  const fmtDate = (value: string | null | undefined) => value ? new Date(value).toLocaleDateString(locale, { dateStyle: 'medium' }) : '—';
  const ago = (value: string | null | undefined) => {
    if (!value) return null;
    const diffMin = Math.round((new Date(value).getTime() - Date.now()) / 60000);
    const rtf = new Intl.RelativeTimeFormat(locale, { numeric: 'auto' });
    if (Math.abs(diffMin) < 60) return rtf.format(diffMin, 'minute');
    if (Math.abs(diffMin) < 1440) return rtf.format(Math.round(diffMin / 60), 'hour');
    return rtf.format(Math.round(diffMin / 1440), 'day');
  };

  const load = useCallback(async () => {
    if (!id) return;
    setLoading(true);
    setError(null);
    try {
      const fresh = await shippingApi.getShipment(id);
      setDetail(fresh); onChanged(fresh);
    } catch (err) {
      setError(shippingErrorMessage(err, t));
    } finally { setLoading(false); }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [id]);

  useEffect(() => {
    setDetail(null); setConfirmCancel(false); setRefreshError(null); setShowOrdium(false); setShowAllRemarks(false);
    if (isOpen && id) void load();
  }, [isOpen, id, load]);
  useEffect(() => () => window.clearTimeout(copyTimer.current), []);

  if (!shipment) return null;
  const s = detail ?? shipment;
  const events = [...(detail?.events ?? [])].sort((a, b) => b.occurred_at.localeCompare(a.occurred_at));
  const returnBranch = s.status === 'returning' || s.status === 'returned';
  const stages = returnBranch ? RETURN_STAGES : STAGES;
  const reached = Math.max(stageIndexIn(stages, s.status), ...events.map(e => stageIndexIn(stages, e.status)), 0);
  const terminalOff = s.status === 'dispatch_failed' || s.status === 'cancelled';
  const cur = s.currency || 'DZD';
  const money = (v: number | null) => v == null ? '—' : `${v.toLocaleString(locale)} ${cur}`.trim();
  const orderRef = s.external_order_id ?? s.order_id.slice(0, 8);
  const carrierLabel = s.carrier_name || s.carrier_code || '—';
  const canRefresh = !!(s.tracking_number && s.carrier_account_id);
  const timeline = [...(s.carrier_timeline ?? [])].sort((a, b) => b.at.localeCompare(a.at));
  const hasCarrierTimeline = timeline.length > 0;
  const reasons = (s.carrier_reasons ?? []).filter(Boolean);
  const reasonsProminent = ['delivery_attempt_failed', 'returning', 'returned'].includes(s.status);
  const remarks = [...(s.carrier_remarks ?? [])].sort((a, b) => (b.at ?? '').localeCompare(a.at ?? ''));
  const shownRemarks = showAllRemarks ? remarks : remarks.slice(0, 2);
  const updatedAt = s.last_polled_at ?? s.carrier_details_at ?? null;
  const updatedAgo = ago(updatedAt);

  const humanize = (key: string) => {
    const plain = key.replace(/_/g, ' ');
    return /^[a-z0-9_]+$/.test(key) ? t(`shipping.carrier_status.${key}`, plain) : key;
  };

  const lastEventAt = events[0]?.occurred_at ?? timeline[0]?.at ?? s.updated_at;
  const dateChip = s.status === 'delivered' && s.delivered_at
    ? `${t('shipping.drawer.delivered_on', 'سُلّمت')} ${fmtDate(s.delivered_at)}`
    : s.status === 'returned' && lastEventAt ? `${t('shipping.drawer.returned_on', 'أُرجعت')} ${fmtDate(lastEventAt)}` : null;

  const cod = num(s.cod_amount);
  const deliveryFee = num(s.delivery_fee);
  const otherFees = num(s.other_fees);
  const returnFee = num(s.return_fee);
  const showReturnFee = returnBranch && returnFee != null && returnFee > 0;
  // A returned parcel collected nothing: what remains is the cost of the fees (a negative net).
  const netStates = ['accepted', 'picked_up', 'in_transit', 'out_for_delivery', 'delivery_attempt_failed', 'delivered', 'returning', 'returned'];
  const net = cod != null && deliveryFee != null && netStates.includes(s.status)
    ? s.status === 'returned'
      ? -(deliveryFee + (otherFees ?? 0) + (returnFee ?? 0))
      : cod - deliveryFee - (otherFees ?? 0)
    : null;
  const delivered = s.status === 'delivered';
  const moneyIdx = MONEY_STAGES.findIndex(m => m.key === (s.payment_stage ?? 'delivered'));

  const doRefresh = async () => {
    setBusy('refresh'); setRefreshError(null);
    try {
      const res = await shippingApi.refreshShipment(s.id);
      setDetail(prev => ({ ...res, events: res.events ?? prev?.events, order: res.order ?? prev?.order })); onChanged(res);
    } catch (err) { setRefreshError(shippingErrorMessage(err, t)); }
    finally { setBusy(null); }
  };
  const doCopy = async () => {
    if (!s.tracking_number) return;
    try {
      await navigator.clipboard.writeText(s.tracking_number);
      setCopied(true);
      window.clearTimeout(copyTimer.current);
      copyTimer.current = window.setTimeout(() => setCopied(false), 1800);
    } catch { /* clipboard unavailable */ }
  };
  const doRetry = async () => {
    setBusy('retry');
    try {
      const res = await shippingApi.retryShipment(s.id);
      setDetail(prev => ({ ...(prev ?? res.shipment), ...res.shipment, events: prev?.events })); onChanged(res.shipment);
      notify(res.outcome === 'failed' ? 'error' : 'success', t(`shipping.outcome.${res.outcome}`, res.outcome));
      void load();
    } catch (err) { notify('error', t('shipping.actions.retry_failed', 'تعذرت إعادة المحاولة'), shippingErrorMessage(err, t)); }
    finally { setBusy(null); }
  };
  const doCancel = async () => {
    setBusy('cancel');
    try {
      const res = await shippingApi.cancelShipment(s.id);
      setDetail(prev => ({ ...(prev ?? res), ...res, events: prev?.events })); onChanged(res);
      notify('success', t('shipping.actions.cancelled', 'أُلغيت الشحنة'));
      setConfirmCancel(false);
    } catch (err) { notify('error', t('shipping.actions.cancel_failed', 'تعذر إلغاء الشحنة'), shippingErrorMessage(err, t)); setConfirmCancel(false); }
    finally { setBusy(null); }
  };

  const facts: [string, React.ReactNode][] = [
    [t('shipping.drawer.fact_source', 'مصدر الإرسال'), s.fulfillment === 'merchant' ? t('shipping.source.merchant', 'من متجري') : t('shipping.source.carrier', 'مستودع الشركة')],
    [t('shipping.drawer.fact_destination', 'الوجهة'), `${s.wilaya ?? '—'}${s.customer_name ? ` · ${s.customer_name}` : ''}`],
    [t('shipping.drawer.fact_type', 'نوع التسليم'), s.delivery_type ? t(`shipping.delivery_type.${s.delivery_type}`, s.delivery_type) : '—'],
    [t('shipping.drawer.fact_attempts', 'محاولات الإرسال'), <span className="tabular-nums">{s.attempts}</span>],
    [t('shipping.drawer.fact_dispatched', 'تاريخ الإرسال'), fmt(s.dispatched_at)],
  ];
  const itemsList = detail?.order?.items ?? [];
  const row = 'flex items-baseline justify-between gap-3 text-sm';
  const secondary = CANCELLABLE.includes(s.status)
    ? [{ key: 'cancel', label: t('shipping.actions.cancel', 'إلغاء الشحنة'), icon: <Ban className="w-4 h-4" aria-hidden="true" />, danger: true, onSelect: () => setConfirmCancel(true) }]
    : [];

  return (
    <Drawer isOpen={isOpen} onClose={() => { if (!confirmCancel) onClose(); }} title={`${t('shipping.drawer.title', 'الشحنة')} ${orderRef}`} width="xl">
      {/* Header: status, carrier, date, actions */}
      <section className="space-y-3">
        <div className="flex flex-wrap items-center gap-2">
          <ShipmentStatusBadge status={s.status} />
          <span className="text-sm text-white" dir="auto">{carrierLabel}</span>
          {dateChip && <span className="rounded-full border border-white/10 px-2.5 py-1 text-xs text-[var(--ordium-muted)]">{dateChip}</span>}
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {s.status === 'dispatch_failed' && <Button variant="primary" size="md" isLoading={busy === 'retry'} onClick={() => void doRetry()} leftIcon={<RotateCcw className="w-3.5 h-3.5" aria-hidden="true" />}>{t('shipping.actions.retry', 'إعادة المحاولة')}</Button>}
          {safeHttpsUrl(s.label_url) && <a href={safeHttpsUrl(s.label_url)!} target="_blank" rel="noopener noreferrer" className="inline-flex items-center justify-center gap-1.5 min-h-11 px-4 py-2.5 text-sm font-medium rounded-lg border border-white/15 text-[var(--ordium-text)] hover:bg-white/5 focus:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ordium-signal)]"><Printer className="w-3.5 h-3.5" aria-hidden="true" />{t('shipping.actions.label', 'طباعة الملصق')}</a>}
          {canRefresh && <Button variant="outline" size="md" isLoading={busy === 'refresh'} onClick={() => void doRefresh()} leftIcon={<RefreshCw className="w-3.5 h-3.5" aria-hidden="true" />}>{t('shipping.actions.refresh', 'تحديث الحالة الآن')}</Button>}
          {secondary.length > 0 && <OverflowMenu items={secondary} label={t('shipping.actions.more', 'المزيد')} />}
        </div>
        {canRefresh && updatedAgo && <p className="text-xs text-[var(--ordium-subtle)]">{t('shipping.drawer.updated_ago', 'حُدّث')} {updatedAgo}</p>}
        {refreshError && <p role="alert" className="text-xs text-[var(--ordium-danger)]">{refreshError}</p>}
      </section>

      {error && <div role="alert" className="rounded-2xl border border-[var(--ordium-danger)]/20 bg-[var(--ordium-danger)]/5 p-4 text-xs text-[var(--ordium-muted)]">{error}</div>}

      {s.last_error && (s.status === 'dispatch_failed' || s.status === 'pending_dispatch') && (
        <div className="rounded-xl border border-[var(--ordium-danger)]/30 bg-[var(--ordium-danger)]/5 p-4 flex gap-3 text-start">
          <AlertTriangle className="w-4 h-4 text-[var(--ordium-danger)] shrink-0 mt-0.5" aria-hidden="true" />
          <div className="min-w-0"><div className="text-sm font-semibold text-white">{t('shipping.drawer.last_error', 'سبب الفشل الأخير')}</div><p className="text-xs text-[var(--ordium-muted)] mt-1 break-words" dir="auto">{s.last_error}</p>{s.next_attempt_at && <p className="text-xs text-[var(--ordium-subtle)] mt-1">{t('shipping.drawer.next_attempt', 'المحاولة التالية')}: {fmt(s.next_attempt_at)}</p>}</div>
        </div>
      )}

      {/* Courier reasons */}
      {reasons.length > 0 && (reasonsProminent ? (
        <div className="rounded-xl border border-[var(--ordium-warning)]/30 bg-[var(--ordium-warning)]/5 p-4 flex gap-3 text-start">
          <AlertTriangle className="w-4 h-4 text-[var(--ordium-warning)] shrink-0 mt-0.5" aria-hidden="true" />
          <div className="min-w-0"><div className="text-sm font-semibold text-white">{t('shipping.drawer.carrier_reasons', 'سبب شركة التوصيل')}</div><ul className="mt-1 space-y-0.5">{reasons.map((r, i) => <li key={i} className="text-xs text-[var(--ordium-muted)] break-words" dir="auto">{r}</li>)}</ul></div>
        </div>
      ) : <p className="text-xs text-[var(--ordium-muted)]" dir="auto">{t('shipping.drawer.carrier_reasons', 'سبب شركة التوصيل')}: {reasons.join('، ')}</p>)}

      {/* Stepper */}
      <section aria-label={t('shipping.drawer.stages', 'مراحل الشحنة')}>
        <ol className="grid gap-1 text-center" style={{ gridTemplateColumns: `repeat(${stages.length}, minmax(0, 1fr))` }}>
          {stages.map((stage, i) => {
            const done = !terminalOff && i <= reached;
            const current = i === reached && !terminalOff;
            const tone = stage.ret ? 'var(--ordium-danger)' : 'var(--ordium-signal)';
            return (
              <li key={stage.key} aria-current={current ? 'step' : undefined} className="min-w-0">
                <div className="h-1.5 rounded-full bg-white/10" style={done ? { background: tone } : undefined} />
                <div className="mt-2 mx-auto w-6 h-6 rounded-full border border-white/15 text-transparent flex items-center justify-center" style={done ? { borderColor: tone, color: tone } : undefined}>{done && <Check className="w-3.5 h-3.5" aria-hidden="true" />}</div>
                <div className={`mt-1.5 text-xs leading-tight ${current ? 'text-white font-semibold' : 'text-[var(--ordium-muted)]'}`}>{t(`shipping.stage.${stage.key}`, stage.key)}</div>
              </li>
            );
          })}
        </ol>
        {s.carrier_station && <p className="mt-3 flex items-center gap-1.5 text-xs text-[var(--ordium-muted)]"><MapPin className="w-3.5 h-3.5 shrink-0" aria-hidden="true" /><span dir="auto">{t('shipping.drawer.now_at', 'الآن في')} {s.carrier_station}</span></p>}
      </section>

      {/* Tracking number + driver */}
      <section className="dashboard-panel p-4 space-y-3">
        <div className={row}>
          <span className="text-xs text-[var(--ordium-muted)]">{t('shipping.drawer.fact_tracking', 'رقم التتبع')}</span>
          <span className="flex items-center gap-1 min-w-0">
            <span dir="ltr" className="font-mono text-white break-all">{s.tracking_number ?? '—'}</span>
            {s.tracking_number && (
              <button type="button" onClick={() => void doCopy()} aria-label={t('shipping.drawer.copy_tracking', 'نسخ رقم التتبع')} className="inline-flex items-center justify-center min-h-11 min-w-11 rounded-lg text-[var(--ordium-muted)] hover:bg-white/5 hover:text-white focus:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ordium-signal)]">
                {copied ? <Check className="w-4 h-4 text-[var(--ordium-success)]" aria-hidden="true" /> : <Copy className="w-4 h-4" aria-hidden="true" />}
              </button>
            )}
            <span className="text-xs text-[var(--ordium-success)] min-w-0" aria-live="polite">{copied ? t('shipping.drawer.copied', 'تم النسخ') : ''}</span>
          </span>
        </div>
        {(s.driver_name || s.driver_phone) && (
          <div className={`${row} !items-center border-t border-white/5 pt-3`}>
            <div className="min-w-0"><div className="text-xs text-[var(--ordium-muted)]">{t('shipping.drawer.driver', 'السائق')}</div><div className="text-sm text-white" dir="auto">{s.driver_name ?? '—'}</div></div>
            {s.driver_phone && <a href={`tel:${s.driver_phone}`} className="inline-flex items-center justify-center gap-1.5 min-h-11 px-4 text-sm font-medium rounded-lg border border-white/15 text-[var(--ordium-signal)] hover:bg-white/5 focus:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ordium-signal)]"><Phone className="w-3.5 h-3.5" aria-hidden="true" /><span>{t('shipping.drawer.call', 'اتصال')}</span><span dir="ltr" className="sr-only">{s.driver_phone}</span></a>}
          </div>
        )}
      </section>

      {/* Money */}
      <section className="dashboard-panel p-4">
        <h4 className="text-sm font-semibold text-white mb-3">{t('shipping.drawer.fact_cod', 'التحصيل عند التسليم')}</h4>
        <dl className="space-y-2 tabular-nums">
          <div className={row}><dt className="text-[var(--ordium-muted)]">{t('shipping.money.cod', 'مبلغ التحصيل')}</dt><dd dir="ltr" className="text-white">{money(cod)}</dd></div>
          {deliveryFee != null && <div className={row}><dt className="text-[var(--ordium-muted)]">{t('shipping.money.delivery_fee', 'رسوم التوصيل')}</dt><dd dir="ltr" className="text-white">− {money(deliveryFee)}</dd></div>}
          {otherFees != null && otherFees > 0 && <div className={row}><dt className="text-[var(--ordium-muted)]">{t('shipping.money.other_fees', 'رسوم أخرى')}</dt><dd dir="ltr" className="text-white">− {money(otherFees)}</dd></div>}
          {showReturnFee && <div className={row}><dt className="text-[var(--ordium-muted)]">{t('shipping.money.return_fee', 'رسوم الإرجاع')}</dt><dd dir="ltr" className="text-white">− {money(returnFee)}</dd></div>}
          {net != null && <div className={`${row} border-t border-white/5 pt-2 font-semibold`}><dt className="text-white">{t('shipping.money.net', 'الصافي لك')}</dt><dd dir="ltr" className="text-white">{money(net)}</dd></div>}
        </dl>
        {delivered && (
          <ol className="mt-4 grid grid-cols-4 gap-1 text-center" aria-label={t('shipping.money.stages', 'مراحل المبلغ')}>
            {MONEY_STAGES.map((m, i) => {
              const done = i <= moneyIdx;
              return (
                <li key={m.key} aria-current={i === moneyIdx ? 'step' : undefined} className="min-w-0">
                  <div className="h-1.5 rounded-full bg-white/10" style={done ? { background: 'var(--ordium-success)' } : undefined} />
                  <div className={`mt-1.5 text-xs leading-tight ${i === moneyIdx ? 'text-white font-semibold' : 'text-[var(--ordium-muted)]'}`}>{t(m.label, m.fallback)}</div>
                </li>
              );
            })}
          </ol>
        )}
      </section>

      {/* Courier timeline */}
      {hasCarrierTimeline && (
        <section className="dashboard-panel p-4">
          <h4 className="text-sm font-semibold text-white mb-3">{t('shipping.drawer.carrier_timeline', 'تتبّع شركة التوصيل')}</h4>
          <ul className="space-y-3">{timeline.map((ev, i) => (
            <li key={`${ev.at}-${i}`} className="flex items-start justify-between gap-3 text-start">
              <div className="min-w-0"><div className="text-sm text-white" dir="auto">{humanize(ev.status)}</div>{ev.location && <div className="text-xs text-[var(--ordium-muted)]" dir="auto">{ev.location}</div>}</div>
              <time dateTime={ev.at} className="text-xs tabular-nums text-[var(--ordium-subtle)] shrink-0">{fmt(ev.at)}</time>
            </li>))}</ul>
        </section>
      )}

      {/* Courier remarks */}
      {remarks.length > 0 && (
        <section className="dashboard-panel p-4">
          <h4 className="text-sm font-semibold text-white mb-3">{t('shipping.drawer.carrier_remarks', 'ملاحظات شركة التوصيل')}</h4>
          <ul className="space-y-3">{shownRemarks.map((r, i) => (
            <li key={i} className="text-start">
              <p className="text-sm text-white break-words" dir="auto">{r.text}</p>
              <p className="text-xs text-[var(--ordium-subtle)] mt-0.5">{[r.by, r.station].filter(Boolean).join(' · ')}{r.at ? `${r.by || r.station ? ' · ' : ''}${fmt(r.at)}` : ''}</p>
            </li>))}</ul>
          {remarks.length > 2 && <button type="button" onClick={() => setShowAllRemarks(v => !v)} aria-expanded={showAllRemarks} className="mt-3 inline-flex items-center min-h-11 text-sm text-[var(--ordium-signal)] focus:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ordium-signal)] rounded-lg">{showAllRemarks ? t('shipping.drawer.show_less', 'عرض أقل') : `${t('shipping.drawer.show_all', 'عرض الكل')} (${remarks.length})`}</button>}
        </section>
      )}

      {/* ORDIUM log */}
      <section className="dashboard-panel p-4">
        {hasCarrierTimeline ? (
          <button type="button" onClick={() => setShowOrdium(v => !v)} aria-expanded={showOrdium} className="flex w-full items-center justify-between gap-2 min-h-11 text-start focus:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ordium-signal)] rounded-lg">
            <h4 className="text-sm font-semibold text-white">{t('shipping.drawer.ordium_log', 'سجل ORDIUM')}</h4>
            <ChevronDown className={`w-4 h-4 text-[var(--ordium-muted)] transition-transform duration-200 ${showOrdium ? 'rotate-180' : ''}`} aria-hidden="true" />
          </button>
        ) : <h4 className="text-sm font-semibold text-white mb-3">{t('shipping.drawer.log', 'سجل التتبع')}</h4>}
        {(!hasCarrierTimeline || showOrdium) && (
          <div className={hasCarrierTimeline ? 'mt-3' : ''}>
            {loading ? <LoadingState message={t('common.loading', 'جارٍ التحميل…')} className="!p-6" />
              : events.length === 0 ? <p className="text-xs text-[var(--ordium-muted)]">{t('shipping.drawer.log_empty', 'لا توجد أحداث تتبع بعد.')}</p>
              : <ul className="space-y-3">{events.map(ev => (
                <li key={ev.id} className="flex items-start justify-between gap-3 text-start">
                  <div className="min-w-0"><div className="text-sm text-white">{t(`shipping.status.${ev.status}`, ev.raw_status ?? ev.status)}</div>{ev.location && <div className="text-xs text-[var(--ordium-muted)]" dir="auto">{ev.location}</div>}{ev.source && <div className="text-xs text-[var(--ordium-subtle)]">{t(`shipping.drawer.event_source_${ev.source}`, ev.source)}</div>}</div>
                  <time dateTime={ev.occurred_at} className="text-xs tabular-nums text-[var(--ordium-subtle)] shrink-0">{fmt(ev.occurred_at)}</time>
                </li>))}</ul>}
            <p className="text-xs text-[var(--ordium-subtle)] mt-4">{t('shipping.drawer.last_sync', 'آخر تحديث')}: {fmt(s.updated_at)}</p>
          </div>
        )}
      </section>

      {/* Parcel facts */}
      <section className="dashboard-panel p-4">
        <h4 className="text-sm font-semibold text-white mb-3">{t('shipping.drawer.parcel', 'الطرد')}</h4>
        <dl className="grid grid-cols-1 sm:grid-cols-2 gap-x-6 gap-y-3">
          {facts.map(([k, v]) => <div key={k} className="min-w-0"><dt className="text-xs text-[var(--ordium-muted)]">{k}</dt><dd className="text-sm text-white break-words">{v}</dd></div>)}
        </dl>
        {itemsList.length > 0 && <ul className="mt-4 pt-3 border-t border-white/5 space-y-1">{itemsList.map((it, i) => <li key={i} className="flex justify-between gap-3 text-xs text-[var(--ordium-muted)]"><span className="truncate" dir="auto">{it.product_name}</span><span className="tabular-nums" dir="ltr">×{it.quantity}</span></li>)}</ul>}
      </section>

      <section className="dashboard-panel p-4">
        <h4 className="text-sm font-semibold text-white mb-2">{t('shipping.drawer.decision', 'قرار Ordium')}</h4>
        <p className="text-sm text-[var(--ordium-muted)] leading-relaxed">
          {s.hold_reason ? t(`shipping.hold.${s.hold_reason}`, s.hold_reason)
            : s.fulfillment === 'merchant' ? t('shipping.drawer.decision_merchant', 'خرج الطلب من مخزونك وأُرسل إلى شركة التوصيل بعد قبوله.')
            : t('shipping.drawer.decision_carrier', 'قُبل الطلب وأُرسل تلقائيًا من مستودع شركة التوصيل.')}
        </p>
        <p className="text-xs text-[var(--ordium-subtle)] mt-2">{t('shipping.drawer.decision_note', 'عند التسليم أو الإرجاع تُسجَّل النتيجة تلقائيًا وتُستعمل لتحسين التقييم.')}</p>
      </section>

      <Modal isOpen={confirmCancel} onClose={() => setConfirmCancel(false)} title={t('shipping.cancel_modal.title', 'إلغاء الشحنة؟')} description={t('shipping.cancel_modal.desc', 'سيُطلب من شركة التوصيل إلغاء هذا الطرد. لا يمكن التراجع عن ذلك.')}>
        <div className="flex flex-wrap justify-end gap-2">
          <Button variant="outline" size="md" onClick={() => setConfirmCancel(false)}>{t('shipping.cancel_modal.keep', 'إبقاء الشحنة')}</Button>
          <Button variant="danger" size="md" isLoading={busy === 'cancel'} onClick={() => void doCancel()}>{t('shipping.cancel_modal.confirm', 'نعم، ألغِ الشحنة')}</Button>
        </div>
      </Modal>
    </Drawer>
  );
};
