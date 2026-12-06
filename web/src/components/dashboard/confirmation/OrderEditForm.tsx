/**
 * Editing an order (D14) — in the call screen and in the order drawer.
 *
 * Field-level: product quantities change with steppers, the delivery place and the
 * customer open in place (on a phone, from a one-line summary with «تعديل»). Only the
 * fields that changed are sent (`PATCH /orders/{id}`, workspace rules: structured
 * 409/422). The amount difference shows live before saving; after saving the server's
 * total is the one shown. Phone/address/products edited after scoring get a badge (D15);
 * orders from a linked store platform get a note that the store is not updated (D16).
 */
import React, { useEffect, useMemo, useState } from 'react';
import { Minus, Plus, Trash2 } from 'lucide-react';
import { useLanguage } from '../../../i18n/LanguageContext';
import { ordiumClient, OrdiumApiError, type RequestScope } from '../../../lib/api/client';
import { inventoryApi } from '../../../lib/api/inventory';
import type { GeoWilaya, Order, OrderEditItem, OrderEditPatch, Product } from '../../../lib/api/types';
import { formatDzd, formatPhone } from './queueFormat';

/** Sources that are not a linked store platform: the API itself and the merchant's own site (gets `order.updated`). */
const NOT_A_PLATFORM = new Set(['api', 'custom', 'simulator', 'dashboard']);
const MAX_QUANTITY = 10000;

const FIELDS = ['first_name', 'last_name', 'phone', 'wilaya', 'commune', 'address', 'stop_desk_id', 'delivery_type', 'total_amount', 'items'] as const;
type Field = typeof FIELDS[number];
interface Line { key: string; id?: string; productId?: string; name: string; price: number; quantity: number; originalQuantity?: number }

const fold = (value: string) => value.toLowerCase().normalize('NFD').replace(/[̀-ًͯ-ْ]/g, '').replace(/[^\p{L}\p{N}]+/gu, '');

/** The geo entry for a stored wilaya (code, French or Arabic name), if any. */
function findWilaya(list: GeoWilaya[], raw: string): GeoWilaya | undefined {
  const value = raw.trim();
  if (!value) return undefined;
  const digits = value.match(/^\D*(\d{1,2})\D*$/);
  if (digits) return list.find(w => Number(w.code) === Number(digits[1]));
  const key = fold(value);
  return list.find(w => fold(w.name) === key || fold(w.name_ar) === key);
}
const findCommune = (wilaya: GeoWilaya | undefined, raw: string) => {
  const key = fold(raw);
  return key ? wilaya?.communes.find(c => fold(c.name) === key || fold(c.name_ar) === key) : undefined;
};

/** Leaving with an unsaved edit: the first press only warns; the same action again within this time proceeds. */
export const LEAVE_CONFIRM_MS = 3000;

/** Moves focus to the edit form's save button (or discard) so the agent sees what is unsaved. */
export function focusEditActions(root: ParentNode | null = document) {
  const actions = root?.querySelector('[data-order-edit-actions]');
  const target = actions?.querySelector<HTMLButtonElement>('button[type=submit]:not(:disabled)') || actions?.querySelector<HTMLButtonElement>('button:not(:disabled)');
  target?.focus();
  target?.scrollIntoView({ block: 'nearest' });
}

export const isLinkedStoreOrder = (order: Order) => Boolean(order.source && !NOT_A_PLATFORM.has(order.source));

/** «عُدِّلت بعد التقييم» (D15). */
export const EditedAfterScoringBadge: React.FC = () => {
  const { t } = useLanguage();
  return (
    <span className="inline-flex items-center rounded-full bg-[var(--ordium-warning)]/12 px-2.5 py-0.5 text-xs font-semibold text-[var(--ordium-warning)]"
      title={t('dashboard.confirmation.edit.edited_badge_hint', 'تغيّر الهاتف أو العنوان أو المنتجات بعد تقييم الخطر، ولم يُعَد التقييم.')}>
      {t('dashboard.confirmation.edit.edited_badge', 'عُدِّلت بعد التقييم')}
    </span>
  );
};

export interface OrderEditFormProps {
  order: Order;
  /** The total the delta is measured against (the order as it was when the screen opened). */
  baseTotal: number;
  /** `call`: the call screen's order section; `drawer`: everything open, with a close button. */
  layout: 'call' | 'drawer';
  disabled?: boolean;
  /** Set by the parent after a save, shown under the total (the form remounts on save). */
  savedFlags?: string[] | null;
  /** Known before saving (e.g. the drawer saw the shipment leave): the form is read only. */
  lockedReason?: string | null;
  onSaved: (order: Order, flags: string[]) => void;
  onDirtyChange?: (dirty: boolean) => void;
  /** Lets the call screen handle `claimed_by_other` / `already_resolved` its own way; true = handled. */
  onConflict?: (error: OrdiumApiError) => boolean;
  onClose?: () => void;
  /** Pins the save to the store/environment the screen was opened in (see RequestScope). */
  scope?: RequestScope;
}

