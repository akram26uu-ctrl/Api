/** Why the customer cancelled (D2). One tap on a reason saves the cancellation. */
import React from 'react';
import { Modal } from '../../common/Modal';
import { useLanguage } from '../../../i18n/LanguageContext';

export const CANCEL_REASONS = [
  'changed_mind', 'price_too_high', 'delivery_fee', 'delivery_too_slow',
  'ordered_elsewhere', 'never_ordered', 'out_of_coverage', 'other',
] as const;
export type CancelReason = typeof CANCEL_REASONS[number];

const FALLBACK: Record<CancelReason, string> = {
  changed_mind: 'غيّر رأيه',
  price_too_high: 'السعر مرتفع',
  delivery_fee: 'سعر التوصيل',
  delivery_too_slow: 'التوصيل بطيء',
  ordered_elsewhere: 'اشترى من مكان آخر',
  never_ordered: 'لم يطلب أصلًا',
  out_of_coverage: 'خارج منطقة التوصيل',
  other: 'سبب آخر',
};

/** Label of a cancel reason, shared with the attempt history. */
export const useCancelReasonLabel = () => {
  const { t } = useLanguage();
  return (code: string) => t(`dashboard.confirmation.reason.${code}`, FALLBACK[code as CancelReason] || code);
};

interface CancelReasonSheetProps {
  isOpen: boolean;
  onClose: () => void;
  onPick: (reason: CancelReason) => void;
}

export const CancelReasonSheet: React.FC<CancelReasonSheetProps> = ({ isOpen, onClose, onPick }) => {
  const { t } = useLanguage();
  const label = useCancelReasonLabel();
  return (
    <Modal
      isOpen={isOpen}
      onClose={onClose}
      title={t('dashboard.confirmation.screen.cancel_title', 'لماذا أُلغيت الطلبية؟')}
      description={t('dashboard.confirmation.screen.cancel_desc', 'اختر السبب ليُحفظ الإلغاء مباشرة.')}
      maxWidth="md"
    >
      <ul className="grid grid-cols-1 sm:grid-cols-2 gap-2">
        {CANCEL_REASONS.map(code => (
          <li key={code}>
            <button
              type="button"
              onClick={() => onPick(code)}
              className="w-full min-h-[44px] rounded-[10px] border border-[var(--ordium-border-strong)] px-3.5 text-start text-[15px] text-[var(--ordium-text)] hover:bg-[var(--ordium-danger)]/[0.08] hover:border-[var(--ordium-danger)]/30 focus:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ordium-signal)]"
            >
              {label(code)}
            </button>
          </li>
        ))}
      </ul>
    </Modal>
  );
};
