// #1593 changed-UI evidence: one Google sign-in opens the full existing Portal, on the real
// built bundle and the shared Portal fixture. The browser-session API is a faithful fake of
// the contract #1592 delivers (docs/AUTH17_OIDC_INSTALL.md); live timing belongs to #1595.
// #1618 extends it with the settings, diagnostics and credential-administration controls of the
// same session (the harness, session fake and evidence helpers are reused, not copied).
import { playwrightTimeout } from './timeout-budget.mjs';
import fs from 'node:fs';
import path from 'node:path';
import { test, expect } from '@playwright/test';
import { ORIGIN, ROOT } from './fixtures/portal-634.mjs';
import { GOOGLE, access, future, harness, id, navLink, noHorizontalScroll, operator, overlayHidden, session, settle, toolCalls, views } from './fixtures/single-login-1593.mjs';
import { serveMemoryOperations } from './fixtures/memory-operations.mjs';

const EVIDENCE = path.join(ROOT, '.artifacts/single-login-1593');
const EVIDENCE_1618 = path.join(ROOT, '.artifacts/native-admin-1618');
const CONFIGURATION = JSON.parse(fs.readFileSync(path.join(ROOT, 'tests/e2e/fixtures/configuration-1390.json'), 'utf8'));

test('a pending session read never hides the available Google button, nor shows the setup as if anonymous', async ({ page }) => {
  let release;
  const state = await harness(page, 'light', { hold: new Promise(resolve => { release = resolve; }) });
  await page.goto(`${ORIGIN}/`);
  const button = page.getByRole('button', { name: 'Continue with Google', exact: true });
  await expect(button).toBeVisible();
  await expect(button).toBeEnabled();
  // The session answer is still held: not a confirmed absence, so no first-time setup or bootstrap yet.
  await expect(page.getByRole('form', { name: 'Set up Google sign-in' })).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'Assign the first operator', exact: true })).toHaveCount(0);
  // Provider startup reads memory-only routes: no tool call, no storage-backed listing.
  expect(state.requests.filter(request => request.endsWith('/api/tool'))).toEqual([]);
  await expect(page.getByRole('button', { name: 'First-time setup', exact: true })).toHaveCount(0);
  release();
  // #1682: both setup affordances sit behind the one First-time setup entry.
  await page.getByRole('button', { name: 'First-time setup', exact: true }).click();
  await expect(page.getByRole('button', { name: 'Assign the first operator', exact: true })).toBeVisible();
  await expect(button).toBeVisible();
});

test('providers still loading show a status, not a blank card', async ({ page }) => {
  await harness(page, 'light');
  let release;
  const gate = new Promise(resolve => { release = resolve; });
  await page.route(`${ORIGIN}/api/auth17/browser/providers`, async route => { await gate; await route.fulfill({ json: { providers: [GOOGLE] } }); });
  await page.goto(`${ORIGIN}/`);
  await expect(page.getByRole('status').filter({ hasText: 'Checking sign-in options' })).toBeVisible();
  release();
  await expect(page.getByRole('button', { name: 'Continue with Google', exact: true })).toBeVisible();
});

for (const viewport of views) for (const theme of ['light', 'dark']) {
  test(`one Google session opens Home with usable navigation, no token ${viewport.width} ${theme}`, async ({ page }) => {
    await page.setViewportSize(viewport);
    fs.mkdirSync(EVIDENCE, { recursive: true });
    const state = await harness(page, theme, { session: operator(), access: access(true) });
    await page.goto(`${ORIGIN}/`);
    await overlayHidden(page);
    // The Portal itself, not a "Signed in" card: Home content and navigation.
    await expect(page.locator('#dashPage')).toBeVisible();
    await expect(page.getByRole('heading', { name: 'Home', exact: true })).toBeVisible();
    const spaces = await navLink(page, 'Spaces');
    await expect(page.locator('#identityBlock')).toContainText('owner@example.org');
    expect(await page.locator('#loginToken').isVisible()).toBe(false);
    // Bootstrapped from the session: neither the legacy token probe nor the legacy identity read.
    expect(state.requests).not.toContain('GET /api/spaces');
    expect(toolCalls(state, 'system_whoami')).toHaveLength(0);
    // Navigation works and its data loads through the session.
    await spaces.click();
    await expect(page.getByText('demo', { exact: true }).first()).toBeVisible();
    expect(toolCalls(state, 'space_list').length).toBeGreaterThan(0);
    await expect(page.getByText(/Activate operator|Leave operator|operator mode/i)).toHaveCount(0);
    await settle(page);
    await noHorizontalScroll(page);
    await page.screenshot({ path: path.join(EVIDENCE, `spaces-${viewport.width}-${theme}.png`), fullPage: true, animations: 'disabled' });
    await (await navLink(page, 'Home')).click();
    await expect(page.locator('#dashPage')).toBeVisible();
    await settle(page);
    await page.screenshot({ path: path.join(EVIDENCE, `home-${viewport.width}-${theme}.png`), fullPage: true, animations: 'disabled' });
    expect(state.portal.unexpected).toEqual([]);
  });
}

