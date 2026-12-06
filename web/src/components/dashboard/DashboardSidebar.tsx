/** ORDIUM dashboard navigation: desktop rail (collapsible), phone drawer and phone tab bar. */
import React, { useEffect, useMemo, useRef, useState } from 'react';
import { BarChart3, LayoutDashboard, ShoppingCart, ClipboardCheck, Network, Zap, X, Settings, Link2, Sliders, Clock, Truck, Package, Package2, PanelLeftClose, PanelLeftOpen, Menu } from 'lucide-react';
import type { LucideIcon } from 'lucide-react';
import { useLanguage } from '../../i18n/LanguageContext';
import { LanguageSwitcher } from '../common/LanguageSwitcher';
import { SETTINGS_ACCESS, TAB_ACCESS, canOpen, usePermissions } from '../../lib/permissions';
import { ordiumClient } from '../../lib/api/client';
import { shippingApi } from '../../lib/api/shipping';
import type { DashboardRoute } from './DashboardLayout';

export type DashboardTab = 'overview' | 'confirmation' | 'orders' | 'shipping' | 'inventory' | 'network' | 'rules' | 'analytics' | 'settings';

export interface DashboardNavItem { id: DashboardTab; label: string; Icon: LucideIcon }
export interface DashboardNavGroup { label: string; items: DashboardNavItem[] }
/** A page reached from inside a tab; listed in the command palette only. */
export interface DashboardShortcut { id: DashboardRoute; label: string; Icon: LucideIcon; group: string }

/** Daily work only. Everything configurable lives in Settings (bottom of the rail). */
export const useDashboardNav = (): { groups: DashboardNavGroup[]; settings: DashboardNavItem; shortcuts: DashboardShortcut[] } => {
  const { t } = useLanguage();
  const access = usePermissions();
  return useMemo(() => {
    const daily = t('dashboard.sidebar.group_daily', 'العمل اليومي');
    const risk = t('dashboard.sidebar.group_risk', 'المخاطر');
    const settingsLabel = t('settings.title', 'الإعدادات');
    return {
      groups: ([
        { label: t('dashboard.sidebar.group_main', 'الرئيسية'), items: [
          { id: 'overview', label: t('dashboard.sidebar.overview', 'نظرة عامة'), Icon: LayoutDashboard },
        ] },
        { label: daily, items: [
          { id: 'confirmation', label: t('dashboard.sidebar.confirmation_page', 'التأكيد'), Icon: ClipboardCheck },
          { id: 'orders', label: t('dashboard.sidebar.orders', 'الطلبات'), Icon: ShoppingCart },
          { id: 'shipping', label: t('dashboard.sidebar.shipping', 'الشحن'), Icon: Truck },
          { id: 'inventory', label: t('dashboard.sidebar.inventory', 'المخزون'), Icon: Package },
        ] },
        { label: risk, items: [
          { id: 'network', label: t('dashboard.sidebar.network_short', 'تحليل المخاطر'), Icon: Network },
          { id: 'rules', label: t('dashboard.sidebar.rules_short', 'القواعد'), Icon: Sliders },
        ] },
        { label: t('dashboard.sidebar.group_reports', 'التقارير'), items: [
          { id: 'analytics', label: t('dashboard.sidebar.analytics', 'التحليلات'), Icon: BarChart3 },
        ] },
      ] as DashboardNavGroup[])
        // A team member sees only what their permissions open.
        .map(group => ({ ...group, items: group.items.filter(item => canOpen(TAB_ACCESS, item.id, access)) }))
        .filter(group => group.items.length > 0),
      settings: { id: 'settings', label: settingsLabel, Icon: Settings },
      // Pages that left the rail stay one search away.
      shortcuts: ([
        { id: 'shipping/pending', label: t('dashboard.sidebar.pending', 'بانتظار القرار'), Icon: Clock, group: daily },
        { id: 'shipping/shipments', label: t('dashboard.sidebar.shipments', 'الشحنات'), Icon: Package2, group: daily },
        { id: 'rules/test', label: t('dashboard.sidebar.simulator', 'طلب تجريبي'), Icon: Zap, group: risk },
        { id: 'settings/integrations', label: t('dashboard.sidebar.integrations', 'ربط المتجر'), Icon: Link2, group: settingsLabel },
      ] as DashboardShortcut[]).filter(item => item.id.startsWith('settings/')
        ? canOpen(SETTINGS_ACCESS, item.id.slice('settings/'.length), access)
        : canOpen(TAB_ACCESS, item.id, access)),
    };
  }, [t, access]);
};

const BADGE_REFRESH_MS = 60_000;

/** Per tab: a count, null when it could not be read, absent while loading. */
export type NavBadges = Partial<Record<DashboardTab, number | null>>;

/**
 * Counts on «التأكيد» (orders due a call) and «الشحن» (decisions waiting), from the same
 * endpoints those pages use. Read on mount and every minute while the page is visible;
 * a page the member cannot open is never asked.
 */
