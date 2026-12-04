// Shared harness of the browser-session journeys (#1593, #1618, #1682): the faithful fake of the
// browser-session API #1592 delivers (docs/AUTH17_OIDC_INSTALL.md) served over the shared Portal fixture.
import fs from 'node:fs';
import path from 'node:path';
import { expect } from '@playwright/test';
import { ORIGIN, ROOT, routePortal } from './portal-634.mjs';

const ENTRY = fs.readFileSync(path.join(ROOT, 'src/live_mem/static/admin-react.html'), 'utf8');

export const id = n => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`;
export const future = minutes => new Date(Date.now() + minutes * 60000).toISOString();
export const GOOGLE = { connection_id: id(6), issuer: 'https://accounts.google.com' };
export const views = [{ width: 1440, height: 900 }, { width: 768, height: 1024 }, { width: 390, height: 844 }];
export const session = (extra = {}) => ({ user_id: id(2), email: 'owner@example.org', email_authority: 'profile',
  email_verifier: GOOGLE.issuer, expires_at_utc: future(480), operator_scope: 'none', operator_available: false,
  connection_id: id(6), permissions: ['read'], ...extra });
export const operator = () => session({ operator_scope: 'deployment_operator', operator_available: true });
export const access = (isOperator = false) => ({ user_id: id(2), operator: isOperator, expires_at_utc: future(60),
  scopes: { actions: ['read'], capability_flags: [], operator_scope: isOperator ? 'deployment_operator' : 'none' },
  users: [], service_accounts: [], agents: [], credentials: [], groups: [], memberships: [], projects: [], space_projects: [],
  grants: [], spaces: [{ space_id: 'demo', actions: ['read'] }], personal_spaces: [], providers: [], delegated_reductions_available: false });

// `initial.session`: the browser session the server reports (null: none). `initial.hold`: a promise the
// /session answer waits for. `initial.begin`: a handler for POST /login.
export async function harness(page, theme = 'light', initial = {}) {
  const state = { providers: [GOOGLE], providersStatus: 200, session: null, hold: null, begin: null, access: access(false),
    requests: [], login: [], logout: [], ...initial };
  const portal = await routePortal(page, { permissions: ['read'] });
  page.on('request', request => state.requests.push(`${request.method()} ${new URL(request.url()).pathname}`));
  await page.route(`${ORIGIN}/`, route => route.fulfill({ contentType: 'text/html', body: ENTRY }));
  // The legacy token probe. A browser session must never need it.
  await page.route(`${ORIGIN}/api/spaces`, route => route.fulfill({ status: 401, json: {} }));
  await page.addInitScript(value => { if (!localStorage.getItem('hivemind.portal.theme')) localStorage.setItem('hivemind.portal.theme', value); }, theme);
  await page.route(`${ORIGIN}/api/auth17/browser/**`, async route => {
    const endpoint = new URL(route.request().url()).pathname.split('/browser/')[1];
    const body = route.request().method() === 'POST' ? route.request().postDataJSON() : null;
    if (endpoint === 'providers') return state.providersStatus === 200
      ? route.fulfill({ json: { providers: state.providers } }) : route.fulfill({ status: state.providersStatus, json: { error: 'auth_runtime_state' } });
    if (endpoint === 'session') {
      // `holdOnce` holds the next read only, and answers with what the server said when it arrived.
      const gate = state.holdOnce, answer = state.session;
      if (gate) { state.holdOnce = null; state.held = (state.held || 0) + 1; await gate; return answer ? route.fulfill({ json: answer }) : route.fulfill({ status: 403, json: { error: 'browser_auth_refused' } }); }
      if (state.hold) await state.hold;
      return state.session ? route.fulfill({ json: state.session }) : route.fulfill({ status: 403, json: { error: 'browser_auth_refused' } });
    }
    if (endpoint === 'access') return route.fulfill({ json: state.access });
    if (endpoint === 'login') {
      state.login.push(body);
      return state.begin ? state.begin(route) : route.fulfill({ json: { redirect: `${ORIGIN}/` } });
    }
    if (endpoint === 'logout') { state.logout.push(body); state.session = null; return route.fulfill({ json: { status: 'ok' } }); }
    return route.fulfill({ status: 403, json: { error: 'browser_auth_refused' } });
  });
  state.portal = portal;
  return state;
}

export const toolCalls = (state, name) => state.portal.calls.filter(call => call.tool === name);
export const overlayHidden = page => expect(page.locator('#loginOverlay')).toHaveClass(/hidden/);
// #3323: the sign-in card has nothing meant for the person who deployed the server: no section, note, form or link.
export async function noOperatorSetup(page) {
  const card = page.locator('#loginOverlay');
  await expect(card.getByRole('button', { name: /First-time setup|Platform Ops|Deployment operator setup|Assign the first operator/ })).toHaveCount(0);
  await expect(card.locator('[data-slot="collapsible-trigger"]')).toHaveCount(0);
  await expect(card.locator('a[href*="first-operator"]')).toHaveCount(0);
  await expect(card.getByLabel('Bootstrap credential')).toHaveCount(0);
  await expect(card.getByRole('form', { name: 'Assign the first operator' })).toHaveCount(0);
  await expect(card).not.toContainText(/First-time setup|Platform Ops|Deployment operator setup|Provider setup|OIDC connections file|bootstrap|first operator/i);
}
export const noHorizontalScroll = async page => expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);

export async function navLink(page, name) {
  // Below 1024px the navigation is a drawer: open it like a person would (aria-expanded tells its state).
  const menu = page.getByRole('button', { name: 'Menu', exact: true }).first();
  if (await menu.getAttribute('aria-expanded') !== 'true') await menu.click();
  return page.getByRole('link', { name, exact: true });
}

// Evidence is taken with the drawer closed, as a person reads the screen.
export async function settle(page) {
  const menu = page.getByRole('button', { name: 'Menu', exact: true }).first();
  if (await page.evaluate(() => innerWidth < 1024) && await menu.getAttribute('aria-expanded') === 'true') await menu.click();
  await page.waitForLoadState('networkidle');
}