test('user-only and user-plus-operator sessions show their own capabilities, with no activation controls', async ({ page }) => {
  const state = await harness(page, 'light', { session: session(), access: access(false) });
  await page.goto(`${ORIGIN}/`);
  await overlayHidden(page);
  await expect(page.locator('#dashPage')).toBeVisible();
  await expect(page.getByRole('button', { name: 'Add user', exact: true })).toHaveCount(0);
  await (await navLink(page, 'Spaces')).click();
  await expect(page.locator('#identityBlock').getByText('User', { exact: true })).toBeVisible();
  // #1682: a user sees Account only; Identity & Groups is the operator's entry.
  await expect(page.getByRole('link', { name: 'Identity & Groups', exact: true })).toHaveCount(0);
  await expect(page.getByRole('link', { name: 'Tenants', exact: true })).toHaveCount(0);
  await (await navLink(page, 'Account')).click();
  await expect(page.locator('#identityPage').getByRole('heading', { name: 'Account', exact: true })).toBeVisible();
  await page.evaluate(() => showToast('ok', 'Account notice'));
  await expect(page.locator('[data-slot="toast-title"]')).toHaveText('Account notice');
  await expect(page.locator('#toastStack .toast')).toHaveCount(0);
  await expect(page.locator('#adminModal')).toHaveCount(0);
  await page.locator('[data-slot="toast-close"]').click();
  await expect(page.locator('[data-slot="toast-title"]')).toHaveCount(0);
  await expect(page.getByRole('tab', { name: 'Users', exact: true })).toHaveCount(0);
  await expect(page.getByRole('tab', { name: 'Identity providers', exact: true })).toHaveCount(0);
  await expect(page.getByRole('button', { name: /Activate operator mode|Leave operator mode/ })).toHaveCount(0);

  state.session = operator(); state.access = access(true);
  await page.reload();
  await overlayHidden(page);
  await (await navLink(page, 'Home')).click();
  await expect(page.locator('#identityBlock').getByText('Operator', { exact: true })).toBeVisible();
  await expect(page.getByRole('button', { name: 'Add user', exact: true })).toBeVisible();
  await expect(page.getByRole('button', { name: 'Add agent', exact: true })).toBeVisible();
  // Consolidation has no native session path yet: its operator action is not offered.
  await expect(page.getByRole('button', { name: 'Consolidate stale', exact: true })).toHaveCount(0);
  await (await navLink(page, 'Spaces')).click();
  await (await navLink(page, 'Identity & Groups')).click();
  await expect(page.locator('#identityPage').getByText('Deployment operator session')).toBeVisible();
  await page.evaluate(() => showToast('ok', 'Identity notice'));
  await expect(page.locator('[data-slot="toast-title"]')).toHaveText('Identity notice');
  await expect(page.locator('#toastStack .toast')).toHaveCount(0);
  await expect(page.locator('#adminModal')).toHaveCount(0);
  await page.locator('[data-slot="toast-close"]').click();
  await expect(page.getByRole('tab', { name: 'Users', exact: true })).toBeVisible();
  await expect(page.getByRole('tab', { name: 'Identity providers', exact: true })).toBeVisible();
  await overlayHidden(page);
  await (await navLink(page, 'Home')).click();
  await expect(page.locator('#dashPage')).toBeVisible();
  expect(state.requests.filter(request => request.includes('operator-login') || request.includes('operator-logout'))).toEqual([]);
});

