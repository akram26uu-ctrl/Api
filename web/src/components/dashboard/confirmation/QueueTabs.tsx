/** The four queue tabs as pill buttons (roving focus, arrow keys move between them). */
import React, { useRef } from 'react';
import type { ConfirmationQueuePage, ConfirmationQueueScope } from '../../../lib/api/types';
import { useLanguage } from '../../../i18n/LanguageContext';

export const QUEUE_PANEL_ID = 'confirmation-queue-panel';

const TABS: { scope: ConfirmationQueueScope; count: keyof ConfirmationQueuePage['counts']; key: string; fallback: string; shortFallback: string }[] = [
  { scope: 'all', count: 'due', key: 'due', fallback: 'حان وقتها', shortFallback: 'حان وقتها' },
  { scope: 'mine', count: 'mine', key: 'mine', fallback: 'المسندة لي', shortFallback: 'لي' },
  { scope: 'scheduled', count: 'scheduled', key: 'scheduled', fallback: 'مجدولة', shortFallback: 'مجدولة' },
  { scope: 'unreachable', count: 'unreachable', key: 'unreachable', fallback: 'تعذّر الوصول', shortFallback: 'تعذّر' },
];

interface QueueTabsProps {
  active: ConfirmationQueueScope;
  counts: ConfirmationQueuePage['counts'];
  onChange: (scope: ConfirmationQueueScope) => void;
}

export const QueueTabs: React.FC<QueueTabsProps> = ({ active, counts, onChange }) => {
  const { t, isRTL } = useLanguage();
  const refs = useRef<(HTMLButtonElement | null)[]>([]);

  const onKeyDown = (event: React.KeyboardEvent, index: number) => {
    const forward = isRTL ? 'ArrowLeft' : 'ArrowRight';
    const back = isRTL ? 'ArrowRight' : 'ArrowLeft';
    let next = -1;
    if (event.key === forward) next = (index + 1) % TABS.length;
    else if (event.key === back) next = (index - 1 + TABS.length) % TABS.length;
    else if (event.key === 'Home') next = 0;
    else if (event.key === 'End') next = TABS.length - 1;
    if (next < 0) return;
    event.preventDefault();
    refs.current[next]?.focus();
    onChange(TABS[next].scope);
  };

  return (
    <div role="tablist" aria-label={t('dashboard.confirmation.queue.tabs_label', 'أقسام الطابور')} className="confirmation-queue-tabs flex gap-2 overflow-x-auto sm:overflow-visible sm:flex-wrap -mx-1 px-1 pb-1 outline-none">
      {TABS.map((tab, index) => {
        const selected = tab.scope === active;
        const label = t(`dashboard.confirmation.queue.tab.${tab.key}`, tab.fallback);
        const short = t(`dashboard.confirmation.queue.tab_short.${tab.key}`, tab.shortFallback);
        const count = counts[tab.count];
        return (
          <button
            key={tab.scope}
            ref={el => { refs.current[index] = el; }}
            type="button"
            role="tab"
            id={`confirmation-queue-tab-${tab.scope}`}
            aria-selected={selected}
            aria-controls={QUEUE_PANEL_ID}
            tabIndex={selected ? 0 : -1}
            onClick={() => onChange(tab.scope)}
            onKeyDown={event => onKeyDown(event, index)}
            className={`flex-none min-h-[44px] px-3.5 sm:px-[18px] rounded-full border text-sm sm:text-[15px] whitespace-nowrap transition-colors focus:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ordium-signal)] focus-visible:ring-offset-2 focus-visible:ring-offset-[var(--ordium-canvas)] ${selected
              ? 'border-[var(--ordium-accent)] bg-[var(--ordium-accent)]/12 text-[var(--ordium-text)] font-semibold'
              : 'border-[var(--ordium-border-strong)] bg-transparent text-[var(--ordium-muted)] hover:text-[var(--ordium-text)] hover:bg-[var(--desk-hover)]'}`}
          >
            <span className="sm:hidden">{short} <span className="tabular-nums">{count}</span></span>
            <span className="hidden sm:inline">{label} · <span className="tabular-nums">{count}</span></span>
          </button>
        );
      })}
    </div>
  );
};
