import React, { useEffect, useState } from 'react';
import { CheckCircle2, ChevronLeft, ChevronRight, FlaskConical, Truck, Store, Rocket } from 'lucide-react';
import { ordiumFetch } from '../../lib/api/client';
import { withStore } from '../../lib/api/queryHelpers';
import { Button } from '../common/Button';
import { useLanguage } from '../../i18n/LanguageContext';
import type { DashboardRoute } from './DashboardLayout';

interface MerchantOnboardingProps {
  onNavigate: (route: DashboardRoute) => void;
  onDismiss: () => void;
}

type StepAction = { kind: 'route'; route: DashboardRoute } | { kind: 'complete' };

type Progress = [boolean, boolean, boolean, boolean];

const countOrders = async (environment: 'test' | 'live') => {
  const page = await ordiumFetch<{ data: unknown[]; pagination?: { total?: number } }>(
    withStore('/orders', { page: 1, limit: 1 }), { headers: { 'X-Ordium-Environment': environment } });
  return page.pagination?.total ?? page.data.length;
};

/** Reads what the merchant has already done, so the checklist reflects real progress. Each check
 *  fails closed (not done) on its own, so one unavailable endpoint never hides the whole guide. */
const loadProgress = async (): Promise<Progress> => {
  const safe = <T,>(p: Promise<T>, fallback: T) => p.catch(() => fallback);
  const [testOrders, connections, carriers, liveOrders] = await Promise.all([
    safe(countOrders('test'), 0),
    safe(ordiumFetch<unknown[]>('/integrations/connections', { headers: { 'X-Ordium-Environment': 'live' } }), []),
    safe(ordiumFetch<{ accounts: unknown[] }>(withStore('/shipping/carriers'), { headers: { 'X-Ordium-Environment': 'live' } }), { accounts: [] }),
    safe(countOrders('live'), 0),
  ]);
  return [testOrders > 0, connections.length > 0, carriers.accounts.length > 0, liveOrders > 0];
};

