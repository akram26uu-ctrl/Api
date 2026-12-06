import React, { useCallback, useEffect, useState } from 'react';
import { AlertTriangle, Check } from 'lucide-react';
import { ordiumClient } from '../../lib/api/client';
import type { DashboardNotification } from '../../lib/api/types';
import { useLanguage } from '../../i18n/LanguageContext';

/**
 * Plain-language reason for a store order Ordium could not turn into an order.
 * The API reports the failing field names (never the customer's values); known
 * fields get a translated explanation, anything else is shown as received.
 */
export const storeRejectReason = (raw: string, t: (key: string, fallback?: string) => string): string => {
  const text = raw.toLowerCase();
  const rules: [RegExp, string, string][] = [
    [/phone/, 'phone', 'رقم الهاتف ناقص أو غير صالح'],
    [/commune|city/, 'commune', 'البلدية أو المدينة غير موجودة في الطلب'],
    [/wilaya|province/, 'wilaya', 'الولاية غير موجودة في الطلب'],
    [/shipping address/, 'address', 'عنوان التوصيل غير موجود في الطلب'],
    [/first name|last name|name/, 'name', 'اسم الزبون غير موجود في الطلب'],
    [/dzd|currency/, 'currency', 'عملة الطلب ليست الدينار الجزائري'],
    [/total|price|amount/, 'amount', 'مبلغ الطلب غير صالح'],
    [/items?/, 'items', 'قائمة المنتجات غير صالحة'],
    [/external order id/, 'order_id', 'رقم الطلب غير موجود'],
  ];
  const match = rules.find(([pattern]) => pattern.test(text));
  return match ? t(`dashboard.integrations.rejected.reasons.${match[1]}`, match[2]) : raw;
};

/** Store orders that reached Ordium signed but could not be read, so the merchant can fix them in the store. */
export const RejectedStoreOrders: React.FC = () => {
  const { t, language } = useLanguage();
  const [items, setItems] = useState<DashboardNotification[]>([]);

  const load = useCallback(async () => {
    try {
      const page = await ordiumClient.getNotifications(100, { category: 'integrations', unreadOnly: true });
      setItems(page.data.filter(item => item.notification_type === 'integration.order_rejected'));
    } catch { setItems([]); }
  }, []);

  useEffect(() => { void load(); }, [load]);

  const dismiss = async (id: string) => {
    setItems(current => current.filter(item => item.id !== id));
    try { await ordiumClient.markNotificationRead(id); } catch { void load(); }
  };

  if (items.length === 0) return null;
  const locale = language === 'ar' ? 'ar-DZ' : language === 'fr' ? 'fr-DZ' : 'en-GB';

  return (
    <section className="dashboard-panel p-4 sm:p-5 border-[var(--ordium-warning)]/25" aria-labelledby="rejected-store-orders-title">
      <div className="flex items-start gap-3">
        <AlertTriangle aria-hidden="true" className="w-4 h-4 mt-0.5 text-[var(--ordium-warning)] shrink-0" />
        <div className="min-w-0">
          <h3 id="rejected-store-orders-title" className="text-sm font-semibold text-white">
            {t('dashboard.integrations.rejected.title', 'طلبات وصلت من متجرك ولم نتمكن من استلامها')} ({items.length})
          </h3>
          <p className="text-xs text-[var(--ordium-muted)] mt-1 leading-relaxed">
            {t('dashboard.integrations.rejected.hint', 'هذه طلبات زبائن حقيقية. عالجها يدويًا من لوحة متجرك، وصحّح إعداد صفحة الطلب حتى تصل الطلبات القادمة كاملة.')}
          </p>
        </div>
      </div>
      <ul className="mt-3 divide-y divide-white/5">
        {items.slice(0, 20).map(item => {
          const meta = (item.metadata ?? {}) as Record<string, unknown>;
          const order = String(meta.external_order_id ?? '—');
          return (
            <li key={item.id} className="py-2.5 flex items-center justify-between gap-3">
              <div className="min-w-0">
                <p className="text-sm text-white"><span dir="ltr" className="font-mono">{order}</span></p>
                <p className="text-xs text-[var(--ordium-muted)] mt-0.5">
                  {storeRejectReason(String(meta.reason ?? ''), t)}
                  <span className="text-[var(--ordium-subtle)]"> · {new Date(item.created_at).toLocaleString(locale, { dateStyle: 'short', timeStyle: 'short' })}</span>
                </p>
              </div>
              <button type="button" onClick={() => void dismiss(item.id)} className="min-h-11 px-3 rounded-lg inline-flex items-center gap-1.5 text-xs font-semibold text-[var(--ordium-signal)] hover:bg-white/5 shrink-0">
                <Check aria-hidden="true" className="w-3.5 h-3.5" />{t('dashboard.integrations.rejected.handled', 'عولج')}
              </button>
            </li>
          );
        })}
      </ul>
    </section>
  );
};
