/**
 * The call screen's fixed bottom bar: optional note, the three main results
 * (confirmed / no answer / cancelled) and "more" for the rarer ones.
 */
import React from 'react';
import { ChevronDown } from 'lucide-react';
import { OverflowMenu } from '../../common/OverflowMenu';
import { useLanguage } from '../../../i18n/LanguageContext';

export type MainOutcome = 'confirmed' | 'no_answer' | 'cancelled';
export type MoreOutcome = 'callback' | 'wrong_number' | 'duplicate' | 'postponed' | 'needs_review';

interface OutcomeBarProps {
  note: string;
  onNoteChange: (note: string) => void;
  disabled?: boolean;
  /** Show the 1/2/3 key hints (desktop, shortcuts on). */
  showKeys?: boolean;
  onOutcome: (outcome: MainOutcome) => void;
  onMore: (outcome: MoreOutcome) => void;
  /** Shown above the buttons, e.g. the undo window. */
  banner?: React.ReactNode;
}

const BASE = 'inline-flex items-center justify-center gap-2 rounded-[10px] border-0 px-[22px] text-[15px] font-semibold whitespace-nowrap focus:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ordium-signal)] focus-visible:ring-offset-2 focus-visible:ring-offset-[var(--ordium-surface)] disabled:opacity-50 disabled:cursor-not-allowed min-h-[46px] md:min-h-[44px]';
const TONES: Record<MainOutcome, string> = {
  confirmed: 'bg-[var(--ordium-accent-fill)] hover:bg-[var(--ordium-accent-fill-hover)] text-white',
  no_answer: 'bg-[var(--ordium-warning)]/12 hover:bg-[var(--ordium-warning)]/20 text-[var(--ordium-warning)]',
  cancelled: 'bg-[var(--ordium-danger)]/12 hover:bg-[var(--ordium-danger)]/20 text-[var(--ordium-danger)]',
};
const KEYS: Record<MainOutcome, string> = { confirmed: '1', no_answer: '2', cancelled: '3' };

export const OutcomeBar: React.FC<OutcomeBarProps> = ({ note, onNoteChange, disabled = false, showKeys = false, onOutcome, onMore, banner }) => {
  const { t } = useLanguage();
  const labels: Record<MainOutcome, string> = {
    confirmed: t('dashboard.confirmation.screen.confirmed', 'مؤكَّد'),
    no_answer: t('dashboard.confirmation.screen.no_answer', 'لا يرد'),
    cancelled: t('dashboard.confirmation.screen.cancelled', 'ملغى'),
  };
  const more = ([
    ['callback', t('dashboard.confirmation.screen.more_callback', 'أعد الاتصال لاحقًا')],
    ['wrong_number', t('dashboard.confirmation.screen.more_wrong_number', 'رقم خاطئ')],
    ['duplicate', t('dashboard.confirmation.screen.more_duplicate', 'طلبية مكرَّرة')],
    ['postponed', t('dashboard.confirmation.screen.more_postponed', 'مؤجَّلة (يستلم لاحقًا)')],
    ['needs_review', t('dashboard.confirmation.screen.more_needs_review', 'تحتاج مراجعة')],
  ] as const).map(([key, label]) => ({ key, label, disabled, onSelect: () => onMore(key) }));
  const moreLabel = t('dashboard.confirmation.screen.more_label', 'نتائج أخرى');

  const main = (Object.keys(labels) as MainOutcome[]).map(outcome => (
    <button key={outcome} type="button" disabled={disabled} onClick={() => onOutcome(outcome)} className={`${BASE} ${TONES[outcome]}`}
      aria-keyshortcuts={showKeys ? KEYS[outcome] : undefined}>
      {labels[outcome]}
      {showKeys && <kbd className="hidden md:inline font-mono text-xs opacity-60" aria-hidden="true">{KEYS[outcome]}</kbd>}
    </button>
  ));

  return (
    <footer className="sticky bottom-0 z-10 flex-none border-t border-[var(--ordium-border-strong)] bg-[var(--ordium-surface)] px-4 pt-3 pb-[max(22px,env(safe-area-inset-bottom))] md:px-10 md:py-4">
      {banner && <div className="mb-3">{banner}</div>}
      {/* Phone: three equal buttons, then the other results as one text button. */}
      <div className="md:hidden flex flex-col gap-2.5">
        <div className="grid grid-cols-3 gap-2 [&>button]:px-2">{main}</div>
        <OverflowMenu bare icon={null} items={more} label={moreLabel}
          text={t('dashboard.confirmation.screen.more_phone', 'نتائج أخرى: أعد الاتصال لاحقًا، رقم خاطئ…')}
          className="w-full text-sm text-[var(--ordium-muted)]" />
      </div>
      {/* Tablet and desktop: note, results, more. */}
      <div className="hidden md:flex flex-wrap items-center gap-3">
        <label className="flex flex-[1_1_240px]">
          <span className="sr-only">{t('dashboard.confirmation.screen.note_label', 'ملاحظة')}</span>
          <input type="text" value={note} maxLength={1000} onChange={event => onNoteChange(event.target.value)}
            placeholder={t('dashboard.confirmation.screen.note_placeholder', 'ملاحظة (اختيارية)')}
            className="min-h-[44px] flex-1 rounded-[10px] border border-[var(--ordium-border-strong)] bg-[var(--ordium-surface-raised)] px-3.5 text-[15px] text-[var(--ordium-text)] placeholder:text-[var(--ordium-subtle)] focus:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ordium-signal)]" />
        </label>
        {main}
        <OverflowMenu bare icon={<ChevronDown className="w-4 h-4" aria-hidden="true" />} items={more} label={moreLabel}
          text={t('dashboard.confirmation.screen.more', 'المزيد')}
          className="px-3.5 text-[15px] text-[var(--ordium-muted)]" />
      </div>
    </footer>
  );
};
