/** Why orders were cancelled during confirmation, for the analytics period; reasons with no case are hidden. */
import React, { useEffect, useState } from 'react';
import { AnalyticsFilters, CancelReasonsReport, fetchCancelReasons } from '../../../lib/api/analytics';
import { useLanguage } from '../../../i18n/LanguageContext';
import { localeFor } from '../../../lib/format';
import { BarList } from './charts';

/** wrong_number / duplicate are call outcomes; the rest are cancellation reasons (D2) or `unreachable`. */
const OUTCOME_KEYS = new Set(['wrong_number', 'duplicate']);

export const CancelReasons: React.FC<{ filters: AnalyticsFilters }> = ({ filters }) => {
  const { t, language } = useLanguage();
  const nf = new Intl.NumberFormat(`${localeFor(language)}-u-nu-latn`, { maximumFractionDigits: 1 });
  const [report, setReport] = useState<CancelReasonsReport | null>(null);
  const [error, setError] = useState(false);

  useEffect(() => {
    let active = true;
    setError(false);
    fetchCancelReasons(filters)
      .then(res => { if (active) setReport(res); })
      .catch(() => { if (active) { setReport(null); setError(true); } });
    return () => { active = false; };
  }, [filters]);

  const label = (key: string) => OUTCOME_KEYS.has(key)
    ? t(`dashboard.confirmation.outcome.${key}`, key)
    : t(`dashboard.confirmation.reason.${key}`, key);
  const rows = report ? (Object.entries(report.data) as [string, number][]).filter(([, n]) => n > 0).sort((a, b) => b[1] - a[1]).map(([key, value]) => ({
    key,
    label: label(key),
    value,
    display: `${nf.format(value)} · ${nf.format(report.total ? (value / report.total) * 100 : 0)}%`,
    // Not reachable is about the call, not the customer's choice: the quieter tone of the palette.
    color: key === 'unreachable' || OUTCOME_KEYS.has(key) ? 'var(--ordium-signal)' : 'var(--ordium-accent)',
  })) : [];

  return (
    <section className="dashboard-panel p-4 sm:p-5" aria-labelledby="cancel-reasons-title">
      <div className="pb-3 mb-3 border-b border-white/5">
        <h3 id="cancel-reasons-title" className="text-base font-semibold text-[var(--ordium-text)]">{t('analytics.cancel_reasons.title', 'أسباب الإلغاء')}</h3>
        <p className="mt-1 text-xs text-[var(--ordium-subtle)] leading-relaxed">
          {report ? t('analytics.cancel_reasons.hint', 'مجموع الإلغاءات المسجّلة أثناء التأكيد في هذه الفترة: {n}.').replace('{n}', nf.format(report.total)) : t('analytics.cancel_reasons.hint_loading', 'الإلغاءات المسجّلة أثناء التأكيد في هذه الفترة.')}
        </p>
      </div>
      {error ? <p className="py-6 text-center text-sm text-[var(--ordium-muted)]" role="alert">{t('analytics.cancel_reasons.error', 'تعذّر تحميل أسباب الإلغاء.')}</p>
        : report === null ? <div className="h-24 animate-pulse rounded-xl bg-white/[0.03]" role="status" aria-label={t('common.loading', 'جارٍ التحميل…')} />
        : <BarList rows={rows} emptyText={t('analytics.cancel_reasons.empty', 'لا إلغاءات في هذه الفترة.')} />}
    </section>
  );
};
