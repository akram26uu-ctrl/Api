/** Number formats for merchant-facing figures. */

const LOCALES: Record<string, string> = { ar: 'ar-DZ', fr: 'fr-DZ', en: 'en-GB' };
// How each language writes the dinar: Arabic "د.ج", French "DA", English "DZD".
const DINAR: Record<string, string> = { ar: 'د.ج', fr: 'DA', en: 'DZD' };

export const localeFor = (language: string) => LOCALES[language] || 'en-GB';

/** Compact money for metric cards: "0 د.ج", "12,5 k DA", "1.2M DZD". Latin digits in every language. */
export function formatDzdCompact(value: number, language: string): string {
  const amount = Number.isFinite(value) ? value : 0;
  const number = new Intl.NumberFormat(`${localeFor(language)}-u-nu-latn`, { notation: 'compact', maximumFractionDigits: 1 }).format(amount);
  return `${number} ${DINAR[language] || 'DZD'}`;
}

/** Full money amount: "4 500 د.ج", "4 500 DA", "4,500 DZD". Latin digits in every language. */
export function formatDzd(value: number, language: string): string {
  const amount = Number.isFinite(value) ? value : 0;
  const number = new Intl.NumberFormat(`${localeFor(language)}-u-nu-latn`, { maximumFractionDigits: 0 }).format(amount);
  return `${number} ${DINAR[language] || 'DZD'}`;
}

/** A server-supplied link (label, payment page) is followed only when it is plain https,
 *  so a `javascript:` or `data:` value can never run in the dashboard. */
export function safeHttpsUrl(value: string | null | undefined): string | null {
  return typeof value === 'string' && /^https:\/\//i.test(value.trim()) ? value.trim() : null;
}
