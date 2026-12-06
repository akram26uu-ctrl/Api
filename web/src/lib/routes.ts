/** Dashboard addresses (#/tab/sub): pure helpers, no React, so they can be unit-tested. */
import type { DashboardTab } from '../components/dashboard/DashboardSidebar';

export const SETTINGS_SECTIONS = ['stores', 'integrations', 'call-rules', 'whatsapp', 'carriers', 'dispatch', 'stock', 'pickup', 'tracking', 'account', 'team', 'usage', 'api-keys', 'webhooks'] as const;
export type SettingsSection = typeof SETTINGS_SECTIONS[number];
export const isSettingsSection = (value: string | undefined): value is SettingsSection =>
  !!value && (SETTINGS_SECTIONS as readonly string[]).includes(value);

export const DASHBOARD_TABS: DashboardTab[] = ['overview', 'confirmation', 'orders', 'shipping', 'inventory', 'network', 'rules', 'analytics', 'settings'];
const isDashboardTab = (value: string): value is DashboardTab => DASHBOARD_TABS.includes(value as DashboardTab);

/** Tabs inside a page. Without one, the page picks (see `defaultSub`). */
export type TabSub = 'pending' | 'shipments' | 'test';
const TAB_SUBS: Partial<Record<DashboardTab, TabSub[]>> = { shipping: ['pending', 'shipments'], rules: ['test'] };

/** A place in the dashboard: a tab, a page inside it, or a settings section. */
export type DashboardRoute = DashboardTab | `settings/${SettingsSection}` | 'shipping/pending' | 'shipping/shipments' | 'rules/test';
export interface ParsedRoute { tab: DashboardTab; section: SettingsSection | null; sub: TabSub | null }

/** Old addresses (bookmarks, notifications, analytics drill-downs) and where they live now. */
export const LEGACY_ROUTES: Record<string, string> = {
  pending: 'shipping/pending',
  shipments: 'shipping/shipments',
  simulator: 'rules/test',
  integrations: 'settings/integrations',
  'settings/risk': 'rules',
  'settings/confirmation': 'settings/whatsapp',
  webhooks: 'settings/webhooks',
  apikeys: 'settings/api-keys',
  usage: 'settings/usage',
};

export const parseRoute = (raw: string, fallback: DashboardTab = 'overview'): ParsedRoute => {
  let clean = raw.replace(/^#\/?/, '');
  if (!clean) return { tab: fallback, section: null, sub: null };
  const [first] = clean.split('/');
  // Own keys only: `#/toString` must not resolve to Object.prototype.
  // (Object.hasOwn needs Chrome 93 / Safari 15.4; the build targets older browsers.)
  if (Object.prototype.hasOwnProperty.call(LEGACY_ROUTES, clean)) clean = LEGACY_ROUTES[clean];
  else if (Object.prototype.hasOwnProperty.call(LEGACY_ROUTES, first)) clean = LEGACY_ROUTES[first];
  const [head, part] = clean.split('/');
  if (!isDashboardTab(head)) return { tab: fallback, section: null, sub: null };
  const sub = TAB_SUBS[head]?.find(item => item === part) ?? null;
  if (sub) return { tab: head, section: null, sub };
  if (head === 'settings') return { tab: 'settings', section: isSettingsSection(part) ? part : null, sub: null };
  return { tab: head, section: null, sub: null };
};
export const routeToHash = ({ tab, section, sub }: ParsedRoute) => sub ? `#/${tab}/${sub}` : tab === 'settings' && section ? `#/settings/${section}` : `#/${tab}`;
