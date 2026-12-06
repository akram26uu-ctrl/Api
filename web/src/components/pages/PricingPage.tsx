import React, { useState } from 'react';
import { ArrowRight, ArrowLeft, Info, Package } from 'lucide-react';
import { PlanFeatureList } from '../common/PlanFeatureList';
import { Button } from '../common/Button';
import { useLanguage } from '../../i18n/LanguageContext';
import { PUBLIC_CREDIT_PACKS, PUBLIC_PLANS } from '../../lib/plans';

interface PricingPageProps { onSelectPlan: (plan: string) => void; onOpenDashboard: () => void; }

type Interval = 'month' | 'year';

export const PricingPage: React.FC<PricingPageProps> = ({ onSelectPlan, onOpenDashboard }) => {
  const { t, isRTL, language } = useLanguage();
  const Arrow = isRTL ? ArrowLeft : ArrowRight;
  const [interval, setInterval_] = useState<Interval>('month');
  const [showAll, setShowAll] = useState(false);
  const locale = language === 'ar' ? 'ar-DZ' : language === 'fr' ? 'fr-DZ' : 'en-GB';
  const unit = language === 'ar' ? 'دج' : language === 'fr' ? 'DA' : 'DZD';
  const money = (amount: number) => `${amount.toLocaleString(locale)} ${unit}`;
  const maxDiscount = Math.max(...PUBLIC_PLANS.map(plan => plan.annualDiscount));

  const choose = (code: string) => { onSelectPlan(code); onOpenDashboard(); };

  return (
    <div className="py-16 sm:py-20">
      <div className="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8">
        <header className="text-center max-w-3xl mx-auto mb-10 space-y-5">
          <h1 className="text-3xl sm:text-5xl font-extrabold text-white tracking-tight text-balance">{t('pages.pricing.title', 'ابدأ مجانًا، وادفع حين يكبر متجرك.')}</h1>
          <p className="text-base text-[#A5B1C3] leading-relaxed max-w-[68ch] mx-auto">{t('pages.pricing.subtitle', 'أسعار بالدينار الجزائري. الدفع لمرة واحدة عبر Chargily بالذهبية أو CIB، دون اقتطاع تلقائي ودون التزام.')}</p>
          <div role="radiogroup" aria-label={t('billing.interval', 'مدة الاشتراك')} className="inline-flex rounded-xl border border-white/10 bg-white/[0.02] p-1 text-sm">
            {(['month', 'year'] as Interval[]).map(value => (
              <button key={value} type="button" role="radio" aria-checked={interval === value} onClick={() => setInterval_(value)}
                className={`min-h-[44px] rounded-lg px-5 font-semibold transition-colors focus:outline-none focus-visible:ring-2 focus-visible:ring-[#22D3EE] ${interval === value ? 'bg-[#22D3EE]/15 text-[#52D9E8]' : 'text-[#A5B1C3] hover:text-white'}`}>
                {value === 'month' ? t('billing.monthly', 'شهري') : <>{t('billing.yearly', 'سنوي')} <span className="ms-1 rounded-full bg-[#22D3EE]/15 px-2 py-0.5 text-xs text-[#52D9E8]">{t('billing.save_upto', 'وفّر حتى')} {maxDiscount}%</span></>}
              </button>
            ))}
          </div>
        </header>

        <section className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-4" aria-label={t('pages.pricing.plans', 'الخطط')}>
          {PUBLIC_PLANS.map(plan => {
            const free = plan.code === 'free';
            const yearly = interval === 'year' && plan.yearly != null;
            const price = yearly ? plan.yearly! : plan.monthly;
            const featured = plan.code === 'pro';
            return (
              <article key={plan.code} className={`ordium-card p-5 flex flex-col ${featured ? '!border-[#22D3EE]/40' : ''}`}>
                <h2 className="text-lg font-bold text-white">{free ? t('billing.free', 'مجاني') : plan.name}</h2>
                <p className="mt-3 flex flex-wrap items-baseline gap-x-1">
                  <span className="text-3xl font-extrabold text-white">{money(price)}</span>
                  {!free && <span className="text-sm text-[#A5B1C3]">/ {yearly ? t('billing.per_year', 'سنة') : t('billing.per_month', 'شهر')}</span>}
                </p>
                <p className="mt-1 min-h-[1.25rem] text-xs text-[#8A97AB]">
                  {free ? t('pages.pricing.free_note', 'دون بطاقة ودون مدة محددة')
                    : yearly ? <><span className="line-through">{money(plan.monthly * 12)}</span> · <span className="text-[#52D9E8] font-semibold">−{plan.annualDiscount}%</span></>
                    : `${t('billing.yearly_hint', 'أو سنويًا بخصم')} ${plan.annualDiscount}%`}
                </p>
                <div className="mt-5 border-t border-white/[0.06] pt-4 flex-1 flex flex-col">
                  <PlanFeatureList plan={plan.code} showAll={showAll} onToggleAll={() => setShowAll(v => !v)} />
                </div>
                <Button variant={featured ? 'primary' : 'outline'} size="lg" className="mt-6 w-full justify-center min-h-[44px]" onClick={() => choose(plan.code)} rightIcon={<Arrow aria-hidden="true" className="w-4 h-4" />}>
                  {free ? t('pages.pricing.cta_free', 'ابدأ مجانًا') : t('billing.action.subscribe', 'اشترك')}
                </Button>
              </article>
            );
          })}
        </section>

        <section className="mt-6 ordium-card p-6 sm:p-8" aria-labelledby="pricing-credits">
          <div className="flex items-start gap-3">
            <span aria-hidden="true" className="p-2.5 rounded-xl bg-[#22D3EE]/10 text-[#52D9E8]"><Package className="w-5 h-5" /></span>
            <div>
              <h2 id="pricing-credits" className="text-lg font-bold text-white">{t('billing.credits_title', 'الدفع حسب الاستهلاك')}</h2>
              <p className="mt-1 text-sm text-[#A5B1C3] leading-relaxed">{t('billing.credits_desc', 'رصيد طلبات مسبق الدفع يُستعمل بعد نفاد حصة خطتك الشهرية، أو وحده دون اشتراك. صالح سنة كاملة من تاريخ الشراء.')}</p>
            </div>
          </div>
          <div className="mt-5 grid grid-cols-1 sm:grid-cols-3 gap-3">
            {PUBLIC_CREDIT_PACKS.map(pack => (
              <div key={pack.orders} className="rounded-2xl border border-white/10 bg-white/[0.02] p-4">
                <div className="text-sm font-bold text-white">{pack.orders.toLocaleString(locale)} {t('billing.orders', 'طلب')}</div>
                <div className="mt-1 text-xl font-bold text-[#52D9E8]">{money(pack.price)}</div>
                <div className="text-xs text-[#8A97AB]">{(pack.price / pack.orders).toLocaleString(locale, { maximumFractionDigits: 1 })} {unit} / {t('billing.order', 'طلب')}</div>
              </div>
            ))}
          </div>
        </section>

        <p className="mt-8 mx-auto max-w-3xl flex items-start justify-center gap-2 text-center text-xs text-[#8A97AB] leading-relaxed">
          <Info aria-hidden="true" className="w-4 h-4 shrink-0 mt-px" />
          {t('pages.pricing.footnote', 'يُحتسب كل طلب حي مرة واحدة؛ طلبات بيئة TEST وإعادة التقييم مجانية، ورسائل التأكيد عبر واتساب مشمولة. الترقية تبدأ فورًا، وعند انتهاء الخطة دون تجديد تعود إلى الخطة المجانية.')}
        </p>
      </div>
    </div>
  );
};