test('a session without any grant is signed in with no access, not a failed login', async ({ page }) => {
  await harness(page, 'light', { session: session(), access: { ...access(false), spaces: [] } });
  await page.goto(`${ORIGIN}/`);
  await overlayHidden(page);
  await expect(page.locator('#identityBlock')).toContainText('owner@example.org');
  await (await navLink(page, 'Spaces')).click();
  await (await navLink(page, 'Account')).click();
  await expect(page.getByText('You are signed in, but have no access yet')).toBeVisible();
  await expect(page.getByText(/sign-in failed|could not start/i)).toHaveCount(0);
});

test('the requested destination is restored once after sign-in; otherwise Home opens', async ({ page }) => {
  // The provider round trip ends on the bare entry, by then signed in.
  const state = await harness(page, 'light', { begin: route => { state.session = session(); return route.fulfill({ json: { redirect: `${ORIGIN}/` } }); } });
  await page.goto(`${ORIGIN}/#/spaces/demo`);
  await page.getByRole('button', { name: 'Continue with Google', exact: true }).click();
  await expect.poll(() => state.login.length).toBe(1);
  await overlayHidden(page);
  await expect.poll(() => page.evaluate(() => location.hash)).toMatch(/^#\/spaces\/demo(\/|$)/);
  expect(await page.evaluate(() => sessionStorage.getItem('hivemind.portal.destination'))).toBeNull();
  // A hostile or stale value is dropped, never navigated to; Home opens.
  await page.evaluate(() => sessionStorage.setItem('hivemind.portal.destination', JSON.stringify({ hash: '#//evil.example', at: Date.now() })));
  await page.goto(`${ORIGIN}/`);
  await overlayHidden(page);
  await expect.poll(() => page.evaluate(() => location.hash)).toMatch(/^(#\/dashboard)?$/);
  await expect(page.locator('#dashPage')).toBeVisible();
});

test('reload keeps the session; one sign-out exits the whole Portal and a reload stays out', async ({ page }) => {
  const state = await harness(page, 'light', { session: session() });
  await page.goto(`${ORIGIN}/`);
  await overlayHidden(page);
  await page.reload();
  await overlayHidden(page);
  await expect(page.locator('#dashPage')).toBeVisible();
  await page.locator('#logoutBtn').click();
  await expect.poll(() => state.logout.length).toBe(1);
  // Protected views are gone and the same card offers the one way back in; no token, no second provider step.
  await expect(page.locator('#loginOverlay')).not.toHaveClass(/hidden/);
  await expect(page.getByRole('button', { name: 'Continue with Google', exact: true })).toBeVisible();
  await expect(page.locator('#dashPage')).toHaveCount(0);
  await page.reload();
  await expect(page.getByRole('button', { name: 'Continue with Google', exact: true })).toBeVisible();
  await expect(page.locator('#dashPage')).toHaveCount(0);
  expect(state.logout).toHaveLength(1);
});

test('an ended session clears the protected views and offers sign-in, without starting another login', async ({ page }) => {
  const state = await harness(page, 'light', { session: session() });
  let ended = false;
  await page.route(`${ORIGIN}/api/tool`, route => ended
    ? route.fulfill({ status: 401, json: { error: 'browser_session_required' } }) : route.fallback());
  await page.goto(`${ORIGIN}/`);
  await expect(page.locator('#dashPage')).toBeVisible();
  await page.waitForLoadState('networkidle');
  // The session is revoked or expired: the next Portal read is refused.
  ended = true; state.session = null;
  await page.locator('#portalRefresh').click();
  await expect(page.locator('#loginOverlay')).not.toHaveClass(/hidden/);
  const loginError = page.locator('#loginOverlay #loginError');
  await expect(loginError).toHaveText('Session expired.');
  await expect(loginError).toBeVisible();
  await expect(page.locator('#dashPage')).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'Continue with Google', exact: true })).toBeEnabled();
  expect(state.login).toHaveLength(0);
});

