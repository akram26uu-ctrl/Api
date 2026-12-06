/**
 * Team member permissions in the dashboard. The control plane enforces them on
 * every request; this only hides what the member cannot use. Keep the codes in
 * sync with control-plane/app/core/permissions.py.
 */
import React, { createContext, useContext } from 'react';

export type Permission =
  | 'orders.view' | 'orders.confirm' | 'orders.export' | 'analytics.view' | 'shipping.manage'
  | 'inventory.manage' | 'settings.manage' | 'developers.manage' | 'billing.manage' | 'team.manage';

export const ALL_PERMISSIONS: Permission[] = [
  'orders.view', 'orders.confirm', 'orders.export', 'analytics.view', 'shipping.manage',
  'inventory.manage', 'settings.manage', 'developers.manage', 'billing.manage', 'team.manage',
];

export type TeamRole = 'owner' | 'admin' | 'confirmation' | 'shipping' | 'viewer' | 'custom';

export interface PermissionState {
  role: string;
  isOwner: boolean;
  has: (permission: Permission) => boolean;
  /** True when the member holds at least one of them. */
  hasAny: (...permissions: Permission[]) => boolean;
}

const FULL: PermissionState = { role: 'owner', isOwner: true, has: () => true, hasAny: () => true };
const PermissionContext = createContext<PermissionState>(FULL);

export const permissionState = (role?: string, permissions?: string[]): PermissionState => {
  // Sessions from before team support carry no list: they are owners.
  if (!role || role === 'owner' || !permissions) return { ...FULL, role: role || 'owner' };
  const granted = new Set(permissions);
  const has = (permission: Permission) => granted.has(permission);
  return { role, isOwner: false, has, hasAny: (...wanted) => wanted.some(has) };
};

export const PermissionProvider: React.FC<{ value: PermissionState; children: React.ReactNode }> = ({ value, children }) =>
  <PermissionContext.Provider value={value}>{children}</PermissionContext.Provider>;

export const usePermissions = () => useContext(PermissionContext);

/**
 * Dashboard pages: any one of these permissions opens the page; [] = every member.
 * `tab/sub` keys gate a page inside a tab (checked instead of the tab's own entry).
 */
export const TAB_ACCESS: Record<string, Permission[]> = {
  overview: ['analytics.view'],
  analytics: ['analytics.view'],
  network: ['analytics.view'],
  orders: ['orders.view'],
  confirmation: ['orders.view'],
  shipping: ['orders.view', 'shipping.manage'],
  'shipping/pending': ['orders.view', 'shipping.manage'],
  'shipping/shipments': ['orders.view', 'shipping.manage'],
  inventory: ['orders.view', 'shipping.manage', 'inventory.manage'],
  // The rail item opens for either tab inside: «القواعد» (settings.manage) or «جرّب» (developers.manage).
  rules: ['settings.manage', 'developers.manage'],
  'rules/test': ['developers.manage'],
  settings: [],
};

/** First page when the dashboard opens without an address: the queue for the «تأكيد» role, else the overview. */
export const defaultTabFor = (state: PermissionState): 'confirmation' | 'overview' =>
  state.has('orders.confirm') && !state.has('analytics.view') ? 'confirmation' : 'overview';

export const SETTINGS_ACCESS: Record<string, Permission[]> = {
  stores: ['settings.manage'],
  integrations: ['settings.manage'],
  'call-rules': ['settings.manage'],
  whatsapp: ['settings.manage'],
  carriers: ['settings.manage'],
  dispatch: ['settings.manage'],
  stock: ['settings.manage'],
  pickup: ['settings.manage'],
  tracking: ['settings.manage'],
  account: [],
  usage: [],
  team: ['team.manage'],
  'api-keys': ['developers.manage'],
  webhooks: ['developers.manage'],
};

export const canOpen = (access: Record<string, Permission[]>, id: string, state: PermissionState) => {
  const needed = access[id];
  return !needed || needed.length === 0 || state.hasAny(...needed);
};

/** A page inside a tab (`rules/test`) uses its own entry when it has one, else the tab's. */
export const canOpenRoute = (tab: string, sub: string | null, state: PermissionState) =>
  canOpen(TAB_ACCESS, sub && `${tab}/${sub}` in TAB_ACCESS ? `${tab}/${sub}` : tab, state);
