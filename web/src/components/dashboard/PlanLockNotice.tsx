import React, { useEffect, useState } from 'react';
import { Lock } from 'lucide-react';
import { ordiumClient } from '../../lib/api/client';
import { Button } from '../common/Button';
import { useLanguage } from '../../i18n/LanguageContext';

/**
 * Shown above shipping screens when the merchant's plan has no LIVE shipping. Silent while
 * loading, on error, and in TEST: every plan can ship there through the simulated carrier.
 */
export const PlanLockNotice: React.FC<{ onUpgrade: () => void; environment?: 'test' | 'live' }> = ({ onUpgrade, environment }) => {
  const { t } = useLanguage();
  const [locked, setLocked] = useState(false);

  useEffect(() => {
    let alive = true;
    ordiumClient.getBillingCatalog()
      .then(catalog => { if (alive) setLocked(!catalog.entitlements.shipping); })
      .catch(() => undefined);
    return () => { alive = false; };
  }, []);

  if (!locked || (environment ?? ordiumClient.getEnvironment()) === 'test') return null;
  return (
    <div role="note" className="mb-4 rounded-2xl border border-[var(--ordium-signal)]/20 bg-[var(--ordium-signal)]/5 p-4 flex flex-col sm:flex-row sm:items-center gap-3 justify-between">
      <div className="flex items-start gap-3 text-sm text-white">
        <Lock className="w-4 h-4 mt-0.5 text-[var(--ordium-signal)] shrink-0" />
        <p className="leading-relaxed">{t('billing.shipping_locked', 'الشحن الحقيقي غير متاح في الخطة المجانية. يمكنك متابعة الشحنات الموجودة أو إلغاؤها، ولإرسال طلبات جديدة اشترك في خطة مدفوعة.')} {t('billing.shipping_try_test', 'ويمكنك تجربة الشحن كاملًا مجانًا في بيئة TEST مع شركة التوصيل التجريبية.')}</p>
      </div>
      <Button size="sm" className="min-h-[44px] shrink-0" onClick={onUpgrade}>{t('billing.see_plans', 'عرض الخطط')}</Button>
    </div>
  );
};
