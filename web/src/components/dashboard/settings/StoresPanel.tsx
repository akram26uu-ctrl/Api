import React, { useState } from 'react';
import { Building2, Pencil, Plus, Power, RefreshCw } from 'lucide-react';
import { Store } from '../../../lib/api/types';
import { ordiumClient } from '../../../lib/api/client';
import { useLanguage } from '../../../i18n/LanguageContext';
import { Button } from '../../common/Button';
import { LoadingState } from '../../common/EmptyState';
import { PRODUCT_CATEGORIES, productCategoryLabel } from '../../../lib/productCategories';

interface StoresPanelProps {
  stores: Store[];
  onStoresChanged: (stores: Store[]) => void;
  /** First-run mode: only the create form, no list actions. */
  required?: boolean;
  onCreated?: () => void;
}

/** Toggle chips for what a store sells. The first one picked is the store's main type. */
const CategoryPicker: React.FC<{ id: string; value: string[]; onChange: (next: string[]) => void; invalid?: boolean }> = ({ id, value, onChange, invalid }) => {
  const { t, language } = useLanguage();
  return (
    <fieldset id={id} className="mt-4" aria-invalid={invalid || undefined}>
      <legend className="text-sm font-medium text-[var(--ordium-text)]">{t('dashboard.stores.categories_label', 'ماذا يبيع المتجر؟')}</legend>
      <p className="text-xs text-[var(--ordium-subtle)] mt-1">{t('dashboard.stores.categories_hint', 'اختر نوعًا واحدًا أو أكثر. أول نوع تختاره هو النوع الرئيسي للمتجر.')}</p>
      <div className="mt-3 flex flex-wrap gap-2">
        {PRODUCT_CATEGORIES.map(category => {
          const index = value.indexOf(category.code);
          const selected = index >= 0;
          return (
            <button
              key={category.code}
              type="button"
              aria-pressed={selected}
              onClick={() => onChange(selected ? value.filter(code => code !== category.code) : [...value, category.code])}
              className={`settings-chip${selected ? ' settings-chip--on' : ''}`}
            >
              {productCategoryLabel(category.code, language)}
              {index === 0 && <span className="settings-chip-tag">{t('dashboard.stores.category_main', 'رئيسي')}</span>}
            </button>
          );
        })}
      </div>
    </fieldset>
  );
};

