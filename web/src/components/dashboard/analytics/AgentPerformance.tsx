/**
 * Per-confirmer results for the analytics period (D19): a table on desktop, cards on phones.
 * Sorted by «التسليم من المؤكَّد» (the share of confirmed orders that were delivered), empty last.
 */
import React, { useEffect, useState } from 'react';
import { AnalyticsFilters, ConfirmationAgentRow, fetchConfirmationAgents } from '../../../lib/api/analytics';
import { useLanguage } from '../../../i18n/LanguageContext';
import { formatDzd, localeFor } from '../../../lib/format';

interface AgentPerformanceProps { filters: AnalyticsFilters }

const byDelivered = (a: ConfirmationAgentRow, b: ConfirmationAgentRow) => {
  const x = a.delivered_of_confirmed_rate, y = b.delivered_of_confirmed_rate;
  if (x === null && y === null) return b.calls - a.calls;
  if (x === null) return 1;
  if (y === null) return -1;
  return y - x || b.calls - a.calls;
};

export const AgentPerformance: React.FC<AgentPerformanceProps> = ({ filters }) => {
  const { t, language } = useLanguage();
  const nf = new Intl.NumberFormat(`${localeFor(language)}-u-nu-latn`, { maximumFractionDigits: 1 });
  const [rows, setRows] = useState<ConfirmationAgentRow[] | null>(null);
  const [error, setError] = useState(false);

  useEffect(() => {
    let active = true;
    setError(false);
    fetchConfirmationAgents(filters)
      .then(res => { if (active) setRows([...res.data].sort(byDelivered)); })
      .catch(() => { if (active) { setRows(null); setError(true); } });
    return () => { active = false; };
  }, [filters]);

  // Handle times are seconds to a few minutes: "45 ث", "2 د 30 ث".
  const formatDuration = (seconds: number | null) => {
    if (seconds === null) return '—';
    const total = Math.round(seconds);
    if (total < 60) return t('analytics.agents.seconds', '{s} ث').replace('{s}', nf.format(total));
    return t('analytics.agents.minutes_seconds', '{m} د {s} ث').replace('{m}', nf.format(Math.floor(total / 60))).replace('{s}', nf.format(total % 60));
  };
  const rate = (v: number | null) => v === null ? '—' : `${nf.format(v * 100)}%`;
  const name = (row: ConfirmationAgentRow) => row.actor_id === 'whatsapp' ? t('analytics.agents.system_whatsapp', 'واتساب (تلقائي)')
    : row.actor_id === 'api' ? t('analytics.agents.system_api', 'عبر API')
    : row.actor_id === 'owner' && !row.actor_name ? t('analytics.agents.owner', 'صاحب الحساب')
    : row.actor_name || t('analytics.agents.unknown', 'عضو غير معروف');
  const isSystem = (row: ConfirmationAgentRow) => row.actor_id === 'whatsapp' || row.actor_id === 'api';
  const columns = [
    { key: 'calls', label: t('analytics.agents.calls', 'المكالمات'), value: (r: ConfirmationAgentRow) => nf.format(r.calls) },
    { key: 'confirmed', label: t('analytics.agents.confirmed', 'مؤكَّدة'), value: (r: ConfirmationAgentRow) => nf.format(r.confirmed) },
    { key: 'cancelled', label: t('analytics.agents.cancelled', 'ملغاة'), value: (r: ConfirmationAgentRow) => nf.format(r.cancelled) },
    { key: 'confirm_rate', label: t('analytics.agents.confirm_rate', 'نسبة التأكيد من المكالمات المحسومة'), value: (r: ConfirmationAgentRow) => rate(r.confirm_rate) },
    { key: 'delivered', label: t('analytics.agents.delivered_rate', 'التسليم من المؤكَّد'), value: (r: ConfirmationAgentRow) => rate(r.delivered_of_confirmed_rate), strong: true },
    { key: 'upsell', label: t('analytics.agents.upsell', 'زيادة قيمة الطلبات'), value: (r: ConfirmationAgentRow) => formatDzd(r.upsell_total, language) },
    { key: 'handle', label: t('analytics.agents.handle', 'متوسط مدة المعالجة'), value: (r: ConfirmationAgentRow) => formatDuration(r.avg_handle_seconds) },
  ];

  return (
    <section className="dashboard-panel p-4 sm:p-5" aria-labelledby="agents-title">
      <div className="pb-3 mb-3 border-b border-white/5">
        <h3 id="agents-title" className="text-base font-semibold text-[var(--ordium-text)]">{t('analytics.agents.title', 'أداء المؤكِّدين')}</h3>
        <p className="mt-1 text-xs text-[var(--ordium-subtle)] leading-relaxed">{t('analytics.agents.hint', 'مرتّبون حسب نسبة التسليم من الطلبات التي أكّدوها. نسبة التأكيد تُحسب من المكالمات التي انتهت بتأكيد أو إلغاء، لا من الطلبات.')}</p>
      </div>
      {error ? <p className="py-6 text-center text-sm text-[var(--ordium-muted)]" role="alert">{t('analytics.agents.error', 'تعذّر تحميل أداء المؤكِّدين.')}</p>
        : rows === null ? <div className="h-24 animate-pulse rounded-xl bg-white/[0.03]" role="status" aria-label={t('common.loading', 'جارٍ التحميل…')} />
        : rows.length === 0 ? <p className="py-6 text-center text-sm text-[var(--ordium-muted)]">{t('analytics.agents.empty', 'لا مكالمات تأكيد في هذه الفترة.')}</p>
        : <>
          <div className="hidden md:block overflow-x-auto" tabIndex={0} role="region" aria-labelledby="agents-title">
            <table className="w-full text-sm">
              <thead><tr className="text-xs text-[var(--ordium-muted)] border-b border-white/5">
                <th className="py-2 px-3 text-start font-medium whitespace-nowrap">{t('analytics.agents.member', 'المؤكِّد')}</th>
                {columns.map(c => <th key={c.key} className="py-2 px-3 text-start font-medium">{c.label}</th>)}
              </tr></thead>
              <tbody className="divide-y divide-white/5">
                {rows.map(row => (
                  <tr key={row.actor_id}>
                    <td className="py-2.5 px-3 text-white">{name(row)}{isSystem(row) && <span className="ms-2 text-xs text-[var(--ordium-subtle)]">{t('analytics.agents.system', 'نظام')}</span>}</td>
                    {columns.map(c => <td key={c.key} className={`py-2.5 px-3 font-mono tabular-nums whitespace-nowrap ${c.strong ? 'text-white' : ''}`}>{c.value(row)}</td>)}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <ul className="md:hidden space-y-3">
            {rows.map(row => (
              <li key={row.actor_id} className="rounded-xl border border-white/[0.08] p-3.5">
                <div className="flex items-baseline justify-between gap-3">
                  <p className="text-sm font-semibold text-white">{name(row)}{isSystem(row) && <span className="ms-2 text-xs font-normal text-[var(--ordium-subtle)]">{t('analytics.agents.system', 'نظام')}</span>}</p>
                  <p className="shrink-0 text-end"><span className="block text-[11px] text-[var(--ordium-subtle)]">{t('analytics.agents.delivered_rate', 'التسليم من المؤكَّد')}</span><span className="text-sm font-mono tabular-nums text-white">{rate(row.delivered_of_confirmed_rate)}</span></p>
                </div>
                <dl className="mt-2 grid grid-cols-2 gap-x-4 gap-y-1.5 text-xs">
                  {columns.filter(c => c.key !== 'delivered').map(c => (
                    <div key={c.key} className="flex flex-col"><dt className="text-[var(--ordium-subtle)]">{c.label}</dt><dd className="font-mono tabular-nums text-[var(--ordium-text)]">{c.value(row)}</dd></div>
                  ))}
                </dl>
              </li>
            ))}
          </ul>
        </>}
    </section>
  );
};
