/** Quick navigation: Ctrl/⌘+K opens a searchable list of every dashboard page. */
import React, { useEffect, useMemo, useRef, useState } from 'react';
import { Search, CornerDownLeft } from 'lucide-react';
import { useLanguage } from '../../i18n/LanguageContext';
import { DashboardTab, useDashboardNav } from './DashboardSidebar';
import type { DashboardRoute } from './DashboardLayout';

interface CommandPaletteProps { open: boolean; onClose: () => void; onSelect: (route: DashboardRoute) => void; activeTab: DashboardTab }

const normalize = (value: string) => value.toLocaleLowerCase().replace(/[ً-ْـ]/g, '').replace(/[أإآ]/g, 'ا').replace(/ة/g, 'ه').replace(/ى/g, 'ي').trim();

export const CommandPalette: React.FC<CommandPaletteProps> = ({ open, onClose, onSelect, activeTab }) => {
  const { t } = useLanguage();
  const { groups, settings, shortcuts } = useDashboardNav();
  const [query, setQuery] = useState('');
  const [cursor, setCursor] = useState(0);
  const inputRef = useRef<HTMLInputElement>(null);
  const restoreRef = useRef<HTMLElement | null>(null);

  const entries = useMemo(() => [
    ...groups.flatMap(group => group.items.map(item => ({ ...item, id: item.id as DashboardRoute, group: group.label }))),
    ...shortcuts,
    { ...settings, id: settings.id as DashboardRoute, group: '' },
  ], [groups, settings, shortcuts]);
  const results = useMemo(() => {
    const needle = normalize(query);
    return needle ? entries.filter(entry => normalize(`${entry.label} ${entry.group} ${entry.id}`).includes(needle)) : entries;
  }, [entries, query]);

  useEffect(() => {
    if (!open) return;
    restoreRef.current = document.activeElement as HTMLElement | null;
    setQuery(''); setCursor(0);
    inputRef.current?.focus();
    return () => restoreRef.current?.focus?.();
  }, [open]);

  if (!open) return null;
  const choose = (route: DashboardRoute) => { onClose(); onSelect(route); };
  const handleKeyDown = (event: React.KeyboardEvent) => {
    if (event.key === 'Escape') { event.preventDefault(); onClose(); }
    else if (event.key === 'ArrowDown') { event.preventDefault(); setCursor(index => (index + 1) % Math.max(results.length, 1)); }
    else if (event.key === 'ArrowUp') { event.preventDefault(); setCursor(index => (index - 1 + results.length) % Math.max(results.length, 1)); }
    else if (event.key === 'Enter' && results[cursor]) { event.preventDefault(); choose(results[cursor].id); }
    else if (event.key === 'Tab') event.preventDefault();
  };

  return (
    <div className="ordium-command" role="dialog" aria-modal="true" aria-label={t('dashboard.command.open', 'انتقال سريع')} onKeyDown={handleKeyDown}>
      <button type="button" tabIndex={-1} className="ordium-command-scrim" onClick={onClose} aria-label={t('common.close', 'إغلاق')} />
      <div className="ordium-command-panel">
        <label className="ordium-command-field">
          <Search aria-hidden="true" className="w-4 h-4 shrink-0" />
          <input ref={inputRef} type="text" value={query} onChange={event => { setQuery(event.target.value); setCursor(0); }} placeholder={t('dashboard.command.placeholder', 'إلى أين تريد الذهاب؟')} aria-label={t('dashboard.command.open', 'انتقال سريع')} role="combobox" aria-expanded="true" aria-controls="ordium-command-list" aria-activedescendant={results[cursor] ? `ordium-command-${results[cursor].id.replace('/', '-')}` : undefined} autoComplete="off" />
          <kbd dir="ltr">Esc</kbd>
        </label>
        <ul id="ordium-command-list" role="listbox" className="ordium-command-list">
          {results.length === 0 ? <li className="ordium-command-empty" role="presentation">{t('dashboard.command.empty', 'لا توجد صفحة بهذا الاسم.')}</li> : results.map((entry, index) => (
            <li key={entry.id} id={`ordium-command-${entry.id.replace('/', '-')}`} role="option" aria-selected={index === cursor} className="ordium-command-item" onMouseMove={() => setCursor(index)} onClick={() => choose(entry.id)}>
              <entry.Icon aria-hidden="true" className="w-4 h-4 shrink-0" strokeWidth={1.75} />
              <span className="flex-1 min-w-0 truncate">{entry.label}</span>
              {entry.id === activeTab ? <span className="ordium-command-meta">{t('dashboard.command.current', 'الصفحة الحالية')}</span> : entry.group && <span className="ordium-command-meta">{entry.group}</span>}
              <CornerDownLeft aria-hidden="true" className="ordium-command-enter w-3.5 h-3.5 shrink-0" />
            </li>
          ))}
        </ul>
      </div>
    </div>
  );
};
