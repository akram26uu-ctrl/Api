/** Linking on the pending page: each unlinked order line gets a product picker (search the
 *  store's inventory, or create a product from the line) — no trip to the inventory page. */
import React, { useId, useMemo, useState } from 'react';
import { Link2, Plus, Search } from 'lucide-react';
import type { PendingItem, PendingOrderLine, Product } from '../../lib/api/types';
import { Button } from '../common/Button';
import { Drawer } from '../common/Drawer';
import { useLanguage } from '../../i18n/LanguageContext';

const NEW = '__new__';

interface LineProps {
  line: PendingOrderLine;
  products: Product[];
  busy: boolean;
  onLink: (line: PendingOrderLine, choice: { product_id?: string; create?: boolean }) => void;
}

const LinePicker: React.FC<LineProps> = ({ line, products, busy, onLink }) => {
  const { t } = useLanguage();
  const groupId = useId();
  const [query, setQuery] = useState('');
  const [choice, setChoice] = useState<string | null>(null);
  const matches = useMemo(() => {
    const q = query.trim().toLowerCase();
    const list = q ? products.filter(p => p.name.toLowerCase().includes(q) || p.sku.toLowerCase().includes(q)) : products;
    return list.slice(0, 8);
  }, [products, query]);
  const optionCls = (selected: boolean) => `flex items-center gap-3 min-h-11 px-3 rounded-lg cursor-pointer text-sm ${selected ? 'bg-[var(--ordium-signal)]/10 text-white' : 'text-[var(--ordium-muted)] hover:bg-white/5 hover:text-white'}`;

  return (
    <div className="rounded-xl border border-white/10 bg-[var(--ordium-surface-raised)]/40 p-3 space-y-2">
      <p className="text-sm text-white" dir="auto">
        <span className="font-semibold">{line.name}</span> <span className="text-[var(--ordium-subtle)] tabular-nums">×{line.quantity}</span>
        {' '}<span className="text-xs font-mono text-[var(--ordium-subtle)]" dir="ltr">{line.sku ?? t('pending.link.no_sku', '(بدون SKU)')}</span>
      </p>
      <label className="relative block">
        <span className="sr-only">{t('pending.link.search', 'ابحث عن منتج في مخزونك…')}</span>
        <Search className="w-4 h-4 absolute top-1/2 -translate-y-1/2 start-3 text-[var(--ordium-subtle)]" aria-hidden="true" />
        <input value={query} onChange={e => setQuery(e.target.value)} placeholder={t('pending.link.search', 'ابحث عن منتج في مخزونك…')} className="w-full bg-[var(--ordium-surface)] border border-white/10 rounded-lg ps-9 pe-3 min-h-11 text-sm text-white placeholder-[var(--ordium-subtle)] focus:outline-none focus:border-[var(--ordium-signal)]" />
      </label>
      <div role="radiogroup" aria-label={`${t('pending.link.choose', 'اختر المنتج')} — ${line.name}`} className="space-y-0.5">
        {matches.map(p => (
          <label key={p.id} className={optionCls(choice === p.id)}>
            <input type="radio" name={groupId} value={p.id} checked={choice === p.id} onChange={() => setChoice(p.id)} className="accent-[var(--ordium-signal)]" />
            <span className="flex-1 truncate" dir="auto">{p.name}</span>
            <span className="text-xs font-mono text-[var(--ordium-subtle)]" dir="ltr">{p.sku}</span>
          </label>
        ))}
        {products.length > 0 && matches.length === 0 && <p className="px-3 py-2 text-xs text-[var(--ordium-subtle)]">{t('pending.link.no_match', 'لا يوجد منتج بهذا الاسم في مخزونك.')}</p>}
        <label className={optionCls(choice === NEW)}>
          <input type="radio" name={groupId} value={NEW} checked={choice === NEW} onChange={() => setChoice(NEW)} className="accent-[var(--ordium-signal)]" />
          <Plus className="w-4 h-4 shrink-0" aria-hidden="true" />
          <span className="flex-1" dir="auto">{t('pending.link.create', 'منتج جديد بهذا الاسم')}: <span className="text-white">{line.name}</span></span>
        </label>
      </div>
      <Button variant="primary" size="md" disabled={!choice || busy} isLoading={busy}
        onClick={() => choice && onLink(line, choice === NEW ? { create: true } : { product_id: choice })}
        leftIcon={<Link2 className="w-3.5 h-3.5" aria-hidden="true" />}>{t('pending.link.submit', 'اربط')}</Button>
    </div>
  );
};

