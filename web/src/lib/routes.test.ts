import { describe, expect, it } from 'vitest';
import { LEGACY_ROUTES, SETTINGS_SECTIONS, parseRoute, routeToHash } from './routes';

describe('parseRoute: legacy addresses', () => {
  it.each([
    ['#/pending', { tab: 'shipping', section: null, sub: 'pending' }],
    ['#/shipments', { tab: 'shipping', section: null, sub: 'shipments' }],
    ['#/simulator', { tab: 'rules', section: null, sub: 'test' }],
    ['#/integrations', { tab: 'settings', section: 'integrations', sub: null }],
    ['#/webhooks', { tab: 'settings', section: 'webhooks', sub: null }],
    ['#/apikeys', { tab: 'settings', section: 'api-keys', sub: null }],
    ['#/usage', { tab: 'settings', section: 'usage', sub: null }],
    ['#/settings/risk', { tab: 'rules', section: null, sub: null }],
    ['#/settings/confirmation', { tab: 'settings', section: 'whatsapp', sub: null }],
  ])('%s', (hash, expected) => {
    expect(parseRoute(hash)).toEqual(expected);
  });
  it('every legacy target is itself a valid route (no chains)', () => {
    for (const target of Object.values(LEGACY_ROUTES)) {
      expect(routeToHash(parseRoute(`#/${target}`))).toBe(`#/${target}`);
    }
  });
});

describe('parseRoute: malformed input', () => {
  it('does not resolve Object.prototype keys', () => {
    for (const hash of ['#/toString', '#/constructor', '#/__proto__', '#/hasOwnProperty', '#/constructor/x']) {
      expect(parseRoute(hash)).toEqual({ tab: 'overview', section: null, sub: null });
    }
  });
  it('falls back for empty and unknown addresses, using the landing route given', () => {
    expect(parseRoute('')).toEqual({ tab: 'overview', section: null, sub: null });
    expect(parseRoute('#/')).toEqual({ tab: 'overview', section: null, sub: null });
    expect(parseRoute('#/nowhere')).toEqual({ tab: 'overview', section: null, sub: null });
    expect(parseRoute('', 'confirmation')).toEqual({ tab: 'confirmation', section: null, sub: null });
    expect(parseRoute('#/nowhere', 'confirmation').tab).toBe('confirmation');
  });
  it('ignores unknown sub-pages and sections', () => {
    expect(parseRoute('#/shipping/zzz')).toEqual({ tab: 'shipping', section: null, sub: null });
    expect(parseRoute('#/settings/zzz')).toEqual({ tab: 'settings', section: null, sub: null });
    expect(parseRoute('#/settings/toString')).toEqual({ tab: 'settings', section: null, sub: null });
  });
});

describe('parseRoute: current addresses', () => {
  it('keeps plain tabs and sub-pages', () => {
    expect(parseRoute('#/orders')).toEqual({ tab: 'orders', section: null, sub: null });
    expect(parseRoute('#/shipping/pending')).toEqual({ tab: 'shipping', section: null, sub: 'pending' });
    expect(parseRoute('#/rules/test')).toEqual({ tab: 'rules', section: null, sub: 'test' });
    expect(parseRoute('orders')).toEqual({ tab: 'orders', section: null, sub: null });
  });
  it.each([...SETTINGS_SECTIONS])('#/settings/%s is unchanged', (section) => {
    expect(parseRoute(`#/settings/${section}`)).toEqual({ tab: 'settings', section, sub: null });
    expect(routeToHash(parseRoute(`#/settings/${section}`))).toBe(`#/settings/${section}`);
  });
  it('lists the 14 settings sections', () => {
    expect(SETTINGS_SECTIONS).toHaveLength(14);
  });
});

describe('routeToHash', () => {
  it('writes canonical hashes', () => {
    expect(routeToHash({ tab: 'overview', section: null, sub: null })).toBe('#/overview');
    expect(routeToHash({ tab: 'shipping', section: null, sub: 'shipments' })).toBe('#/shipping/shipments');
    expect(routeToHash({ tab: 'settings', section: null, sub: null })).toBe('#/settings');
    expect(routeToHash(parseRoute('#/simulator'))).toBe('#/rules/test');
  });
});
