import React, { useCallback, useEffect, useRef, useState } from 'react';
import { AlertTriangle, Bell, CheckCircle2, ChevronLeft, ChevronRight, Info, ShieldAlert, XCircle } from 'lucide-react';
import { ordiumClient } from '../../lib/api/client';
import { DashboardNotification, Environment, NotificationCategory, NotificationSummary } from '../../lib/api/types';
import { useLanguage } from '../../i18n/LanguageContext';
import { Button } from '../common/Button';
import { ToastContainer, ToastMessage } from '../common/Toast';

interface NotificationsCenterProps {
  environment: Environment;
  storeId?: string | null;
  /** Opens a dashboard tab (same values as the sidebar, e.g. "orders" or "settings/webhooks"). */
  onNavigate?: (tab: string) => void;
}

const PAGE_SIZE = 20;
const SUMMARY_POLL_MS = 45000;
const CATEGORIES: (NotificationCategory | 'all')[] = ['all', 'orders', 'shipping', 'inventory', 'integrations', 'account'];
const ACTIONABLE = new Set(['warning', 'error', 'critical']);

const iconFor = (severity: DashboardNotification['severity']) => {
  if (severity === 'critical') return <ShieldAlert className="w-4 h-4 text-red-400" />;
  if (severity === 'error') return <XCircle className="w-4 h-4 text-red-400" />;
  if (severity === 'warning') return <AlertTriangle className="w-4 h-4 text-amber-400" />;
  if (severity === 'success') return <CheckCircle2 className="w-4 h-4 text-emerald-400" />;
  return <Info className="w-4 h-4 text-cyan-400" />;
};

type Translate = (key: string, fallback?: string) => string;

const fill = (template: string, values: Record<string, unknown>) =>
  template.replace(/\{(\w+)\}/g, (_, name) => String(values[name] ?? '—'));

/** The category the API reports, or the same prefix rules for older rows. */
export function categoryOf(item: DashboardNotification): NotificationCategory {
  if (item.category) return item.category;
  const type = item.notification_type || '';
  if (type.startsWith('order.')) return 'orders';
  if (type.startsWith('shipment.')) return 'shipping';
  if (type.startsWith('inventory.')) return 'inventory';
  if (type.startsWith('integration.') || type.startsWith('webhook.')) return 'integrations';
  if (type.startsWith('security.') || type.startsWith('usage.') || type.startsWith('store.')) return 'account';
  return 'system';
}

/** Where clicking a notification takes the merchant. */
export function destinationFor(item: DashboardNotification): string | null {
  const type = item.notification_type || '';
  if (type === 'shipment.held') return 'shipping/pending';
  if (type.startsWith('order.confirmation.') || type === 'order.whatsapp_failed' || type === 'order.whatsapp_followup_failed') return 'confirmation';
  if (type.startsWith('webhook.')) return 'settings/webhooks';
  if (type.startsWith('security.')) return 'settings/api-keys';
  if (type.startsWith('usage.')) return 'settings/usage';
  switch (categoryOf(item)) {
    case 'orders': return 'orders';
    case 'shipping': return 'shipping/shipments';
    case 'inventory': return 'inventory';
    case 'integrations': return 'settings/integrations';
    default: return null;
  }
}

/** Alerts are stored with English text; show them in the merchant's language
 *  from their type and metadata, falling back to the stored text. */