/** Existing product capabilities arranged as a concise activation checklist. */
export const MerchantOnboarding: React.FC<MerchantOnboardingProps> = ({ onNavigate, onDismiss }) => {
  const { t, isRTL, language } = useLanguage();
  const [step, setStep] = useState(0);
  const [done, setDone] = useState<Progress>([false, false, false, false]);

  useEffect(() => {
    let alive = true;
    void loadProgress().then(progress => {
      if (!alive) return;
      setDone(progress);
      // Open on the first step that is still to do.
      const next = progress.findIndex(value => !value);
      setStep(next === -1 ? progress.length - 1 : next);
    });
    return () => { alive = false; };
  }, []);
  const allDone = done.every(Boolean);
  const Arrow = isRTL ? ChevronLeft : ChevronRight;
  const localized = (ar: string, en: string, fr: string) => language === 'ar' ? ar : language === 'fr' ? fr : en;

  // A merchant's path to value: try it, connect the store, let customers confirm, go live.
  const steps: { icon: React.ReactNode; title: string; text: string; action: string; target: StepAction }[] = [
    { icon: <FlaskConical className="w-5 h-5" />, title: localized('جرّب بطلب تجريبي', 'Try a test order', 'Essayez une commande test'), text: localized('أنشئ طلبًا تجريبيًا وشاهد كيف يقيّم Ordium مخاطره، دون أن يُحتسب من باقتك.', 'Create a test order and see how Ordium scores it. It does not count toward your plan.', 'Créez une commande test et voyez comment Ordium l’évalue. Elle n’est pas décomptée de votre forfait.'), action: localized('إنشاء طلب تجريبي', 'Create a test order', 'Créer une commande test'), target: { kind: 'route', route: 'rules/test' } },
    { icon: <Store className="w-5 h-5" />, title: localized('اربط متجرك', 'Connect your store', 'Connectez votre boutique'), text: localized('اربط Shopify أو YouCan أو WooCommerce أو Ayor لتصل الطلبات الجديدة تلقائيًا.', 'Connect Shopify, YouCan, WooCommerce or Ayor so new orders arrive automatically.', 'Connectez Shopify, YouCan, WooCommerce ou Ayor pour recevoir les commandes automatiquement.'), action: localized('ربط المتجر', 'Connect store', 'Connecter la boutique'), target: { kind: 'route', route: 'settings/integrations' } },
    { icon: <Truck className="w-5 h-5" />, title: localized('اربط شركة توصيل', 'Link a delivery company', 'Liez un transporteur'), text: localized('تُرسل الطلبات المؤكدة إلى شركة التوصيل تلقائيًا. جرّب الشحن مجانًا في بيئة TEST مع الشركة التجريبية.', 'Confirmed orders go to the delivery company automatically. Try shipping for free in TEST with the simulated carrier.', 'Les commandes confirmées partent automatiquement chez le transporteur. Essayez gratuitement en TEST avec le transporteur simulé.'), action: localized('ربط شركة توصيل', 'Link a carrier', 'Lier un transporteur'), target: { kind: 'route', route: 'settings/carriers' } },
    { icon: <Rocket className="w-5 h-5" />, title: localized('استقبل أول طلب حقيقي', 'Receive your first real order', 'Recevez votre première vraie commande'), text: localized('عندما يصل أول طلب من متجرك ترى قراره وتأكيده وشحنه في صفحة الطلبات.', 'When your store sends its first order, the orders page shows its decision, confirmation and shipping.', 'Dès la première commande de votre boutique, la page commandes montre sa décision, sa confirmation et son expédition.'), action: localized('فتح الطلبات', 'Open orders', 'Ouvrir les commandes'), target: { kind: 'route', route: 'orders' } },
  ];
  const current = steps[step];

  const runAction = () => {
    if (current.target.kind === 'route') onNavigate(current.target.route);
    if (current.target.kind === 'complete') onDismiss();
  };

  return (
    <section className="mx-4 sm:mx-6 mt-4 rounded-2xl border border-[var(--ordium-signal)]/15 bg-gradient-to-br from-[var(--ordium-surface)] to-[#10182A] shadow-xl overflow-hidden" aria-label={t('onboarding.title', 'إعداد المتجر')}>
      <div className="p-5 sm:p-6">
        <div className="flex items-start justify-between gap-4">
          <div>
            <h2 className="text-lg sm:text-xl font-semibold text-white">{localized('جهّز مساحة عمل ORDIUM', 'Set up your ORDIUM workspace', 'Configurez votre espace ORDIUM')}</h2>
            <p className="text-xs sm:text-sm text-[var(--ordium-muted)] mt-1 max-w-2xl">{allDone
              ? localized('اكتمل الإعداد. يمكنك إخفاء هذا الدليل.', 'Setup is complete. You can hide this guide.', 'Configuration terminée. Vous pouvez masquer ce guide.')
              : localized('أربع خطوات من أول طلب تجريبي إلى استقبال طلباتك الحقيقية وشحنها.', 'Four steps from your first test order to receiving and shipping real orders.', 'Quatre étapes, de la première commande test à la réception et l’expédition des vraies commandes.')}</p>
          </div>
          <button type="button" onClick={onDismiss} className="min-h-11 px-2 text-xs text-[var(--ordium-muted)] hover:text-white shrink-0">{t('onboarding.skip', 'إخفاء')}</button>
        </div>

        <div className="mt-5 grid grid-cols-4 gap-2" aria-label={t('onboarding.progress', 'تقدم الإعداد')}>
          {steps.map((item, index) => (
            <button key={item.title} type="button" onClick={() => setStep(index)} aria-current={index === step ? 'step' : undefined} aria-label={`${index + 1}. ${item.title}${done[index] ? ` (${t('onboarding.step_done', 'تم')})` : ''}`} className={`min-h-11 text-start ${index <= step ? 'opacity-100' : 'opacity-80'}`}>
              <div className={`h-1 rounded-full ${done[index] ? 'bg-[var(--ordium-signal)]' : index === step ? 'bg-[var(--ordium-signal)]/40' : 'bg-white/10'}`} />
              <span className={`hidden sm:flex items-center gap-1 mt-2 text-xs truncate ${index === step ? 'text-white' : 'text-[var(--ordium-muted)]'}`}>{done[index] ? <CheckCircle2 className="w-3 h-3 text-[var(--ordium-signal)] shrink-0" aria-hidden="true" /> : `${index + 1}.`} {item.title}</span>
            </button>
          ))}
        </div>

        <div className="mt-5 flex flex-col md:flex-row md:items-center gap-4 p-4 rounded-xl bg-[var(--ordium-canvas)]/60 border border-white/5">
          <div className="w-11 h-11 rounded-xl bg-[var(--ordium-signal)]/10 border border-[var(--ordium-signal)]/20 flex items-center justify-center text-[var(--ordium-signal)] shrink-0">{current.icon}</div>
          <div className="min-w-0 flex-1"><div className="text-sm font-semibold text-white">{current.title}</div><p className="text-xs text-[var(--ordium-muted)] mt-1 leading-relaxed">{current.text}</p></div>
          {done[step]
            ? <span className="inline-flex items-center gap-1.5 text-xs font-semibold text-[var(--ordium-signal)] shrink-0"><CheckCircle2 className="w-4 h-4" aria-hidden="true" />{t('onboarding.step_done', 'تم')}</span>
            : <Button variant="primary" size="sm" onClick={runAction} rightIcon={<Arrow className="w-3.5 h-3.5" />}>{current.action}</Button>}
        </div>

        <div className="mt-4 flex items-center justify-between gap-3">
          <button type="button" disabled={step === 0} onClick={() => setStep(s => Math.max(0, s - 1))} className="min-h-11 px-2 text-xs text-[var(--ordium-muted)] hover:text-white disabled:opacity-30 flex items-center gap-1"><ChevronLeft className="w-3.5 h-3.5 rtl-mirror" />{t('onboarding.previous', 'السابق')}</button>
          {step < steps.length - 1 ? <button type="button" onClick={() => setStep(s => Math.min(steps.length - 1, s + 1))} className="min-h-11 px-2 text-xs text-[var(--ordium-signal)] hover:underline flex items-center gap-1">{t('onboarding.next', 'التالي')}<ChevronRight className="w-3.5 h-3.5 rtl-mirror" /></button> : <button type="button" onClick={onDismiss} className="min-h-11 px-2 text-xs text-[var(--ordium-signal)] hover:underline flex items-center gap-1"><CheckCircle2 className="w-3.5 h-3.5" />{t('onboarding.done', 'إنهاء')}</button>}
        </div>
      </div>
    </section>
  );
};