export const OrderEditForm: React.FC<OrderEditFormProps> = ({ order, baseTotal, layout, disabled = false, savedFlags, lockedReason, onSaved, onDirtyChange, onConflict, onClose, scope }) => {
  const { t, language } = useLanguage();
  const drawer = layout === 'drawer';
  const status = order.status;

  // ---- reference data ----
  const [geo, setGeo] = useState<GeoWilaya[] | null>(null);
  const [geoError, setGeoError] = useState(false);
  useEffect(() => {
    let active = true;
    ordiumClient.getGeoWilayas().then(list => { if (active) setGeo(list); }).catch(() => { if (active) setGeoError(true); });
    return () => { active = false; };
  }, []);

  // ---- the order as it is (the comparison base) ----
  const address = order.shipping_address;
  const initialWilaya = useMemo(() => (geo ? findWilaya(geo, address?.state || '') : undefined), [geo, address?.state]);
  const initialCommune = useMemo(() => findCommune(initialWilaya, address?.city || ''), [initialWilaya, address?.city]);
  const originalLines = useMemo<Line[]>(() => (order.items || []).map(item => ({ key: item.id, id: item.id, name: item.name, price: item.price, quantity: item.quantity, originalQuantity: item.quantity })), [order.items]);
  const initialType = order.delivery_type === 'stop_desk' ? 'stop_desk' : 'home';
  const nameParts = useMemo(() => {
    if (order.first_name !== undefined || order.last_name !== undefined) return { first: order.first_name || '', last: order.last_name || '' };
    const [first = '', ...rest] = order.customer.name.split(' ');
    return { first, last: rest.join(' ') };
  }, [order.customer.name, order.first_name, order.last_name]);

  // ---- drafts (null = untouched) ----
  const [lines, setLines] = useState<Line[]>(originalLines);
  const [wilayaCode, setWilayaCode] = useState<string | null>(null);
  const [commune, setCommune] = useState<string | null>(null);
  const [street, setStreet] = useState<string | null>(null);
  const [deliveryType, setDeliveryType] = useState<'home' | 'stop_desk'>(initialType);
  const [stopDesk, setStopDesk] = useState<string>(order.stop_desk_id || '');
  const [firstName, setFirstName] = useState<string | null>(null);
  const [lastName, setLastName] = useState<string | null>(null);
  const [phone, setPhone] = useState<string | null>(null);
  const [totalText, setTotalText] = useState<string | null>(null);
  const [placeOpen, setPlaceOpen] = useState(drawer);
  const [customerOpen, setCustomerOpen] = useState(drawer);
  const [totalOpen, setTotalOpen] = useState(false);
  const [adding, setAdding] = useState(false);
  const [products, setProducts] = useState<Product[] | null>(null);
  const [productsError, setProductsError] = useState(false);
  const [addProduct, setAddProduct] = useState('');
  const [addQuantity, setAddQuantity] = useState(1);
  const [addPrice, setAddPrice] = useState('');
  const [saving, setSaving] = useState(false);
  const [errors, setErrors] = useState<Partial<Record<Field, string>>>({});
  const [general, setGeneral] = useState<string | null>(null);
  const [locked, setLocked] = useState<string | null>(lockedReason ?? null);
  useEffect(() => { if (lockedReason) setLocked(lockedReason); }, [lockedReason]);

  const selectedWilaya = geo?.find(w => w.code === (wilayaCode ?? initialWilaya?.code));
  const communeValue = commune ?? (initialCommune?.name || address?.city || '');

  // ---- what changed ----
  const linesChanged = lines.length !== originalLines.length || lines.some(line => !line.id || line.quantity !== line.originalQuantity);
  const linesTotal = (list: Line[]) => list.reduce((sum, line) => sum + line.price * line.quantity, 0);
  const totalOverride = totalText !== null && totalText.trim() !== '' ? Number(totalText.replace(',', '.')) : null;
  const estimate = totalOverride !== null && Number.isFinite(totalOverride)
    ? totalOverride
    : order.amount + (linesChanged ? linesTotal(lines) - linesTotal(originalLines) : 0);

  const patch = useMemo((): OrderEditPatch => {
    const body: OrderEditPatch = {};
    if (firstName !== null && firstName.trim() !== nameParts.first) body.first_name = firstName.trim();
    if (lastName !== null && lastName.trim() !== nameParts.last) body.last_name = lastName.trim();
    if (phone !== null && phone.replace(/\s+/g, '') !== (order.customer.phone || '').replace(/\s+/g, '')) body.phone = phone.trim();
    const wilayaChanged = wilayaCode !== null && wilayaCode !== initialWilaya?.code;
    if (wilayaChanged && selectedWilaya) body.wilaya = selectedWilaya.name;
    if (wilayaChanged || (commune !== null && commune !== (initialCommune?.name || address?.city || ''))) body.commune = commune ?? '';
    if (street !== null && street.trim() !== (address?.street1 || '')) body.address = street.trim();
    if (deliveryType !== initialType || (deliveryType === 'stop_desk' && stopDesk.trim() !== (order.stop_desk_id || ''))) {
      body.delivery_type = deliveryType;
      if (deliveryType === 'stop_desk') body.stop_desk_id = stopDesk.trim() || null;
    }
    if (linesChanged) {
      const items: OrderEditItem[] = [];
      const kept = new Set(lines.map(line => line.id).filter(Boolean));
      originalLines.forEach(line => { if (!kept.has(line.id)) items.push({ id: line.id, remove: true }); });
      lines.forEach(line => {
        if (line.id && line.quantity !== line.originalQuantity) items.push({ id: line.id, quantity: line.quantity });
        if (!line.id && line.productId) items.push({ product_id: line.productId, quantity: line.quantity, unit_price: line.price });
      });
      if (items.length) body.items = items;
    }
    // A typed total is kept even when it equals the old one, if the lines changed: otherwise the
    // server would recompute Σ lines + fee, an amount (and upsell) the agent never saw.
    if (totalOverride !== null && (linesChanged || totalOverride !== order.amount)) body.total_amount = totalOverride;
    return body;
  }, [address?.city, address?.street1, commune, deliveryType, firstName, initialCommune?.name, initialType, initialWilaya?.code, lastName, lines, linesChanged, nameParts, order.amount, order.customer.phone, order.stop_desk_id, originalLines, phone, selectedWilaya, stopDesk, street, totalOverride, wilayaCode]);
  const dirty = Object.keys(patch).length > 0;
  useEffect(() => { onDirtyChange?.(dirty); }, [dirty, onDirtyChange]);
  useEffect(() => () => onDirtyChange?.(false), [onDirtyChange]);

  const editable = !locked && (status === 'pending' || status === 'confirmed');
  const off = disabled || saving || !editable;

  const fieldMessage = (field: Field): string => ({
    first_name: t('dashboard.confirmation.edit.error_name', 'الاسم مطلوب.'),
    last_name: t('dashboard.confirmation.edit.error_name', 'الاسم مطلوب.'),
    phone: t('dashboard.confirmation.edit.error_phone', 'رقم هاتف جزائري غير صالح.'),
    wilaya: t('dashboard.confirmation.edit.error_wilaya', 'اختر ولاية من القائمة.'),
    commune: t('dashboard.confirmation.edit.error_commune', 'اختر بلدية من هذه الولاية.'),
    address: t('dashboard.confirmation.edit.error_address', 'العنوان مطلوب.'),
    stop_desk_id: t('dashboard.confirmation.edit.error_stop_desk', 'أدخل رمز نقطة المكتب.'),
    delivery_type: t('dashboard.confirmation.edit.error_stop_desk', 'أدخل رمز نقطة المكتب.'),
    total_amount: t('dashboard.confirmation.edit.error_total', 'المجموع غير صالح.'),
    items: t('dashboard.confirmation.edit.error_items', 'تحقّق من المنتجات: الكمية والسعر.'),
  })[field];
  const lockedText = (reason: string) => (reason === 'shipment_sent'
    ? t('dashboard.confirmation.edit.locked_shipment', 'أُرسلت شحنة هذه الطلبية إلى شركة التوصيل، فلم يعد تعديلها ممكنًا.')
    : t('dashboard.confirmation.edit.locked_status', 'لم تعد هذه الطلبية قابلة للتعديل: التعديل ممكن ما دامت بانتظار التأكيد أو مؤكَّدة.'));

  /** Checks the browser can make before sending. */
  const localErrors = (): Partial<Record<Field, string>> => {
    const found: Partial<Record<Field, string>> = {};
    if (patch.first_name !== undefined && !patch.first_name) found.first_name = fieldMessage('first_name');
    if (patch.last_name !== undefined && !patch.last_name) found.last_name = fieldMessage('last_name');
    if (patch.phone !== undefined && !/^\+?[\d\s.-]{9,20}$/.test(patch.phone)) found.phone = fieldMessage('phone');
    if (patch.commune !== undefined && !patch.commune) found.commune = fieldMessage('commune');
    if (patch.address !== undefined && !patch.address) found.address = fieldMessage('address');
    if (patch.delivery_type === 'stop_desk' && !patch.stop_desk_id) found.stop_desk_id = fieldMessage('stop_desk_id');
    if (patch.total_amount !== undefined && !(patch.total_amount > 0)) found.total_amount = fieldMessage('total_amount');
    return found;
  };

  const save = async (event?: React.FormEvent) => {
    event?.preventDefault();
    if (!dirty || off) return;
    const found = localErrors();
    setErrors(found);
    setGeneral(null);
    if (Object.keys(found).length) {
      if (found.commune || found.address || found.stop_desk_id) setPlaceOpen(true);
      if (found.first_name || found.last_name || found.phone) setCustomerOpen(true);
      return;
    }
    setSaving(true);
    try {
      const result = await ordiumClient.editOrder(order.id, patch, { scope });
      onSaved(result.order, result.flags);
    } catch (err) {
      if (err instanceof OrdiumApiError) {
        if (err.code === 'not_editable') {
          // Nothing here can be saved any more: drop the drafts and show the order as it is.
          reset();
          setLocked(typeof err.detail?.reason === 'string' ? err.detail.reason : 'status');
        } else if (onConflict?.(err)) {
          // handled by the call screen (taken by someone else / settled elsewhere)
        } else if (err.code === 'claimed_by_other') {
          const name = typeof err.detail?.claimed_by_name === 'string' ? err.detail.claimed_by_name : '';
          setGeneral(name
            ? t('dashboard.confirmation.edit.claimed_by', 'يعمل {name} على هذه الطلبية الآن؛ لا يمكن تعديلها حتى ينتهي.').replace('{name}', name)
            : t('dashboard.confirmation.edit.claimed_by_unknown', 'يعمل عضو آخر على هذه الطلبية الآن؛ لا يمكن تعديلها حتى ينتهي.'));
        } else if (err.statusCode === 422 && err.field && (FIELDS as readonly string[]).includes(err.field)) {
          const field = err.field as Field;
          setErrors({ [field]: fieldMessage(field) });
          // A closed section would hide the message: open the one the field is in.
          if (['wilaya', 'commune', 'address', 'stop_desk_id', 'delivery_type'].includes(field)) setPlaceOpen(true);
          if (['first_name', 'last_name', 'phone'].includes(field)) setCustomerOpen(true);
          if (field === 'total_amount') setTotalOpen(true);
        } else {
          setGeneral(`${t('dashboard.confirmation.edit.save_error', 'تعذّر حفظ التعديل.')}${err.message ? ` — ${err.message}` : ''}`);
        }
      } else {
        setGeneral(t('dashboard.confirmation.edit.save_error', 'تعذّر حفظ التعديل.'));
      }
    } finally {
      setSaving(false);
    }
  };

  const reset = () => {
    setLines(originalLines); setWilayaCode(null); setCommune(null); setStreet(null);
    setDeliveryType(initialType); setStopDesk(order.stop_desk_id || ''); setFirstName(null); setLastName(null); setPhone(null);
    setTotalText(null); setTotalOpen(false); setAdding(false); setErrors({}); setGeneral(null);
    if (!drawer) { setPlaceOpen(false); setCustomerOpen(false); }
  };

  const setQuantity = (key: string, quantity: number) =>
    setLines(prev => prev.map(line => (line.key === key ? { ...line, quantity: Math.min(MAX_QUANTITY, Math.max(1, quantity)) } : line)));
  const removeLine = (key: string) => setLines(prev => (prev.length > 1 ? prev.filter(line => line.key !== key) : prev));

  const openAdd = () => {
    setAdding(true);
    if (products === null) {
      inventoryApi.listProducts().then(setProducts).catch(() => { setProducts([]); setProductsError(true); });
    }
  };
  const chosenProduct = products?.find(product => product.id === addProduct);
  useEffect(() => {
    // Same SKU already on the order: start from its price (the catalogue keeps none).
    if (!chosenProduct) return;
    const match = (order.items || []).find(item => item.sku && item.sku === chosenProduct.sku);
    setAddPrice(match ? String(match.price) : '');
  }, [chosenProduct, order.items]);
  const addPriceValue = Number(addPrice.replace(',', '.'));
  const canAdd = Boolean(chosenProduct) && Number.isFinite(addPriceValue) && addPriceValue > 0 && addQuantity >= 1;
  const confirmAdd = () => {
    if (!chosenProduct || !canAdd) return;
    setLines(prev => [...prev, { key: `new-${chosenProduct.id}-${Date.now()}`, productId: chosenProduct.id, name: chosenProduct.name, price: addPriceValue, quantity: addQuantity }]);
    setAdding(false); setAddProduct(''); setAddQuantity(1); setAddPrice('');
  };

  // ---- presentation ----
  const wilayaLabel = (w: GeoWilaya) => `${w.code} · ${language === 'ar' ? w.name_ar : w.name}`;
  const communeLabel = (name: string) => {
    const found = selectedWilaya?.communes.find(c => c.name === name);
    return found ? (language === 'ar' ? found.name_ar : found.name) : name;
  };
  const placeSummary = [
    selectedWilaya ? (language === 'ar' ? selectedWilaya.name_ar : selectedWilaya.name) : address?.state,
    communeValue ? communeLabel(communeValue) : null,
    deliveryType === 'stop_desk' ? t('dashboard.confirmation.edit.to_desk', 'إلى المكتب') : t('dashboard.confirmation.edit.to_home', 'إلى المنزل'),
  ].filter(Boolean).join(' · ');
  const customerName = `${firstName ?? nameParts.first} ${lastName ?? nameParts.last}`.trim();

  const delta = Math.round((estimate - baseTotal) * 100) / 100;
  const deltaText = delta === 0 ? null : `${delta > 0 ? '+' : '−'}${formatDzd(Math.abs(delta), language)}`;
  const deltaLabel = delta > 0
    ? t('dashboard.confirmation.edit.delta_up', 'زيادة {amount} عن المبلغ الأصلي')
    : t('dashboard.confirmation.edit.delta_down', 'نقص {amount} عن المبلغ الأصلي');

  const input = 'min-h-[44px] w-full rounded-[10px] border bg-[var(--ordium-surface-raised)] px-3 text-[15px] text-[var(--ordium-text)] placeholder:text-[var(--ordium-subtle)] focus:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ordium-signal)] disabled:opacity-60';
  const border = (field: Field) => (errors[field] ? 'border-[var(--ordium-danger)]' : 'border-[var(--ordium-border-strong)]');
  const label = 'flex flex-col gap-1.5 text-[13px] text-[var(--ordium-subtle)]';
  const stepper = 'inline-flex h-11 w-11 items-center justify-center rounded-[10px] border border-[var(--ordium-border-strong)] text-[var(--ordium-text)] hover:bg-white/5 disabled:opacity-40 disabled:cursor-not-allowed focus:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ordium-signal)]';
  const textButton = 'inline-flex min-h-[44px] items-center px-2 text-[15px] font-semibold text-[var(--ordium-signal)] hover:underline underline-offset-4 disabled:opacity-50 disabled:no-underline focus:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ordium-signal)] rounded-lg';
  const summaryRow = 'min-h-[44px] w-full items-center justify-between gap-3 rounded-[10px] border border-[var(--ordium-border-strong)] bg-[var(--ordium-surface-raised)] px-3 text-start text-[15px] text-[var(--ordium-text)] hover:border-[var(--ordium-signal)]/50 disabled:opacity-60 focus:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ordium-signal)]';
  const error = (field: Field) => (errors[field] ? <span id={`edit-${order.id}-${field}-error`} role="alert" className="text-[13px] text-[var(--ordium-danger)]">{errors[field]}</span> : null);
  const described = (field: Field) => (errors[field] ? `edit-${order.id}-${field}-error` : undefined);
  // The call screen on a desktop shows the place fields at once; a phone (and a closed row) shows the summary.
  const placeFields = `${placeOpen ? 'grid' : 'hidden'} ${!drawer ? 'md:grid' : ''}`;
  const placeRow = `${placeOpen ? 'hidden' : 'flex'} ${!drawer ? 'md:hidden' : ''}`;

  return (
    <form onSubmit={save} noValidate aria-labelledby={`order-edit-title-${order.id}`}
      className={drawer ? 'flex flex-col gap-4 text-sm' : 'flex flex-col gap-4 rounded-[14px] md:rounded-2xl border border-[var(--ordium-border)] bg-[var(--ordium-surface)] p-3.5 md:p-6 md:gap-5'}>
      <div className={`${drawer ? 'flex' : 'hidden md:flex'} flex-wrap items-baseline justify-between gap-2`}>
        <h2 id={`order-edit-title-${order.id}`} className={`m-0 font-semibold text-[var(--ordium-text)] ${drawer ? 'text-sm' : 'text-lg'}`}>
          {drawer ? t('dashboard.confirmation.edit.title', 'تعديل الطلبية') : t('dashboard.confirmation.screen.order_title', 'الطلبية')}
        </h2>
        <span className="flex flex-wrap items-center gap-2">
          {order.edited_after_scoring && <EditedAfterScoringBadge />}
          {editable && !drawer && <span className="text-[13px] text-[var(--ordium-subtle)]">{t('dashboard.confirmation.edit.hint', 'اضغط أي حقل لتعديله')}</span>}
        </span>
      </div>
      {!drawer && order.edited_after_scoring && <div className="md:hidden"><EditedAfterScoringBadge /></div>}

      {locked && (
        <p role="alert" className="m-0 rounded-xl border border-[var(--ordium-warning)]/25 bg-[var(--ordium-warning)]/[0.08] px-3.5 py-2.5 text-sm text-[var(--ordium-text)]">{lockedText(locked)}</p>
      )}
      {isLinkedStoreOrder(order) && editable && (
        <p className="m-0 text-[13px] leading-relaxed text-[var(--ordium-muted)]">
          {t('dashboard.confirmation.edit.store_note', 'التعديل يُحفظ في Ordium فقط ولا يُرسل إلى متجرك.')}
        </p>
      )}

      {/* Products */}
      <div className="flex flex-col gap-2.5">
        <ul className="m-0 flex list-none flex-col gap-2.5 p-0" aria-label={t('dashboard.confirmation.screen.products', 'المنتجات')}>
          {lines.map(line => (
            <li key={line.key} className="flex items-center justify-between gap-2 md:gap-3 rounded-xl md:bg-[var(--ordium-surface-raised)] md:px-4 md:py-3">
              <span className="flex min-w-0 flex-col">
                <span className="truncate font-semibold text-[var(--ordium-text)]" dir="auto">{line.name}</span>
                <span className="text-[13px] tabular-nums text-[var(--ordium-muted)]">
                  {t('dashboard.confirmation.screen.unit_price', '{price} للقطعة').replace('{price}', formatDzd(line.price, language))}
                </span>
              </span>
              <span className="flex shrink-0 items-center gap-1.5 md:gap-2">
                <button type="button" className={stepper} disabled={off || line.quantity <= 1} onClick={() => setQuantity(line.key, line.quantity - 1)}
                  aria-label={t('dashboard.confirmation.edit.decrease', 'إنقاص الكمية: {name}').replace('{name}', line.name)}>
                  <Minus className="h-4 w-4" aria-hidden="true" />
                </button>
                <span className="min-w-[28px] text-center text-lg font-bold tabular-nums text-[var(--ordium-text)]" aria-live="polite"
                  aria-label={t('dashboard.confirmation.screen.quantity', 'الكمية {count}').replace('{count}', String(line.quantity))}>{line.quantity}</span>
                <button type="button" className={stepper} disabled={off || line.quantity >= MAX_QUANTITY} onClick={() => setQuantity(line.key, line.quantity + 1)}
                  aria-label={t('dashboard.confirmation.edit.increase', 'زيادة الكمية: {name}').replace('{name}', line.name)}>
                  <Plus className="h-4 w-4" aria-hidden="true" />
                </button>
                {lines.length > 1 && (
                  <button type="button" className={`${stepper} border-transparent text-[var(--ordium-muted)] hover:text-[var(--ordium-danger)]`} disabled={off}
                    onClick={() => removeLine(line.key)} aria-label={t('dashboard.confirmation.edit.remove', 'حذف المنتج: {name}').replace('{name}', line.name)}>
                    <Trash2 className="h-4 w-4" aria-hidden="true" />
                  </button>
                )}
              </span>
            </li>
          ))}
        </ul>
        {lines.length === 0 && <p className="m-0 text-sm text-[var(--ordium-muted)]">{t('dashboard.confirmation.screen.no_products', 'لا تحمل الطلبية أسطر منتجات.')}</p>}
        {error('items')}

        {editable && !adding && (
          <button type="button" onClick={openAdd} disabled={off}
            className="min-h-[44px] rounded-xl border border-dashed border-[var(--ordium-border-strong)] bg-transparent text-[15px] text-[var(--ordium-signal)] hover:bg-[var(--ordium-signal)]/[0.06] disabled:opacity-50 focus:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ordium-signal)]">
            + {t('dashboard.confirmation.edit.add_product', 'أضف منتجاً من المخزون')}
          </button>
        )}
        {adding && (
          <fieldset className="m-0 flex flex-col gap-3 rounded-xl border border-dashed border-[var(--ordium-border-strong)] p-3">
            <legend className="px-1 text-[13px] text-[var(--ordium-subtle)]">{t('dashboard.confirmation.edit.add_product', 'أضف منتجاً من المخزون')}</legend>
            {products === null ? (
              <div className="h-11 rounded-[10px] bg-white/[0.06] animate-pulse" aria-hidden="true" />
            ) : products.length === 0 ? (
              <p className="m-0 text-sm text-[var(--ordium-muted)]">
                {productsError ? t('dashboard.confirmation.edit.products_error', 'تعذّر تحميل منتجات المخزون.') : t('dashboard.confirmation.edit.products_empty', 'لا منتجات في مخزون هذا المتجر بعد.')}
              </p>
            ) : (
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-[minmax(0,2fr)_minmax(0,1fr)_minmax(0,1fr)]">
                <label className={label}>{t('dashboard.confirmation.edit.product', 'المنتج')}
                  <select className={`${input} border-[var(--ordium-border-strong)]`} value={addProduct} onChange={event => setAddProduct(event.target.value)} disabled={off}>
                    <option value="">{t('dashboard.confirmation.edit.choose_product', 'اختر منتجًا')}</option>
                    {products.map(product => <option key={product.id} value={product.id}>{product.name}{product.sku ? ` · ${product.sku}` : ''}</option>)}
                  </select>
                </label>
                <label className={label}>{t('dashboard.confirmation.edit.quantity', 'الكمية')}
                  <input type="number" inputMode="numeric" min={1} max={MAX_QUANTITY} className={`${input} border-[var(--ordium-border-strong)] tabular-nums`} value={addQuantity}
                    onChange={event => setAddQuantity(Math.min(MAX_QUANTITY, Math.max(1, Math.floor(Number(event.target.value) || 1))))} disabled={off} />
                </label>
                <label className={label}>{t('dashboard.confirmation.edit.unit_price', 'سعر القطعة (دج)')}
                  <input type="text" inputMode="decimal" dir="ltr" className={`${input} border-[var(--ordium-border-strong)] tabular-nums`} value={addPrice}
                    onChange={event => setAddPrice(event.target.value)} disabled={off} />
                </label>
              </div>
            )}
            <div className="flex flex-wrap items-center justify-end gap-2">
              <button type="button" className={`${textButton} text-[var(--ordium-muted)]`} onClick={() => setAdding(false)}>{t('dashboard.confirmation.edit.cancel', 'إلغاء')}</button>
              {products && products.length > 0 && (
                <button type="button" className={textButton} disabled={!canAdd || off} onClick={confirmAdd}>{t('dashboard.confirmation.edit.add', 'إضافة')}</button>
              )}
            </div>
          </fieldset>
        )}
      </div>

      {/* Delivery place */}
      <button type="button" className={`${summaryRow} ${placeRow}`} onClick={() => setPlaceOpen(true)} disabled={!editable} aria-expanded={placeOpen}>
        <span className="min-w-0 truncate" dir="auto">{placeSummary || '—'}</span>
        {editable && <span className="shrink-0 text-sm text-[var(--ordium-signal)]">{t('dashboard.confirmation.edit.edit', 'تعديل')}</span>}
      </button>
      <div className={`${placeFields} grid-cols-2 gap-3`}>
        <label className={label}>{t('dashboard.confirmation.edit.wilaya', 'الولاية')}
          <select className={`${input} ${border('wilaya')}`} disabled={off || !geo} aria-invalid={Boolean(errors.wilaya)} aria-describedby={described('wilaya')}
            value={wilayaCode ?? initialWilaya?.code ?? ''}
            onChange={event => { setWilayaCode(event.target.value); setCommune(''); setErrors(prev => ({ ...prev, wilaya: undefined, commune: undefined })); }}>
            {!initialWilaya && <option value="">{address?.state || t('dashboard.confirmation.edit.choose', 'اختر')}</option>}
            {(geo || []).map(w => <option key={w.code} value={w.code}>{wilayaLabel(w)}</option>)}
          </select>
          {error('wilaya')}
        </label>
        <label className={label}>{t('dashboard.confirmation.edit.commune', 'البلدية')}
          <select className={`${input} ${border('commune')}`} disabled={off || !geo} aria-invalid={Boolean(errors.commune)} aria-describedby={described('commune')}
            value={communeValue}
            onChange={event => { setCommune(event.target.value); setErrors(prev => ({ ...prev, commune: undefined })); }}>
            {(!communeValue || !selectedWilaya?.communes.some(c => c.name === communeValue)) && <option value={communeValue}>{communeValue || t('dashboard.confirmation.edit.choose', 'اختر')}</option>}
            {(selectedWilaya?.communes || []).map(c => <option key={c.name} value={c.name}>{language === 'ar' ? c.name_ar : c.name}</option>)}
          </select>
          {error('commune')}
        </label>
        {geoError && <p className="col-span-2 m-0 text-[13px] text-[var(--ordium-muted)]">{t('dashboard.confirmation.edit.geo_error', 'تعذّر تحميل قائمة الولايات والبلديات.')}</p>}
        <label className={`${label} col-span-2`}>{t('dashboard.confirmation.edit.address', 'العنوان')}
          <input type="text" dir="auto" maxLength={500} className={`${input} ${border('address')}`} disabled={off} aria-invalid={Boolean(errors.address)} aria-describedby={described('address')}
            value={street ?? (address?.street1 || '')} placeholder={t('dashboard.confirmation.edit.address_placeholder', 'الحي، الشارع، رقم البيت')}
            onChange={event => { setStreet(event.target.value); setErrors(prev => ({ ...prev, address: undefined })); }} />
          {error('address')}
        </label>
        <div role="radiogroup" aria-label={t('dashboard.confirmation.edit.delivery_type', 'نوع التوصيل')} className="col-span-2 grid grid-cols-2 gap-3">
          {(['home', 'stop_desk'] as const).map(value => {
            const checked = deliveryType === value;
            return (
              <button key={value} type="button" role="radio" aria-checked={checked} disabled={off}
                onClick={() => { setDeliveryType(value); setErrors(prev => ({ ...prev, stop_desk_id: undefined })); }}
                className={`min-h-[44px] rounded-[10px] border text-[15px] focus:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ordium-signal)] disabled:opacity-60 ${checked ? 'border-[var(--ordium-signal)] bg-[var(--ordium-signal)]/10 text-[var(--ordium-text)]' : 'border-[var(--ordium-border-strong)] bg-transparent text-[var(--ordium-muted)] hover:text-[var(--ordium-text)]'}`}>
                {value === 'home' ? t('dashboard.confirmation.edit.to_home', 'إلى المنزل') : t('dashboard.confirmation.edit.to_desk', 'إلى المكتب')}
              </button>
            );
          })}
        </div>
        {deliveryType === 'stop_desk' && (
          <label className={`${label} col-span-2`}>{t('dashboard.confirmation.edit.stop_desk', 'رمز نقطة المكتب عند شركة التوصيل')}
            <input type="text" dir="ltr" maxLength={100} className={`${input} ${border('stop_desk_id')}`} disabled={off} aria-invalid={Boolean(errors.stop_desk_id)} aria-describedby={described('stop_desk_id')}
              value={stopDesk} onChange={event => { setStopDesk(event.target.value); setErrors(prev => ({ ...prev, stop_desk_id: undefined })); }} />
            {error('stop_desk_id')}
          </label>
        )}
        {!drawer && placeOpen && (
          <button type="button" className={`${textButton} col-span-2 justify-self-end md:hidden`} onClick={() => setPlaceOpen(false)}>{t('dashboard.confirmation.edit.collapse', 'إخفاء')}</button>
        )}
      </div>

      {/* Customer */}
      {!customerOpen ? (
        <button type="button" className={`${summaryRow} flex`} onClick={() => setCustomerOpen(true)} disabled={!editable} aria-expanded={false}>
          <span className="min-w-0 truncate"><span dir="auto">{customerName || '—'}</span> · <span dir="ltr">{formatPhone(phone ?? order.customer.phone) || '—'}</span></span>
          {editable && <span className="shrink-0 text-sm text-[var(--ordium-signal)]">{t('dashboard.confirmation.edit.edit', 'تعديل')}</span>}
        </button>
      ) : (
        <div className="grid grid-cols-2 gap-3">
          <label className={label}>{t('dashboard.confirmation.edit.first_name', 'الاسم')}
            <input type="text" dir="auto" maxLength={100} className={`${input} ${border('first_name')}`} disabled={off} aria-invalid={Boolean(errors.first_name)} aria-describedby={described('first_name')}
              value={firstName ?? nameParts.first} onChange={event => { setFirstName(event.target.value); setErrors(prev => ({ ...prev, first_name: undefined })); }} />
            {error('first_name')}
          </label>
          <label className={label}>{t('dashboard.confirmation.edit.last_name', 'اللقب')}
            <input type="text" dir="auto" maxLength={100} className={`${input} ${border('last_name')}`} disabled={off} aria-invalid={Boolean(errors.last_name)} aria-describedby={described('last_name')}
              value={lastName ?? nameParts.last} onChange={event => { setLastName(event.target.value); setErrors(prev => ({ ...prev, last_name: undefined })); }} />
            {error('last_name')}
          </label>
          <label className={`${label} col-span-2`}>{t('dashboard.confirmation.edit.phone', 'الهاتف')}
            <input type="tel" dir="ltr" inputMode="tel" maxLength={32} className={`${input} ${border('phone')}`} disabled={off} aria-invalid={Boolean(errors.phone)} aria-describedby={described('phone')}
              value={phone ?? (order.customer.phone || '')} onChange={event => { setPhone(event.target.value); setErrors(prev => ({ ...prev, phone: undefined })); }} />
            {error('phone')}
          </label>
          {!drawer && (
            <button type="button" className={`${textButton} col-span-2 justify-self-end`} onClick={() => setCustomerOpen(false)}>{t('dashboard.confirmation.edit.collapse', 'إخفاء')}</button>
          )}
        </div>
      )}

      {/* Total and the difference */}
      <div className="flex flex-col gap-2 border-t border-[var(--ordium-border)] pt-3 md:pt-4">
        <div className="flex items-baseline justify-between gap-3">
          <span className="text-[var(--ordium-muted)] md:text-base">{t('dashboard.confirmation.edit.total_with_delivery', 'المجموع مع التوصيل')}</span>
          <span className="flex items-baseline gap-2.5">
            {deltaText && (
              <span className={`text-[13px] md:text-sm tabular-nums ${delta > 0 ? 'text-[var(--ordium-success)]' : 'text-[var(--ordium-muted)]'}`}
                aria-label={deltaLabel.replace('{amount}', formatDzd(Math.abs(delta), language))}>{deltaText}</span>
            )}
            {totalOpen ? (
              <label className="flex items-center gap-2">
                <span className="sr-only">{t('dashboard.confirmation.edit.total', 'المجموع')}</span>
                <input type="text" inputMode="decimal" dir="ltr" autoFocus className={`${input} ${border('total_amount')} w-36 text-end text-lg font-bold tabular-nums`} disabled={off}
                  aria-invalid={Boolean(errors.total_amount)} aria-describedby={described('total_amount')}
                  value={totalText ?? String(estimate)} onChange={event => { setTotalText(event.target.value); setErrors(prev => ({ ...prev, total_amount: undefined })); }} />
              </label>
            ) : (
              <button type="button" disabled={!editable || off} onClick={() => setTotalOpen(true)}
                aria-label={t('dashboard.confirmation.edit.total_edit', 'تعديل المجموع')}
                className="rounded-lg px-1 text-[22px] md:text-[26px] font-bold tabular-nums text-[var(--ordium-text)] hover:bg-white/5 disabled:hover:bg-transparent focus:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ordium-signal)]">
                {formatDzd(estimate, language)}
              </button>
            )}
          </span>
        </div>
        {error('total_amount')}
        {dirty && linesChanged && totalOverride === null && (
          <p className="m-0 text-[13px] text-[var(--ordium-subtle)]">{t('dashboard.confirmation.edit.estimate_hint', 'مبلغ تقديري: المنتجات بأسعارها مع رسوم التوصيل نفسها؛ يثبت بعد الحفظ.')}</p>
        )}
        {!dirty && savedFlags && (
          <p role="status" className="m-0 text-[13px] text-[var(--ordium-success)]">{t('dashboard.confirmation.edit.saved', 'حُفظ التعديل.')}</p>
        )}
        {!dirty && savedFlags?.includes('phone_blocked') && (
          <p role="alert" className="m-0 rounded-xl border border-[var(--ordium-danger)]/25 bg-[var(--ordium-danger)]/[0.08] px-3.5 py-2.5 text-sm text-[var(--ordium-text)]">
            {status === 'confirmed'
              ? t('dashboard.confirmation.edit.phone_blocked_confirmed', 'هذا الرقم في قائمة الحظر لديك؛ أُوقف شحن الطلبية حتى المراجعة.')
              : t('dashboard.confirmation.edit.phone_blocked', 'هذا الرقم في قائمة الحظر لديك؛ عادت الطلبية إلى المراجعة.')}
          </p>
        )}
      </div>

      {general && <p role="alert" className="m-0 text-sm text-[var(--ordium-danger)]">{general}</p>}
      {(dirty || drawer) && (
        <div data-order-edit-actions="" className="flex flex-wrap items-center justify-end gap-2">
          {saving && <span role="status" className="me-auto text-sm text-[var(--ordium-muted)]">{t('dashboard.confirmation.saving', 'جارٍ الحفظ…')}</span>}
          {dirty && <button type="button" className={`${textButton} text-[var(--ordium-muted)]`} disabled={saving} onClick={reset}>{t('dashboard.confirmation.edit.discard', 'تجاهل التعديل')}</button>}
          {drawer && onClose && !dirty && <button type="button" className={`${textButton} text-[var(--ordium-muted)]`} onClick={onClose}>{t('dashboard.confirmation.edit.close', 'إغلاق')}</button>}
          {dirty && (
            <button type="submit" disabled={off}
              className="inline-flex min-h-[44px] items-center justify-center rounded-[10px] border border-[var(--ordium-signal)] px-[18px] text-[15px] font-semibold text-[var(--ordium-signal)] hover:bg-[var(--ordium-signal)]/10 disabled:opacity-50 disabled:cursor-not-allowed focus:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ordium-signal)]">
              {t('dashboard.confirmation.edit.save', 'حفظ التعديل')}
            </button>
          )}
        </div>
      )}
    </form>
  );
};
