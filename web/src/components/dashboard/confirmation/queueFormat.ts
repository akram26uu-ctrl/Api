/** Display helpers for the confirmation queue: Algiers clock times, relative ages, amounts, phones. */
import { localeFor } from '../../../lib/format';

export const ALGIERS_TZ = 'Africa/Algiers';
const DINAR: Record<string, string> = { ar: 'د.ج', fr: 'DA', en: 'DZD' };

type Translate = (key: string, fallback?: string) => string;

const dayKey = (date: Date) =>
  new Intl.DateTimeFormat('en-CA', { timeZone: ALGIERS_TZ, year: 'numeric', month: '2-digit', day: '2-digit' }).format(date);

/** "14:00" today, "غدًا 09:00" tomorrow, "3 déc. 09:00" later — always on the Algiers clock. */
export function formatCallTime(iso: string, language: string, t: Translate, now: Date = new Date()): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return '';
  const locale = `${localeFor(language)}-u-nu-latn`;
  const time = new Intl.DateTimeFormat(locale, { timeZone: ALGIERS_TZ, hour: '2-digit', minute: '2-digit', hourCycle: 'h23' }).format(date);
  const day = dayKey(date);
  if (day === dayKey(now)) return time;
  if (day === dayKey(new Date(now.getTime() + 86_400_000))) return `${t('dashboard.confirmation.queue.tomorrow', 'غدًا')} ${time}`;
  const dateLabel = new Intl.DateTimeFormat(locale, { timeZone: ALGIERS_TZ, day: 'numeric', month: 'short' }).format(date);
  return `${dateLabel} ${time}`;
}

/** "قبل ساعتين" / "il y a 2 heures" / "2 hours ago". */
export function formatAgo(iso: string, language: string, now: Date = new Date()): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return '';
  const minutes = Math.round((now.getTime() - date.getTime()) / 60_000);
  const rtf = new Intl.RelativeTimeFormat(`${localeFor(language)}-u-nu-latn`, { numeric: 'auto' });
  if (Math.abs(minutes) < 60) return rtf.format(-Math.max(1, minutes), 'minute');
  const hours = Math.round(minutes / 60);
  if (Math.abs(hours) < 24) return rtf.format(-hours, 'hour');
  return rtf.format(-Math.round(hours / 24), 'day');
}

/** How long until a future time: "بعد 25 دقيقة" — null when it is a day or more away. */
export function formatIn(iso: string, language: string, now: Date = new Date()): string | null {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return null;
  const minutes = Math.max(1, Math.round((date.getTime() - now.getTime()) / 60_000));
  const rtf = new Intl.RelativeTimeFormat(`${localeFor(language)}-u-nu-latn`, { numeric: 'auto' });
  if (minutes < 60) return rtf.format(minutes, 'minute');
  if (minutes < 12 * 60) return rtf.format(Math.round(minutes / 60), 'hour');
  return null;
}

/** "4 800 د.ج" — whole dinars, Latin digits, space-grouped as dinar prices are written in Algeria. */
export function formatDzd(value: string | number, language: string): string {
  const amount = Number(value);
  const locale = language === 'en' ? 'en-GB' : 'fr-DZ';
  const number = new Intl.NumberFormat(`${locale}-u-nu-latn`, { maximumFractionDigits: 0 }).format(Number.isFinite(amount) ? amount : 0);
  return `${number} ${DINAR[language] || 'DZD'}`;
}

/** "0550 12 34 56" for a 10-digit Algerian number; anything else as stored. */
export function formatPhone(phone: string | null): string {
  if (!phone) return '';
  const digits = phone.replace(/\D/g, '');
  const local = digits.length === 12 && digits.startsWith('213') ? `0${digits.slice(3)}` : digits;
  if (/^0\d{9}$/.test(local)) return `${local.slice(0, 4)} ${local.slice(4, 6)} ${local.slice(6, 8)} ${local.slice(8)}`;
  return phone;
}