export function localizeNotification(item: DashboardNotification, t: Translate): { title: string; message: string } {
  const meta = item.metadata ?? {};
  const order = meta.external_order_id ?? '—';
  const type = item.notification_type || '';
  if (type === 'order.risk.review' || type === 'order.risk.reject') {
    const kind = type.endsWith('reject') ? 'reject' : 'review';
    return {
      title: t(`dashboard.notifications.types.risk_${kind}.title`, item.title),
      message: fill(t(`dashboard.notifications.types.risk_${kind}.message`, item.message), { order, score: meta.score }),
    };
  }
  if (type === 'order.received') {
    const source = String(meta.source ?? '');
    return {
      title: t('dashboard.notifications.types.order_received.title', item.title),
      message: fill(t('dashboard.notifications.types.order_received.message', item.message), {
        order,
        source: t(`dashboard.orders.sources.${source}`, source),
      }),
    };
  }
  if (type.startsWith('order.confirmation.')) {
    const outcome = String(meta.outcome ?? type.split('.').pop() ?? '');
    return {
      title: t(`dashboard.notifications.types.confirmation.title`, item.title),
      message: fill(t('dashboard.notifications.types.confirmation.message', item.message), {
        order,
        outcome: t(`dashboard.notifications.outcomes.${outcome}`, outcome),
        channel: t(`dashboard.notifications.channels.${meta.channel}`, String(meta.channel ?? '')),
      }),
    };
  }
  if (type === 'integration.order_queued') {
    return {
      title: t('dashboard.notifications.types.store_queued.title', item.title),
      message: fill(t('dashboard.notifications.types.store_queued.message', item.message), { order, platform: meta.platform }),
    };
  }
  if (type === 'integration.order_rejected') {
    const reason = String(meta.reason ?? '');
    return {
      title: t('dashboard.notifications.types.store_rejected.title', item.title),
      message: fill(t('dashboard.notifications.types.store_rejected.message', item.message), {
        order,
        platform: meta.platform,
        reason: t(`dashboard.notifications.reasons.${reason}`, reason),
      }),
    };
  }
  if (type === 'shipment.held') {
    const reason = String(meta.hold_reason ?? '');
    return {
      title: t('dashboard.notifications.types.shipment_held.title', item.title),
      message: fill(t('dashboard.notifications.types.shipment_held.message', item.message), { reason: t(`shipping.hold.${reason}`, reason) }),
    };
  }
  if (type === 'shipment.dispatch_failed') {
    return {
      title: t('dashboard.notifications.types.shipment_dispatch_failed.title', item.title),
      message: fill(t('dashboard.notifications.types.shipment_dispatch_failed.message', item.message), { error: item.message }),
    };
  }
  if (type.startsWith('shipment.')) {
    const status = type.slice('shipment.'.length);
    return {
      title: t('dashboard.notifications.types.shipment_problem.title', item.title),
      message: fill(t('dashboard.notifications.types.shipment_problem.message', item.message), { status: t(`shipping.status.${status}`, status) }),
    };
  }
  // Every other type: dashboard.notifications.types.<type with "_" for ".">, filled from metadata.
  const key = `dashboard.notifications.types.${type.replace(/\./g, '_')}`;
  return {
    title: t(`${key}.title`, item.title),
    message: fill(t(`${key}.message`, item.message), { ...meta, order }),
  };
}

function relativeTime(iso: string, locale: string, justNow: string): string {
  const seconds = Math.round((new Date(iso).getTime() - Date.now()) / 1000);
  if (!Number.isFinite(seconds)) return '';
  if (Math.abs(seconds) < 45) return justNow;
  const steps: [Intl.RelativeTimeFormatUnit, number][] = [['minute', 60], ['hour', 3600], ['day', 86400], ['week', 604800]];
  const format = new Intl.RelativeTimeFormat(locale, { numeric: 'auto' });
  for (let i = steps.length - 1; i >= 0; i -= 1) {
    const [unit, size] = steps[i];
    if (Math.abs(seconds) >= size || unit === 'minute') {
      if (unit === 'week' && Math.abs(seconds) >= 4 * 604800) return new Date(iso).toLocaleDateString(locale);
      return format.format(Math.round(seconds / size), unit);
    }
  }
  return '';
}