export const useNavBadges = (confirmation: boolean, shipping: boolean, scopeKey: string | undefined): NavBadges => {
  const [badges, setBadges] = useState<NavBadges>({});
  useEffect(() => {
    setBadges({});
    if (!scopeKey || (!confirmation && !shipping)) return;
    let alive = true;
    const put = (tab: DashboardTab, value: number | null) => { if (alive) setBadges(prev => ({ ...prev, [tab]: value })); };
    const load = () => {
      if (document.visibilityState !== 'visible') return;
      if (confirmation) ordiumClient.getConfirmationQueue('all', 1).then(page => put('confirmation', page.counts?.due ?? 0)).catch(() => put('confirmation', null));
      if (shipping) shippingApi.listPending({ limit: 1 }).then(page => put('shipping', (page.counts?.review ?? 0) + (page.counts?.stock ?? 0))).catch(() => put('shipping', null));
    };
    load();
    const timer = window.setInterval(load, BADGE_REFRESH_MS);
    const onVisible = () => { if (document.visibilityState === 'visible') load(); };
    document.addEventListener('visibilitychange', onVisible);
    // Pages announce their own changes (a decision taken, a call recorded): read the counts again.
    const events = ['ordium:shipping-updated', 'ordium:confirmation-updated'];
    events.forEach(name => window.addEventListener(name, load));
    return () => {
      alive = false; window.clearInterval(timer); document.removeEventListener('visibilitychange', onVisible);
      events.forEach(name => window.removeEventListener(name, load));
    };
  }, [confirmation, shipping, scopeKey]);
  return badges;
};

interface DashboardSidebarProps {
  activeTab: DashboardTab;
  onSelectTab: (tab: DashboardTab) => void;
  mobileOpen?: boolean;
  onCloseMobile?: () => void;
  onOpenMobile?: () => void;
  collapsed?: boolean;
  onToggleCollapsed?: () => void;
  /** Counts from `useNavBadges` (read by the layout, which also uses the shipping count). */
  badges?: NavBadges;
}

const TAB_BAR: DashboardTab[] = ['overview', 'confirmation', 'orders', 'shipping'];

