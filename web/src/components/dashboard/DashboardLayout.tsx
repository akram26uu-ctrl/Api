/** ORDIUM authenticated merchant workspace. */
import React, { lazy, Suspense, useCallback, useEffect, useState, useMemo } from 'react';
import { flushSync } from 'react-dom';
import { AuthSession, Environment, Store } from '../../lib/api/types';
import { ordiumClient } from '../../lib/api/client';
import { PermissionProvider, SETTINGS_ACCESS, TAB_ACCESS, canOpen, canOpenRoute, defaultTabFor, permissionState } from '../../lib/permissions';
import { authApi } from '../../lib/api/auth';
import { onPermissionsStale } from '../../lib/api/sessionEvents';
import { DashboardSidebar, DashboardTab, useNavBadges } from './DashboardSidebar';
import type { RulesTab } from './RulesEngineView';
import { DashboardHeader } from './DashboardHeader';
import { MerchantOnboarding } from './MerchantOnboarding';
import { useLanguage } from '../../i18n/LanguageContext';
import { StoreManagementModal } from './StoreManagementModal';
import { ErrorBoundary } from '../common/ErrorBoundary';
import type { SettingsSection } from '../../lib/routes';
import { CommandPalette } from './CommandPalette';

const SIDEBAR_STORAGE_KEY = 'ordium.dashboard.sidebar';

const OverviewView = lazy(() => import('./OverviewView').then(m => ({ default: m.OverviewView })));
const AnalyticsView = lazy(() => import('./AnalyticsView').then(m => ({ default: m.AnalyticsView })));
const OrdersView = lazy(() => import('./OrdersView').then(m => ({ default: m.OrdersView })));
const ConfirmationView = lazy(() => import('./ConfirmationView').then(m => ({ default: m.ConfirmationView })));
const IdentityNetworkView = lazy(() => import('./IdentityNetworkView').then(m => ({ default: m.IdentityNetworkView })));
const SimulatorView = lazy(() => import('./SimulatorView').then(m => ({ default: m.SimulatorView })));
const ShippingView = lazy(() => import('./ShippingView').then(m => ({ default: m.ShippingView })));
const RulesPage = lazy(() => import('./RulesEngineView').then(m => ({ default: m.RulesPage })));
const SettingsView = lazy(() => import('./settings/SettingsView').then(m => ({ default: m.SettingsView })));
const InventoryView = lazy(() => import('./InventoryView').then(m => ({ default: m.InventoryView })));

interface DashboardLayoutProps {
  session: AuthSession;
  onLogout: () => void;
}

import { LEGACY_ROUTES, parseRoute, routeToHash, DASHBOARD_TABS } from '../../lib/routes';
import type { DashboardRoute, ParsedRoute, TabSub } from '../../lib/routes';
export { LEGACY_ROUTES };
export type { DashboardRoute };

const routeFromHash = (fallback: DashboardTab): ParsedRoute => {
  if (typeof window === 'undefined') return { tab: fallback, section: null, sub: null };
  // Back from a Chargily checkout: open billing, which confirms the payment.
  if (new URLSearchParams(window.location.search).has('billing_payment')) return { tab: 'settings', section: 'usage', sub: null };
  const route = parseRoute(window.location.hash, fallback);
  // An old or malformed address is rewritten in place, so Back does not return to it.
  const hash = routeToHash(route);
  if (window.location.hash && window.location.hash !== hash) window.history.replaceState(null, '', `${window.location.pathname}${window.location.search}${hash}`);
  return route;
};

const ENVIRONMENT_STORAGE_KEY = 'ordium.dashboard.environment';