test('the one absolute expiry clears the Portal by itself, without any request failing first', async ({ page }) => {
  await page.clock.install();
  const state = await harness(page, 'light', { session: session({ expires_at_utc: future(5) }) });
  await page.goto(`${ORIGIN}/`);
  await expect(page.locator('#dashPage')).toBeVisible();
  // The session ends server-side; its stated expiry passes.
  state.session = null;
  await page.clock.fastForward(6 * 60000);
  await expect(page.locator('#loginOverlay')).not.toHaveClass(/hidden/);
  await expect(page.getByText('Your session has ended. Sign in again.').locator('visible=true')).toHaveCount(1);
  await expect(page.locator('#dashPage')).toHaveCount(0);
  expect(state.login).toHaveLength(0);
});

// R1-F1: another tab can sign out account A and sign in account B in this browser.
test('R1-F1: a different person signed in elsewhere replaces everything of the previous owner, at expiry', async ({ page }) => {
  await page.clock.install();
  const state = await harness(page, 'light', { session: session({ expires_at_utc: future(5) }) });
  await page.goto(`${ORIGIN}/`);
  await expect(page.locator('#dashPage')).toBeVisible();
  await expect(page.locator('#identityBlock')).toContainText('owner@example.org');
  state.session = session({ user_id: id(9), email: 'other@example.org', expires_at_utc: future(480) });
  await page.clock.fastForward(6 * 60000);
  await expect(page.locator('#identityBlock')).toContainText('other@example.org');
  await expect(page.getByText('owner@example.org')).toHaveCount(0);
  await expect(page.locator('#loginOverlay')).toHaveClass(/hidden/);
  await expect(page.locator('#dashPage')).toBeVisible();
  expect(state.login).toHaveLength(0);
});

test('R1-F1 sibling: the same switch is caught when the tab becomes visible again, with no polling', async ({ page }) => {
  const state = await harness(page, 'light', { session: session() });
  await page.goto(`${ORIGIN}/`);
  await expect(page.locator('#identityBlock')).toContainText('owner@example.org');
  const reads = () => state.requests.filter(request => request === 'GET /api/auth17/browser/session').length;
  const before = reads();
  // A visibility event during a read already in flight is ignored by design: repeat until it takes effect.
  const visible = () => page.evaluate(() => document.dispatchEvent(new Event('visibilitychange')));
  state.session = session({ user_id: id(9), email: 'other@example.org' });
  await expect(async () => { await visible(); await expect(page.locator('#identityBlock')).toContainText('other@example.org', { timeout: playwrightTimeout(1000) }); }).toPass();
  await expect(page.getByText('owner@example.org')).toHaveCount(0);
  // The same person with new capabilities keeps their screen and updates their rights.
  state.session = { ...operator(), user_id: id(9), email: 'other@example.org' };
  await expect(async () => { await visible(); await expect(page.locator('#identityBlock').getByText('Operator', { exact: true })).toBeVisible({ timeout: playwrightTimeout(1000) }); }).toPass();
  // And a session ended elsewhere clears the views.
  state.session = null;
  await expect(async () => { await visible(); await expect(page.locator('#loginOverlay')).not.toHaveClass(/hidden/, { timeout: playwrightTimeout(1000) }); }).toPass();
  await expect(page.getByText('Your session has ended. Sign in again.').locator('visible=true')).toHaveCount(1);
  // Event-driven only: once settled, no further session read happens by itself.
  await page.waitForTimeout(500);
  const settled = reads();
  expect(settled).toBeGreaterThan(before);
  await page.waitForTimeout(1500);
  expect(reads()).toBe(settled);
});

