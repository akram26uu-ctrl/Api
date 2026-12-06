/** Block / trust the customer's phone from the order drawer. Applies to orders
    scored from now on; the order on screen keeps its decision. */
import React, { useEffect, useState } from 'react';
import { Ban, ShieldCheck, X } from 'lucide-react';
import { Button } from '../common/Button';
import { useLanguage } from '../../i18n/LanguageContext';
import { PhoneListEntry, PhoneListType, deletePhoneEntry, lookupPhoneEntry, savePhoneEntry } from '../../lib/api/phoneLists';

export const PhoneListControl: React.FC<{ phone?: string | null }> = ({ phone }) => {
  const { t } = useLanguage();
  const [entry, setEntry] = useState<PhoneListEntry | null>(null);
  const [loading, setLoading] = useState(false);
  const [pending, setPending] = useState<PhoneListType | null>(null);
  const [note, setNote] = useState('');
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    setEntry(null); setPending(null); setNote(''); setError(null);
    if (!phone) return;
    let active = true;
    lookupPhoneEntry(phone).then(found => { if (active) setEntry(found); }).catch(() => { /* lists are optional here */ });
    return () => { active = false; };
  }, [phone]);

  if (!phone) return null;

  const save = async (listType: PhoneListType) => {
    setLoading(true); setError(null);
    try { setEntry(await savePhoneEntry(phone, listType, note)); setPending(null); setNote(''); }
    catch (err) { setError((err as Error)?.message || t('dashboard.phone_lists.save_error', 'تعذر حفظ القائمة.')); }
    finally { setLoading(false); }
  };

  const remove = async () => {
    if (!entry) return;
    setLoading(true); setError(null);
    try { await deletePhoneEntry(entry.id); setEntry(null); }
    catch (err) { setError((err as Error)?.message || t('dashboard.phone_lists.save_error', 'تعذر حفظ القائمة.')); }
    finally { setLoading(false); }
  };

  return (
    <div className="space-y-2 border-t border-white/5 pt-3">
      <div className="flex flex-wrap items-center gap-2">
        {entry ? (
          <>
            <span className={`inline-flex items-center gap-1.5 rounded-full px-2.5 py-1 text-xs font-semibold ${entry.list_type === 'block' ? 'bg-[var(--ordium-danger)]/15 text-[var(--ordium-danger)]' : 'bg-[var(--ordium-success)]/15 text-[var(--ordium-success)]'}`}>
              {entry.list_type === 'block' ? <Ban className="w-3.5 h-3.5" aria-hidden="true" /> : <ShieldCheck className="w-3.5 h-3.5" aria-hidden="true" />}
              {entry.list_type === 'block' ? t('dashboard.phone_lists.status_blocked', 'رقم محظور') : t('dashboard.phone_lists.status_trusted', 'رقم موثوق')}
            </span>
            {entry.note && <span className="text-xs text-[var(--ordium-muted)]">{entry.note}</span>}
            <Button variant="ghost" size="sm" isLoading={loading} onClick={() => void remove()} leftIcon={<X className="w-3.5 h-3.5" />}>{t('dashboard.phone_lists.remove', 'إزالة من القائمة')}</Button>
          </>
        ) : (
          <>
            <Button variant="outline" size="sm" disabled={loading} aria-pressed={pending === 'block'} onClick={() => setPending(pending === 'block' ? null : 'block')} leftIcon={<Ban className="w-3.5 h-3.5" />}>{t('dashboard.phone_lists.block', 'حظر الرقم')}</Button>
            <Button variant="ghost" size="sm" disabled={loading} aria-pressed={pending === 'trust'} onClick={() => setPending(pending === 'trust' ? null : 'trust')} leftIcon={<ShieldCheck className="w-3.5 h-3.5" />}>{t('dashboard.phone_lists.trust', 'الثقة بالرقم')}</Button>
          </>
        )}
      </div>
      {pending && !entry && (
        <div role="alertdialog" aria-labelledby="phone-list-q" className={`rounded-lg border p-3 space-y-2 ${pending === 'block' ? 'border-[var(--ordium-danger)]/30 bg-[var(--ordium-danger)]/[0.06]' : 'border-[var(--ordium-success)]/30 bg-[var(--ordium-success)]/[0.06]'}`}>
          <p id="phone-list-q" className="text-sm text-[var(--ordium-text)]">
            {pending === 'block'
              ? t('dashboard.phone_lists.block_question', 'كل طلبية قادمة من هذا الرقم ستُرفض تلقائيًا، في كل متاجرك. الطلبية الحالية لا تتغير.')
              : t('dashboard.phone_lists.trust_question', 'كل طلبية قادمة من هذا الرقم ستُقبل تلقائيًا مهما كانت الإشارات، في كل متاجرك. الطلبية الحالية لا تتغير.')}
          </p>
          <input value={note} onChange={e => setNote(e.target.value)} maxLength={200} aria-label={t('dashboard.phone_lists.note', 'ملاحظة')} placeholder={t('dashboard.phone_lists.note_placeholder', 'السبب (اختياري)، مثلًا: رفض 3 طرود')} className="w-full min-h-11 rounded-lg border border-white/10 bg-[var(--ordium-surface)] px-3 text-sm text-white placeholder-[var(--ordium-subtle)] outline-none focus:border-[var(--ordium-signal)]" />
          <div className="flex flex-wrap gap-2">
            <Button variant={pending === 'block' ? 'danger' : 'primary'} size="sm" isLoading={loading} onClick={() => void save(pending)}>
              {pending === 'block' ? t('dashboard.phone_lists.block_yes', 'نعم، احظر الرقم') : t('dashboard.phone_lists.trust_yes', 'نعم، أثق بالرقم')}
            </Button>
            <Button variant="ghost" size="sm" onClick={() => setPending(null)}>{t('dashboard.confirmation.cancel_keep', 'تراجع')}</Button>
          </div>
        </div>
      )}
      {error && <p className="text-xs text-red-300" role="alert">{error}</p>}
    </div>
  );
};