export const DashboardSidebar: React.FC<DashboardSidebarProps> = ({ activeTab, onSelectTab, mobileOpen = false, onCloseMobile, onOpenMobile, collapsed = false, onToggleCollapsed, badges = {} }) => {
  const { t, isRTL, language } = useLanguage();
  const locale = language === 'ar' ? 'ar-DZ' : language === 'fr' ? 'fr-DZ' : 'en-GB';
  const { groups, settings } = useDashboardNav();
  const renderBadge = (tab: DashboardTab, className: string) => {
    const count = badges[tab];
    if (!count) return null;
    // Plural forms: Arabic one/two/few/other (طلبية واحدة، طلبيتان، 3 طلبيات، 11 طلبية); French/English one/other.
    const category = new Intl.PluralRules(language).select(count);
    const base = tab === 'confirmation' ? 'dashboard.sidebar.badge_due' : 'dashboard.sidebar.badge_pending';
    const form = ['one', 'two', 'few'].includes(category) ? `${base}_${category}` : base;
    const label = t(form, t(base, '{n}')).replace('{n}', count.toLocaleString(locale));
    return <><span aria-hidden="true" className={`${className}${tab === 'shipping' ? ' is-warn' : ''}`}>{count > 99 ? '99+' : count.toLocaleString(locale)}</span><span className="sr-only">{label}</span></>;
  };
  const mobileDialogRef = useRef<HTMLDivElement>(null);
  const closeButtonRef = useRef<HTMLButtonElement>(null);
  const previousFocusRef = useRef<HTMLElement | null>(null);
  const onCloseRef = useRef(onCloseMobile);
  onCloseRef.current = onCloseMobile;

  useEffect(() => {
    if (!mobileOpen) return;
    previousFocusRef.current = document.activeElement as HTMLElement | null;
    closeButtonRef.current?.focus();
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') { event.preventDefault(); onCloseRef.current?.(); return; }
      if (event.key !== 'Tab' || !mobileDialogRef.current) return;
      const focusable = (Array.from(mobileDialogRef.current.querySelectorAll<HTMLElement>('button, [href], select, [tabindex]:not([tabindex="-1"])')) as HTMLElement[]).filter(el => !el.hasAttribute('disabled'));
      if (!focusable.length) return;
      const first = focusable[0];
      const last = focusable[focusable.length - 1];
      if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); }
      else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
    };
    document.addEventListener('keydown', handleKeyDown);
    return () => {
      document.removeEventListener('keydown', handleKeyDown);
      previousFocusRef.current?.focus?.();
    };
  }, [mobileOpen]);

  const navButton = (item: DashboardNavItem, isCollapsed: boolean, inDrawer: boolean) => {
    const isActive = activeTab === item.id;
    const badge = renderBadge(item.id, 'ordium-nav-badge');
    return (
      <button key={item.id} type="button" onClick={() => { onSelectTab(item.id); if (inDrawer) onCloseMobile?.(); }} aria-current={isActive ? 'page' : undefined} title={isCollapsed ? item.label : undefined} className="ordium-nav-item">
        <item.Icon aria-hidden="true" className="ordium-nav-icon" strokeWidth={1.75} />
        <span className={isCollapsed ? 'sr-only' : 'ordium-nav-text'}>{item.label}</span>
        {badge}
        {isActive && !badge && <span aria-hidden="true" className="ordium-nav-dot" />}
      </button>
    );
  };

  const renderSidebar = (isCollapsed: boolean, inDrawer: boolean) => (
    <div className={`ordium-sidebar ${isCollapsed ? 'is-collapsed' : ''}`}>
      <div className="ordium-sidebar-brand">
        <div className="ordium-brand-mark ordium-brand-logo"><img src="/brand/logo-mark-128.png" alt="" aria-hidden="true" width={32} height={32} /></div>
        {!isCollapsed && <span className="ordium-brand-name" dir="ltr">ORDIUM</span>}
        {inDrawer && onCloseMobile && <button ref={closeButtonRef} type="button" onClick={onCloseMobile} className="ordium-sidebar-tool ms-auto" aria-label={t('common.close', 'إغلاق')}><X aria-hidden="true" className="w-4 h-4" /></button>}
      </div>
      <nav className="ordium-sidebar-nav" aria-label={t('nav.console', 'Console')}>
        {groups.map(group => (
          <div key={group.label} className="ordium-nav-group" role="group" aria-label={group.label}>
            <div className="ordium-nav-label" aria-hidden="true">{isCollapsed ? '' : group.label}</div>
            {group.items.map(item => navButton(item, isCollapsed, inDrawer))}
          </div>
        ))}
      </nav>
      <div className="ordium-sidebar-foot">
        {navButton(settings, isCollapsed, inDrawer)}
        {!isCollapsed && <div className="ordium-sidebar-lang"><span>{t('language.select', 'اللغة')}</span><LanguageSwitcher variant="dropdown" align="start" /></div>}
        {!inDrawer && onToggleCollapsed && (
          <button type="button" onClick={onToggleCollapsed} className="ordium-nav-item ordium-nav-collapse" aria-pressed={isCollapsed} title={isCollapsed ? t('dashboard.sidebar.expand', 'توسيع القائمة') : undefined}>
            {isCollapsed ? <PanelLeftOpen aria-hidden="true" className="ordium-nav-icon rtl:-scale-x-100" strokeWidth={1.75} /> : <PanelLeftClose aria-hidden="true" className="ordium-nav-icon rtl:-scale-x-100" strokeWidth={1.75} />}
            <span className={isCollapsed ? 'sr-only' : 'ordium-nav-text'}>{isCollapsed ? t('dashboard.sidebar.expand', 'توسيع القائمة') : t('dashboard.sidebar.collapse', 'طيّ القائمة')}</span>
          </button>
        )}
      </div>
    </div>
  );

  const tabBarItems = groups.flatMap(group => group.items).filter(item => TAB_BAR.includes(item.id));

  return <>
    <aside className="hidden lg:flex shrink-0 h-full">{renderSidebar(collapsed, false)}</aside>
    {mobileOpen && <div ref={mobileDialogRef} className="lg:hidden fixed inset-0 z-50 flex" role="dialog" aria-modal="true" aria-label={t('nav.console', 'Console')}>
      <button type="button" tabIndex={-1} className="fixed inset-0 bg-black/70 cursor-default" onClick={onCloseMobile} aria-label={t('common.close', 'إغلاق')} />
      <div className={`ordium-mobile-drawer relative z-10 h-[100dvh] max-h-[100dvh] ${isRTL ? 'ordium-drawer-from-right' : 'ordium-drawer-from-left'}`}>{renderSidebar(false, true)}</div>
    </div>}
    <nav className="ordium-tabbar lg:hidden" aria-label={t('dashboard.sidebar.quick_nav', 'تنقل سريع')}>
      {tabBarItems.map(item => (
        <button key={item.id} type="button" onClick={() => onSelectTab(item.id)} aria-current={activeTab === item.id ? 'page' : undefined} className="ordium-tabbar-item">
          <span className="ordium-tabbar-icon"><item.Icon aria-hidden="true" className="w-5 h-5" strokeWidth={1.75} />{renderBadge(item.id, 'ordium-tabbar-badge')}</span><span>{item.label}</span>
        </button>
      ))}
      <button type="button" onClick={onOpenMobile} aria-current={!TAB_BAR.includes(activeTab) ? 'page' : undefined} className="ordium-tabbar-item" aria-haspopup="dialog">
        <Menu aria-hidden="true" className="w-5 h-5" strokeWidth={1.75} /><span>{t('dashboard.sidebar.more', 'المزيد')}</span>
      </button>
    </nav>
  </>;
};
