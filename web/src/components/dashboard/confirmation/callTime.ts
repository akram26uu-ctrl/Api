/**
 * Call-screen clock helpers. Africa/Algiers is UTC+1 all year (no DST), so local
 * times convert with a fixed offset and are sent as ISO strings ending in +01:00
 * (the API rejects naive datetimes).
 */
const ALGIERS_OFFSET_MS = 60 * 60 * 1000;
const pad = (value: number) => String(value).padStart(2, '0');

/** The Algiers wall-clock fields of an instant. */
export function algiersParts(date: Date) {
  const local = new Date(date.getTime() + ALGIERS_OFFSET_MS);
  return {
    year: local.getUTCFullYear(), month: local.getUTCMonth() + 1, day: local.getUTCDate(),
    hour: local.getUTCHours(), minute: local.getUTCMinutes(),
  };
}

/** "2026-11-27T14:30:00+01:00" for the API. */
export function toAlgiersIso(date: Date): string {
  const p = algiersParts(date);
  const seconds = pad(new Date(date.getTime() + ALGIERS_OFFSET_MS).getUTCSeconds());
  return `${p.year}-${pad(p.month)}-${pad(p.day)}T${pad(p.hour)}:${pad(p.minute)}:${seconds}+01:00`;
}

/** Algiers date "YYYY-MM-DD" (for date inputs). */
export function algiersDate(date: Date): string {
  const p = algiersParts(date);
  return `${p.year}-${pad(p.month)}-${pad(p.day)}`;
}

/** Algiers time "HH:MM" (for time inputs). */
export function algiersTime(date: Date): string {
  const p = algiersParts(date);
  return `${pad(p.hour)}:${pad(p.minute)}`;
}

/** The instant for an Algiers date ("YYYY-MM-DD") and time ("HH:MM"); null when invalid. */
export function fromAlgiers(day: string, time: string): Date | null {
  const d = /^(\d{4})-(\d{2})-(\d{2})$/.exec(day);
  const t = /^(\d{2}):(\d{2})/.exec(time);
  if (!d || !t) return null;
  const utc = Date.UTC(Number(d[1]), Number(d[2]) - 1, Number(d[3]), Number(t[1]), Number(t[2])) - ALGIERS_OFFSET_MS;
  return Number.isNaN(utc) ? null : new Date(utc);
}

const minutesOf = (hhmm: string | undefined, fallback: number) => {
  const m = /^(\d{1,2}):(\d{2})/.exec(hhmm || '');
  return m ? Number(m[1]) * 60 + Number(m[2]) : fallback;
};

/**
 * Same rule as the server's next_call_window (D8): a time inside [start, end) on the
 * Algiers clock stays; otherwise it moves to the start of the next calling window.
 */
export function nextCallWindow(at: Date, start = '08:00', end = '21:00'): Date {
  const startMin = minutesOf(start, 8 * 60);
  const endMin = minutesOf(end, 21 * 60);
  const p = algiersParts(at);
  const now = p.hour * 60 + p.minute;
  if (now >= startMin && now < endMin) return at;
  const dayStart = Date.UTC(p.year, p.month - 1, p.day) - ALGIERS_OFFSET_MS;
  const day = now < startMin ? dayStart : dayStart + 86_400_000;
  return new Date(day + startMin * 60_000);
}

/**
 * The next 08:00 on the Algiers clock: today's when it is still before 08:00 (e.g. 02:00),
 * otherwise tomorrow's. `today` says which one it is, for the label.
 */
export function nextMorning(now: Date = new Date()): { at: Date; today: boolean } {
  const p = algiersParts(now);
  const today = p.hour < 8;
  return { at: new Date(Date.UTC(p.year, p.month - 1, p.day + (today ? 0 : 1), 8, 0) - ALGIERS_OFFSET_MS), today };
}
