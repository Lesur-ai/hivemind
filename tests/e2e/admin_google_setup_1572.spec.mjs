// #1572 changed-UI evidence: the sign-in / operator journey on the real built bundle. The API
// is a faithful fake of the browser-session contracts; actual Google proof belongs to the
// qualification ticket. #2641 removed the guided Google setup form: the store-backed server
// answers its install route with 503 auth_runtime_adapter (src/live_mem/auth/human.py, #1731),
// so the install routes stay faked here only to prove the page never calls them.
import fs from 'node:fs';
import path from 'node:path';
import { test, expect } from '@playwright/test';
import { ORIGIN, ROOT, routePortal } from './fixtures/portal-634.mjs';
import { smallTouchTargets } from './fixtures/portal-entry.mjs';
import { noOperatorSetup } from './fixtures/single-login-1593.mjs';

const ENTRY = fs.readFileSync(path.join(ROOT, 'src/live_mem/static/admin-react.html'), 'utf8');
const EVIDENCE = path.join(ROOT, '.artifacts/google-1572');
const id = n => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`;
const views = [{ width: 1440, height: 900 }, { width: 768, height: 1024 }, { width: 390, height: 844 }];
const ACTOR = { kind: 'bootstrap', capability_id: id(1) };
const PROVIDER_NOTE = 'Sign-in providers are configured by the deployment operator in the OIDC connections file.';
const future = minutes => new Date(Date.now() + minutes * 60000).toISOString();
const emptyAccess = (operator = false) => ({ user_id: id(2), operator, expires_at_utc: future(60),
  scopes: { actions: [], capability_flags: [], operator_scope: operator ? 'deployment_operator' : 'none' },
  users: [], service_accounts: [], agents: [], credentials: [], groups: [], memberships: [], projects: [], space_projects: [],
  grants: [], spaces: [], personal_spaces: [], providers: [], delegated_reductions_available: false });
const session = (extra = {}) => ({ user_id: id(2), email: 'owner@example.org', email_authority: 'profile',
  email_verifier: 'https://accounts.google.com', expires_at_utc: future(480), operator_scope: 'none',
  connection_id: id(6), operator_available: false, ...extra });

async function harness(page, theme, initial = {}) {
  const state = { providers: [], providersStatus: 200, setupOpen: true, session: null, access: emptyAccess(), install: null,
    calls: { context: [], install: [], login: [] }, ...initial };
  await routePortal(page);
  await page.route(`${ORIGIN}/`, route => route.fulfill({ contentType: 'text/html', body: ENTRY }));
  await page.route(`${ORIGIN}/api/spaces`, route => route.fulfill({ status: 401, json: {} }));
  // The fixture serves plain HTTP, where crypto.randomUUID is unavailable; production setup requires HTTPS.
  await page.addInitScript(() => {
    if (!crypto.randomUUID) crypto.randomUUID = () => ([1e7] + -1e3 + -4e3 + -8e3 + -1e11).replace(/[018]/g,
      c => (c ^ crypto.getRandomValues(new Uint8Array(1))[0] & 15 >> c / 4).toString(16));
  });
  await page.addInitScript(value => { if (!sessionStorage.getItem('__seeded')) localStorage.setItem('hivemind.portal.theme', value); }, theme);
  await page.route(`${ORIGIN}/api/auth17/oidc/install-context`, route => {
    state.calls.context.push(route.request().headers().authorization);
    return route.fulfill({ json: { store_id: id(50), actor: ACTOR } });
  });
  await page.route(`${ORIGIN}/api/auth17/oidc/install`, route => {
    state.calls.install.push(route.request().postDataJSON());
    return state.install ? state.install(route, state) : route.fulfill({ json: { oidc_connection_id: id(6) } });
  });
  await page.route(`${ORIGIN}/api/auth17/browser/**`, route => {
    const endpoint = new URL(route.request().url()).pathname.split('/browser/')[1];
    const body = route.request().method() === 'POST' ? route.request().postDataJSON() : null;
    if (endpoint === 'providers') return state.providersStatus === 200
      ? route.fulfill({ json: { providers: state.providers } }) : route.fulfill({ status: state.providersStatus, json: { error: 'auth_runtime_state' } });
    if (endpoint === 'first-operator') return route.fulfill({ json: { open: state.setupOpen } });
    if (endpoint === 'session') return state.session ? route.fulfill({ json: state.session }) : route.fulfill({ status: 403, json: { error: 'browser_auth_refused' } });
    if (endpoint === 'access') return route.fulfill({ json: state.access });
    if (endpoint === 'login') { state.calls.login.push(body); return route.fulfill({ json: { redirect: `${ORIGIN}/` } }); }
    if (endpoint === 'logout') { state.session = null; return route.fulfill({ json: { status: 'ok' } }); }
    return route.fulfill({ status: 403, json: { error: 'browser_auth_refused' } });
  });
  return state;
}

async function noHorizontalScroll(page) {
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
}

// Same measure as frontend/portal/verify-browser.mjs: the design system paints 32/40px
// controls and extends the pointer region to 44px with an absolute `::after`.
async function touchTargets(page, scope = '#loginOverlay') {
  const small = await page.locator(`${scope} :is(button, input:not([type=hidden]), a[href])`).evaluateAll(nodes => nodes
    .filter(node => node.getClientRects().length).map(node => {
      const target = node.matches('input') && node.closest('[data-slot="input-control"]') || node;
      const box = target.getBoundingClientRect(), after = getComputedStyle(target, '::after');
      const expanded = after.content === '""' && after.position === 'absolute';
      const height = expanded ? Math.max(box.height, parseFloat(after.height) || 0, parseFloat(after.minHeight) || 0) : box.height;
      return { label: (node.textContent || node.type || '').trim().slice(0, 40), height: Math.round(height) };
    }).filter(target => target.height < 44));
  expect(small).toEqual([]);
}

for (const viewport of views) for (const theme of ['light', 'dark']) {
  test(`setup, no-rights and operator states ${viewport.width} ${theme}: real built layout`, async ({ page }) => {
    await page.setViewportSize(viewport);
    fs.mkdirSync(EVIDENCE, { recursive: true });
    const state = await harness(page, theme);
    await page.goto(`${ORIGIN}/`);
    // #3323: the card has nothing for the operator, with no provider as with one.
    await expect(page.getByRole('form', { name: 'Sign in with email' })).toBeVisible();
    await noOperatorSetup(page);
    await expect(page.getByText(PROVIDER_NOTE, { exact: true })).toHaveCount(0);
    await noHorizontalScroll(page); await touchTargets(page);
    await page.screenshot({ path: path.join(EVIDENCE, `sign-in-${viewport.width}-${theme}.png`), fullPage: true });
    // #2641: on its own page the setup points the operator to the connections file instead of offering a setup
    // form whose submission is refused by design.
    await page.goto(`${ORIGIN}/#/first-operator`);
    await expect(page.getByRole('heading', { name: 'Assign the first operator', level: 1 })).toBeVisible();
    await expect(page.getByText(PROVIDER_NOTE, { exact: true })).toBeVisible();
    // The note is the DS information Banner, not metadata-sized muted text (dashboard-reference gate 2.1).
    await expect(page.locator('[data-slot="banner"][data-status="information"]', { hasText: PROVIDER_NOTE })).toBeVisible();
    // Kept from the removed install case: an empty provider list offers no provider button.
    await expect(page.getByRole('button', { name: /^Continue with/ })).toHaveCount(0);
    await expect(page.getByRole('button', { name: 'Set up Google sign-in', exact: true })).toHaveCount(0);
    await expect(page.getByRole('form', { name: 'Set up Google sign-in' })).toHaveCount(0);
    await expect(page.getByLabel('Google client file (JSON)')).toHaveCount(0);
    await expect(page.getByRole('form', { name: 'Assign the first operator' })).toBeVisible();
    await noHorizontalScroll(page); await touchTargets(page);
    await page.screenshot({ path: path.join(EVIDENCE, `setup-${viewport.width}-${theme}.png`), fullPage: true });
    // The retired install routes are never called, not even to read their context.
    expect(state.calls).toMatchObject({ context: [], install: [] });

    state.providers = [{ connection_id: id(6), issuer: 'https://accounts.google.com' }];
    state.session = session(); state.access = emptyAccess();
    await page.goto(`${ORIGIN}/`);
    await page.reload();
    // #1593/#1682: the Portal opens from the session; the person's account is a routed screen of its navigation.
    await expect(page.locator('#loginOverlay')).toHaveClass(/hidden/);
    if (!await page.getByRole('link', { name: 'Account', exact: true }).isVisible()) await page.getByRole('button', { name: 'Menu', exact: true }).first().click();
    await page.getByRole('link', { name: 'Account', exact: true }).click();
    await expect(page.getByText('You are signed in, but have no access yet')).toBeVisible();
    await expect(page.getByText('No access granted')).toBeVisible();
    await expect(page.getByText(/failed|error/i)).toHaveCount(0);
    await noHorizontalScroll(page); await touchTargets(page, '#identityPage');
    await page.screenshot({ path: path.join(EVIDENCE, `no-rights-${viewport.width}-${theme}.png`), fullPage: true });
  });
}

test('a provider list failure stays visible with a retry, then recovers', async ({ page }) => {
  const state = await harness(page, 'light', { providersStatus: 500 });
  await page.goto(`${ORIGIN}/`);
  await expect(page.getByText('Single sign-on status unavailable')).toBeVisible();
  // #3323: the one state with no way to sign in on the page shows no operator instructions at all.
  await expect(page.getByRole('form', { name: 'Sign in with email' })).toHaveCount(0);
  await expect(page.getByRole('button', { name: /^Continue with/ })).toHaveCount(0);
  await noOperatorSetup(page);
  // The official portal proof meets this exact state (no identity API) and audits 44px targets.
  await touchTargets(page);
  await noHorizontalScroll(page);
  state.providersStatus = 200; state.providers = [{ connection_id: id(6), issuer: 'https://accounts.google.com' }];
  await page.getByRole('button', { name: 'Retry', exact: true }).click();
  await expect(page.getByRole('button', { name: 'Continue with Google', exact: true })).toBeVisible();
  await noOperatorSetup(page);
});

test('the intended Portal route survives sign-in once and is not reused', async ({ page }) => {
  const state = await harness(page, 'light', { providers: [{ connection_id: id(6), issuer: 'https://accounts.google.com' }] });
  await page.goto(`${ORIGIN}/#/spaces/team-research`);
  await page.getByRole('button', { name: 'Continue with Google', exact: true }).dblclick();
  await expect.poll(() => state.calls.login.length).toBeGreaterThan(0);
  expect(state.calls.login).toHaveLength(1);
  // Let the fake provider's redirect settle before simulating its callback.
  await page.waitForURL(`${ORIGIN}/`, { waitUntil: 'domcontentloaded' });
  // The provider round trip returns to the bare entry, now signed in.
  state.session = session();
  await page.goto(`${ORIGIN}/`);
  await expect(page.locator('#loginOverlay')).toHaveClass(/hidden/);
  // The router may canonicalize the route (it appends the default tab); the restored space is what matters.
  await expect.poll(() => page.evaluate(() => location.hash)).toMatch(/^#\/spaces\/team-research(\/|$)/);
  const leftover = await page.evaluate(() => sessionStorage.getItem('hivemind.portal.destination'));
  expect(leftover).toBeNull();
  // A hostile or stale value is dropped, never navigated to.
  await page.evaluate(() => sessionStorage.setItem('hivemind.portal.destination', JSON.stringify({ hash: '#//evil.example', at: Date.now() })));
  await page.goto(`${ORIGIN}/`);
  await expect(page.locator('#loginOverlay')).toHaveClass(/hidden/);
  expect(await page.evaluate(() => location.hash)).toMatch(/^(#\/dashboard)?$/);
});