export const DashboardLayout: React.FC<DashboardLayoutProps> = ({ session, onLogout }) => {
  const { t } = useLanguage();
  const [currentSession, setCurrentSession] = useState<AuthSession>(session);
  useEffect(() => setCurrentSession(session), [session]);
  const access = useMemo(() => permissionState(currentSession.role, currentSession.permissions), [currentSession.role, currentSession.permissions]);
  // Without an address, the «تأكيد» role opens on the queue and everyone else on the overview.
  const landingTab = useMemo(() => defaultTabFor(access), [access]);
  const [route, setRoute] = useState<ParsedRoute>(() => routeFromHash(defaultTabFor(permissionState(session.role, session.permissions))));
  const activeTab = route.tab;
  const firstAllowedTab = useMemo(() => canOpen(TAB_ACCESS, landingTab, access) ? landingTab : DASHBOARD_TABS.find(tab => canOpen(TAB_ACCESS, tab, access)) ?? 'settings', [access, landingTab]);
  const [environment, setEnvironmentState] = useState<Environment>(() => {
    let initial: Environment = 'live';
    try { if (window.localStorage.getItem(ENVIRONMENT_STORAGE_KEY) === 'test') initial = 'test'; } catch { /* storage unavailable */ }
    // Set synchronously so child effects (which run before this component's effects) already send the right header.
    ordiumClient.setEnvironment(initial);
    return initial;
  });
  const handleEnvironmentChange = useCallback((env: Environment) => {
    ordiumClient.setEnvironment(env);
    try { window.localStorage.setItem(ENVIRONMENT_STORAGE_KEY, env); } catch { /* storage unavailable */ }
    setEnvironmentState(env);
  }, []);
  const [stores, setStores] = useState<Store[]>([]);
  const [storesLoading, setStoresLoading] = useState(true);
  const [storeManagementOpen, setStoreManagementOpen] = useState(false);
  const [selectedStoreId, setSelectedStoreId] = useState<string | null>(ordiumClient.getStoreId());
  const [keyRefreshCounter, setKeyRefreshCounter] = useState(0);
  const [isMobileSidebarOpen, setIsMobileSidebarOpen] = useState(false);
  const [commandOpen, setCommandOpen] = useState(false);
  const [sidebarCollapsed, setSidebarCollapsed] = useState(() => {
    try { return window.localStorage.getItem(SIDEBAR_STORAGE_KEY) === 'collapsed'; } catch { return false; }
  });
  const toggleSidebarCollapsed = useCallback(() => setSidebarCollapsed(prev => {
    try { window.localStorage.setItem(SIDEBAR_STORAGE_KEY, prev ? 'expanded' : 'collapsed'); } catch { /* storage unavailable */ }
    return !prev;
  }), []);
  useEffect(() => {
    const handleKeyDown = (event: KeyboardEvent) => {
      if ((event.ctrlKey || event.metaKey) && !event.altKey && event.key.toLowerCase() === 'k') { event.preventDefault(); setCommandOpen(prev => !prev); }
    };
    document.addEventListener('keydown', handleKeyDown);
    return () => document.removeEventListener('keydown', handleKeyDown);
  }, []);

  /** `replace` swaps the current history entry (redirects), so Back does not return to a page that bounces. */
  // Counts on the rail («التأكيد», «الشحن»); the shipping count also picks that page's first tab.
  const badges = useNavBadges(canOpen(TAB_ACCESS, 'confirmation', access), canOpen(TAB_ACCESS, 'shipping', access), selectedStoreId ? `${environment}-${selectedStoreId}` : undefined);
  const rulesTabs = useMemo(() => ([access.has('settings.manage') && 'rules', access.has('developers.manage') && 'test'] as const).filter((tab): tab is RulesTab => !!tab), [access]);
  /**
   * The tab a page opens on when the address names none: «الشحن» opens on «بانتظار القرار»
   * when decisions are waiting, else «الشحنات» (null while that count loads); «القواعد»
   * opens on «جرّب» for a member who may test orders but not edit rules.
   */
  const defaultSub: TabSub | null = route.sub ?? (
    activeTab === 'shipping' ? (badges.shipping === undefined ? null : badges.shipping ? 'pending' : 'shipments')
    : activeTab === 'rules' && !rulesTabs.includes('rules') ? 'test' : null);

  const navigateTab = useCallback((target: DashboardRoute, options?: { replace?: boolean }) => {
    const next = parseRoute(target);
    // Cross-fade the sheet and glide the rail's signal dot where the browser supports view transitions.
    const doc = document as Document & { startViewTransition?: (update: () => void) => unknown };
    if (doc.startViewTransition && !window.matchMedia('(prefers-reduced-motion: reduce)').matches) doc.startViewTransition(() => flushSync(() => setRoute(next)));
    else setRoute(next);
    const hash = routeToHash(next);
    if (typeof window !== 'undefined' && window.location.hash !== hash) {
      const url = `${window.location.pathname}${window.location.search}${hash}`;
      if (options?.replace) window.history.replaceState(null, '', url);
      else window.history.pushState(null, '', url);
    }
    document.querySelector('.dashboard-main')?.scrollTo({ top: 0, behavior: 'auto' });
  }, []);

  // Permissions can change while a member works: re-read them when the tab is shown again,
  // every few minutes, and right after a request is refused for lack of permission.
  useEffect(() => {
    let last = 0;
    const refresh = () => {
      const now = Date.now();
      if (now - last < 10_000) return;
      last = now;
      authApi.me().then(setCurrentSession).catch(() => undefined);
    };
    const onVisible = () => { if (document.visibilityState === 'visible') refresh(); };
    document.addEventListener('visibilitychange', onVisible);
    const timer = window.setInterval(refresh, 5 * 60_000);
    const stop = onPermissionsStale(refresh);
    return () => { document.removeEventListener('visibilitychange', onVisible); window.clearInterval(timer); stop(); };
  }, []);

  // A team member who lands on a tab they cannot use goes to their first allowed one.
  useEffect(() => {
    // Confirmation settings a member cannot change: the confirmation page itself (where `#/settings/confirmation` used to lead).
    if (route.tab === 'settings' && (route.section === 'whatsapp' || route.section === 'call-rules') && !canOpen(SETTINGS_ACCESS, route.section, access)) {
      navigateTab(canOpen(TAB_ACCESS, 'confirmation', access) ? 'confirmation' : firstAllowedTab, { replace: true });
      return;
    }
    if (canOpenRoute(route.tab, route.sub, access)) return;
    // A tab inside a page they cannot use: the page itself when they may open it.
    navigateTab(route.sub && canOpenRoute(route.tab, null, access) ? route.tab : firstAllowedTab, { replace: true });
  }, [route.tab, route.sub, route.section, access, firstAllowedTab, navigateTab]);

  // Write the chosen tab into the address once it is known, without a history entry.
  useEffect(() => {
    if (!route.sub && defaultSub && canOpenRoute(route.tab, defaultSub, access)) navigateTab(`${route.tab}/${defaultSub}` as DashboardRoute, { replace: true });
  }, [route.tab, route.sub, defaultSub, access, navigateTab]);

  useEffect(() => {
    const syncTab = () => setRoute(routeFromHash(landingTab));
    window.addEventListener('hashchange', syncTab);
    window.addEventListener('popstate', syncTab);
    return () => {
      window.removeEventListener('hashchange', syncTab);
      window.removeEventListener('popstate', syncTab);
    };
  }, [landingTab]);

  useEffect(() => {
    let mounted = true;
    setStoresLoading(true);
    void ordiumClient.getStores().then(items => {
      if (!mounted) return;
      setStores(items);
      const active = items.find(item => item.id === selectedStoreId && item.is_active) || items.find(item => item.is_active);
      if (active) { ordiumClient.setStoreId(active.id); setSelectedStoreId(active.id); }
      else { ordiumClient.setStoreId(null); setSelectedStoreId(null); }
      setStoreManagementOpen(items.every(item => !item.is_active));
    }).catch(() => {
      if (mounted) { setStores([]); setStoreManagementOpen(true); }
    }).finally(() => { if (mounted) setStoresLoading(false); });
    return () => { mounted = false; };
  }, []);

  const onboardingStorageKey = `ordium:onboarding:${currentSession.organization?.id ?? currentSession.user.id}`;
  const [showOnboarding, setShowOnboarding] = useState(() => {
    try { return window.localStorage.getItem(onboardingStorageKey) !== 'complete'; }
    catch { return true; }
  });
  const dismissOnboarding = () => {
    try { window.localStorage.setItem(onboardingStorageKey, 'complete'); } catch { /* Storage may be restricted. */ }
    setShowOnboarding(false);
  };

  const handleStoreChange = (storeId: string) => {
    ordiumClient.setStoreId(storeId);
    setSelectedStoreId(storeId);
    setKeyRefreshCounter(prev => prev + 1);
  };
  const handleStoresChanged = (items: Store[]) => {
    setStores(items);
    const active = items.find(item => item.id === selectedStoreId && item.is_active) || items.find(item => item.is_active);
    if (active) { ordiumClient.setStoreId(active.id); setSelectedStoreId(active.id); }
    else { ordiumClient.setStoreId(null); setSelectedStoreId(null); }
    if (items.length > 0) setStoreManagementOpen(false);
  };

  const getTabTitle = () => {
    switch (activeTab) {
      case 'overview': return t('dashboard.sidebar.overview', 'نظرة عامة');
      case 'analytics': return t('dashboard.sidebar.analytics', 'التحليلات');
      case 'confirmation': return t('dashboard.sidebar.confirmation_page', 'التأكيد');
      case 'orders': return t('dashboard.sidebar.orders', 'الطلبات');
      case 'shipping': return t('dashboard.sidebar.shipping', 'الشحن');
      case 'inventory': return t('dashboard.sidebar.inventory', 'المخزون');
      case 'network': return t('dashboard.titles.network', 'تحليل المخاطر');
      case 'rules': return t('dashboard.sidebar.rules', 'قواعد المخاطر');
      case 'settings': return t('settings.title', 'الإعدادات');
      default: return t('nav.console', 'لوحة التحكم');
    }
  };

  // Switching tabs inside a page swaps its panel only; the page itself does not re-enter.
  const pageKey = activeTab;
  const storeName = stores.find(store => store.id === selectedStoreId)?.name;
  const viewFallback = <div className="dashboard-content" role="status"><div className="dashboard-panel h-40 animate-pulse" aria-label={t('common.loading', 'جارٍ التحميل…')} /></div>;
  /** What each route shows. */
  const renderPage = () => {
    switch (activeTab) {
      case 'overview': return <>{showOnboarding && access.isOwner && <MerchantOnboarding onNavigate={navigateTab} onDismiss={dismissOnboarding} />}<OverviewView onNavigateTab={navigateTab} /></>;
      case 'analytics': return <AnalyticsView stores={stores} selectedStoreId={selectedStoreId} environment={environment} onNavigate={navigateTab} />;
      case 'confirmation': return <ConfirmationView storeName={storeName} showMetrics={access.has('orders.view') && !access.has('analytics.view')} onOpenSettings={access.has('settings.manage') ? () => navigateTab('settings/call-rules') : undefined} />;
      case 'orders': return <OrdersView storeName={storeName} onOpenSimulator={() => navigateTab('rules/test')} onOpenConfirmation={() => navigateTab('confirmation')} />;
      case 'inventory': return <InventoryView />;
      case 'shipping': return defaultSub === 'pending' || defaultSub === 'shipments'
        ? <ShippingView initialTab={defaultSub} pendingCount={badges.shipping ?? undefined} environment={environment} storeName={storeName} showPlanNotice={access.has('billing.manage')} onTabChange={tab => navigateTab(`shipping/${tab}`, { replace: true })} onNavigate={navigateTab} />
        : viewFallback;
      case 'network': return <IdentityNetworkView />;
      case 'rules': return <RulesPage
        tab={defaultSub === 'test' ? 'test' : 'rules'}
        tabs={rulesTabs}
        onTabChange={tab => navigateTab(tab === 'test' ? 'rules/test' : 'rules', { replace: true })}
        simulator={<SimulatorView storeId={selectedStoreId} onViewTestOrders={() => { handleEnvironmentChange('test'); navigateTab('orders'); }} />}
      />;
      case 'settings': return <SettingsView section={route.section} onSelectSection={section => navigateTab(section ? `settings/${section}` : 'settings')} session={currentSession} onSessionUpdate={setCurrentSession} stores={stores} selectedStoreId={selectedStoreId} onStoresChanged={handleStoresChanged} environment={environment} onNavigate={navigateTab} />;
      default: return null;
    }
  };


  return (
    <PermissionProvider value={access}>
    <div className="dashboard-shell flex h-[100dvh] min-h-0 text-[var(--ordium-text)] overflow-hidden">
      <DashboardSidebar activeTab={activeTab} onSelectTab={navigateTab} mobileOpen={isMobileSidebarOpen} onCloseMobile={() => setIsMobileSidebarOpen(false)} onOpenMobile={() => setIsMobileSidebarOpen(true)} collapsed={sidebarCollapsed} onToggleCollapsed={toggleSidebarCollapsed} badges={badges} />
      <div className="dashboard-workspace flex-1 flex flex-col min-w-0 overflow-hidden">
        <DashboardHeader environment={environment} onEnvironmentChange={handleEnvironmentChange} stores={stores} selectedStoreId={selectedStoreId} onStoreChange={handleStoreChange} onManageStores={() => navigateTab('settings/stores')} onOpenAccountSettings={() => navigateTab('settings/account')} onToggleMobileSidebar={() => setIsMobileSidebarOpen(prev => !prev)} onNavigate={navigateTab} onOpenCommand={() => setCommandOpen(true)} title={getTabTitle()} session={currentSession} onLogout={onLogout} />
        <main className="dashboard-main flex-1 overflow-y-auto" key={`${environment}-${selectedStoreId || 'none'}-${keyRefreshCounter}`}>
          {storesLoading ? (
            <div className="min-h-full flex items-center justify-center text-sm text-[var(--ordium-muted)]" role="status">{t('dashboard.stores.loading', 'جارٍ تحميل المتاجر…')}</div>
          ) : selectedStoreId ? (
            <Suspense fallback={viewFallback}>
              <ErrorBoundary resetKey={pageKey}>
              <div className="dashboard-page-enter" key={pageKey}>
                {renderPage()}
              </div>
              </ErrorBoundary>
            </Suspense>
          ) : (
            <div className="min-h-full flex items-center justify-center p-6 text-center"><div className="max-w-md"><p className="text-sm font-semibold text-white">{t('dashboard.stores.required_title', 'أنشئ متجرك أولًا')}</p><p className="text-sm text-[var(--ordium-muted)] mt-2">{t('dashboard.stores.required_desc', 'للبدء واستقبال الطلبات، يجب إنشاء متجر واحد على الأقل.')}</p></div></div>
          )}
        </main>
      </div>
      <CommandPalette open={commandOpen} onClose={() => setCommandOpen(false)} onSelect={navigateTab} activeTab={activeTab} />
      {storeManagementOpen && !storesLoading && access.has('settings.manage') && !stores.some(item => item.is_active) && <StoreManagementModal stores={stores} onStoresChanged={handleStoresChanged} />}
    </div>
    </PermissionProvider>
  );
};
