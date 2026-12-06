/** Merchant phone block/trust lists, managed from the rules page. */
import React, { useEffect, useState } from 'react';
import { Ban, Plus, Search, ShieldCheck, Trash2 } from 'lucide-react';
import { Button } from '../common/Button';
import { useLanguage } from '../../i18n/LanguageContext';
import { PhoneListEntry, PhoneListType, deletePhoneEntry, listPhoneEntries, savePhoneEntry } from '../../lib/api/phoneLists';

const inputClass = 'min-h-11 rounded-xl border border-white/[0.12] bg-[var(--ordium-surface-raised)] px-3 text-sm text-white placeholder-[var(--ordium-muted)] focus:outline-none focus:border-[var(--ordium-signal)] focus:ring-2 focus:ring-[var(--ordium-signal)]/15';

export const PhoneListsPanel: React.FC = () => {
  const { t, language } = useLanguage();
  const [filter, setFilter] = useState<PhoneListType | 'all'>('all');
  const [search, setSearch] = useState('');
  const [entries, setEntries] = useState<PhoneListEntry[]>([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [phone, setPhone] = useState('');
  const [listType, setListType] = useState<PhoneListType>('block');
  const [note, setNote] = useState('');
  const [saving, setSaving] = useState(false);
  const [removingId, setRemovingId] = useState<string | null>(null);

  const load = async () => {
    setLoading(true); setError(null);
    try {
      const result = await listPhoneEntries({ listType: filter === 'all' ? undefined : filter, search });
      setEntries(result.data); setTotal(result.total);
    } catch (err) {
      setError((err as Error)?.message || t('dashboard.phone_lists.load_error', 'تعذر تحميل القوائم.'));
    } finally { setLoading(false); }
  };

  useEffect(() => { const timer = window.setTimeout(() => { void load(); }, 250); return () => window.clearTimeout(timer); }, [filter, search]);

  const add = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!phone.trim()) return;
    setSaving(true); setError(null);
    try {
      await savePhoneEntry(phone, listType, note);
      setPhone(''); setNote('');
      await load();
    } catch (err) {
      setError((err as Error)?.message || t('dashboard.phone_lists.save_error', 'تعذر حفظ القائمة.'));
    } finally { setSaving(false); }
  };

  const remove = async (entry: PhoneListEntry) => {
    setRemovingId(entry.id); setError(null);
    try { await deletePhoneEntry(entry.id); setEntries(prev => prev.filter(e => e.id !== entry.id)); setTotal(n => Math.max(0, n - 1)); }
    catch (err) { setError((err as Error)?.message || t('dashboard.phone_lists.save_error', 'تعذر حفظ القائمة.')); }
    finally { setRemovingId(null); }
  };

  const dateFormat = language === 'ar' ? 'ar-DZ' : language === 'fr' ? 'fr-DZ' : 'en-GB';

  return (
    <section className="dashboard-panel overflow-hidden" aria-labelledby="phone-lists-title">
      <div className="px-5 py-4 border-b border-white/5">
        <h3 id="phone-lists-title" className="text-sm font-semibold text-white">{t('dashboard.phone_lists.title', 'قوائم الأرقام')}</h3>
        <p className="mt-1 text-xs text-[var(--ordium-subtle)] max-w-[70ch]">{t('dashboard.phone_lists.subtitle', 'رقم محظور: تُرفض طلبياته تلقائيًا. رقم موثوق: تُقبل طلبياته تلقائيًا. تُطبق على كل متاجرك وعلى الطلبيات الجديدة فقط، ويظهر السبب في تفاصيل كل طلبية.')}</p>
      </div>

      <form onSubmit={add} className="px-5 py-4 border-b border-white/5 flex flex-col lg:flex-row gap-3">
        <input value={phone} onChange={e => setPhone(e.target.value)} inputMode="tel" dir="ltr" required aria-label={t('dashboard.phone_lists.phone', 'رقم الهاتف')} placeholder="0555 12 34 56" className={`${inputClass} lg:w-48 font-mono`} />
        <div role="radiogroup" aria-label={t('dashboard.phone_lists.list_type', 'القائمة')} className="inline-flex rounded-xl border border-white/10 bg-[var(--ordium-surface)] p-1 self-start">
          {(['block', 'trust'] as const).map(type => (
            <button key={type} type="button" role="radio" aria-checked={listType === type} onClick={() => setListType(type)} className={`min-h-9 inline-flex items-center gap-1.5 px-3 rounded-lg text-sm font-semibold ${listType === type ? 'bg-[var(--ordium-surface-raised)] text-white' : 'text-[var(--ordium-muted)] hover:text-white'}`}>
              {type === 'block' ? <Ban className="w-3.5 h-3.5" aria-hidden="true" /> : <ShieldCheck className="w-3.5 h-3.5" aria-hidden="true" />}
              {type === 'block' ? t('dashboard.phone_lists.blocked', 'محظور') : t('dashboard.phone_lists.trusted', 'موثوق')}
            </button>
          ))}
        </div>
        <input value={note} onChange={e => setNote(e.target.value)} maxLength={200} aria-label={t('dashboard.phone_lists.note', 'ملاحظة')} placeholder={t('dashboard.phone_lists.note_placeholder', 'السبب (اختياري)، مثلًا: رفض 3 طرود')} className={`${inputClass} flex-1`} />
        <Button type="submit" variant="primary" size="md" isLoading={saving} disabled={!phone.trim()} leftIcon={<Plus className="w-4 h-4" />}>{t('dashboard.phone_lists.add', 'إضافة')}</Button>
      </form>

      <div className="px-5 py-3 border-b border-white/5 flex flex-col sm:flex-row sm:items-center justify-between gap-3">
        <div role="tablist" aria-label={t('dashboard.phone_lists.filter', 'تصفية القوائم')} className="inline-flex rounded-xl border border-white/10 bg-[var(--ordium-surface)] p-1">
          {(['all', 'block', 'trust'] as const).map(key => (
            <button key={key} type="button" role="tab" aria-selected={filter === key} onClick={() => setFilter(key)} className={`min-h-9 px-3 rounded-lg text-sm font-semibold ${filter === key ? 'bg-[var(--ordium-surface-raised)] text-white' : 'text-[var(--ordium-muted)] hover:text-white'}`}>
              {key === 'all' ? t('dashboard.phone_lists.all', 'الكل') : key === 'block' ? t('dashboard.phone_lists.blocked', 'محظور') : t('dashboard.phone_lists.trusted', 'موثوق')}
            </button>
          ))}
        </div>
        <div className="relative sm:w-64">
          <Search className="w-4 h-4 text-[var(--ordium-muted)] absolute start-3 top-1/2 -translate-y-1/2" aria-hidden="true" />
          <input value={search} onChange={e => setSearch(e.target.value)} inputMode="tel" dir="ltr" aria-label={t('dashboard.phone_lists.search', 'ابحث عن رقم')} placeholder={t('dashboard.phone_lists.search', 'ابحث عن رقم')} className={`${inputClass} w-full ps-9 font-mono`} />
        </div>
      </div>

      {error && <div className="mx-5 mt-4 rounded-xl border border-red-500/20 bg-red-500/5 px-4 py-3 text-xs text-red-300" role="alert">{error}</div>}

      {loading ? (
        <p className="px-5 py-6 text-sm text-[var(--ordium-muted)]">{t('dashboard.phone_lists.loading', 'جارٍ تحميل القوائم…')}</p>
      ) : entries.length === 0 ? (
        <p className="px-5 py-6 text-sm text-[var(--ordium-muted)]">{search || filter !== 'all' ? t('dashboard.phone_lists.empty_filtered', 'لا توجد أرقام تطابق البحث.') : t('dashboard.phone_lists.empty', 'لا توجد أرقام بعد. احظر رقمًا من هنا أو من تفاصيل أي طلبية.')}</p>
      ) : (
        <>
          <ul className="divide-y divide-white/5">
            {entries.map(entry => (
              <li key={entry.id} className="px-5 py-3 flex flex-wrap items-center gap-x-4 gap-y-1">
                <span className="font-mono text-sm font-semibold text-white" dir="ltr">{entry.phone}</span>
                <span className={`inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-xs font-semibold ${entry.list_type === 'block' ? 'bg-[var(--ordium-danger)]/15 text-[var(--ordium-danger)]' : 'bg-[var(--ordium-success)]/15 text-[var(--ordium-success)]'}`}>
                  {entry.list_type === 'block' ? t('dashboard.phone_lists.blocked', 'محظور') : t('dashboard.phone_lists.trusted', 'موثوق')}
                </span>
                <span className="min-w-0 flex-1 truncate text-sm text-[var(--ordium-muted)]">{entry.note || '—'}</span>
                <span className="text-xs text-[var(--ordium-subtle)]">{new Date(entry.created_at).toLocaleDateString(dateFormat)}</span>
                <button type="button" onClick={() => void remove(entry)} disabled={removingId === entry.id} aria-label={`${t('dashboard.phone_lists.remove', 'إزالة من القائمة')} ${entry.phone}`} className="inline-flex min-w-11 min-h-11 items-center justify-center rounded-lg text-[var(--ordium-muted)] hover:bg-white/5 hover:text-[var(--ordium-danger)] disabled:opacity-50">
                  <Trash2 className="w-4 h-4" aria-hidden="true" />
                </button>
              </li>
            ))}
          </ul>
          {total > entries.length && <p className="px-5 py-3 text-xs text-[var(--ordium-subtle)] border-t border-white/5">{t('dashboard.phone_lists.showing', 'معروض')} {entries.length} / {total}</p>}
        </>
      )}
    </section>
  );
};