export const NotificationsCenter: React.FC<NotificationsCenterProps> = ({ environment, storeId, onNavigate }) => {
  const { t, isRTL, language } = useLanguage();
  const locale = language === 'ar' ? 'ar-DZ' : language === 'fr' ? 'fr-DZ' : 'en-GB';
  const [open, setOpen] = useState(false);
  const [items, setItems] = useState<DashboardNotification[]>([]);
  const [summary, setSummary] = useState<NotificationSummary | null>(null);
  const [category, setCategory] = useState<NotificationCategory | 'all'>('all');
  const [unreadOnly, setUnreadOnly] = useState(false);
  const [cursor, setCursor] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [loadingMore, setLoadingMore] = useState(false);
  const [error, setError] = useState('');
  const [toasts, setToasts] = useState<ToastMessage[]>([]);
  const ref = useRef<HTMLDivElement>(null);
  const [panelTop, setPanelTop] = useState(64);
  const lastSeenLatest = useRef<string | null | undefined>(undefined);
  const requestId = useRef(0);

  const unreadCount = summary?.unread_count ?? 0;
  const filters = { category: category === 'all' ? undefined : category, unreadOnly };

  const refreshSummary = useCallback(async () => {
    try {
      const next = await ordiumClient.getNotificationSummary();
      setSummary(next);
      const latestId = next.latest?.id ?? null;
      // Toast only for alerts that arrive while the dashboard is open, never for the backlog on load.
      if (lastSeenLatest.current !== undefined && latestId && latestId !== lastSeenLatest.current
          && next.latest && ACTIONABLE.has(next.latest.severity)) {
        const text = localizeNotification(next.latest, t);
        const toastId = next.latest.id;
        const type = next.latest.severity === 'warning' ? 'info' : 'error';
        setToasts(current => [...current.slice(-2), { id: toastId, type, title: text.title, message: text.message }]);
        window.setTimeout(() => setToasts(current => current.filter(toast => toast.id !== toastId)), 8000);
      }
      lastSeenLatest.current = latestId;
    } catch { /* the badge keeps its last value; the next poll retries */ }
  }, [t]);

  const load = useCallback(async () => {
    const id = ++requestId.current;
    setLoading(true);
    setError('');
    try {
      const result = await ordiumClient.getNotifications(PAGE_SIZE, filters);
      if (id !== requestId.current) return;
      setItems(result.data);
      setCursor(result.pagination.has_more ? result.pagination.next_cursor ?? null : null);
    } catch (err) {
      if (id !== requestId.current) return;
      setError(err instanceof Error ? err.message : t('dashboard.notifications.load_error', 'Unable to load notifications.'));
    } finally {
      if (id === requestId.current) setLoading(false);
    }
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [category, unreadOnly, t]);

  const loadMore = async () => {
    if (!cursor || loadingMore) return;
    setLoadingMore(true);
    try {
      const result = await ordiumClient.getNotifications(PAGE_SIZE, { ...filters, cursor });
      setItems(current => [...current, ...result.data.filter(row => !current.some(item => item.id === row.id))]);
      setCursor(result.pagination.has_more ? result.pagination.next_cursor ?? null : null);
    } catch (err) {
      setError(err instanceof Error ? err.message : t('dashboard.notifications.load_error', 'Unable to load notifications.'));
    } finally {
      setLoadingMore(false);
    }
  };

  // Badge: poll the cheap summary while the tab is visible, and right away when it becomes visible again.
  useEffect(() => {
    lastSeenLatest.current = undefined;
    setSummary(null);
    setItems([]);
    void refreshSummary();
    const tick = () => { if (document.visibilityState === 'visible') void refreshSummary(); };
    const timer = window.setInterval(tick, SUMMARY_POLL_MS);
    document.addEventListener('visibilitychange', tick);
    return () => { window.clearInterval(timer); document.removeEventListener('visibilitychange', tick); };
  }, [environment, storeId, refreshSummary]);

  // List: load when the panel opens or the filters change, and follow new alerts while open.
  useEffect(() => { if (open) void load(); }, [open, load, environment, storeId]);
  useEffect(() => {
    if (open && summary?.latest?.id && !items.some(item => item.id === summary.latest!.id)) void load();
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [summary?.latest?.id]);

  useEffect(() => {
    if (!open) return;
    const onPointer = (event: MouseEvent) => {
      if (ref.current && !ref.current.contains(event.target as Node)) setOpen(false);
    };
    const onKey = (event: KeyboardEvent) => { if (event.key === 'Escape') setOpen(false); };
    document.addEventListener('mousedown', onPointer);
    document.addEventListener('keydown', onKey);
    return () => { document.removeEventListener('mousedown', onPointer); document.removeEventListener('keydown', onKey); };
  }, [open]);

  const decrement = (item: DashboardNotification) => setSummary(current => {
    if (!current) return current;
    const name = categoryOf(item);
    return {
      ...current,
      unread_count: Math.max(0, current.unread_count - 1),
      actionable_unread: ACTIONABLE.has(item.severity) ? Math.max(0, current.actionable_unread - 1) : current.actionable_unread,
      by_category: { ...current.by_category, [name]: Math.max(0, (current.by_category[name] ?? 0) - 1) },
    };
  });

  const markRead = async (item: DashboardNotification) => {
    if (item.read_at) return;
    try {
      const updated = await ordiumClient.markNotificationRead(item.id);
      setItems(current => unreadOnly ? current.filter(row => row.id !== updated.id) : current.map(row => row.id === updated.id ? updated : row));
      decrement(item);
    } catch { /* keep the item unread and allow retry */ }
  };

  const openItem = (item: DashboardNotification) => {
    void markRead(item);
    const target = destinationFor(item);
    if (target && onNavigate) {
      onNavigate(target);
      setOpen(false);
    }
  };

  const markAll = async () => {
    if (!visibleUnread) return;
    try {
      await ordiumClient.markAllNotificationsRead(category === 'all' ? undefined : category);
      const now = new Date().toISOString();
      setItems(current => unreadOnly ? [] : current.map(item => ({ ...item, read_at: item.read_at ?? now })));
      setCursor(null);
      void refreshSummary();
    } catch (err) {
      setError(err instanceof Error ? err.message : t('dashboard.notifications.read_error', 'Unable to update notifications.'));
    }
  };

  const countFor = (name: NotificationCategory | 'all') =>
    name === 'all' ? unreadCount : summary?.by_category[name] ?? 0;
  const visibleUnread = countFor(category);
  const actionable = summary?.actionable_unread ?? 0;
  const Chevron = isRTL ? ChevronLeft : ChevronRight;

  return (
    <div className="relative shrink-0" ref={ref}>
      <button
        type="button"
        onClick={() => {
          // Phones: the panel is pinned to the viewport just below the bell, so it can never run off either edge.
          // Below the whole header: on phones it has two rows and the bell sits on the first.
          const anchor = ref.current?.closest('header') ?? ref.current;
          const rect = anchor?.getBoundingClientRect();
          if (rect) setPanelTop(Math.round(rect.bottom + 8));
          setOpen(value => !value);
        }}
        aria-label={t('dashboard.notifications.open', 'فتح الإشعارات')}
        aria-expanded={open}
        aria-haspopup="dialog"
        className="relative p-2 rounded-xl text-[var(--ordium-muted)] hover:text-white hover:bg-white/5 border border-transparent hover:border-white/10 transition-colors"
      >
        <Bell className="w-4 h-4" />
        {/* The red count is for alerts that need the merchant (warnings, critical). Plain
            information such as "new order received" only lights a quiet dot, so a busy
            store does not bury the alerts that matter under one badge per order. */}
        {actionable > 0 ? (
          <span className="absolute -top-0.5 -end-0.5 min-w-4 h-4 px-1 rounded-full bg-[var(--ordium-danger-fill)] text-xs font-bold text-white flex items-center justify-center border-2 border-[var(--ordium-canvas)]">
            {actionable > 99 ? '99+' : actionable}
          </span>
        ) : unreadCount > 0 ? (
          <span aria-hidden="true" className="absolute top-1 end-1 w-2 h-2 rounded-full bg-[var(--ordium-signal)] border border-[var(--ordium-canvas)]" />
        ) : null}
      </button>

      {open && (
        <div role="dialog" aria-label={t('dashboard.notifications.title', 'الإشعارات')} style={{ '--notif-top': `${panelTop}px` } as React.CSSProperties} className={`fixed inset-x-2 top-[var(--notif-top)] max-h-[calc(100dvh-var(--notif-top)-0.5rem)] flex flex-col sm:absolute sm:inset-x-auto sm:top-full sm:mt-2 sm:max-h-none sm:block z-[80] ${isRTL ? 'sm:left-0' : 'sm:right-0'} sm:w-[26rem] overflow-hidden rounded-2xl border border-white/10 bg-[var(--ordium-surface)]/98 shadow-2xl shadow-black/50 backdrop-blur-xl`}>
          <div className="px-4 py-3 border-b border-white/5 flex items-center justify-between gap-3">
            <div className="min-w-0">
              <h2 className="text-sm font-semibold text-white">{t('dashboard.notifications.title', 'الإشعارات')}</h2>
              <p className="text-xs text-[#8A97AB] mt-0.5 truncate">
                {actionable > 0
                  ? <span className="text-amber-300">{fill(t('dashboard.notifications.needs_action', '{count} need action'), { count: actionable })}</span>
                  : t('dashboard.notifications.subtitle', 'Every important event in your store')}
              </p>
            </div>
            <Button variant="ghost" size="sm" disabled={!visibleUnread} onClick={() => void markAll()}>
              {t('dashboard.notifications.mark_all', 'Mark all read')}
            </Button>
          </div>

          <div className="px-3 py-2 border-b border-white/5 flex items-center gap-2">
            <div className="flex-1 min-w-0 flex gap-1 overflow-x-auto [scrollbar-width:none]" role="tablist">
              {CATEGORIES.map(name => {
                const count = countFor(name);
                const active = category === name;
                return (
                  <button
                    key={name}
                    type="button"
                    role="tab"
                    aria-selected={active}
                    onClick={() => setCategory(name)}
                    className={`shrink-0 inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg text-xs border transition-colors ${active ? 'bg-white/10 border-white/15 text-white' : 'border-transparent text-[var(--ordium-muted)] hover:text-white hover:bg-white/5'}`}
                  >
                    {t(`dashboard.notifications.categories.${name}`, name)}
                    {count > 0 && <span className="min-w-4 px-1 rounded-full bg-white/10 text-xs leading-4 text-white">{count > 99 ? '99+' : count}</span>}
                  </button>
                );
              })}
            </div>
            <label className="shrink-0 inline-flex items-center gap-1.5 text-xs text-[var(--ordium-muted)] cursor-pointer select-none">
              <input type="checkbox" className="accent-cyan-400" checked={unreadOnly} onChange={event => setUnreadOnly(event.target.checked)} />
              {t('dashboard.notifications.unread_only', 'Unread')}
            </label>
          </div>

          <div className="min-h-0 flex-1 sm:flex-none max-h-[28rem] overflow-y-auto">
            {loading && items.length === 0 ? (
              <div className="p-8 text-center text-xs text-[var(--ordium-subtle)]">{t('dashboard.notifications.loading', 'جارٍ تحميل الإشعارات…')}</div>
            ) : error && items.length === 0 ? (
              <div className="p-6 text-center"><p className="text-xs text-red-300">{error}</p><Button className="mt-3" variant="outline" size="sm" onClick={() => void load()}>{t('common.retry', 'Retry')}</Button></div>
            ) : items.length === 0 ? (
              <div className="p-8 text-center">
                <Bell className="w-7 h-7 mx-auto text-[#334155]" />
                <p className="mt-3 text-sm text-white">{t('dashboard.notifications.empty', 'You are all caught up.')}</p>
                <p className="mt-1 text-xs text-[var(--ordium-subtle)]">
                  {category === 'all' && !unreadOnly
                    ? t('dashboard.notifications.empty_desc', 'Important events will appear here.')
                    : t('dashboard.notifications.empty_filtered', 'No notifications in this section.')}
                </p>
              </div>
            ) : (
              <>
                {items.map(item => {
                  const text = localizeNotification(item, t);
                  const target = destinationFor(item);
                  return (
                    <button
                      key={item.id}
                      type="button"
                      onClick={() => openItem(item)}
                      className={`group w-full text-start px-4 py-3.5 border-b border-white/5 hover:bg-white/[0.03] transition-colors ${item.read_at ? 'opacity-65' : 'bg-white/[0.015]'}`}
                    >
                      <div className="flex gap-3">
                        <div className="mt-0.5 shrink-0">{iconFor(item.severity)}</div>
                        <div className="min-w-0 flex-1">
                          <div className="flex items-start justify-between gap-3"><p className="text-xs font-semibold text-white">{text.title}</p>{!item.read_at && <span className="w-1.5 h-1.5 rounded-full bg-cyan-400 mt-1.5 shrink-0" />}</div>
                          <p className="text-xs leading-relaxed text-[var(--ordium-muted)] mt-1 break-words">{text.message}</p>
                          <div className="mt-2 flex items-center justify-between gap-3 text-xs text-[#475569]">
                            <span>
                              <time dateTime={item.created_at} title={new Date(item.created_at).toLocaleString(locale)}>{relativeTime(item.created_at, locale, t('dashboard.notifications.just_now', 'just now'))}</time>
                              {' · '}{t(`dashboard.notifications.categories.${categoryOf(item)}`, categoryOf(item))}
                            </span>
                            {target && onNavigate && (
                              <span className="inline-flex items-center gap-0.5 text-[var(--ordium-muted)] group-hover:text-white transition-colors">
                                {t('dashboard.notifications.open_action', 'Open')}<Chevron className="w-3 h-3" />
                              </span>
                            )}
                          </div>
                        </div>
                      </div>
                    </button>
                  );
                })}
                {cursor && (
                  <div className="p-3 text-center">
                    <Button variant="ghost" size="sm" disabled={loadingMore} onClick={() => void loadMore()}>
                      {loadingMore ? t('dashboard.notifications.loading', 'Loading…') : t('dashboard.notifications.load_more', 'Show more')}
                    </Button>
                  </div>
                )}
              </>
            )}
          </div>
        </div>
      )}
      <ToastContainer toasts={toasts} onDismiss={id => setToasts(current => current.filter(toast => toast.id !== id))} />
    </div>
  );
};
