import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { AlertTriangle, Check, CreditCard, Loader2, Package, RefreshCw, Receipt, ShieldCheck } from 'lucide-react';
import { ordiumClient } from '../../lib/api/client';
import type { BillingCatalog, BillingPayment, BillingPlan } from '../../lib/api/types';
import { Button } from '../common/Button';
import { PlanFeatureList } from '../common/PlanFeatureList';
import type { PlanCode } from '../../lib/plans';
import { FormAlert } from '../common/FormAlert';
import { useLanguage } from '../../i18n/LanguageContext';
import { safeHttpsUrl } from '../../lib/format';

type Interval = 'month' | 'year';
type Method = 'edahabia' | 'cib';

const RETURN_PARAMS = ['billing_payment', 'billing_result'] as const;
const POLL_MS = 3000;
const POLL_LIMIT = 20; // about one minute

/** Removes the Chargily return parameters from the address bar, keeping the hash route. */
function clearReturnParams() {
  try {
    const url = new URL(window.location.href);
    RETURN_PARAMS.forEach(name => url.searchParams.delete(name));
    window.history.replaceState(null, '', `${url.pathname}${url.search}${url.hash}`);
  } catch { /* ignore */ }
}

export const BillingPanel: React.FC<{ onChanged?: () => void }> = ({ onChanged }) => {
  const { t, isRTL, language } = useLanguage();
  const [catalog, setCatalog] = useState<BillingCatalog | null>(null);
  const [payments, setPayments] = useState<BillingPayment[]>([]);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [interval, setInterval_] = useState<Interval>('month');
  const [method, setMethod] = useState<Method>('edahabia');
  const [busy, setBusy] = useState<string | null>(null);
  const [showAll, setShowAll] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);
  const [returned, setReturned] = useState<{ id: string; status: BillingPayment['status'] | 'checking' } | null>(null);
  const attempts = useRef(0);

  const locale = language === 'ar' ? 'ar-DZ' : language === 'fr' ? 'fr-DZ' : 'en-GB';
  const money = useCallback((amount: number) => {
    const unit = language === 'ar' ? 'دج' : language === 'fr' ? 'DA' : 'DZD';
    return `${amount.toLocaleString(locale)} ${unit}`;
  }, [language, locale]);
  const day = useCallback((iso?: string | null) => iso
    ? new Date(iso).toLocaleDateString(locale, { day: 'numeric', month: 'short', year: 'numeric' }) : '—', [locale]);

  const load = useCallback(async () => {
    setLoadError(null);
    try {
      const [c, p] = await Promise.all([ordiumClient.getBillingCatalog(), ordiumClient.listBillingPayments()]);
      setCatalog(c); setPayments(p);
    } catch (e) {
      setLoadError(e instanceof Error ? e.message : t('billing.load_error', 'تعذر تحميل الخطط والمدفوعات.'));
    }
  }, [t]);

  useEffect(() => { void load(); }, [load]);

  // Back from Chargily: the redirect proves nothing, so ask Ordium (which asks Chargily) until it settles.
  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const id = params.get('billing_payment');
    if (!id) return;
    setReturned({ id, status: 'checking' });
    attempts.current = 0;
    let timer: number | undefined;
    const check = async () => {
      attempts.current += 1;
      try {
        const payment = await ordiumClient.getBillingPayment(id);
        if (payment.status !== 'pending' || attempts.current >= POLL_LIMIT) {
          setReturned({ id, status: payment.status });
          clearReturnParams();
          void load();
          onChanged?.();
          return;
        }
      } catch {
        if (attempts.current >= POLL_LIMIT) { setReturned({ id, status: 'pending' }); clearReturnParams(); return; }
      }
      timer = window.setTimeout(check, POLL_MS);
    };
    void check();
    return () => { if (timer) window.clearTimeout(timer); };
  }, [load, onChanged]);

  const buy = async (kind: 'subscription' | 'credits', code: string) => {
    setBusy(`${kind}:${code}`); setActionError(null);
    try {
      const { checkout_url } = await ordiumClient.createBillingCheckout({
        kind, code, interval: kind === 'subscription' ? interval : null, payment_method: method,
        locale: language as 'ar' | 'fr' | 'en',
      });
      const target = safeHttpsUrl(checkout_url);
      if (!target) throw new Error('Invalid checkout URL');
      window.location.assign(target);
    } catch (e) {
      const code = (e as { message?: string })?.message || '';
      const known: Record<string, string> = {
        downgrade_while_active: t('billing.err.downgrade', 'لا يمكن الانتقال إلى خطة أصغر قبل انتهاء خطتك الحالية.'),
        billing_disabled: t('billing.err.disabled', 'الدفع الإلكتروني غير مفعّل حاليًا.'),
        payment_provider_unavailable: t('billing.err.provider', 'تعذر الاتصال بـ Chargily. حاول مرة أخرى بعد قليل.'),
        too_many_pending_checkouts: t('billing.err.too_many', 'لديك عدة عمليات دفع غير مكتملة. انتظر قليلًا ثم أعد المحاولة.'),
      };
      setActionError(known[code] || code || t('billing.err.generic', 'تعذر بدء عملية الدفع.'));
      setBusy(null);
    }
  };

  const usage = catalog?.usage;
  const planActive = !!usage && usage.plan_code !== 'free';
  const maxDiscount = useMemo(() => Math.max(0, ...(catalog?.plans.map(p => p.annual_discount_percent) ?? [0])), [catalog]);

  if (loadError) return (
    <section className="dashboard-panel p-6 text-center text-sm text-white">
      {loadError}
      <div><Button className="mt-4" variant="outline" size="sm" onClick={() => void load()} leftIcon={<RefreshCw className="w-3.5 h-3.5" />}>{t('common.retry', 'إعادة المحاولة')}</Button></div>
    </section>
  );
  if (!catalog || !usage) return (
    <section className="dashboard-panel p-6 flex items-center justify-center gap-2 text-sm text-[var(--ordium-muted)]">
      <Loader2 className="w-4 h-4 animate-spin" />{t('billing.loading', 'جارٍ تحميل الخطط…')}
    </section>
  );


  const actionLabel = (plan: BillingPlan) => ({
    subscribe: t('billing.action.subscribe', 'اشترك'),
    renew: t('billing.action.renew', 'جدّد'),
    upgrade: t('billing.action.upgrade', 'ترقية'),
    unavailable: t('billing.action.unavailable', 'بعد انتهاء خطتك'),
  }[plan.action]);

  const statusLabel: Record<BillingPayment['status'], string> = {
    pending: t('billing.status.pending', 'قيد الانتظار'),
    paid: t('billing.status.paid', 'مدفوع'),
    failed: t('billing.status.failed', 'فشل'),
    canceled: t('billing.status.canceled', 'أُلغي'),
  };

  return (
    <div className="space-y-6" dir={isRTL ? 'rtl' : 'ltr'}>
      {returned && (
        <div role="status" className={`rounded-2xl border p-4 text-sm flex items-start gap-3 ${
          returned.status === 'paid' ? 'border-emerald-400/20 bg-emerald-400/5 text-emerald-100'
          : returned.status === 'checking' || returned.status === 'pending' ? 'border-[var(--ordium-signal)]/20 bg-[var(--ordium-signal)]/5 text-white'
          : 'border-amber-400/20 bg-amber-400/5 text-amber-100'}`}>
          {returned.status === 'checking' ? <Loader2 className="w-4 h-4 mt-0.5 animate-spin shrink-0" /> : returned.status === 'paid' ? <Check className="w-4 h-4 mt-0.5 shrink-0" /> : <Receipt className="w-4 h-4 mt-0.5 shrink-0" />}
          <p className="leading-relaxed">{{
            checking: t('billing.return.checking', 'جارٍ تأكيد الدفع مع Chargily…'),
            paid: t('billing.return.paid', 'تم الدفع وتفعيل مشترياتك. شكرًا لك!'),
            pending: t('billing.return.pending', 'لم يصلنا تأكيد الدفع بعد. سيُفعَّل تلقائيًا فور وصوله؛ يمكنك تحديث الصفحة لاحقًا.'),
            failed: t('billing.return.failed', 'لم يكتمل الدفع ولم يُخصم شيء. يمكنك المحاولة مرة أخرى.'),
            canceled: t('billing.return.canceled', 'أُلغيت عملية الدفع. لم يُخصم شيء.'),
          }[returned.status]}</p>
        </div>
      )}

      <section className="dashboard-panel p-5 sm:p-6">
        <div className="flex flex-col md:flex-row md:items-center justify-between gap-4">
          <div className="flex items-start gap-3">
            <div className="w-10 h-10 rounded-xl bg-[var(--ordium-signal)]/10 border border-[var(--ordium-signal)]/20 flex items-center justify-center text-[var(--ordium-signal)]"><CreditCard className="w-5 h-5" /></div>
            <div>
              <h2 className="text-lg font-bold text-white">{t('billing.title', 'الخطط والدفع')}</h2>
              <p className="mt-1 text-xs text-[var(--ordium-muted)] leading-relaxed">
                {planActive
                  ? `${t('billing.current', 'خطتك الحالية')}: ${usage.plan_name} · ${t('billing.ends', 'تنتهي في')} ${day(usage.plan_expires_at)}`
                  : t('billing.free_line', 'أنت على الخطة المجانية. الدفع لمرة واحدة عبر Chargily (الذهبية أو CIB)، دون اقتطاع تلقائي.')}
              </p>
            </div>
          </div>
          <div role="radiogroup" aria-label={t('billing.interval', 'مدة الاشتراك')} className="inline-flex rounded-xl border border-white/10 bg-[var(--ordium-canvas)] p-1 text-xs">
            {(['month', 'year'] as Interval[]).map(value => (
              <button key={value} type="button" role="radio" aria-checked={interval === value} onClick={() => setInterval_(value)}
                className={`min-h-[44px] rounded-lg px-4 font-semibold transition-colors ${interval === value ? 'bg-[var(--ordium-signal)]/15 text-[var(--ordium-signal)]' : 'text-[var(--ordium-muted)] hover:text-white'}`}>
                {value === 'month' ? t('billing.monthly', 'شهري') : <>{t('billing.yearly', 'سنوي')} <span className="ms-1 rounded-full bg-[var(--ordium-signal)]/15 px-2 py-0.5 text-[10px] text-[var(--ordium-signal)]">{t('billing.save_upto', 'وفّر حتى')} {maxDiscount}%</span></>}
              </button>
            ))}
          </div>
        </div>

        <div className="mt-5 rounded-2xl border border-white/10 bg-white/[0.02] p-4">
          <fieldset>
          <legend className="text-xs font-semibold text-white">{t('billing.method', 'وسيلة الدفع')}</legend>
          <div className="mt-2 flex flex-wrap gap-3">
            {(catalog.payment_methods as Method[]).map(value => (
              <label key={value} className={`min-h-[44px] inline-flex items-center gap-2 rounded-xl border px-4 text-sm cursor-pointer ${method === value ? 'border-[var(--ordium-signal)]/50 bg-[var(--ordium-signal)]/10 text-white' : 'border-white/10 text-[var(--ordium-muted)]'}`}>
                <input type="radio" name="billing-method" value={value} checked={method === value} onChange={() => setMethod(value)} className="accent-[var(--ordium-signal)]" />
                {value === 'edahabia' ? t('billing.edahabia', 'الذهبية (بريد الجزائر)') : t('billing.cib', 'بطاقة CIB')}
              </label>
            ))}
          </div>
          <p className="mt-3 flex items-center gap-2 text-[11px] text-[var(--ordium-subtle)]"><ShieldCheck className="w-3.5 h-3.5" />{t('billing.secure', 'تُدخل بيانات البطاقة في صفحة Chargily الآمنة؛ لا يرى Ordium بيانات بطاقتك.')}</p>
        </fieldset>
          {actionError && <div className="mt-3"><FormAlert message={actionError} /></div>}
        </div>

        {!catalog.enabled && <div className="mt-4 rounded-xl border border-amber-400/20 bg-amber-400/5 p-3 text-xs text-amber-100">{t('billing.disabled_note', 'الدفع الإلكتروني غير مفعّل بعد. ستتمكن من الاشتراك هنا فور تفعيله.')}</div>}

        <div className="mt-5 grid grid-cols-1 sm:grid-cols-2 2xl:grid-cols-4 gap-4">
          <article className={`rounded-2xl border p-4 flex flex-col ${!planActive ? 'border-[var(--ordium-signal)]/40 bg-[var(--ordium-signal)]/5' : 'border-white/10 bg-white/[0.02]'}`}>
            <div className="flex items-center justify-between"><h3 className="font-bold text-white">{t('billing.free', 'مجاني')}</h3>{!planActive && <span className="text-[10px] font-semibold text-[var(--ordium-signal)]">{t('billing.your_plan', 'خطتك')}</span>}</div>
            <div className="mt-2 text-2xl font-bold text-white">{money(0)}</div>
            <div className="mt-4 flex-1 flex flex-col"><PlanFeatureList plan="free" showAll={showAll} onToggleAll={() => setShowAll(v => !v)} /></div>
          </article>
          {catalog.plans.map(plan => {
            const current = planActive && usage.plan_code === plan.code;
            const price = plan.prices[interval];
            const fullYear = plan.prices.month * 12;
            return (
              <article key={plan.code} className={`rounded-2xl border p-4 flex flex-col ${current ? 'border-[var(--ordium-signal)]/40 bg-[var(--ordium-signal)]/5' : 'border-white/10 bg-white/[0.02]'}`}>
                <div className="flex items-center justify-between"><h3 className="font-bold text-white">{plan.name}</h3>{current && <span className="text-[10px] font-semibold text-[var(--ordium-signal)]">{t('billing.your_plan', 'خطتك')}</span>}</div>
                <div className="mt-2 text-2xl font-bold text-white">{money(price)}<span className="text-xs font-medium text-[var(--ordium-subtle)]"> / {interval === 'month' ? t('billing.per_month', 'شهر') : t('billing.per_year', 'سنة')}</span></div>
                {interval === 'year'
                  ? <div className="mt-1 text-[11px] text-[var(--ordium-subtle)]"><span className="line-through">{money(fullYear)}</span> · <span className="text-[var(--ordium-signal)] font-semibold">−{plan.annual_discount_percent}%</span> · {money(Math.round(price / 12))} / {t('billing.per_month', 'شهر')}</div>
                  : <div className="mt-1 text-[11px] text-[var(--ordium-subtle)]">{t('billing.yearly_hint', 'أو سنويًا بخصم')} {plan.annual_discount_percent}%</div>}
                <div className="mt-4 flex-1 flex flex-col"><PlanFeatureList plan={plan.code as PlanCode} showAll={showAll} onToggleAll={() => setShowAll(v => !v)} /></div>
                <Button className="mt-4 w-full min-h-[44px]" size="sm" variant={plan.action === 'upgrade' || plan.action === 'subscribe' ? 'primary' : 'outline'}
                  disabled={!catalog.enabled || plan.action === 'unavailable' || busy !== null}
                  isLoading={busy === `subscription:${plan.code}`} onClick={() => void buy('subscription', plan.code)}>
                  {actionLabel(plan)}
                </Button>
              </article>
            );
          })}
        </div>
        {planActive && <p className="mt-3 text-[11px] text-[var(--ordium-subtle)]">{t('billing.upgrade_note', 'الترقية تبدأ فورًا بحصة جديدة، وتتحوّل قيمة الأيام المتبقية من خطتك الحالية إلى أيام إضافية في الخطة الجديدة. التجديد يضيف المدة بعد تاريخ الانتهاء.')}</p>}
      </section>

      <section className="dashboard-panel p-5 sm:p-6">
        <div className="flex items-start gap-3">
          <div className="w-10 h-10 rounded-xl bg-[var(--ordium-signal)]/10 border border-[var(--ordium-signal)]/20 flex items-center justify-center text-[var(--ordium-signal)]"><Package className="w-5 h-5" /></div>
          <div>
            <h2 className="text-base font-bold text-white">{t('billing.credits_title', 'الدفع حسب الاستهلاك')}</h2>
            <p className="mt-1 text-xs text-[var(--ordium-muted)] leading-relaxed">{t('billing.credits_desc', 'رصيد طلبات مسبق الدفع يُستعمل بعد نفاد حصة خطتك الشهرية، أو وحده دون اشتراك. صالح سنة كاملة من تاريخ الشراء.')}</p>
            <p className="mt-2 text-xs text-white">{t('billing.credits_balance', 'رصيدك الحالي')}: <b>{(usage.credits_remaining ?? 0).toLocaleString(locale)}</b> {t('billing.orders', 'طلب')}{usage.credits_next_expiry ? ` · ${t('billing.credits_next_expiry', 'أقرب انتهاء')}: ${day(usage.credits_next_expiry)}` : ''}</p>
          </div>
        </div>
        <div className="mt-4 grid grid-cols-1 sm:grid-cols-3 gap-3">
          {catalog.credit_packs.map(pack => (
            <button key={pack.code} type="button" disabled={!catalog.enabled || busy !== null} onClick={() => void buy('credits', pack.code)}
              className="min-h-[44px] rounded-2xl border border-white/10 bg-white/[0.02] p-4 text-start transition-colors hover:border-[var(--ordium-signal)]/40 disabled:opacity-50 disabled:cursor-not-allowed focus:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ordium-signal)]">
              <div className="flex items-center justify-between gap-2"><span className="text-sm font-bold text-white">{pack.orders.toLocaleString(locale)} {t('billing.orders', 'طلب')}</span>{busy === `credits:${pack.code}` && <Loader2 className="w-4 h-4 animate-spin text-[var(--ordium-signal)]" />}</div>
              <div className="mt-1 text-lg font-bold text-[var(--ordium-signal)]">{money(pack.price)}</div>
              <div className="text-[11px] text-[var(--ordium-subtle)]">{(pack.price / pack.orders).toLocaleString(locale, { maximumFractionDigits: 1 })} {language === 'ar' ? 'دج' : language === 'fr' ? 'DA' : 'DZD'} / {t('billing.order', 'طلب')}</div>
            </button>
          ))}
        </div>
      </section>


      <section className="dashboard-panel p-5 sm:p-6">
        <h2 className="flex items-center gap-2 text-sm font-bold text-white"><Receipt className="w-4 h-4 text-[var(--ordium-signal)]" />{t('billing.history', 'سجل المدفوعات')}</h2>
        {payments.length === 0
          ? <p className="mt-3 text-xs text-[var(--ordium-subtle)]">{t('billing.history_empty', 'لا توجد مدفوعات بعد.')}</p>
          : (
            <div className="mt-3 overflow-x-auto">
              <table className="w-full text-xs">
                <thead><tr className="text-[var(--ordium-subtle)] text-start">
                  <th className="py-2 text-start font-medium">{t('billing.col.date', 'التاريخ')}</th>
                  <th className="py-2 text-start font-medium">{t('billing.col.item', 'الشراء')}</th>
                  <th className="py-2 text-start font-medium">{t('billing.col.amount', 'المبلغ')}</th>
                  <th className="py-2 text-start font-medium">{t('billing.col.status', 'الحالة')}</th>
                </tr></thead>
                <tbody>{payments.map(p => (
                  <tr key={p.id} className="border-t border-white/5 text-white">
                    <td className="py-2.5">{day(p.created_at)}</td>
                    <td className="py-2.5">{p.kind === 'subscription'
                      ? `${p.product_name} · ${p.interval === 'year' ? t('billing.yearly', 'سنوي') : t('billing.monthly', 'شهري')}`
                      : `${p.orders_granted.toLocaleString(locale)} ${t('billing.orders', 'طلب')}`}</td>
                    <td className="py-2.5">{money(p.amount_dzd)}</td>
                    <td className="py-2.5">
                      <span className={p.status === 'paid' ? 'text-emerald-300' : p.status === 'pending' ? 'text-[var(--ordium-signal)]' : 'text-[var(--ordium-subtle)]'}>{statusLabel[p.status]}</span>
                      {p.status === 'pending' && safeHttpsUrl(p.checkout_url) && <a className="ms-2 underline text-[var(--ordium-signal)]" href={safeHttpsUrl(p.checkout_url)!}>{t('billing.resume', 'إكمال الدفع')}</a>}
                      {p.needs_attention && <span className="ms-2 inline-flex items-center gap-1 text-amber-300"><AlertTriangle className="w-3 h-3" />{t('billing.attention', 'سنراجعها ونتواصل معك')}</span>}
                    </td>
                  </tr>
                ))}</tbody>
              </table>
            </div>
          )}
      </section>
    </div>
  );
};