for (const [reason, replacement] of [['HTTP 503', false], ['HTTP 503 and a different user', true], ['a proxy refusal', false]]) {
  test(`#2805 Account retries an unavailable session read after ${reason}`, async ({ page }) => {
    const state = await harness(page, 'light', { session: session(), access: access(false) });
    let unavailable = false;
    await page.route(`${ORIGIN}/api/auth17/browser/session`, route => {
      if (!unavailable) return route.fallback();
      return reason === 'a proxy refusal' ? route.fulfill({ status: 403, body: 'Request blocked' })
        : route.fulfill({ status: 503, json: { error: 'auth_runtime_state' } });
    });
    await page.goto(`${ORIGIN}/#/dashboard`);
    await expect(page.locator('#identityBlock')).toContainText('owner@example.org');
    await page.evaluate(() => { window.__samePortalDocument = true; });

    unavailable = true;
    await (await navLink(page, 'Account')).click();
    const account = page.locator('#identityPage');
    await expect(account.getByText('Sign-in could not be verified', { exact: true })).toBeVisible();
    await expect(account.getByText('Your session has ended', { exact: true })).toHaveCount(0);

    if (replacement) state.session = session({ user_id: id(9), email: 'other@example.org' });
    unavailable = false;
    await account.getByRole('button', { name: 'Retry', exact: true }).click();
    await expect(account).toContainText(state.session.email);
    await expect(page.locator('#identityBlock')).toContainText(state.session.email);
    if (replacement) await expect(page.getByText('owner@example.org')).toHaveCount(0);
    await overlayHidden(page);
    await expect(page.locator('#content')).toBeFocused();
    expect(await page.evaluate(() => window.__samePortalDocument)).toBe(true);
  });
}

// R2-F1: the same switch while the person's own screen is open (#1682: Account is a routed screen,
// no longer a card over the session).
test('R2-F1: with Account open, returning after an account switch replaces A everywhere', async ({ page }) => {
  const state = await harness(page, 'light', { session: session(), access: access(false) });
  await page.goto(`${ORIGIN}/`);
  await expect(page.locator('#dashPage')).toBeVisible();
  await (await navLink(page, 'Account')).click();
  await expect(page.locator('#identityPage').getByRole('heading', { name: 'Account', exact: true })).toBeVisible();
  await expect(page.locator('#identityPage')).toContainText('owner@example.org');
  state.session = session({ user_id: id(9), email: 'other@example.org' });
  const visible = () => page.evaluate(() => document.dispatchEvent(new Event('visibilitychange')));
  await expect(async () => { await visible(); await expect(page.locator('#identityBlock')).toContainText('other@example.org', { timeout: playwrightTimeout(1000) }); }).toPass();
  await overlayHidden(page);
  await expect(page.getByText('owner@example.org')).toHaveCount(0);
  await expect(page.locator('#identityPage')).toContainText('other@example.org');
  // Reopening shows B's account, never A's.
  await (await navLink(page, 'Home')).click();
  await (await navLink(page, 'Account')).click();
  await expect(page.locator('#identityPage')).toContainText('other@example.org');
  await expect(page.getByText('owner@example.org')).toHaveCount(0);
});

// R3-F1: a read already in flight carries the previous owner; a trigger arriving meanwhile must not be dropped.
test('R3-F1: one return event during a slow read of A still replaces A by B, with no further event', async ({ page }) => {
  const state = await harness(page, 'light', { session: session() });
  await page.goto(`${ORIGIN}/`);
  await expect(page.locator('#identityBlock')).toContainText('owner@example.org');
  let release;
  state.holdOnce = new Promise(resolve => { release = resolve; });
  const visible = () => page.evaluate(() => document.dispatchEvent(new Event('visibilitychange')));
  await visible();
  // The first read reached the server while A was signed in, and its answer is still on the way.
  await expect.poll(() => state.held).toBe(1);
  state.session = session({ user_id: id(9), email: 'other@example.org' });
  await visible();            // the one and only return event after the switch
  release();                  // A's answer lands now
  await expect(page.locator('#identityBlock')).toContainText('other@example.org');
  await expect(page.getByText('owner@example.org')).toHaveCount(0);
  await expect(page.locator('#loginOverlay')).toHaveClass(/hidden/);
});

