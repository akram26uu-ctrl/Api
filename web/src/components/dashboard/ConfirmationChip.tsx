/** Where an order stands in the confirmation work: shown on every queue row so the
    agent can see at a glance what was already contacted, and with what result. */
import React from 'react';
import { OrderConfirmationAttempt } from '../../lib/api/types';
import { useLanguage } from '../../i18n/LanguageContext';

type Outcome = OrderConfirmationAttempt['outcome'];

const TONE: Record<Outcome | 'none', string> = {
  none: 'border-white/10 text-[var(--ordium-subtle)]',
  contact_started: 'border-[var(--ordium-signal)]/30 text-[var(--ordium-signal)]',
  no_answer: 'border-[var(--ordium-warning)]/30 text-[var(--ordium-warning)]',
  callback_requested: 'border-[var(--ordium-warning)]/30 text-[var(--ordium-warning)]',
  callback: 'border-[var(--ordium-warning)]/30 text-[var(--ordium-warning)]',
  postponed: 'border-[var(--ordium-warning)]/30 text-[var(--ordium-warning)]',
  wrong_number: 'border-[var(--ordium-danger)]/30 bg-[var(--ordium-danger)]/10 text-[var(--ordium-danger)]',
  duplicate: 'border-[var(--ordium-danger)]/30 bg-[var(--ordium-danger)]/10 text-[var(--ordium-danger)]',
  needs_review: 'border-[var(--ordium-warning)]/30 text-[var(--ordium-warning)]',
  confirmed: 'border-[var(--ordium-success)]/30 bg-[var(--ordium-success)]/10 text-[var(--ordium-success)]',
  cancelled: 'border-[var(--ordium-danger)]/30 bg-[var(--ordium-danger)]/10 text-[var(--ordium-danger)]',
};

const FALLBACK: Record<Outcome, string> = {
  contact_started: 'بدأ التواصل', confirmed: 'تم التأكيد', cancelled: 'أُلغي الطلب',
  no_answer: 'لم يرد', callback_requested: 'طلب معاودة الاتصال', needs_review: 'يتطلب المراجعة',
  callback: 'إعادة الاتصال لاحقًا', wrong_number: 'رقم خاطئ', duplicate: 'طلبية مكرَّرة', postponed: 'مؤجَّلة',
};

export const useConfirmationLabel = () => {
  const { t } = useLanguage();
  return (outcome: Outcome | null | undefined) => outcome
    ? t(`dashboard.confirmation.outcome.${outcome}`, FALLBACK[outcome] || outcome)
    : t('dashboard.confirmation.not_contacted', 'لم يُتصل بعد');
};

export const ConfirmationChip: React.FC<{ outcome?: Outcome | null; attempts?: number }> = ({ outcome, attempts = 0 }) => {
  const { t } = useLanguage();
  const label = useConfirmationLabel()(outcome);
  return (
    <span className={`inline-flex items-center gap-1.5 whitespace-nowrap rounded-full border px-2 py-0.5 text-xs font-semibold ${TONE[outcome || 'none']}`}>
      {label}
      {attempts > 1 && (
        <span className="tabular-nums font-normal opacity-80" title={t('dashboard.confirmation.attempts_title', 'عدد محاولات التواصل')}>
          ·&nbsp;{t('dashboard.confirmation.attempts_short', '{count} محاولات').replace('{count}', attempts.toLocaleString())}
        </span>
      )}
    </span>
  );
};
