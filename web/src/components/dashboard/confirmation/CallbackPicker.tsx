/**
 * When to call back (D4, ≤14 days) or until when the order waits (D5, ≤60 days).
 * Quick choices save in one tap; each shows the time it will really be scheduled,
 * because the server moves a time outside the merchant's call hours to the next window (D8).
 */
import React, { useEffect, useState } from 'react';
import { Modal } from '../../common/Modal';
import { Button } from '../../common/Button';
import { useLanguage } from '../../../i18n/LanguageContext';
import { formatCallTime } from './queueFormat';
import { algiersDate, algiersTime, fromAlgiers, nextCallWindow, nextMorning } from './callTime';

export const CALLBACK_MAX_DAYS = 14;
export const POSTPONE_MAX_DAYS = 60;
const DAY_MS = 86_400_000;

export interface CallHours { start: string; end: string }

interface CallbackPickerProps {
  isOpen: boolean;
  mode: 'callback' | 'postponed';
  callHours: CallHours;
  onClose: () => void;
  /** The time the agent chose (the server applies the call-hours shift itself). */
  onPick: (at: Date) => void;
}

const fill = (text: string, values: Record<string, string>) =>
  Object.entries(values).reduce((acc, [key, value]) => acc.split(`{${key}}`).join(value), text);