// R1-F2: a stalled revocation must not hold the sign-out lock.
test('R1-F2: a stalled sign-out is reported as unconfirmed and can be repeated', async ({ page }) => {
  await page.clock.install();
  const state = await harness(page, 'light', { session: session() });
  let stalled = true;
  await page.route(`${ORIGIN}/api/auth17/browser/logout`, route => {
    state.logout.push(null);
    if (stalled) return new Promise(() => {});
    state.session = null;
    return route.fulfill({ json: { status: 'ok' } });
  });
  await page.goto(`${ORIGIN}/`);
  await expect(page.locator('#dashPage')).toBeVisible();
  await page.locator('#logoutBtn').click();
  await expect(page.locator('#loginOverlay')).not.toHaveClass(/hidden/);
  await page.clock.fastForward(11000);
  await expect(page.locator('#loginOverlay [data-slot="banner-description"]').filter({ hasText: 'Sign-out could not be confirmed. Your session may still be active: sign out again.' })).toBeVisible();
  // Not trapped: the lock is released and the still-valid session offers its own Sign out.
  stalled = false;
  const again = page.locator('#loginOverlay').getByRole('button', { name: 'Sign out', exact: true });
  await expect(again).toBeEnabled();
  await again.click();
  await expect.poll(() => state.logout.length).toBe(2);
  await expect(page.getByRole('button', { name: 'Continue with Google', exact: true })).toBeVisible();
});

test('a function with no native path yet is named as such, not as a missing sign-in or token', async ({ page }) => {
  const state = await harness(page, 'light', { session: session() });
  await page.goto(`${ORIGIN}/`);
  await expect(page.locator('#dashPage')).toBeVisible();
  await page.route(`${ORIGIN}/api/tool`, route => route.fulfill({ status: 403, json: { status: 'error', code: 'auth17_session_unavailable',
    message: "'space_list' is not yet available to a signed-in browser session" } }));
  await (await navLink(page, 'Spaces')).click();
  await expect(page.getByText('Not available yet with your sign-in.').first()).toBeVisible();
  await overlayHidden(page);
  expect(state.login).toHaveLength(0);
  await expect(page.getByLabel('Access token')).toBeHidden();
});

test('a start failure is visible, actionable and a double click sends one request', async ({ page }) => {
  let attempts = 0;
  const state = await harness(page, 'light', { begin: async route => {
    attempts += 1;
    await new Promise(resolve => setTimeout(resolve, 400));
    return attempts === 1 ? route.fulfill({ status: 503, json: { error: 'auth_runtime_state' } }) : route.fulfill({ json: { redirect: `${ORIGIN}/` } });
  } });
  await page.goto(`${ORIGIN}/`);
  const button = page.getByRole('button', { name: 'Continue with Google', exact: true });
  await button.dblclick();
  // While the request is in flight the control says so and cannot be pressed again.
  await expect(page.getByRole('button', { name: /Opening Google/ })).toBeDisabled();
  await expect(page.getByText('Sign-in could not start. Try again or contact your operator.')).toBeVisible();
  expect(state.login).toHaveLength(1);
  await expect(button).toBeEnabled();
  await button.click();
  await expect.poll(() => state.login.length).toBe(2);
});

test('a provider list failure is visible with a retry, then recovers', async ({ page }) => {
  const state = await harness(page, 'light', { providersStatus: 500 });
  await page.goto(`${ORIGIN}/`);
  await expect(page.getByText('Single sign-on status unavailable')).toBeVisible();
  state.providersStatus = 200;
  await page.getByRole('button', { name: 'Retry', exact: true }).click();
  await expect(page.getByRole('button', { name: 'Continue with Google', exact: true })).toBeVisible();
});

test('keyboard: sign-in starts from the keyboard and the signed-in Portal is reachable by Tab', async ({ page }) => {
  const state = await harness(page, 'light', { begin: route => { state.session = session(); return route.fulfill({ json: { redirect: `${ORIGIN}/` } }); } });
  await page.goto(`${ORIGIN}/`);
  const button = page.getByRole('button', { name: 'Continue with Google', exact: true });
  await button.focus();
  await page.keyboard.press('Enter');
  await expect.poll(() => state.login.length).toBe(1);
  await overlayHidden(page);
  await expect(page.locator('#dashPage')).toBeVisible();
  const order = [];
  await page.getByRole('link', { name: 'Home', exact: true }).focus();
  for (let step = 0; step < 6; step += 1) {
    await page.keyboard.press('Tab');
    order.push(await page.evaluate(() => document.activeElement?.getAttribute('aria-label') || document.activeElement?.textContent?.trim() || ''));
  }
  expect(order.join('|')).toMatch(/Spaces/);
  expect(order.join('|')).toMatch(/Account/);
});

