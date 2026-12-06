/** ORDIUM store analytics: every number comes from GET /analytics/report. */
import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { InfoTip } from '../common/InfoTip';
import { AlertTriangle, ArrowRight, ArrowLeft, Info, RefreshCw, TrendingUp, X } from 'lucide-react';
import { Environment, Store } from '../../lib/api/types';
import { AnalyticsFilters, AnalyticsPreset, AnalyticsReport, AnalyticsSection, Granularity, fetchAnalyticsReport, setOrdersDrilldown } from '../../lib/api/analytics';
import { useLanguage } from '../../i18n/LanguageContext';
import { MetricCard } from '../common/MetricCard';
import { EmptyState } from '../common/EmptyState';
import { Button } from '../common/Button';
import { riskSignalLabel } from '../../lib/riskSignals';
import { resolveWilaya } from './wilaya';
import { BarList, Heatmap, Histogram, StackedBar, TrendChart } from './analytics/charts';
import type { DashboardRoute } from './DashboardLayout';
import { OrderConfirmationMetrics } from './OrderConfirmationMetrics';
import { usePermissions } from '../../lib/permissions';
import { AgentPerformance } from './analytics/AgentPerformance';
import { CancelReasons } from './analytics/CancelReasons';

type Tab = 'overview' | 'orders' | 'confirmation' | 'shipping' | 'risk' | 'customers' | 'products' | 'geography';
const TABS: Tab[] = ['overview', 'orders', 'confirmation', 'shipping', 'risk', 'customers', 'products', 'geography'];
const PRESETS: AnalyticsPreset[] = ['today', 'yesterday', 'last_7_days', 'last_30_days', 'last_90_days', 'this_month', 'previous_month', 'custom'];
const TAB_SECTIONS: Record<Tab, AnalyticsSection[]> = {
  overview: ['overview', 'insights'], orders: ['orders'], confirmation: ['confirmation'], shipping: ['shipping'],
  risk: ['risk'], customers: ['customers'], products: ['products', 'inventory'], geography: ['geography'],
};
const C = { a: 'var(--ordium-accent)', b: 'var(--ordium-signal)', good: 'var(--ordium-success)', warn: 'var(--ordium-warning)', bad: 'var(--ordium-danger)', mute: 'rgba(148,163,184,.45)' };
const STATUS_COLOR: Record<string, string> = { pending: C.mute, confirmed: C.b, shipped: C.a, delivered: C.good, cancelled: C.warn, returned: C.bad };

interface AnalyticsViewProps { stores: Store[]; selectedStoreId: string | null; environment: Environment; onNavigate: (route: DashboardRoute) => void }

