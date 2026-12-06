/**
 * Product types (app/core/business_context.py → PRODUCT_CATEGORIES).
 * A store lists what it sells (first = main type); a product has one type.
 */
import type { Language } from '../i18n/LanguageContext';

type Labels = Record<'ar' | 'fr' | 'en', string>;

export const PRODUCT_CATEGORIES: { code: string; label: Labels }[] = [
  { code: 'fashion', label: { ar: 'ملابس وأزياء', fr: 'Mode et vêtements', en: 'Fashion and clothing' } },
  { code: 'electronics', label: { ar: 'إلكترونيات وهواتف', fr: 'Électronique et téléphones', en: 'Electronics and phones' } },
  { code: 'home_appliances', label: { ar: 'أجهزة منزلية', fr: 'Électroménager', en: 'Home appliances' } },
  { code: 'furniture', label: { ar: 'أثاث وديكور', fr: 'Meubles et déco', en: 'Furniture and decor' } },
  { code: 'beauty_cosmetics', label: { ar: 'تجميل وعناية', fr: 'Beauté et soins', en: 'Beauty and care' } },
  { code: 'food_grocery', label: { ar: 'غذاء وبقالة', fr: 'Alimentation', en: 'Food and grocery' } },
  { code: 'health', label: { ar: 'صحة وشبه صيدلية', fr: 'Santé et parapharmacie', en: 'Health' } },
  { code: 'automotive', label: { ar: 'سيارات وقطع غيار', fr: 'Auto et pièces', en: 'Automotive and parts' } },
  { code: 'sports', label: { ar: 'رياضة', fr: 'Sport', en: 'Sports' } },
  { code: 'jewelry', label: { ar: 'مجوهرات وإكسسوارات', fr: 'Bijoux et accessoires', en: 'Jewelry and accessories' } },
  { code: 'digital_goods', label: { ar: 'منتجات رقمية', fr: 'Produits numériques', en: 'Digital goods' } },
  { code: 'other', label: { ar: 'أخرى', fr: 'Autre', en: 'Other' } },
];

const BY_CODE = new Map(PRODUCT_CATEGORIES.map(c => [c.code, c.label]));

export function productCategoryLabel(code: string | null | undefined, language: Language | string): string {
  if (!code) return '';
  const labels = BY_CODE.get(code);
  if (!labels) return code.replace(/_/g, ' ');
  return labels[(language as 'ar' | 'fr' | 'en')] ?? labels.ar;
}