/** Create, list, enable and disable stores. Used by Settings and by the first-run dialog. */
export const StoresPanel: React.FC<StoresPanelProps> = ({ stores, onStoresChanged, required = false, onCreated }) => {
  const { t, language } = useLanguage();
  const locale = language === 'ar' ? 'ar-DZ' : language === 'fr' ? 'fr-DZ' : 'en-GB';
  const [name, setName] = useState('');
  const [categories, setCategories] = useState<string[]>([]);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [editCategories, setEditCategories] = useState<string[]>([]);
  const [creating, setCreating] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [pendingId, setPendingId] = useState<string | null>(null);

  const refresh = async () => {
    setLoading(true); setError('');
    try { onStoresChanged(await ordiumClient.getStores()); }
    catch (e) { setError(e instanceof Error ? e.message : t('dashboard.stores.load_error', 'تعذر تحميل المتاجر.')); }
    finally { setLoading(false); }
  };

  const create = async (event?: React.FormEvent) => {
    event?.preventDefault();
    const trimmed = name.trim();
    if (trimmed.length < 2) { setError(t('dashboard.stores.name_required', 'أدخل اسم المتجر.')); return; }
    if (categories.length === 0) { setError(t('dashboard.stores.categories_required', 'اختر نوع المنتجات التي يبيعها المتجر.')); return; }
    setCreating(true); setError('');
    try {
      const created = await ordiumClient.createStore(trimmed, undefined, categories);
      onStoresChanged([...stores, created]);
      setName(''); setCategories([]);
      onCreated?.();
    } catch (e) { setError(e instanceof Error ? e.message : t('dashboard.stores.create_error', 'تعذر إنشاء المتجر.')); }
    finally { setCreating(false); }
  };

  const startEdit = (store: Store) => { setEditingId(store.id); setEditCategories(store.product_categories ?? []); setError(''); };
  const saveCategories = async (store: Store) => {
    if (editCategories.length === 0) { setError(t('dashboard.stores.categories_required', 'اختر نوع المنتجات التي يبيعها المتجر.')); return; }
    setError(''); setPendingId(store.id);
    try {
      const updated = await ordiumClient.updateStore(store.id, { name: store.name, is_active: store.is_active, product_categories: editCategories });
      onStoresChanged(stores.map(item => item.id === updated.id ? updated : item));
      setEditingId(null);
    } catch (e) { setError(e instanceof Error ? e.message : t('dashboard.stores.update_error', 'تعذر تحديث المتجر.')); }
    finally { setPendingId(null); }
  };

  const toggle = async (store: Store) => {
    if (store.is_active && stores.filter(item => item.is_active).length <= 1) {
      setError(t('dashboard.stores.keep_one_active', 'يجب أن يبقى متجر واحد نشطًا على الأقل.'));
      return;
    }
    setError(''); setPendingId(store.id);
    try {
      const updated = await ordiumClient.updateStore(store.id, { name: store.name, is_active: !store.is_active });
      onStoresChanged(stores.map(item => item.id === updated.id ? updated : item));
    } catch (e) { setError(e instanceof Error ? e.message : t('dashboard.stores.update_error', 'تعذر تحديث المتجر.')); }
    finally { setPendingId(null); }
  };

  return (
    <div className="space-y-6">
      <form onSubmit={create} className="settings-card" noValidate>
        <label htmlFor="ordium-new-store" className="settings-card-title">{t('dashboard.stores.create_title', 'إضافة متجر')}</label>
        <div className="mt-3 flex flex-col sm:flex-row gap-2">
          <input
            id="ordium-new-store"
            autoFocus={required}
            value={name}
            onChange={e => setName(e.target.value)}
            placeholder={t('dashboard.stores.name_placeholder', 'اسم المتجر')}
            aria-invalid={!!error && name.trim().length < 2}
            aria-describedby={error ? 'ordium-store-error' : undefined}
            className="settings-input flex-1"
          />
          <Button type="submit" variant="primary" isLoading={creating} leftIcon={<Plus className="w-4 h-4" />}>{t('dashboard.stores.create', 'إنشاء المتجر')}</Button>
        </div>
        <CategoryPicker id="ordium-new-store-categories" value={categories} onChange={setCategories} invalid={!!error && categories.length === 0} />
        {error && <p id="ordium-store-error" role="alert" className="mt-3 text-xs text-[var(--ordium-danger)]">{error}</p>}
      </form>

      {!required && (
        <div className="space-y-3">
          <div className="flex items-center justify-between gap-3">
            <p className="text-sm text-[var(--ordium-muted)]">{t('dashboard.stores.count_label', 'متاجرك')} <span className="text-[var(--ordium-text)] font-semibold tabular-nums">{stores.length.toLocaleString(locale)}</span></p>
            <Button variant="ghost" size="sm" onClick={() => void refresh()} leftIcon={<RefreshCw className="w-3.5 h-3.5" />}>{t('common.refresh', 'تحديث')}</Button>
          </div>
          {error && editingId && <p role="alert" className="text-xs text-[var(--ordium-danger)]">{error}</p>}
          {loading ? <LoadingState message={t('dashboard.stores.loading', 'جارٍ تحميل المتاجر…')} /> : stores.length > 0 ? (
            <ul className="settings-list">
              {stores.map(store => (
                <li key={store.id} className="settings-list-row flex-wrap">
                  <span className="settings-list-icon" aria-hidden="true"><Building2 className="w-4 h-4" /></span>
                  <div className="min-w-0 flex-1">
                    <p className="text-sm font-semibold text-[var(--ordium-text)] truncate">{store.name}</p>
                    <p className="text-xs text-[var(--ordium-subtle)] mt-0.5">
                      {(store.order_count || 0).toLocaleString(locale)} {t('dashboard.stores.orders_suffix', 'طلبية')}
                      {' · '}
                      {(store.product_categories ?? []).length > 0
                        ? (store.product_categories ?? []).map(code => productCategoryLabel(code, language)).join('، ')
                        : <span className="text-[var(--ordium-warning,var(--ordium-muted))]">{t('dashboard.stores.categories_missing', 'نوع المنتجات غير محدد')}</span>}
                    </p>
                  </div>
                  <Button variant="ghost" size="sm" onClick={() => editingId === store.id ? setEditingId(null) : startEdit(store)} leftIcon={<Pencil className="w-3.5 h-3.5" />}>
                    {t('dashboard.stores.edit_categories', 'نوع المنتجات')}
                  </Button>
                  <span className={`settings-status ${store.is_active ? 'settings-status--ok' : 'settings-status--off'}`}>
                    {store.is_active ? t('dashboard.stores.active', 'نشط') : t('dashboard.stores.inactive', 'متوقف')}
                  </span>
                  <Button variant="ghost" size="sm" isLoading={pendingId === store.id} onClick={() => void toggle(store)} leftIcon={<Power className="w-3.5 h-3.5" />}>
                    {store.is_active ? t('dashboard.stores.disable', 'إيقاف') : t('dashboard.stores.enable', 'تفعيل')}
                  </Button>
                  {editingId === store.id && (
                    <div className="basis-full">
                      <CategoryPicker id={`ordium-store-${store.id}-categories`} value={editCategories} onChange={setEditCategories} />
                      <div className="mt-3 flex justify-end gap-2">
                        <Button variant="outline" size="sm" onClick={() => setEditingId(null)}>{t('common.cancel', 'إلغاء')}</Button>
                        <Button variant="primary" size="sm" isLoading={pendingId === store.id} onClick={() => void saveCategories(store)}>{t('common.save', 'حفظ')}</Button>
                      </div>
                    </div>
                  )}
                </li>
              ))}
            </ul>
          ) : <p className="py-8 text-center text-sm text-[var(--ordium-muted)]">{t('dashboard.stores.empty', 'لا توجد متاجر بعد. أنشئ متجرك الأول أعلاه.')}</p>}
        </div>
      )}
    </div>
  );
};
