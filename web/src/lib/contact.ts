/** Customer contact helpers shared by the orders list and the order drawer. */

/** Algerian number in international digits (213…), or null when it cannot be dialled. */
export function internationalDzPhone(phone: string | null | undefined): string | null {
  const digits = (phone || '').replace(/\D/g, '');
  const normalized = digits.startsWith('00213') ? digits.slice(2) : digits;
  const international = normalized.startsWith('213') ? normalized : normalized.startsWith('0') ? `213${normalized.slice(1)}` : normalized;
  return international.length >= 11 ? international : null;
}

export function callUrl(phone: string | null | undefined): string | undefined {
  const international = internationalDzPhone(phone);
  return international ? `tel:+${international}` : undefined;
}

export function whatsappUrl(phone: string | null | undefined, text?: string): string | undefined {
  const international = internationalDzPhone(phone);
  if (!international) return undefined;
  return `https://wa.me/${international}${text ? `?text=${encodeURIComponent(text)}` : ''}`;
}
