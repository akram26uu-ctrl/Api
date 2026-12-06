/**
 * Tabs inside a page («بانتظار القرار / الشحنات», «القواعد / جرّب»): the same 44px pills
 * as the confirmation queue tabs, with roving focus and arrow keys.
 */
import React, { useRef } from 'react';
import { useLanguage } from '../../i18n/LanguageContext';

export interface PageTab<T extends string> { id: T; label: string; count?: number }

interface PageTabsProps<T extends string> {
  tabs: PageTab<T>[];
  active: T;
  onChange: (id: T) => void;
  /** Accessible name of the tab list. */
  label: string;
  /** Prefix for tab/panel ids: tabs are `${idPrefix}-tab-${id}`, the panel is `${idPrefix}-panel`. */
  idPrefix: string;
}

export function PageTabs<T extends string>({ tabs, active, onChange, label, idPrefix }: PageTabsProps<T>) {
  const { isRTL, language } = useLanguage();
  const locale = language === 'ar' ? 'ar-DZ' : language === 'fr' ? 'fr-DZ' : 'en-GB';
  const refs = useRef<(HTMLButtonElement | null)[]>([]);

  const onKeyDown = (event: React.KeyboardEvent, index: number) => {
    const forward = isRTL ? 'ArrowLeft' : 'ArrowRight';
    const back = isRTL ? 'ArrowRight' : 'ArrowLeft';
    let next = -1;
    if (event.key === forward) next = (index + 1) % tabs.length;
    else if (event.key === back) next = (index - 1 + tabs.length) % tabs.length;
    else if (event.key === 'Home') next = 0;
    else if (event.key === 'End') next = tabs.length - 1;
    if (next < 0) return;
    event.preventDefault();
    refs.current[next]?.focus();
    onChange(tabs[next].id);
  };

  return (
    <div role="tablist" aria-label={label} className="page-tabs flex gap-2 overflow-x-auto sm:overflow-visible sm:flex-wrap -mx-1 px-1 pb-1">
      {tabs.map((tab, index) => {
        const selected = tab.id === active;
        return (
          <button
            key={tab.id}
            ref={el => { refs.current[index] = el; }}
            type="button"
            role="tab"
            id={`${idPrefix}-tab-${tab.id}`}
            aria-selected={selected}
            aria-controls={`${idPrefix}-panel`}
            tabIndex={selected ? 0 : -1}
            onClick={() => onChange(tab.id)}
            onKeyDown={event => onKeyDown(event, index)}
            className={`flex-none min-h-[44px] px-3.5 sm:px-[18px] rounded-full border text-sm sm:text-[15px] whitespace-nowrap transition-colors focus:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ordium-signal)] focus-visible:ring-offset-2 focus-visible:ring-offset-[var(--ordium-canvas)] ${selected
              ? 'border-[var(--ordium-accent)] bg-[var(--ordium-accent)]/12 text-[var(--ordium-text)] font-semibold'
              : 'border-[var(--ordium-border-strong)] bg-transparent text-[var(--ordium-muted)] hover:text-[var(--ordium-text)] hover:bg-[var(--desk-hover)]'}`}
          >
            {tab.label}{tab.count ? <> · <span className="tabular-nums">{tab.count.toLocaleString(locale)}</span></> : null}
          </button>
        );
      })}
    </div>
  );
}

/** Tab strip above a page that keeps its own padding: no bottom padding, so the page follows closely. */
export const PageTabsBar: React.FC<{ children: React.ReactNode }> = ({ children }) => (
  <div className="dashboard-content page-tabs-bar">{children}</div>
);
