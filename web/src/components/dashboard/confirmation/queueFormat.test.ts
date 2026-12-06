import { describe, expect, it } from 'vitest';
import { formatAgo, formatCallTime, formatDzd, formatIn, formatPhone } from './queueFormat';

const NOW = new Date('2026-11-28T10:00:00Z'); // 11:00 in Algiers
const t = (_key: string, fallback?: string) => fallback ?? _key;
// Intl groups with narrow no-break spaces; compare with plain spaces.
const plain = (value: string) => value.replace(/\s/g, ' ');

describe('formatDzd', () => {
  it('groups thousands and adds the per-language currency', () => {
    expect(plain(formatDzd(4800, 'fr'))).toBe('4 800 DA');
    expect(plain(formatDzd('4800', 'ar'))).toBe('4 800 د.ج');
    expect(formatDzd(4800, 'en')).toBe('4,800 DZD');
  });
  it('treats non-numbers as 0', () => {
    expect(formatDzd('abc', 'en')).toBe('0 DZD');
  });
});

describe('formatPhone', () => {
  it('formats a 10-digit local number', () => {
    expect(formatPhone('0550123456')).toBe('0550 12 34 56');
  });
  it('turns +213 into the local form', () => {
    expect(formatPhone('+213550123456')).toBe('0550 12 34 56');
  });
  it('leaves other shapes as stored and null as empty', () => {
    expect(formatPhone('123')).toBe('123');
    expect(formatPhone(null)).toBe('');
  });
});

describe('formatAgo / formatIn', () => {
  it('writes relative ages', () => {
    expect(formatAgo('2026-11-28T08:00:00Z', 'en', NOW)).toBe('2 hours ago');
    expect(formatAgo('2026-11-28T09:59:30Z', 'en', NOW)).toBe('1 minute ago');
    expect(formatAgo('2026-11-25T10:00:00Z', 'en', NOW)).toBe('3 days ago');
    expect(formatAgo('2026-11-28T08:00:00Z', 'fr', NOW)).toBe('il y a 2 heures');
    expect(formatAgo('nope', 'en', NOW)).toBe('');
  });
  it('writes time until a near future moment, null when a day away or invalid', () => {
    expect(formatIn('2026-11-28T10:25:00Z', 'en', NOW)).toBe('in 25 minutes');
    expect(formatIn('2026-11-28T13:00:00Z', 'en', NOW)).toBe('in 3 hours');
    expect(formatIn('2026-11-29T10:00:00Z', 'en', NOW)).toBeNull();
    expect(formatIn('nope', 'en', NOW)).toBeNull();
  });
});

describe('formatCallTime (Algiers clock)', () => {
  it('shows only the time for today', () => {
    expect(formatCallTime('2026-11-28T13:00:00Z', 'en', t, NOW)).toBe('14:00');
  });
  it('prefixes tomorrow', () => {
    expect(formatCallTime('2026-11-29T08:00:00Z', 'en', t, NOW)).toBe('غدًا 09:00');
  });
  it('shows the date for later days', () => {
    expect(formatCallTime('2026-12-03T08:00:00Z', 'en', t, NOW)).toBe('3 Dec 09:00');
  });
  it('uses the Algiers day, not the machine day, at midnight', () => {
    // 23:30Z is 00:30 on the 29th in Algiers: that is "tomorrow" relative to 22:00Z (23:00 on the 28th).
    expect(formatCallTime('2026-11-28T23:30:00Z', 'en', t, new Date('2026-11-28T22:00:00Z'))).toBe('غدًا 00:30');
    expect(formatCallTime('2026-11-28T22:30:00Z', 'en', t, new Date('2026-11-28T22:00:00Z'))).toBe('23:30');
  });
  it('returns an empty string for an invalid date', () => {
    expect(formatCallTime('nope', 'en', t, NOW)).toBe('');
  });
});