export const AnalyticsView: React.FC<AnalyticsViewProps> = ({ stores, selectedStoreId, environment, onNavigate }) => {
  const { t, language, isRTL } = useLanguage();
  const access = usePermissions();
  const tx = useCallback((key: string, vars?: Record<string, string | number>) => {
    let text = t(`analytics.${key}`, key);
    if (vars) for (const [k, v] of Object.entries(vars)) text = text.split(`{${k}}`).join(String(v));
    return text;
  }, [t]);
  const locale = language === 'ar' ? 'ar-DZ' : language === 'fr' ? 'fr-FR' : 'en-GB';
  const Arrow = isRTL ? ArrowLeft : ArrowRight;

  const [filters, setFilters] = useState<AnalyticsFilters>({ preset: 'last_30_days', granularity: 'auto', storeId: selectedStoreId });
  const [draftRange, setDraftRange] = useState({ from: '', to: '' });
  const [customOpen, setCustomOpen] = useState(false);
  const [tab, setTab] = useState<Tab>('overview');
  const [report, setReport] = useState<AnalyticsReport | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [reloadKey, setReloadKey] = useState(0);
  const [chartMetric, setChartMetric] = useState('total_orders');
  const [knownSources, setKnownSources] = useState<string[]>([]);
  const [knownCarriers, setKnownCarriers] = useState<{ id: string; name: string }[]>([]);
  const [productName, setProductName] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    const sections = Array.from(new Set<AnalyticsSection>(['overview', 'insights', ...TAB_SECTIONS[tab]]));
    setLoading(true); setError(null);
    fetchAnalyticsReport(sections, filters).then(data => {
      if (!active) return;
      setReport(data);
      if (data.orders?.by_source) setKnownSources(prev => Array.from(new Set([...prev, ...data.orders.by_source.map((s: any) => s.source)])));
      if (data.shipping?.carriers) setKnownCarriers(prev => {
        const map = new Map(prev.map(c => [c.id, c.name]));
        data.shipping.carriers.forEach((c: any) => { if (c.carrier_account_id) map.set(c.carrier_account_id, c.name || c.carrier_code); });
        return [...map.entries()].map(([id, name]) => ({ id, name }));
      });
    }).catch(err => { if (active) setError(err?.message || 'error'); })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [filters, tab, reloadKey]);

  // ---------------------------------------------------------------- format
  const nf = useMemo(() => new Intl.NumberFormat(locale, { maximumFractionDigits: 1 }), [locale]);
  const num = (v: number | null | undefined) => v === null || v === undefined ? '—' : nf.format(v);
  const pct = (v: number | null | undefined) => v === null || v === undefined ? '—' : `${nf.format(v)}%`;
  const money = (v: number | null | undefined, currency?: string | null) => {
    if (v === null || v === undefined) return '—';
    const compact = Math.abs(v) >= 100000 ? new Intl.NumberFormat(locale, { notation: 'compact', maximumFractionDigits: 1 }).format(v) : new Intl.NumberFormat(locale, { maximumFractionDigits: 0 }).format(v);
    return currency ? `${compact} ${currency}` : compact;
  };
  const duration = (seconds: number | null | undefined) => {
    if (seconds === null || seconds === undefined) return '—';
    if (seconds < 3600) return tx('unit.minutes', { n: nf.format(Math.round(seconds / 60)) });
    if (seconds < 86400 * 2) return tx('unit.hours', { n: nf.format(Math.round(seconds / 360) / 10) });
    return tx('unit.days', { n: nf.format(Math.round(seconds / 8640) / 10) });
  };
  const granularity = report?.meta.granularity ?? 'day';
  const fmtBucket = (bucket: string) => {
    const [d, time] = bucket.split('T');
    const [y, m, day] = d.split('-').map(Number);
    const date = new Date(Date.UTC(y, m - 1, day, Number(time?.slice(0, 2) || 0)));
    const opts: Intl.DateTimeFormatOptions = granularity === 'hour' ? { hour: '2-digit', minute: '2-digit', timeZone: 'UTC' }
      : granularity === 'month' ? { month: 'short', year: '2-digit', timeZone: 'UTC' } : { day: 'numeric', month: 'short', timeZone: 'UTC' };
    return new Intl.DateTimeFormat(locale, opts).format(date);
  };
  const fmtDate = (iso: string) => new Intl.DateTimeFormat(locale, { day: 'numeric', month: 'short', year: 'numeric', timeZone: 'UTC' }).format(new Date(`${iso}T00:00:00Z`));
  const dayLabels = useMemo(() => Array.from({ length: 7 }, (_, i) => new Intl.DateTimeFormat(locale, { weekday: 'short', timeZone: 'UTC' }).format(new Date(Date.UTC(2024, 0, 1 + i)))), [locale]);
  const statusLabel = (s: string) => tx(`status.${s}`);
  const decisionLabel = (d: string) => tx(`decision.${d}`);
  const wilayaLabel = (code: string) => code === 'unknown' ? tx('geo.unknown') : (resolveWilaya(code, language) ?? code);

  // ---------------------------------------------------------- drill-down
  const meta = report?.meta;
  const openOrders = (opts: { status?: string; decision?: string; label: string }) => {
    if (!meta) return;
    setOrdersDrilldown({ ...opts, source: filters.source, createdFrom: meta.period.start, createdTo: meta.period.end,
      label: `${opts.label} · ${fmtDate(meta.period.start_local)} – ${fmtDate(meta.period.end_local)}` });
    onNavigate('orders');
  };
  const drillHint = filters.storeId === null ? tx('drill.current_store_only') : undefined;

  const update = (patch: Partial<AnalyticsFilters>) => setFilters(prev => ({ ...prev, ...patch }));
  const storeName = filters.storeId ? stores.find(s => s.id === filters.storeId)?.name : null;

  // ----------------------------------------------------------- pieces
  const Panel: React.FC<{ title: string; hint?: string; action?: React.ReactNode; children: React.ReactNode; className?: string }> = ({ title, hint, action, children, className = '' }) => (
    <section className={`dashboard-panel p-4 sm:p-5 ${className}`}>
      <div className="flex flex-wrap items-start justify-between gap-2 pb-3 mb-3 border-b border-white/5">
        <div className="min-w-0">
          <h3 className="text-base font-semibold text-[var(--ordium-text)]">{title}</h3>
          {hint && <p className="mt-1 text-xs text-[var(--ordium-subtle,#8291a7)] leading-relaxed">{hint}</p>}
        </div>
        {action}
      </div>
      {children}
    </section>
  );
  const Definition: React.FC<{ k: string }> = ({ k }) => (
    <span className="ms-1"><InfoTip text={tx(`def.${k}`)} /></span>
  );
  const ViewOrders: React.FC<{ status?: string; decision?: string; label: string }> = props => (
    <button type="button" onClick={() => openOrders(props)} title={drillHint} className="min-h-11 inline-flex items-center gap-1 text-xs font-semibold text-[var(--ordium-signal)] hover:underline underline-offset-4">{tx('drill.view_orders')} <Arrow className="w-3.5 h-3.5" /></button>
  );

  type Kpi = { key: string; value: string; delta?: number | null; deltaKind?: 'pct' | 'pp'; goodWhenUp?: boolean; subtitle?: string; def?: string; onClick?: () => void; active?: boolean };
  const KpiCard: React.FC<{ kpi: Kpi }> = ({ kpi }) => {
    const d = kpi.delta;
    const change = d === null || d === undefined ? undefined : {
      value: `${d > 0 ? '+' : ''}${nf.format(d)}${kpi.deltaKind === 'pp' ? ` ${tx('unit.pp')}` : '%'}`,
      trend: (d > 0 ? 'up' : d < 0 ? 'down' : 'neutral') as 'up' | 'down' | 'neutral',
      tone: (d === 0 || kpi.goodWhenUp === undefined ? 'neutral' : (d > 0) === kpi.goodWhenUp ? 'good' : 'bad') as 'good' | 'bad' | 'neutral',
    };
    const title = <>{tx(`kpi.${kpi.key}`)}{kpi.def && <Definition k={kpi.def} />}</>;
    const card = <MetricCard title={title} value={kpi.value} change={change} subtitle={kpi.subtitle ?? (change ? tx('vs_previous') : undefined)} className={kpi.active ? 'ring-1 ring-[var(--ordium-accent)]' : ''} />;
    return kpi.onClick ? <button type="button" onClick={kpi.onClick} aria-pressed={kpi.active} className="text-start rounded-2xl focus-visible:outline-2">{card}</button> : card;
  };
  const KpiGrid: React.FC<{ items: Kpi[] }> = ({ items }) => <div className="grid grid-cols-2 md:grid-cols-3 xl:grid-cols-4 gap-3">{items.map(k => <KpiCard key={k.key} kpi={k} />)}</div>;
  const LowSample: React.FC<{ n: number | undefined }> = ({ n }) => n !== undefined && meta && n < meta.min_sample ? <p className="text-xs text-[var(--ordium-warning)] mt-2">{tx('low_sample', { n: num(n), min: meta.min_sample })}</p> : null;
  const Unavailable: React.FC<{ k: string }> = ({ k }) => <p className="text-xs text-[var(--ordium-subtle,#8291a7)] flex gap-1.5"><Info className="w-3.5 h-3.5 shrink-0 mt-0.5" />{tx(`unavailable.${k}`)}</p>;

  // ------------------------------------------------------------- tabs
  const renderOverview = () => {
    const ov = report?.overview; if (!ov) return null;
    const m = ov.metrics; const cur = ov.primary_currency;
    const chartable: Record<string, { key: string; money?: boolean; rate?: boolean }> = {
      total_orders: { key: 'orders' }, new_orders: { key: 'pending' }, confirmed_orders: { key: 'confirmed' }, shipped_orders: { key: 'shipped' },
      delivered_orders: { key: 'delivered' }, returned_orders: { key: 'returned' }, cancelled_orders: { key: 'cancelled' }, pending_orders: { key: 'pending' },
      primary_value: { key: 'value', money: true }, aov: { key: 'aov', money: true }, delivery_success_rate: { key: 'delivery_success_rate', rate: true },
      cancellation_rate: { key: 'cancellation_rate', rate: true },
    };
    const sel = chartable[chartMetric] ?? chartable.total_orders;
    const pick = (key: string) => chartable[key] ? () => setChartMetric(key) : undefined;
    const count = (key: string, goodWhenUp?: boolean, def?: string): Kpi => ({ key, value: num(m[key].value), delta: m[key].change_pct, deltaKind: 'pct', goodWhenUp, def, onClick: pick(key), active: chartMetric === key });
    const value = (key: string, def: string): Kpi => ({ key, value: money(m[key].value, cur), delta: m[key].change_pct, deltaKind: 'pct', goodWhenUp: true, def, onClick: pick(key), active: chartMetric === key });
    const rateK = (key: string, goodWhenUp: boolean, def: string): Kpi => ({ key, value: pct(m[key].value), delta: m[key].change_pp, deltaKind: 'pp', goodWhenUp, def, onClick: pick(key), active: chartMetric === key,
      subtitle: m[key].sample !== undefined ? tx('based_on', { n: num(m[key].sample) }) : undefined });
    const att = ov.attention;
    const statusDrill: Record<string, string> = { new_orders: 'pending', pending_orders: 'pending', confirmed_orders: 'confirmed', shipped_orders: 'shipped', delivered_orders: 'delivered', returned_orders: 'returned', cancelled_orders: 'cancelled' };
    return (
      <div className="space-y-6">
        {ov.mixed_currencies && <p className="settings-note"><Info className="w-4 h-4 shrink-0" />{tx('mixed_currency', { currency: cur, list: ov.currencies.join(', ') })}</p>}
        <div>
          <h3 className="text-sm font-semibold text-[var(--ordium-muted)] mb-3">{tx('group.volume')}</h3>
          <KpiGrid items={[count('total_orders', true, 'total_orders'), count('new_orders', undefined, 'new_orders'), count('awaiting_confirmation', undefined, 'awaiting_confirmation'), count('confirmed_orders', true),
            count('shipped_orders', true), count('delivered_orders', true), count('returned_orders', false), count('cancelled_orders', false)]} />
        </div>
        <div>
          <h3 className="text-sm font-semibold text-[var(--ordium-muted)] mb-3">{tx('group.value_rates')}</h3>
          <KpiGrid items={[value('primary_value', 'total_value'), value('primary_delivered_value', 'delivered_value'), value('aov', 'aov'), value('delivered_aov', 'delivered_aov'),
            rateK('delivery_success_rate', true, 'order_delivery_rate'), rateK('confirmation_rate', true, 'confirmation_rate'), rateK('cancellation_rate', false, 'cancellation_rate'), rateK('return_rate', false, 'order_return_rate')]} />
        </div>
        <Panel title={tx('chart.evolution', { metric: tx(`kpi.${chartMetric in chartable ? chartMetric : 'total_orders'}`) })} hint={tx('chart.evolution_hint')}
          action={statusDrill[chartMetric] ? <ViewOrders status={statusDrill[chartMetric]} label={tx(`kpi.${chartMetric}`)} /> : chartMetric === 'total_orders' ? <ViewOrders label={tx('kpi.total_orders')} /> : undefined}>
          <TrendChart points={ov.series} series={[{ key: sel.key, label: tx(`kpi.${chartMetric}`), color: C.a }]} variant={sel.rate || sel.key === 'aov' ? 'line' : 'bar'}
            formatValue={v => sel.money ? money(v) : sel.rate ? pct(v) : num(v)} formatBucket={fmtBucket} ariaLabel={tx(`kpi.${chartMetric}`)} maxValue={sel.rate ? 100 : undefined} />
        </Panel>
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
          <Panel title={tx('attention.title')} hint={tx('attention.hint')}>
            <ul className="divide-y divide-white/5">
              {[{ k: 'stale_pending_confirmation', n: att.stale_pending_confirmation, go: () => openOrders({ status: 'pending', label: tx('attention.stale_pending_confirmation', { h: att.stale_threshold_hours }) }) },
                { k: 'pending_risk_review', n: att.pending_risk_review, go: () => onNavigate('shipping/pending') },
                { k: 'dispatch_failed', n: att.dispatch_failed, go: () => onNavigate('shipping/shipments') },
                { k: 'held_shipments', n: att.held_shipments, go: () => onNavigate('shipping/pending') }].map(row => (
                <li key={row.k}><button type="button" onClick={row.go} className="w-full min-h-12 flex items-center justify-between gap-3 py-2 text-start hover:bg-white/[0.02] rounded-lg">
                  <span className="text-sm text-[var(--ordium-text)]">{tx(`attention.${row.k}`, { h: att.stale_threshold_hours })}</span>
                  <span className={`font-mono text-sm tabular-nums ${row.n ? 'text-[var(--ordium-warning)]' : 'text-[var(--ordium-muted)]'}`}>{num(row.n)}</span>
                </button></li>
              ))}
            </ul>
          </Panel>
          <Panel title={tx('orders.by_status')} action={<ViewOrders label={tx('kpi.total_orders')} />}>
            <StackedBar parts={Object.entries(ov.status_counts as Record<string, number>).map(([s, v]) => ({ key: s, label: statusLabel(s), value: v, color: STATUS_COLOR[s], onClick: () => openOrders({ status: s, label: statusLabel(s) }) }))} format={num} />
            {ov.total_value?.length > 1 && <ul className="mt-4 text-xs text-[var(--ordium-muted)] space-y-1">{ov.total_value.map((mv: any) => <li key={mv.currency}>{tx('value_in', { currency: mv.currency })}: <span className="font-mono text-white">{money(mv.amount, mv.currency)}</span></li>)}</ul>}
          </Panel>
        </div>
      </div>
    );
  };

  const renderOrders = () => {
    const o = report?.orders; if (!o) return null;
    const cur = report?.overview?.primary_currency;
    const nr = o.new_vs_repeat;
    return (
      <div className="space-y-6">
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
          <Panel title={tx('orders.volume_over_time')}><TrendChart points={o.series} series={[{ key: 'orders', label: tx('kpi.total_orders'), color: C.a }]} variant="bar" formatValue={num} formatBucket={fmtBucket} ariaLabel={tx('orders.volume_over_time')} /></Panel>
          <Panel title={tx('orders.aov_over_time')} hint={tx('def.aov')}><TrendChart points={o.series} series={[{ key: 'aov', label: tx('kpi.aov'), color: C.b }]} formatValue={v => money(v)} formatBucket={fmtBucket} ariaLabel={tx('orders.aov_over_time')} /></Panel>
        </div>
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
          <Panel title={tx('orders.funnel')} hint={tx('orders.funnel_hint')}>
            <BarList emptyText={tx('empty')} rows={o.funnel.map((f: any) => ({ key: f.stage, label: tx(`funnel.${f.stage}`), value: f.orders, display: `${num(f.orders)} · ${pct(o.funnel[0].orders ? Math.round(f.orders / o.funnel[0].orders * 1000) / 10 : null)}` }))} />
            <p className="mt-3 text-xs text-[var(--ordium-muted)]">{tx('orders.lost', { cancelled: num(o.lost.cancelled), returned: num(o.lost.returned) })}</p>
          </Panel>
          <Panel title={tx('orders.by_decision')} hint={tx('risk.disclaimer')}>
            <StackedBar format={num} parts={(['allow', 'review', 'reject', 'not_evaluated'] as const).map(d => ({ key: d, label: decisionLabel(d), value: o.by_decision[d], color: d === 'allow' ? C.good : d === 'review' ? C.warn : d === 'reject' ? C.bad : C.mute,
              onClick: d !== 'not_evaluated' ? () => openOrders({ decision: d, label: decisionLabel(d) }) : undefined }))} />
          </Panel>
        </div>
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
          <Panel title={tx('orders.by_source')} hint={tx('unavailable.acquisition_channel')}>
            <BarList emptyText={tx('empty')} rows={o.by_source.map((s: any) => ({ key: s.source, label: s.source, value: s.orders, display: num(s.orders), sub: tx('orders.source_sub', { rate: pct(s.delivery_success_rate), cancelled: num(s.cancelled) }), onClick: () => update({ source: s.source }) }))} />
          </Panel>
          {o.by_store.length > 0 ? (
            <Panel title={tx('orders.by_store')}>
              <BarList emptyText={tx('empty')} rows={o.by_store.map((s: any) => ({ key: s.store_id ?? 'none', label: s.name ?? tx('orders.no_store'), value: s.orders, display: num(s.orders), sub: `${tx('kpi.delivery_success_rate')}: ${pct(s.delivery_success_rate)}`, onClick: s.store_id ? () => update({ storeId: s.store_id }) : undefined }))} />
            </Panel>
          ) : (
            <Panel title={tx('orders.value_distribution')} hint={cur ? tx('in_currency', { currency: cur }) : undefined}>
              <Histogram ariaLabel={tx('orders.value_distribution')} bins={o.value_distribution.map((b: any) => ({ label: b.max ? `${money(b.min)}–${money(b.max)}` : `${money(b.min)}+`, value: b.orders }))} />
            </Panel>
          )}
        </div>
        {o.by_store.length > 0 && (
          <Panel title={tx('orders.value_distribution')} hint={cur ? tx('in_currency', { currency: cur }) : undefined}>
            <Histogram ariaLabel={tx('orders.value_distribution')} bins={o.value_distribution.map((b: any) => ({ label: b.max ? `${money(b.min)}–${money(b.max)}` : `${money(b.min)}+`, value: b.orders }))} />
          </Panel>
        )}
        <div className="grid grid-cols-1 lg:grid-cols-12 gap-6">
          <Panel className="lg:col-span-7" title={tx('orders.peak')} hint={o.peak_weekday ? tx('orders.peak_hint', { day: dayLabels[o.peak_weekday - 1], hour: o.peak_hour }) : undefined}>
            <Heatmap grid={o.heatmap} dayLabels={dayLabels} ariaLabel={tx('orders.peak')} cellLabel={(d, h, v) => tx('orders.cell', { day: d, hour: h, n: num(v) })} />
          </Panel>
          <Panel className="lg:col-span-5" title={tx('orders.new_vs_repeat')} hint={tx('orders.new_vs_repeat_hint')}>
            <StackedBar format={num} parts={[{ key: 'new', label: tx('customers.new_orders'), value: nr.new, color: C.a }, { key: 'repeat', label: tx('customers.repeat_orders'), value: nr.repeat, color: C.b }, { key: 'unknown', label: tx('customers.unknown'), value: nr.unknown, color: C.mute }]} />
            <div className="mt-4"><TrendChart points={o.new_vs_repeat_series} series={[{ key: 'new', label: tx('customers.new_orders'), color: C.a }, { key: 'repeat', label: tx('customers.repeat_orders'), color: C.b }]} formatValue={num} formatBucket={fmtBucket} height={150} ariaLabel={tx('orders.new_vs_repeat')} /></div>
          </Panel>
        </div>
      </div>
    );
  };

  const renderConfirmation = () => {
    const c = report?.confirmation; if (!c) return null;
    const w = c.waiting_too_long;
    return (
      <div className="space-y-6">
        <KpiGrid items={[
          { key: 'requiring_confirmation', value: num(c.requiring_confirmation) },
          { key: 'confirmed', value: num(c.confirmed), onClick: () => openOrders({ status: 'confirmed', label: tx('kpi.confirmed') }) },
          { key: 'rejected', value: num(c.rejected), onClick: () => openOrders({ status: 'cancelled', label: tx('kpi.rejected') }) },
          { key: 'unresolved', value: num(c.unresolved), def: 'awaiting_confirmation' },
          { key: 'untouched_pending', value: num(c.untouched_pending), def: 'new_orders', onClick: () => openOrders({ status: 'pending', label: tx('kpi.untouched_pending') }) },
          { key: 'confirmation_rate', value: pct(c.confirmation_rate), delta: c.change.confirmation_rate_pp, deltaKind: 'pp', goodWhenUp: true, def: 'confirmation_rate', subtitle: tx('based_on', { n: num(c.decided) }) },
          { key: 'failure_rate', value: pct(c.failure_rate), def: 'confirmation_rate' },
          { key: 'time_to_confirmation', value: duration(c.avg_seconds_to_confirmation), delta: c.change.avg_seconds_to_confirmation_pct, deltaKind: 'pct', goodWhenUp: false, def: 'time_to_confirmation', subtitle: tx('based_on', { n: num(c.timed_confirmations) }) },
        ]} />
        <LowSample n={c.decided} />
        <Panel title={tx('confirmation.over_time')}>
          <TrendChart points={c.series} variant="bar" series={[{ key: 'confirmed', label: tx('kpi.confirmed'), color: C.a }, { key: 'rejected', label: tx('kpi.rejected'), color: C.b }]} formatValue={num} formatBucket={fmtBucket} ariaLabel={tx('confirmation.over_time')} />
        </Panel>
        <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
          <Panel title={tx('confirmation.by_channel')}>
            <BarList emptyText={tx('empty')} rows={c.by_channel.map((ch: any) => ({ key: ch.channel, label: tx(`channel.${ch.channel}`), value: ch.confirmed + ch.rejected, display: pct(ch.confirmation_rate), sub: tx('confirmation.channel_sub', { c: num(ch.confirmed), r: num(ch.rejected) }) }))} />
          </Panel>
          <Panel title={tx('confirmation.attempt_outcomes')} hint={c.average_attempts_per_order ? tx('confirmation.avg_attempts', { n: num(c.average_attempts_per_order) }) : undefined}>
            <BarList emptyText={tx('empty')} rows={Object.entries(c.attempt_outcomes as Record<string, number>).sort((a, b) => b[1] - a[1]).map(([k, v]) => ({ key: k, label: tx(`attempt.${k}`), value: v }))} />
          </Panel>
          <Panel title={tx('confirmation.waiting')} hint={tx('confirmation.waiting_hint', { h: w.threshold_hours })} action={w.total ? <ViewOrders status="pending" label={tx('confirmation.waiting')} /> : undefined}>
            <BarList emptyText={tx('confirmation.none_waiting')} max={Math.max(1, w['24_48h'], w['48_72h'], w.over_72h)} rows={w.total ? (['24_48h', '48_72h', 'over_72h'] as const).map(k => ({ key: k, label: tx(`age.${k}`), value: w[k], color: k === 'over_72h' ? C.bad : C.warn })) : []} />
          </Panel>
        </div>
      </div>
    );
  };

  const renderShipping = () => {
    const s = report?.shipping; if (!s) return null;
    const carriers = [...s.carriers].sort((a: any, b: any) => (b.delivery_success_rate ?? -1) - (a.delivery_success_rate ?? -1));
    return (
      <div className="space-y-6">
        <KpiGrid items={[
          { key: 'shipments', value: num(s.total), delta: s.change.total_pct, deltaKind: 'pct' },
          { key: 'awaiting_dispatch', value: num(s.awaiting_dispatch), onClick: () => onNavigate('shipping/shipments') },
          { key: 'in_transit', value: num(s.in_transit), subtitle: s.stale_in_transit ? tx('shipping.stale', { n: num(s.stale_in_transit), d: s.stale_transit_days }) : undefined, onClick: () => onNavigate('shipping/shipments') },
          { key: 'delivered', value: num(s.delivered) },
          { key: 'returned', value: num(s.returned), subtitle: s.returning ? tx('shipping.returning', { n: num(s.returning) }) : undefined },
          { key: 'dispatch_failed', value: num(s.dispatch_failed), onClick: () => onNavigate('shipping/shipments') },
          { key: 'delivery_success_rate', value: pct(s.delivery_success_rate), delta: s.change.delivery_success_rate_pp, deltaKind: 'pp', goodWhenUp: true, def: 'shipment_delivery_rate', subtitle: tx('based_on', { n: num(s.terminal) }) },
          { key: 'return_rate', value: pct(s.return_rate), delta: s.change.return_rate_pp, deltaKind: 'pp', goodWhenUp: false, def: 'shipment_return_rate' },
          { key: 'dispatch_to_delivery', value: duration(s.avg_dispatch_to_delivery_seconds), delta: s.change.avg_dispatch_to_delivery_pct, deltaKind: 'pct', goodWhenUp: false, def: 'dispatch_to_delivery', subtitle: tx('based_on', { n: num(s.timed_deliveries) }) },
          { key: 'order_to_delivery', value: duration(s.avg_order_to_delivery_seconds), def: 'order_to_delivery' },
          { key: 'confirmation_to_dispatch', value: duration(s.avg_confirmation_to_dispatch_seconds), def: 'confirmation_to_dispatch', subtitle: tx('based_on', { n: num(s.timed_dispatches) }) },
        ]} />
        <LowSample n={s.terminal} />
        <Panel title={tx('shipping.over_time')} hint={tx('shipping.over_time_hint')}>
          <TrendChart points={s.series} variant="bar" series={[{ key: 'delivered', label: tx('kpi.delivered'), color: C.a }, { key: 'returned', label: tx('kpi.returned'), color: C.b }]} formatValue={num} formatBucket={fmtBucket} ariaLabel={tx('shipping.over_time')} />
        </Panel>
        <Panel title={tx('shipping.carriers')} hint={tx('shipping.carriers_hint')}>
          {carriers.length === 0 ? <p className="py-6 text-center text-sm text-[var(--ordium-muted)]">{tx('empty')}</p> : (
            <div className="overflow-x-auto" tabIndex={0}>
              <table className="w-full text-sm">
                <thead><tr className="text-xs text-[var(--ordium-muted)] border-b border-white/5">
                  {['carrier', 'shipments', 'delivered', 'returned', 'in_transit', 'delivery_rate', 'return_rate', 'avg_transit'].map(h => <th key={h} className="py-2 px-3 text-start font-medium whitespace-nowrap">{tx(`table.${h}`)}</th>)}
                </tr></thead>
                <tbody className="divide-y divide-white/5">
                  {carriers.map((c: any, i: number) => (
                    <tr key={c.carrier_account_id ?? c.fulfillment}>
                      <td className="py-2.5 px-3 text-white">{c.name ?? (c.fulfillment === 'merchant' ? tx('shipping.self_delivery') : tx('shipping.no_carrier'))}{i === 0 && !c.low_sample && c.delivery_success_rate !== null && <span className="ms-2 text-xs rounded-full px-2 py-0.5 bg-[var(--ordium-success)]/15 text-[var(--ordium-success)]">{tx('shipping.best')}</span>}{c.low_sample && <span className="ms-2 text-xs text-[var(--ordium-warning)]">{tx('shipping.low_sample')}</span>}</td>
                      <td className="py-2.5 px-3 font-mono tabular-nums">{num(c.shipments)}</td>
                      <td className="py-2.5 px-3 font-mono tabular-nums">{num(c.delivered)}</td>
                      <td className="py-2.5 px-3 font-mono tabular-nums">{num(c.returned)}</td>
                      <td className="py-2.5 px-3 font-mono tabular-nums">{num(c.in_transit)}</td>
                      <td className="py-2.5 px-3 font-mono tabular-nums text-white">{pct(c.delivery_success_rate)}</td>
                      <td className="py-2.5 px-3 font-mono tabular-nums">{pct(c.return_rate)}</td>
                      <td className="py-2.5 px-3 font-mono tabular-nums">{duration(c.avg_dispatch_to_delivery_seconds)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          {carriers.length > 0 && <div className="mt-3 flex flex-wrap gap-2">{carriers.filter((c: any) => c.carrier_account_id).map((c: any) => <button key={c.carrier_account_id} type="button" onClick={() => update({ carrierAccountId: c.carrier_account_id })} className="min-h-11 text-xs rounded-lg border border-white/10 px-3 hover:border-white/25">{tx('shipping.filter_carrier', { name: c.name })}</button>)}</div>}
        </Panel>
        <div className="space-y-2"><Unavailable k="shipping_costs" /><Unavailable k="delayed_shipments" /></div>
      </div>
    );
  };

  const renderRisk = () => {
    const r = report?.risk; if (!r) return null;
    const statuses = ['pending', 'confirmed', 'shipped', 'delivered', 'returned', 'cancelled'];
    return (
      <div className="space-y-6">
        <p className="settings-note"><AlertTriangle className="w-4 h-4 shrink-0" />{tx('risk.disclaimer')}</p>
        <KpiGrid items={[
          { key: 'evaluated', value: num(r.evaluated) },
          { key: 'avg_score', value: r.avg_score === null ? '—' : `${num(r.avg_score)} / 100` },
          { key: 'high_risk', value: num(r.levels.high), subtitle: tx('risk.level_hint', { min: r.thresholds.reject }), def: 'risk_levels' },
          { key: 'medium_risk', value: num(r.levels.medium), subtitle: tx('risk.level_range', { min: r.thresholds.review, max: r.thresholds.reject - 1 }), def: 'risk_levels' },
          { key: 'low_risk', value: num(r.levels.low), subtitle: tx('risk.level_below', { max: r.thresholds.review }), def: 'risk_levels' },
          { key: 'decision_allow', value: `${num(r.decisions.allow)} · ${pct(r.decision_rates.allow)}`, onClick: () => openOrders({ decision: 'allow', label: decisionLabel('allow') }) },
          { key: 'decision_review', value: `${num(r.decisions.review)} · ${pct(r.decision_rates.review)}`, onClick: () => openOrders({ decision: 'review', label: decisionLabel('review') }) },
          { key: 'decision_reject', value: `${num(r.decisions.reject)} · ${pct(r.decision_rates.reject)}`, onClick: () => openOrders({ decision: 'reject', label: decisionLabel('reject') }) },
        ]} />
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
          <Panel title={tx('risk.over_time')}>
            <TrendChart points={r.series} series={[{ key: 'review', label: decisionLabel('review'), color: C.a }, { key: 'reject', label: decisionLabel('reject'), color: C.b }]} formatValue={num} formatBucket={fmtBucket} ariaLabel={tx('risk.over_time')} />
          </Panel>
          <Panel title={tx('risk.distribution')}>
            <Histogram ariaLabel={tx('risk.distribution')} bins={r.score_distribution.map((b: any) => ({ label: `${b.min}`, value: b.orders }))} />
          </Panel>
        </div>
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
          <Panel title={tx('risk.signals')} hint={tx('risk.signals_hint')}>
            <BarList emptyText={tx('risk.no_signals')} max={100} rows={r.signals.slice(0, 10).map((s: any) => ({ key: s.signal, label: riskSignalLabel(s.signal, language), value: s.share ?? 0, display: `${pct(s.share)} · ${num(s.orders)}`, color: C.warn }))} />
          </Panel>
          <Panel title={tx('risk.flagged_reasons')} hint={tx('risk.flagged_hint')}>
            <BarList emptyText={tx('risk.no_signals')} max={100} rows={r.top_flagged_signals.map((s: any) => ({ key: s.signal, label: riskSignalLabel(s.signal, language), value: s.flagged_share ?? 0, display: `${pct(s.flagged_share)} · ${num(s.flagged_orders)}`, color: C.bad, onClick: () => openOrders({ decision: 'review', label: riskSignalLabel(s.signal, language) }) }))} />
          </Panel>
        </div>
        <Panel title={tx('risk.outcomes')} hint={tx('risk.outcomes_hint')}>
          <div className="overflow-x-auto" tabIndex={0}>
            <table className="w-full text-sm">
              <thead><tr className="text-xs text-[var(--ordium-muted)] border-b border-white/5"><th className="py-2 px-3 text-start font-medium">{tx('table.decision')}</th>{statuses.map(s => <th key={s} className="py-2 px-3 text-start font-medium">{statusLabel(s)}</th>)}</tr></thead>
              <tbody className="divide-y divide-white/5">{(['allow', 'review', 'reject'] as const).map(d => <tr key={d}><td className="py-2.5 px-3 text-white">{decisionLabel(d)}</td>{statuses.map(s => <td key={s} className="py-2.5 px-3 font-mono tabular-nums">{num(r.decision_outcomes[d][s])}</td>)}</tr>)}</tbody>
            </table>
          </div>
        </Panel>
        {(r.by_store.length > 0 || r.by_source.length > 0) && (
          <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
            {r.by_store.length > 0 && <Panel title={tx('risk.by_store')}><BarList emptyText={tx('empty')} max={100} rows={r.by_store.map((e: any) => ({ key: e.store_id ?? 'none', label: e.name ?? tx('orders.no_store'), value: e.flagged_rate ?? 0, display: `${pct(e.flagged_rate)} · ${num(e.evaluated)}` }))} /></Panel>}
            <Panel title={tx('risk.by_source')}><BarList emptyText={tx('empty')} max={100} rows={r.by_source.map((e: any) => ({ key: e.source ?? 'none', label: e.source ?? '—', value: e.flagged_rate ?? 0, display: `${pct(e.flagged_rate)} · ${num(e.evaluated)}` }))} /></Panel>
          </div>
        )}
      </div>
    );
  };

  const CustomerTable: React.FC<{ rows: any[]; currency: string | null }> = ({ rows, currency }) => rows.length === 0 ? <p className="py-6 text-center text-sm text-[var(--ordium-muted)]">{tx('empty')}</p> : (
    <div className="overflow-x-auto" tabIndex={0}>
      <table className="w-full text-sm">
        <thead><tr className="text-xs text-[var(--ordium-muted)] border-b border-white/5">{['customer', 'phone', 'orders', 'value', 'delivered', 'returned'].map(h => <th key={h} className="py-2 px-3 text-start font-medium">{tx(`table.${h}`)}</th>)}</tr></thead>
        <tbody className="divide-y divide-white/5">{rows.map(r => <tr key={r.customer_key}><td className="py-2.5 px-3 text-white">{r.name ?? '—'}</td><td className="py-2.5 px-3 font-mono" dir="ltr">{r.phone_masked ?? '—'}</td><td className="py-2.5 px-3 font-mono tabular-nums">{num(r.orders)}</td><td className="py-2.5 px-3 font-mono tabular-nums">{money(r.value, currency)}</td><td className="py-2.5 px-3 font-mono tabular-nums">{num(r.delivered)}</td><td className="py-2.5 px-3 font-mono tabular-nums">{num(r.returned)}</td></tr>)}</tbody>
      </table>
    </div>
  );

  const renderCustomers = () => {
    const c = report?.customers; if (!c) return null;
    return (
      <div className="space-y-6">
        <KpiGrid items={[
          { key: 'unique_customers', value: num(c.unique_customers) },
          { key: 'new_customers', value: num(c.new_customers), def: 'new_customers' },
          { key: 'returning_customers', value: num(c.returning_customers) },
          { key: 'repeat_customer_rate', value: pct(c.repeat_customer_rate), def: 'repeat_customer_rate' },
          { key: 'avg_orders_per_customer', value: num(c.avg_orders_per_customer) },
          { key: 'avg_customer_value', value: money(c.avg_customer_value, c.currency) },
          { key: 'multi_return_customers', value: num(c.multi_return_customers) },
        ]} />
        {c.orders_without_customer > 0 && <p className="text-xs text-[var(--ordium-subtle,#8291a7)]">{tx('customers.without_phone', { n: num(c.orders_without_customer) })}</p>}
        <Panel title={tx('customers.growth')}><TrendChart points={c.growth} variant="bar" series={[{ key: 'new_customers', label: tx('kpi.new_customers'), color: C.a }]} formatValue={num} formatBucket={fmtBucket} ariaLabel={tx('customers.growth')} /></Panel>
        <div className="grid grid-cols-1 xl:grid-cols-2 gap-6">
          <Panel title={tx('customers.top')} hint={tx('customers.privacy')}><CustomerTable rows={c.top_customers} currency={c.currency} /></Panel>
          <Panel title={tx('customers.multi_return')} hint={tx('customers.multi_return_hint')}><CustomerTable rows={c.multi_return_list} currency={c.currency} /></Panel>
        </div>
      </div>
    );
  };

  const renderProducts = () => {
    const p = report?.products; const inv = report?.inventory; if (!p || !inv) return null;
    const pick = (row: any) => () => { setProductName(row.name); update({ product: row.key }); };
    const sum = inv.summary;
    return (
      <div className="space-y-6">
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
          <Panel title={tx('products.by_units')} hint={tx('products.click_to_filter')}>
            <BarList emptyText={tx('empty')} rows={p.top_by_units.slice(0, 10).map((r: any) => ({ key: r.key, label: r.name, value: r.units, display: num(r.units), sub: tx('products.sub', { orders: num(r.orders), sku: r.sku ?? '—' }), onClick: pick(r) }))} />
          </Panel>
          <Panel title={tx('products.by_value')} hint={tx('def.product_value') + (p.currency ? ` · ${p.currency}` : '')}>
            <BarList emptyText={tx('empty')} rows={p.top_by_value.slice(0, 10).map((r: any) => ({ key: r.key, label: r.name, value: r.value, display: money(r.value, p.currency), color: C.b, onClick: pick(r) }))} />
          </Panel>
        </div>
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
          <Panel title={tx('products.returns')} hint={tx('products.returns_hint', { n: p.return_rate_min_sample })}>
            <BarList emptyText={tx('products.no_returns')} max={100} rows={p.highest_return_rate.map((r: any) => ({ key: r.key, label: r.name, value: r.return_rate, display: pct(r.return_rate), sub: tx('products.returns_sub', { r: num(r.returned_orders), d: num(r.delivered_orders) }), color: C.bad, onClick: pick(r) }))} />
          </Panel>
          <Panel title={tx('products.trend')}>
            {p.trend_keys.length === 0 ? <p className="py-6 text-center text-sm text-[var(--ordium-muted)]">{tx('empty')}</p> :
              <TrendChart points={p.trend} series={p.trend_keys.slice(0, 2).map((k: any, i: number) => ({ key: k.key, label: k.name, color: i === 0 ? C.a : C.b }))} formatValue={num} formatBucket={fmtBucket} ariaLabel={tx('products.trend')} />}
          </Panel>
        </div>
        <h3 className="text-base font-semibold text-[var(--ordium-text)] pt-2">{tx('inventory.title')}</h3>
        <p className="text-xs text-[var(--ordium-subtle,#8291a7)] -mt-4">{tx('inventory.snapshot', { time: new Intl.DateTimeFormat(locale, { dateStyle: 'medium', timeStyle: 'short' }).format(new Date(inv.snapshot_at)) })}</p>
        <KpiGrid items={[
          { key: 'stock_on_hand', value: num(sum.on_hand) }, { key: 'stock_available', value: num(sum.available), def: 'available_stock' },
          { key: 'stock_reserved', value: num(sum.reserved) }, { key: 'stock_inbound', value: num(sum.inbound) },
          { key: 'low_stock', value: num(sum.low_stock), def: 'days_of_stock', onClick: () => onNavigate('inventory') },
          { key: 'out_of_stock', value: num(sum.out_of_stock), onClick: () => onNavigate('inventory') },
          { key: 'products', value: num(sum.products), subtitle: tx('inventory.no_history', { n: num(sum.insufficient_history) }) },
        ]} />
        <Panel title={tx('inventory.items')} hint={tx('inventory.items_hint', { days: inv.sales_window_days })} action={<button type="button" onClick={() => onNavigate('inventory')} className="min-h-11 inline-flex items-center gap-1 text-xs font-semibold text-[var(--ordium-signal)] hover:underline">{tx('inventory.open')} <Arrow className="w-3.5 h-3.5" /></button>}>
          {inv.items.length === 0 ? <p className="py-6 text-center text-sm text-[var(--ordium-muted)]">{tx('inventory.none')}</p> : (
            <div className="overflow-x-auto" tabIndex={0}>
              <table className="w-full text-sm">
                <thead><tr className="text-xs text-[var(--ordium-muted)] border-b border-white/5">{['product', 'available', 'reserved', 'velocity', 'days_left', 'state'].map(h => <th key={h} className="py-2 px-3 text-start font-medium whitespace-nowrap">{tx(`table.${h}`)}</th>)}</tr></thead>
                <tbody className="divide-y divide-white/5">{inv.items.slice(0, 15).map((i: any) => (
                  <tr key={i.product_id}>
                    <td className="py-2.5 px-3 text-white">{i.name} <span className="text-xs text-[var(--ordium-subtle,#8291a7)] font-mono">{i.sku}</span></td>
                    <td className="py-2.5 px-3 font-mono tabular-nums">{num(i.available)}</td>
                    <td className="py-2.5 px-3 font-mono tabular-nums">{num(i.reserved)}</td>
                    <td className="py-2.5 px-3 font-mono tabular-nums">{i.daily_velocity === null ? '—' : tx('inventory.per_day', { n: num(i.daily_velocity) })}</td>
                    <td className="py-2.5 px-3 font-mono tabular-nums">{i.days_of_stock === null ? '—' : num(i.days_of_stock)}</td>
                    <td className="py-2.5 px-3"><span className={`text-xs rounded-full px-2 py-0.5 ${i.state === 'out_of_stock' ? 'bg-[var(--ordium-danger)]/15 text-[var(--ordium-danger)]' : i.state === 'low_stock' ? 'bg-[var(--ordium-warning)]/15 text-[var(--ordium-warning)]' : 'bg-white/5 text-[var(--ordium-muted)]'}`}>{tx(`stock.${i.state}`)}</span></td>
                  </tr>
                ))}</tbody>
              </table>
            </div>
          )}
          {inv.items_total > 15 && <p className="mt-2 text-xs text-[var(--ordium-subtle,#8291a7)]">{tx('inventory.more', { n: num(inv.items_total - 15) })}</p>}
        </Panel>
        <Panel title={tx('inventory.movements')} hint={tx('inventory.movements_hint')}>
          <TrendChart points={inv.movements.map((mv: any) => ({ bucket: mv.bucket, out: Math.abs(Math.min(0, mv.shipment)), in: Math.max(0, mv.return) + Math.max(0, mv.deposit) }))} variant="bar"
            series={[{ key: 'out', label: tx('inventory.units_out'), color: C.a }, { key: 'in', label: tx('inventory.units_in'), color: C.b }]} formatValue={num} formatBucket={fmtBucket} ariaLabel={tx('inventory.movements')} />
        </Panel>
      </div>
    );
  };

  const renderGeography = () => {
    const g = report?.geography; if (!g) return null;
    const known = g.regions.filter((r: any) => r.code !== 'unknown');
    return (
      <div className="space-y-6">
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
          <Panel title={tx('geo.orders')}><BarList emptyText={tx('empty')} rows={known.slice(0, 12).map((r: any) => ({ key: r.code, label: wilayaLabel(r.code), value: r.orders, display: `${num(r.orders)} · ${money(r.value, g.currency)}` }))} /></Panel>
          <Panel title={tx('geo.returns')} hint={tx('geo.returns_hint', { n: meta?.min_sample ?? 20 })}>
            <BarList emptyText={tx('geo.no_returns')} max={100} rows={known.filter((r: any) => !r.low_sample && r.return_rate !== null).sort((a: any, b: any) => b.return_rate - a.return_rate).slice(0, 12).map((r: any) => ({ key: r.code, label: wilayaLabel(r.code), value: r.return_rate, display: pct(r.return_rate), sub: tx('based_on', { n: num(r.shipment_terminal) }), color: C.bad }))} />
          </Panel>
        </div>
        <Panel title={tx('geo.table')} hint={g.unknown_orders ? tx('geo.unknown_hint', { n: num(g.unknown_orders) }) : undefined}>
          {g.regions.length === 0 ? <p className="py-6 text-center text-sm text-[var(--ordium-muted)]">{tx('empty')}</p> : (
            <div className="overflow-x-auto max-h-[28rem]" tabIndex={0}>
              <table className="w-full text-sm">
                <thead className="sticky top-0 bg-[var(--ordium-surface)]"><tr className="text-xs text-[var(--ordium-muted)] border-b border-white/5">{['wilaya', 'orders', 'value', 'customers', 'delivered', 'delivery_rate', 'return_rate', 'avg_transit'].map(h => <th key={h} className="py-2 px-3 text-start font-medium whitespace-nowrap">{tx(`table.${h}`)}</th>)}</tr></thead>
                <tbody className="divide-y divide-white/5">{g.regions.map((r: any) => (
                  <tr key={r.code}><td className="py-2.5 px-3 text-white whitespace-nowrap">{wilayaLabel(r.code)}</td><td className="py-2.5 px-3 font-mono tabular-nums">{num(r.orders)}</td><td className="py-2.5 px-3 font-mono tabular-nums">{money(r.value, g.currency)}</td><td className="py-2.5 px-3 font-mono tabular-nums">{num(r.customers)}</td><td className="py-2.5 px-3 font-mono tabular-nums">{num(r.delivered_shipments)}</td><td className="py-2.5 px-3 font-mono tabular-nums">{pct(r.delivery_success_rate)}{r.low_sample && r.shipment_terminal > 0 ? ' *' : ''}</td><td className="py-2.5 px-3 font-mono tabular-nums">{pct(r.return_rate)}</td><td className="py-2.5 px-3 font-mono tabular-nums">{duration(r.avg_dispatch_to_delivery_seconds)}</td></tr>
                ))}</tbody>
              </table>
            </div>
          )}
          <p className="mt-2 text-xs text-[var(--ordium-subtle,#8291a7)]">{tx('geo.footnote', { n: meta?.min_sample ?? 20 })}</p>
        </Panel>
      </div>
    );
  };

  const insightText = (i: any) => {
    const p = { ...i.params };
    if (p.signal) p.signal = riskSignalLabel(p.signal, language);
    if (p.wilaya) p.wilaya = wilayaLabel(p.wilaya);
    if (p.current_seconds) { p.current = duration(p.current_seconds); p.previous = duration(p.previous_seconds); }
    if (Array.isArray(p.examples)) p.examples = p.examples.join('، ');
    for (const k of ['current', 'previous', 'rate', 'overall', 'share', 'diff_pp', 'change_pct']) if (typeof p[k] === 'number') p[k] = nf.format(p[k]);
    return tx(`insight.${i.id}`, p);
  };
  const followInsight = (i: any) => {
    const d = i.drilldown;
    if (d.tab === 'orders') openOrders({ status: d.status, decision: d.decision, label: tx(`insight_title.${i.id}`) });
    else onNavigate(d.tab as DashboardRoute);
  };

  // ------------------------------------------------------------- layout
  const insights = report?.insights ?? [];
  const activeFilters = [
    filters.status && { k: 'status', label: `${tx('filter.status')}: ${statusLabel(filters.status)}` },
    filters.riskDecision && { k: 'riskDecision', label: `${tx('filter.decision')}: ${decisionLabel(filters.riskDecision)}` },
    filters.source && { k: 'source', label: `${tx('filter.source')}: ${filters.source}` },
    filters.carrierAccountId && { k: 'carrierAccountId', label: `${tx('filter.carrier')}: ${knownCarriers.find(c => c.id === filters.carrierAccountId)?.name ?? '…'}` },
    filters.product && { k: 'product', label: `${tx('filter.product')}: ${productName ?? filters.product}` },
  ].filter(Boolean) as { k: keyof AnalyticsFilters; label: string }[];
  const selectCls = 'min-h-11 bg-[var(--ordium-surface)] border border-white/10 rounded-xl px-3 text-sm text-white';
  const totalOrders = report?.overview?.metrics?.total_orders?.value ?? 0;

  return (
    <div className="dashboard-content space-y-6">
      <section className="dashboard-page-heading">
        <div className="relative z-10 min-w-0"><h2>{tx('title')}</h2><p className="mt-2 text-sm">{tx('subtitle')}</p></div>
        <div className="relative z-10 shrink-0"><Button variant="outline" size="md" onClick={() => setReloadKey(k => k + 1)} leftIcon={<RefreshCw className="w-4 h-4" />}>{tx('refresh')}</Button></div>
      </section>

      <section className="dashboard-panel p-3 sm:p-4 space-y-3" aria-label={tx('filters')}>
        <div className="flex flex-wrap items-end gap-2">
          <label className="flex flex-col gap-1 text-xs text-[var(--ordium-muted)]">{tx('filter.period')}
            <select className={selectCls} value={customOpen ? 'custom' : filters.preset} onChange={e => {
              const preset = e.target.value as AnalyticsPreset;
              if (preset === 'custom') { setCustomOpen(true); if (!draftRange.from && meta) setDraftRange({ from: meta.period.start_local, to: meta.period.end_local }); }
              else { setCustomOpen(false); update({ preset }); }
            }}>
              {PRESETS.map(p => <option key={p} value={p}>{tx(`preset.${p}`)}</option>)}
            </select>
          </label>
          {customOpen && (
            <div className="flex flex-wrap items-end gap-2">
              <label className="flex flex-col gap-1 text-xs text-[var(--ordium-muted)]">{tx('filter.from')}<input type="date" className={selectCls} value={draftRange.from} max={draftRange.to || undefined} onChange={e => setDraftRange(r => ({ ...r, from: e.target.value }))} /></label>
              <label className="flex flex-col gap-1 text-xs text-[var(--ordium-muted)]">{tx('filter.to')}<input type="date" className={selectCls} value={draftRange.to} min={draftRange.from || undefined} onChange={e => setDraftRange(r => ({ ...r, to: e.target.value }))} /></label>
              <Button variant="secondary" size="sm" disabled={!draftRange.from || !draftRange.to || draftRange.from > draftRange.to} onClick={() => update({ preset: 'custom', from: draftRange.from, to: draftRange.to })}>{tx('filter.apply')}</Button>
            </div>
          )}
          <label className="flex flex-col gap-1 text-xs text-[var(--ordium-muted)]">{tx('filter.granularity')}
            <select className={selectCls} value={filters.granularity} onChange={e => update({ granularity: e.target.value as Granularity })}>
              {(['auto', 'hour', 'day', 'week', 'month'] as Granularity[]).map(g => <option key={g} value={g}>{tx(`granularity.${g}`)}</option>)}
            </select>
          </label>
          <label className="flex flex-col gap-1 text-xs text-[var(--ordium-muted)]">{tx('filter.store')}
            <select className={selectCls} value={filters.storeId ?? '__all'} onChange={e => update({ storeId: e.target.value === '__all' ? null : e.target.value })}>
              {stores.filter(s => s.is_active).map(s => <option key={s.id} value={s.id}>{s.name}</option>)}
              {stores.filter(s => s.is_active).length > 1 && <option value="__all">{tx('filter.all_stores')}</option>}
            </select>
          </label>
          <label className="flex flex-col gap-1 text-xs text-[var(--ordium-muted)]">{tx('filter.status')}
            <select className={selectCls} value={filters.status ?? ''} onChange={e => update({ status: e.target.value || undefined })}>
              <option value="">{tx('filter.any')}</option>
              {['pending', 'confirmed', 'shipped', 'delivered', 'returned', 'cancelled'].map(s => <option key={s} value={s}>{statusLabel(s)}</option>)}
            </select>
          </label>
          <label className="flex flex-col gap-1 text-xs text-[var(--ordium-muted)]">{tx('filter.decision')}
            <select className={selectCls} value={filters.riskDecision ?? ''} onChange={e => update({ riskDecision: e.target.value || undefined })}>
              <option value="">{tx('filter.any')}</option>
              {['allow', 'review', 'reject', 'not_evaluated'].map(d => <option key={d} value={d}>{decisionLabel(d)}</option>)}
            </select>
          </label>
          {knownSources.length > 0 && <label className="flex flex-col gap-1 text-xs text-[var(--ordium-muted)]">{tx('filter.source')}
            <select className={selectCls} value={filters.source ?? ''} onChange={e => update({ source: e.target.value || undefined })}>
              <option value="">{tx('filter.any')}</option>{knownSources.map(s => <option key={s} value={s}>{s}</option>)}
            </select>
          </label>}
          {knownCarriers.length > 0 && <label className="flex flex-col gap-1 text-xs text-[var(--ordium-muted)]">{tx('filter.carrier')}
            <select className={selectCls} value={filters.carrierAccountId ?? ''} onChange={e => update({ carrierAccountId: e.target.value || undefined })}>
              <option value="">{tx('filter.any')}</option>{knownCarriers.map(c => <option key={c.id} value={c.id}>{c.name}</option>)}
            </select>
          </label>}
        </div>
        {activeFilters.length > 0 && (
          <div className="flex flex-wrap gap-2">
            {activeFilters.map(f => <button key={f.k} type="button" onClick={() => { if (f.k === 'product') setProductName(null); update({ [f.k]: undefined } as Partial<AnalyticsFilters>); }} className="min-h-9 inline-flex items-center gap-1.5 rounded-full border border-[var(--ordium-accent)]/40 bg-[var(--ordium-accent)]/10 px-3 text-xs text-white">{f.label}<X className="w-3 h-3" aria-label={tx('filter.remove')} /></button>)}
          </div>
        )}
        {meta && (
          <p className="text-xs text-[var(--ordium-muted)] flex flex-wrap items-center gap-x-2 gap-y-1">
            <span className="font-semibold text-white">{meta.all_stores ? tx('filter.all_stores') : (meta.store_name ?? storeName)}</span>
            <span className={`rounded-full px-2 py-0.5 text-xs font-bold ${meta.environment === 'live' ? 'bg-[var(--ordium-success)]/15 text-[var(--ordium-success)]' : 'bg-[var(--ordium-warning)]/15 text-[var(--ordium-warning)]'}`}>{meta.environment === 'live' ? tx('env.live') : tx('env.test')}</span>
            <span>{fmtDate(meta.period.start_local)} – {fmtDate(meta.period.end_local)}</span>
            <span className="text-[var(--ordium-subtle,#8291a7)]">{tx('compared_with', { from: fmtDate(meta.previous_period.start_local), to: fmtDate(meta.previous_period.end_local) })}</span>
            <span className="text-[var(--ordium-subtle,#8291a7)]">· {tx('updated_at', { time: new Intl.DateTimeFormat(locale, { timeStyle: 'short' }).format(new Date(meta.generated_at)) })} · {meta.timezone}</span>
          </p>
        )}
        {environment !== meta?.environment && meta && <p className="text-xs text-[var(--ordium-warning)]">{tx('env.mismatch')}</p>}
      </section>

      {insights.length > 0 && (
        <section aria-label={tx('insights.title')} className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-3">
          {insights.map((i, idx) => (
            <button key={`${i.id}-${idx}`} type="button" onClick={() => followInsight(i)} className={`dashboard-panel text-start p-4 flex gap-3 border ${i.severity === 'warning' ? 'border-[var(--ordium-warning)]/30' : i.severity === 'positive' ? 'border-[var(--ordium-success)]/30' : ''}`}>
              {i.severity === 'positive' ? <TrendingUp className="w-4 h-4 shrink-0 mt-0.5 text-[var(--ordium-success)]" /> : i.severity === 'warning' ? <AlertTriangle className="w-4 h-4 shrink-0 mt-0.5 text-[var(--ordium-warning)]" /> : <Info className="w-4 h-4 shrink-0 mt-0.5 text-[var(--ordium-signal)]" />}
              <span className="min-w-0">
                <span className="block text-sm font-semibold text-white">{tx(`insight_title.${i.id}`)}</span>
                <span className="block mt-1 text-xs text-[var(--ordium-muted)] leading-relaxed">{insightText(i)}</span>
                <span className="mt-2 inline-flex items-center gap-1 text-xs text-[var(--ordium-signal)]">{tx('insights.inspect')} <Arrow className="w-3 h-3" /></span>
              </span>
            </button>
          ))}
        </section>
      )}

      <div role="tablist" aria-label={tx('sections')} className="flex gap-1 overflow-x-auto rounded-xl border border-white/10 bg-[var(--ordium-surface)] p-1">
        {TABS.map(key => <button key={key} type="button" role="tab" aria-selected={tab === key} onClick={() => setTab(key)} className={`min-h-11 shrink-0 px-4 rounded-lg text-sm font-semibold whitespace-nowrap ${tab === key ? 'bg-[var(--ordium-surface-raised)] text-white' : 'text-[var(--ordium-muted)] hover:text-white'}`}>{tx(`tab.${key}`)}</button>)}
      </div>

      <div role="tabpanel" aria-busy={loading}>
        {error ? (
          <EmptyState title={tx('error_title')} description={tx('error_desc')} actionText={tx('retry')} onAction={() => setReloadKey(k => k + 1)} />
        ) : loading && !report ? (
          <div className="grid grid-cols-2 lg:grid-cols-4 gap-3" role="status" aria-label={tx('loading')}>{Array.from({ length: 8 }, (_, i) => <div key={i} className="dashboard-panel h-28 animate-pulse" />)}</div>
        ) : (
          <div className={loading ? 'opacity-60 transition-opacity' : 'transition-opacity'}>
            {totalOrders === 0 && !loading && <p className="settings-note mb-6"><Info className="w-4 h-4 shrink-0" />{tx('no_orders')}</p>}
            {tab === 'overview' && renderOverview()}
            {tab === 'orders' && renderOrders()}
            {tab === 'confirmation' && <div className="space-y-6">
              {renderConfirmation()}
              {/* Moved from the confirmation page: overall metrics, per-confirmer results, cancel reasons. */}
              {access.has('orders.view') && <OrderConfirmationMetrics />}
              <AgentPerformance filters={filters} />
              <CancelReasons filters={filters} />
            </div>}
            {tab === 'shipping' && renderShipping()}
            {tab === 'risk' && renderRisk()}
            {tab === 'customers' && renderCustomers()}
            {tab === 'products' && renderProducts()}
            {tab === 'geography' && renderGeography()}
          </div>
        )}
      </div>
    </div>
  );
};
