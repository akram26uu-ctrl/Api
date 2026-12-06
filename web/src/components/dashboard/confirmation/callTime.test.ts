import { describe, expect, it } from 'vitest';
import { algiersDate, algiersParts, algiersTime, fromAlgiers, nextCallWindow, nextMorning, toAlgiersIso } from './callTime';

// Algiers is UTC+1 all year, so 20:59 Algiers = 19:59Z. These run under two TZ
// values in CI (npm run test:tz): the results must not depend on the machine clock.
const algiers = (day: string, time: string) => fromAlgiers(day, time) as Date;

describe('nextCallWindow (08:00-21:00 Algiers)', () => {
  it('keeps 20:59 as is', () => {
    const at = algiers('2026-11-28', '20:59');
    expect(nextCallWindow(at)).toBe(at);
  });
  it('moves 21:00 to 08:00 the next day', () => {
    expect(toAlgiersIso(nextCallWindow(algiers('2026-11-28', '21:00')))).toBe('2026-11-29T08:00:00+01:00');
  });
  it('moves 23:30 to 08:00 the next day, across the month end', () => {
    expect(toAlgiersIso(nextCallWindow(algiers('2026-11-30', '23:30')))).toBe('2026-12-01T08:00:00+01:00');
  });
  it('moves 07:59 to 08:00 the same day', () => {
    expect(toAlgiersIso(nextCallWindow(algiers('2026-11-28', '07:59')))).toBe('2026-11-28T08:00:00+01:00');
  });
  it('keeps 08:00 as is', () => {
    const at = algiers('2026-11-28', '08:00');
    expect(nextCallWindow(at)).toBe(at);
  });
  it('moves just after midnight (00:30) to 08:00 the same day', () => {
    expect(toAlgiersIso(nextCallWindow(algiers('2026-11-28', '00:30')))).toBe('2026-11-28T08:00:00+01:00');
  });
  it('honours custom hours', () => {
    expect(toAlgiersIso(nextCallWindow(algiers('2026-11-28', '09:30'), '10:00', '18:00'))).toBe('2026-11-28T10:00:00+01:00');
    expect(toAlgiersIso(nextCallWindow(algiers('2026-11-28', '18:00'), '10:00', '18:00'))).toBe('2026-11-29T10:00:00+01:00');
  });
});

describe('nextMorning', () => {
  it('before 08:00 Algiers it is today', () => {
    const r = nextMorning(algiers('2026-11-28', '02:00'));
    expect(r.today).toBe(true);
    expect(toAlgiersIso(r.at)).toBe('2026-11-28T08:00:00+01:00');
  });
  it('at 07:59 it is still today', () => {
    expect(nextMorning(algiers('2026-11-28', '07:59')).today).toBe(true);
  });
  it('at 08:00 and after it is tomorrow', () => {
    for (const time of ['08:00', '14:30', '23:59']) {
      const r = nextMorning(algiers('2026-11-28', time));
      expect(r.today).toBe(false);
      expect(toAlgiersIso(r.at)).toBe('2026-11-29T08:00:00+01:00');
    }
  });
});

describe('toAlgiersIso', () => {
  it('always ends with +01:00, whatever the instant', () => {
    for (const iso of ['2026-01-01T00:00:00Z', '2026-06-15T12:34:56Z', '2026-07-01T23:59:59Z', '2026-12-31T23:59:59Z']) {
      expect(toAlgiersIso(new Date(iso))).toMatch(/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+01:00$/);
    }
  });
  it('writes the Algiers wall clock', () => {
    expect(toAlgiersIso(new Date('2026-11-27T13:30:15Z'))).toBe('2026-11-27T14:30:15+01:00');
    expect(toAlgiersIso(new Date('2026-12-31T23:30:00Z'))).toBe('2027-01-01T00:30:00+01:00');
  });
  it('round-trips through fromAlgiers and Date.parse', () => {
    const date = new Date('2026-07-04T09:15:00Z');
    expect(Date.parse(toAlgiersIso(date))).toBe(date.getTime());
    expect(fromAlgiers(algiersDate(date), algiersTime(date))?.getTime()).toBe(date.getTime());
  });
});

describe('algiers fields', () => {
  it('splits an instant into Algiers parts', () => {
    expect(algiersParts(new Date('2026-11-28T23:05:00Z'))).toEqual({ year: 2026, month: 11, day: 29, hour: 0, minute: 5 });
    expect(algiersDate(new Date('2026-11-28T23:05:00Z'))).toBe('2026-11-29');
    expect(algiersTime(new Date('2026-11-28T08:05:00Z'))).toBe('09:05');
  });
  it('fromAlgiers rejects malformed input', () => {
    expect(fromAlgiers('28/11/2026', '10:00')).toBeNull();
    expect(fromAlgiers('2026-11-28', '')).toBeNull();
    expect(fromAlgiers('2026-11-28', '10:00')?.toISOString()).toBe('2026-11-28T09:00:00.000Z');
  });
});