interface Props {
  item: PendingItem;
  /** Opens the link drawer for one line. */
  onPick: (item: PendingItem, line: PendingOrderLine) => void;
  busy: boolean;
}

export const unlinkedLines = (item: PendingItem) => (item.items ?? []).filter(l => !l.product_id);

/** Unlinked lines of an unmapped_product hold: one compact row each; the picker opens in a drawer. */
export const PendingLinkItems: React.FC<Props> = ({ item, onPick, busy }) => {
  const { t } = useLanguage();
  const lines = unlinkedLines(item);
  if (lines.length === 0) return null;
  return (
    <ul className="mt-2 space-y-1">
      {lines.map(line => (
        <li key={line.id} className="flex items-center gap-2 text-xs text-[var(--ordium-muted)]">
          <span className="min-w-0 flex-1 truncate" dir="auto">
            <span className="text-white">{line.name}</span> <span className="tabular-nums">×{line.quantity}</span> — <span className="text-[var(--ordium-warning)]">{t('pending.link.unlinked', 'غير مربوط')}</span>
          </span>
          {/* One unlinked line: the row's main "Link product" button already opens it, so no second button here. */}
          {lines.length > 1 && <Button variant="outline" size="md" disabled={busy} onClick={() => onPick(item, line)} leftIcon={<Link2 className="w-3.5 h-3.5" aria-hidden="true" />}>{t('pending.link.row_btn', 'ربط')}</Button>}
        </li>
      ))}
    </ul>
  );
};

interface DrawerProps {
  target: { item: PendingItem; line: PendingOrderLine } | null;
  products: Product[] | null;
  busy: boolean;
  onClose: () => void;
  /** Resolves true when the link succeeded; the drawer (and the merchant's choice) stays open on failure. */
  onLink: (item: PendingItem, line: PendingOrderLine, choice: { product_id?: string; create?: boolean }) => Promise<boolean>;
}

/** Bottom-sheet style drawer hosting the full product picker for one line. */
export const PendingLinkDrawer: React.FC<DrawerProps> = ({ target, products, busy, onClose, onLink }) => {
  const { t } = useLanguage();
  return (
    <Drawer isOpen={Boolean(target)} onClose={onClose} width="md" title={t('pending.link.drawer_title', 'ربط المنتج')} description={t('pending.link.hint', 'اختر المنتج المطابق من مخزونك، أو أنشئه بضغطة. يُطبَّق الربط على كل الطلبات الموقوفة بنفس المنتج.')}>
      {target && (products === null
        ? <p className="text-xs text-[var(--ordium-subtle)]">{t('pending.link.loading', 'جارٍ تحميل منتجات المخزون…')}</p>
        : <LinePicker key={target.line.id} line={target.line} products={products} busy={busy} onLink={(l, c) => { void onLink(target.item, l, c).then(ok => { if (ok) onClose(); }); }} />)}
    </Drawer>
  );
};

/** Lines of an out_of_stock hold with what is free now at the merchant's location. */
export const PendingStockLines: React.FC<{ item: PendingItem }> = ({ item }) => {
  const { t, language } = useLanguage();
  const lines = item.items ?? [];
  if (lines.length === 0) return null;
  const locale = language === 'ar' ? 'ar-DZ' : language === 'fr' ? 'fr-DZ' : 'en-GB';
  return (
    <ul className="mt-2 space-y-0.5">
      {lines.map(l => (
        <li key={l.id} className="text-xs text-[var(--ordium-muted)]" dir="auto">
          <span className="text-white">{l.name}</span> ×{l.quantity}
          {l.available != null && <> — <span className={l.available >= l.quantity ? 'text-[var(--ordium-success)]' : 'text-[var(--ordium-danger)]'}>{t('pending.stock_line.available_now', 'متوفر الآن')}: <span className="tabular-nums">{l.available.toLocaleString(locale)}</span></span></>}
        </li>
      ))}
    </ul>
  );
};