// ───────────── #1618: settings, diagnostics and credential administration ─────────────

const AUDIT_ENTRY = { ts: '2026-11-01T14:52:03Z', event: 'admin_tool_call', tool: 'admin_audit_recent', arguments_keys: ['limit'],
  client: 'owner@example.org', auth_type: 'auth17' };
const REFUSED = { status: 'error', code: 'access_denied', message: 'This function needs deployment operator access' };

// The two operator tools as the server answers them for a signed-in session (the real handlers are proven
// through the ASGI app in tests/test_auth_portal_session.py). `mode.refuse` answers a rights refusal.
async function operatorTools(page, state, mode = {}) {
  await page.route(`${ORIGIN}/api/tool`, async route => {
    const request = route.request().postDataJSON();
    if (!['admin_audit_recent', 'admin_configuration'].includes(request.tool)) return route.fallback();
    state.portal.calls.push(request);
    if (mode.refuse) return route.fulfill({ json: REFUSED });
    if (request.tool === 'admin_audit_recent') return route.fulfill({ json: { status: 'ok', entries: [AUDIT_ENTRY], total: 1, capacity: 500, scope_note: 'Since the last restart.' } });
    return route.fulfill({ json: structuredClone(CONFIGURATION) });
  });
}

for (const viewport of views) for (const theme of ['light', 'dark']) {
  test(`#1618 an operator session opens Audit and Configuration through its own capability ${viewport.width} ${theme}`, async ({ page }) => {
    await page.setViewportSize(viewport);
    fs.mkdirSync(EVIDENCE_1618, { recursive: true });
    const state = await harness(page, theme, { session: operator(), access: access(true) });
    await operatorTools(page, state);
    await page.goto(`${ORIGIN}/`);
    await overlayHidden(page);
    await (await navLink(page, 'Audit')).click();
    await expect(page.locator('#auditPage')).toContainText('owner@example.org');
    await expect(page.locator('#auditPage')).not.toContainText('Requires');
    expect(toolCalls(state, 'admin_audit_recent').map(call => call.arguments)).toEqual([{ limit: 500 }]);
    await settle(page);
    await noHorizontalScroll(page);
    await page.screenshot({ path: path.join(EVIDENCE_1618, `audit-${viewport.width}-${theme}.png`), fullPage: true, animations: 'disabled' });
    await (await navLink(page, 'Configuration')).click();
    await expect(page.locator('#configurationPage')).toContainText('Instance services');
    expect(toolCalls(state, 'admin_configuration').map(call => call.arguments)).toEqual([{}]);
    await settle(page);
    await noHorizontalScroll(page);
    await page.screenshot({ path: path.join(EVIDENCE_1618, `configuration-${viewport.width}-${theme}.png`), fullPage: true, animations: 'disabled' });
    // Neither a token nor a login was asked for, and nothing outside the contract was requested.
    expect(await page.locator('#loginToken').isVisible()).toBe(false);
    expect(state.requests.filter(request => request.includes('/api/login') || request.includes('operator-login'))).toEqual([]);
    expect(state.portal.unexpected).toEqual([]);
  });
}

