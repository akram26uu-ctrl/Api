import React, { useState } from 'react';
import { Check, ChevronDown, Clock, Minus } from 'lucide-react';
import { useLanguage } from '../../i18n/LanguageContext';
import { FEATURE_GROUPS, PLAN_FEATURES, type FeatureValue, type PlanCode } from '../../lib/plans';

/** Shown on every card before "all features" is opened. */
const HIGHLIGHTS = ['orders', 'ai_review', 'signals', 'stores', 'connections', 'auto_dispatch', 'manual_confirmation', 'credits', 'whatsapp'];

interface Props {
  plan: PlanCode;
  /** Shared across cards so all plans open and close together and stay comparable. */
  showAll: boolean;
  onToggleAll: () => void;
}

export const PlanFeatureList: React.FC<Props> = ({ plan, showAll, onToggleAll }) => {
  const { t, language } = useLanguage();
  const [open, setOpen] = useState<string | null>(null);
  const locale = language === 'ar' ? 'ar-DZ' : language === 'fr' ? 'fr-DZ' : 'en-GB';

  const figure = (value: FeatureValue) => {
    if (value === 'unlimited') return t('plans.unlimited', 'غير محدود');
    if (typeof value === 'string' && value !== 'soon') return Number(value.replace(/,/g, '')).toLocaleString(locale);
    return '';
  };
  const title = (id: string, value: FeatureValue) => t(`plans.features.${id}.title`, id).replace('{n}', figure(value));

  const row = (id: string, value: FeatureValue) => {
    const included = value !== false;
    const soon = value === 'soon';
    const expanded = open === id;
    const detailId = `feature-${plan}-${id}`;
    return (
      <li key={id}>
        <button type="button" aria-expanded={expanded} aria-controls={detailId} onClick={() => setOpen(expanded ? null : id)}
          className="group w-full min-h-[44px] flex items-start gap-2 rounded-lg px-1 py-2 text-start text-[13px] leading-snug hover:bg-white/[0.03] focus:outline-none focus-visible:ring-2 focus-visible:ring-[#22D3EE]">
          <span aria-hidden="true" className={`mt-0.5 inline-flex w-5 h-5 shrink-0 items-center justify-center rounded-full ${soon ? 'bg-amber-400/10 text-amber-300' : included ? 'bg-[#22D3EE]/10 text-[#52D9E8]' : 'bg-white/5 text-[#8A97AB]'}`}>
            {soon ? <Clock className="w-3 h-3" /> : included ? <Check className="w-3.5 h-3.5" /> : <Minus className="w-3.5 h-3.5" />}
          </span>
          <span className={`flex-1 ${included ? 'text-[#E2E8F0]' : 'text-[#8A97AB] line-through'}`}>
            {title(id, value)}
            {soon && <span className="ms-1.5 rounded-full bg-amber-400/10 px-1.5 py-0.5 text-[10px] font-semibold text-amber-300 no-underline">{t('plans.soon', 'قريبًا')}</span>}
          </span>
          <ChevronDown aria-hidden="true" className={`mt-0.5 w-4 h-4 shrink-0 text-[#8A97AB] transition-transform ${expanded ? 'rotate-180' : ''}`} />
        </button>
        <div id={detailId} hidden={!expanded} className="ms-7 me-1 mb-2 rounded-lg border border-white/[0.06] bg-white/[0.02] p-3 text-xs leading-relaxed text-[#A5B1C3]">
          {t(`plans.features.${id}.detail`, '')}
          {!included && <span className="block mt-1.5 text-[#52D9E8]">{t('plans.not_in_plan', 'غير متاح في هذه الخطة.')}</span>}
        </div>
      </li>
    );
  };

  const byId = Object.fromEntries(PLAN_FEATURES.map(feature => [feature.id, feature]));
  return (
    <div className="flex-1 flex flex-col">
      {!showAll ? (
        <ul className="space-y-0.5">{HIGHLIGHTS.map(id => row(id, byId[id].values[plan]))}</ul>
      ) : (
        <div className="space-y-3">
          {FEATURE_GROUPS.map(group => (
            <section key={group}>
              <h3 className="px-1.5 mb-0.5 text-[11px] font-semibold uppercase tracking-wide text-[#8A97AB]">{t(`plans.groups.${group}`, group)}</h3>
              <ul className="space-y-0.5">{PLAN_FEATURES.filter(f => f.group === group).map(f => row(f.id, f.values[plan]))}</ul>
            </section>
          ))}
        </div>
      )}
      <button type="button" onClick={onToggleAll} aria-expanded={showAll}
        className="mt-3 min-h-[44px] rounded-lg text-sm font-semibold text-[#52D9E8] hover:underline focus:outline-none focus-visible:ring-2 focus-visible:ring-[#22D3EE]">
        {showAll ? t('plans.show_less', 'عرض أقل') : `${t('plans.show_all', 'كل الميزات')} (${PLAN_FEATURES.length})`}
      </button>
    </div>
  );
};
