import { describe, expect, it } from 'vitest';
import { ALL_PERMISSIONS, canOpenRoute, defaultTabFor, permissionState, type Permission } from './permissions';

// Same sets as ROLE_PRESETS in control-plane/app/core/permissions.py.
const PRESETS: Record<string, Permission[]> = {
  admin: ALL_PERMISSIONS.filter(p => p !== 'billing.manage'),
  confirmation: ['orders.view', 'orders.confirm'],
  shipping: ['orders.view', 'shipping.manage', 'inventory.manage'],
  viewer: ['orders.view', 'analytics.view'],
};
const state = (role: string) => permissionState(role, PRESETS[role]);

describe('defaultTabFor', () => {
  it('owner (and sessions without a list) land on the overview', () => {
    expect(defaultTabFor(permissionState('owner'))).toBe('overview');
    expect(defaultTabFor(permissionState(undefined, undefined))).toBe('overview');
  });
  it('admin lands on the overview', () => expect(defaultTabFor(state('admin'))).toBe('overview'));
  it('confirmation lands on the queue', () => expect(defaultTabFor(state('confirmation'))).toBe('confirmation'));
  it('shipping lands on the overview', () => expect(defaultTabFor(state('shipping'))).toBe('overview'));
  it('viewer lands on the overview', () => expect(defaultTabFor(state('viewer'))).toBe('overview'));
  it('a custom member with confirm and analytics lands on the overview', () => {
    expect(defaultTabFor(permissionState('custom', ['orders.confirm', 'analytics.view']))).toBe('overview');
  });
});

describe('canOpenRoute', () => {
  const settingsOnly = permissionState('custom', ['settings.manage']);
  const developersOnly = permissionState('custom', ['developers.manage']);

  it('settings.manage only: opens rules but not rules/test', () => {
    expect(canOpenRoute('rules', null, settingsOnly)).toBe(true);
    expect(canOpenRoute('rules', 'test', settingsOnly)).toBe(false);
  });
  it('developers.manage only: opens rules and rules/test', () => {
    expect(canOpenRoute('rules', null, developersOnly)).toBe(true);
    expect(canOpenRoute('rules', 'test', developersOnly)).toBe(true);
  });
  it('a member with neither cannot open rules at all', () => {
    const none = state('confirmation');
    expect(canOpenRoute('rules', null, none)).toBe(false);
    expect(canOpenRoute('rules', 'test', none)).toBe(false);
  });
  it('a sub-page without its own entry uses the tab entry', () => {
    expect(canOpenRoute('shipping', 'pending', state('shipping'))).toBe(true);
    expect(canOpenRoute('orders', 'whatever', state('viewer'))).toBe(true);
    expect(canOpenRoute('orders', 'whatever', permissionState('custom', ['analytics.view']))).toBe(false);
  });
  it('presets: confirmation sees the queue and orders, not the overview or analytics', () => {
    const s = state('confirmation');
    expect(canOpenRoute('confirmation', null, s)).toBe(true);
    expect(canOpenRoute('orders', null, s)).toBe(true);
    expect(canOpenRoute('overview', null, s)).toBe(false);
    expect(canOpenRoute('analytics', null, s)).toBe(false);
    expect(canOpenRoute('settings', null, s)).toBe(true);
  });
  it('owner opens everything', () => {
    expect(canOpenRoute('rules', 'test', permissionState('owner'))).toBe(true);
  });
});