test('#1618 a user-only session lists neither operator screen, and a forced deep link goes Home without a request', async ({ page }) => {
  const state = await harness(page, 'light', { session: session(), access: access(false) });
  await operatorTools(page, state);
  await page.goto(`${ORIGIN}/`);
  await overlayHidden(page);
  await expect(page.locator('#dashPage')).toBeVisible();
  await expect(page.getByRole('link', { name: 'Audit', exact: true })).toHaveCount(0);
  await expect(page.getByRole('link', { name: 'Configuration', exact: true })).toHaveCount(0);
  await page.evaluate(() => { location.hash = '#/audit'; });
  await expect(page).toHaveURL(/#\/dashboard$/);
  await page.evaluate(() => { location.hash = '#/operator/configuration'; });
  await expect(page).toHaveURL(/#\/dashboard$/);
  expect(toolCalls(state, 'admin_audit_recent')).toHaveLength(0);
  expect(toolCalls(state, 'admin_configuration')).toHaveLength(0);
});

test('#1618 a rights refusal is explained where it happens, with no token or sign-in prompt', async ({ page }) => {
  // The shell still shows operator navigation (a grant removed since the last read); the server decides.
  const state = await harness(page, 'light', { session: operator(), access: access(true) });
  await operatorTools(page, state, { refuse: true });
  await page.goto(`${ORIGIN}/`);
  await overlayHidden(page);
  await (await navLink(page, 'Audit')).click();
  await expect(page.locator('#auditPage')).toContainText('This function needs deployment operator access');
  await (await navLink(page, 'Configuration')).click();
  await expect(page.locator('#configurationPage')).toContainText('Configuration unavailable');
  await expect(page.locator('#configurationPage')).toContainText('This function needs deployment operator access');
  await overlayHidden(page);
  expect(state.login).toHaveLength(0);
  await expect(page.getByLabel('Access token')).toBeHidden();
});

test('#1618 #/access no longer exists for a session (#1740), and no token administration is requested', async ({ page }) => {
  const state = await harness(page, 'light', { session: operator(), access: access(true) });
  await page.goto(`${ORIGIN}/#/access`);
  // #1740: the legacy token route is removed, not redirected to a token screen; the sign-in card stays closed.
  await expect(page).toHaveURL(/#\/dashboard$/);
  await expect(page.locator('#accessPageView')).toHaveCount(0);
  await overlayHidden(page);
  expect(state.portal.calls.filter(call => /_token/.test(call.tool))).toEqual([]);
  expect(state.requests.filter(request => request.includes('/api/login'))).toEqual([]);
});

for (const viewport of views) for (const theme of ['light', 'dark']) {
  test(`#1618 Space Settings points an operator to Memory Operations instead of token metadata ${viewport.width} ${theme}`, async ({ page }) => {
    await page.setViewportSize(viewport);
    fs.mkdirSync(EVIDENCE_1618, { recursive: true });
    const state = await harness(page, theme, { session: operator(), access: access(true) });
    await serveMemoryOperations(page, {});
    await page.goto(`${ORIGIN}/#/spaces/demo/settings`);
    await overlayHidden(page);
    await expect(page.getByText('Access is managed in Memory Operations, under your current rights.')).toBeVisible();
    await expect(page.getByText('Token metadata requires an admin session.')).toHaveCount(0);
    await settle(page);
    await noHorizontalScroll(page);
    await page.screenshot({ path: path.join(EVIDENCE_1618, `settings-access-${viewport.width}-${theme}.png`), fullPage: true, animations: 'disabled' });
    await page.getByRole('button', { name: 'Open Memory Operations', exact: true }).click();
    await expect(page).toHaveURL(/#\/operator\/memory$/);
    await expect(page.getByRole('heading', { level: 1, name: 'Memory Operations', exact: true })).toBeVisible();
    await expect(page.getByRole('table', { name: 'Spaces by project', exact: true })).toBeVisible();
    await overlayHidden(page);
    expect(state.portal.calls.filter(call => /_token/.test(call.tool))).toEqual([]);
  });
}

test('#1618 the space automatic-consolidation policy says why it does not apply on a native space', async ({ page }) => {
  const state = await harness(page, 'light', { session: operator(), access: access(true) });
  await operatorTools(page, state);
  await page.route(`${ORIGIN}/api/tool`, route => {
    const request = route.request().postDataJSON();
    if (request.tool !== 'space_info') return route.fallback();
    return route.fulfill({ json: { status: 'ok', space_id: 'demo', automatic_consolidation:
      { state: 'not_applicable', reason: 'native_maintenance_unqualified', threshold: null, source: null, pending_job: null } } });
  });
  await page.goto(`${ORIGIN}/#/operator/configuration`);
  await expect(page.locator('#configurationPage')).toContainText('Instance services');
  await page.getByRole('combobox', { name: 'Scope', exact: true }).click();
  await page.getByRole('option', { name: /Space · demo/ }).click();
  await expect(page.getByText('Native automatic maintenance is unavailable on this deployment. Legacy-v3 credentials have no automatic executor.', { exact: false })).toBeVisible();
  await expect(page.getByText('native_maintenance_unqualified')).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'Save overrides', exact: true })).toBeDisabled();
});