export const CallbackPicker: React.FC<CallbackPickerProps> = ({ isOpen, mode, callHours, onClose, onPick }) => {
  const { t, language } = useLanguage();
  const [now, setNow] = useState(() => new Date());
  const [custom, setCustom] = useState(false);
  const [day, setDay] = useState('');
  const [time, setTime] = useState('');

  useEffect(() => {
    if (!isOpen) return;
    const opened = new Date();
    setNow(opened);
    setCustom(mode === 'postponed');
    // Day and time come from one instant, so the default is never "today 00:xx" after 22:00.
    if (mode === 'postponed') {
      setDay(algiersDate(new Date(opened.getTime() + DAY_MS)));
      setTime(callHours.start);
    } else {
      const proposal = new Date(opened.getTime() + 2 * 3_600_000);
      setDay(algiersDate(proposal));
      setTime(algiersTime(proposal));
    }
  }, [isOpen, mode, callHours.start]);

  const maxDays = mode === 'postponed' ? POSTPONE_MAX_DAYS : CALLBACK_MAX_DAYS;
  const maxDate = new Date(now.getTime() + maxDays * DAY_MS);
  const when = (date: Date) => formatCallTime(date.toISOString(), language, t, now);

  /** "14:00", or "سيُجدول غدًا 08:00" when the call hours move it. */
  const effective = (date: Date) => {
    const moved = nextCallWindow(date, callHours.start, callHours.end);
    return moved.getTime() !== date.getTime()
      ? { text: fill(t('dashboard.confirmation.screen.scheduled_at', 'سيُجدول {time}'), { time: when(moved) }), moved: true }
      : { text: when(date), moved: false };
  };

  const quick = [
    { key: 'h1', label: t('dashboard.confirmation.screen.in_1h', 'بعد ساعة'), at: new Date(now.getTime() + 3_600_000) },
    { key: 'h3', label: t('dashboard.confirmation.screen.in_3h', 'بعد 3 ساعات'), at: new Date(now.getTime() + 3 * 3_600_000) },
    (() => {
      const morning = nextMorning(now);
      return {
        key: 'am',
        label: morning.today
          ? t('dashboard.confirmation.screen.this_morning', 'صباح اليوم')
          : t('dashboard.confirmation.screen.tomorrow_morning', 'غدًا صباحًا'),
        at: morning.at,
      };
    })(),
  ];

  const chosen = custom ? fromAlgiers(day, time) : null;
  const chosenError = !custom || !chosen
    ? (custom ? t('dashboard.confirmation.screen.pick_invalid', 'اختر تاريخًا ووقتًا صحيحين') : null)
    : chosen.getTime() <= Date.now()
      ? t('dashboard.confirmation.screen.pick_past', 'اختر وقتًا في المستقبل')
      : chosen.getTime() > maxDate.getTime()
        ? fill(t('dashboard.confirmation.screen.pick_too_far', 'الحد الأقصى {days} يومًا من الآن'), { days: String(maxDays) })
        : null;
  const chosenEffective = chosen && !chosenError ? effective(chosen) : null;

  const title = mode === 'postponed'
    ? t('dashboard.confirmation.screen.postpone_title', 'إلى متى تُؤجَّل الطلبية؟')
    : t('dashboard.confirmation.screen.callback_title', 'متى نعيد الاتصال؟');
  const description = fill(t('dashboard.confirmation.screen.call_hours_note', 'ساعات الاتصال {start}–{end} بتوقيت الجزائر.'), { start: `\u2066${callHours.start}`, end: `${callHours.end}\u2069` });  // LTR isolate: the range keeps its order in Arabic
  const inputClass = 'min-h-[44px] w-full rounded-[10px] border border-[var(--ordium-border-strong)] bg-[var(--ordium-surface-raised)] px-3 text-[15px] text-[var(--ordium-text)] focus:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ordium-signal)]';

  return (
    <Modal isOpen={isOpen} onClose={onClose} title={title} description={description} maxWidth="md">
      <div className="space-y-4">
        {mode === 'callback' && (
          <ul className="flex flex-col gap-2">
            {quick.map(option => {
              const result = effective(option.at);
              return (
                <li key={option.key}>
                  <button
                    type="button"
                    onClick={() => onPick(option.at)}
                    className="flex w-full min-h-[44px] items-center justify-between gap-3 rounded-[10px] border border-[var(--ordium-border-strong)] px-3.5 py-2 text-start text-[15px] text-[var(--ordium-text)] hover:bg-white/5 focus:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ordium-signal)]"
                  >
                    <span>{option.label}</span>
                    <span className={`text-[13px] tabular-nums ${result.moved ? 'text-[var(--ordium-warning)]' : 'text-[var(--ordium-muted)]'}`}>{result.text}</span>
                  </button>
                </li>
              );
            })}
            <li>
              <button
                type="button"
                onClick={() => setCustom(open => !open)}
                aria-expanded={custom}
                className="w-full min-h-[44px] rounded-[10px] px-3.5 text-start text-[15px] text-[var(--ordium-accent)] hover:bg-white/5 focus:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ordium-signal)]"
              >
                {t('dashboard.confirmation.screen.pick_specific', 'تاريخ ووقت محدَّدان')}
              </button>
            </li>
          </ul>
        )}

        {custom && (
          <div className="space-y-3">
            <div className="grid grid-cols-2 gap-3">
              <label className="flex flex-col gap-1.5 text-[13px] text-[var(--ordium-subtle)]">
                {t('dashboard.confirmation.screen.pick_date', 'التاريخ')}
                <input type="date" className={inputClass} value={day} min={algiersDate(now)} max={algiersDate(maxDate)} onChange={event => setDay(event.target.value)} />
              </label>
              <label className="flex flex-col gap-1.5 text-[13px] text-[var(--ordium-subtle)]">
                {t('dashboard.confirmation.screen.pick_time', 'الوقت')}
                <input type="time" className={inputClass} value={time} step={300} onChange={event => setTime(event.target.value)} />
              </label>
            </div>
            <p className={`text-[13px] ${chosenError ? 'text-[var(--ordium-danger)]' : chosenEffective?.moved ? 'text-[var(--ordium-warning)]' : 'text-[var(--ordium-muted)]'}`} role="status">
              {chosenError ?? chosenEffective?.text}
            </p>
            <div className="flex justify-end">
              <Button className="confirmation-btn" disabled={!chosen || Boolean(chosenError)} onClick={() => { if (chosen && !chosenError) onPick(chosen); }}>
                {t('dashboard.confirmation.screen.pick_save', 'حفظ الموعد')}
              </Button>
            </div>
          </div>
        )}
      </div>
    </Modal>
  );
};
