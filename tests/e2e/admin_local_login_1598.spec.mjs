// #1598 changed-UI evidence: local password + TOTP and Google sign-in on ONE page, both ending in the same
// Portal. Real built bundle on the shared Portal fixture; the browser API is a faithful fake of the closed
// #1597 interface (docs/AUTH17_LOCAL_CREDENTIALS.md). Live timing and real credentials are out of scope.
import { playwrightTimeout } from './timeout-budget.mjs';
import fs from 'node:fs';
import path from 'node:path';
import { test, expect } from '@playwright/test';
import { ORIGIN, ROOT, routePortal } from './fixtures/portal-634.mjs';
import { closeUser, drawerActions, openUser, usersTable } from './fixtures/user-drawer.mjs';
import { smallTouchTargets } from './fixtures/portal-entry.mjs';

// #2191: the tenant switcher is the sidebar's tenant menu, under the person's name; a menu item switches at once.
const tenantMenu = page => page.locator('#identityBlock').getByRole('group', { name: 'Tenant', exact: true });
async function switchTo(page, name) {
  await tenantMenu(page).getByRole('button', { name: /switch tenant$/ }).click();
  await page.getByRole('menuitem', { name, exact: true }).click();
}

const ENTRY = fs.readFileSync(path.join(ROOT, 'src/live_mem/static/admin-react.html'), 'utf8');
const EVIDENCE = path.join(ROOT, '.artifacts/local-login-1598');
const id = n => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`;
const future = minutes => new Date(Date.now() + minutes * 60000).toISOString();
const GOOGLE = { connection_id: id(6), issuer: 'https://accounts.google.com' };
const SEED = 'JBSWY3DPEHPK3PXP';
const URI = `otpauth://totp/Hivemind:ada%40example.org?secret=${SEED}&issuer=Hivemind`;
const CODES = Array.from({ length: 8 }, (_, index) => `recoverycode${String(index).padStart(2, '0')}abcdefgh`);
const RECOVERY = 'savedrecoverycodeabcdefg';
const PASSWORD = 'correct horse battery staple';
// Tall viewports: the sign-in card scrolls inside the overlay, so a full-page capture would cut it.
const views = [{ width: 1440, height: 1700 }, { width: 390, height: 2400 }];
const localSession = (extra = {}) => ({ user_id: id(2), email: 'ada@example.org', email_authority: 'local', email_verifier: null,
  expires_at_utc: future(480), operator_scope: 'none', operator_available: false, connection_id: null, permissions: ['read'], ...extra });
const user = (n, email, signIn, extra = {}) => ({ user_id: id(n), display_email: email, status: 'active', source: 'jit', effective_rights: [],
  directory_managed: false, sign_in: signIn, ...extra });
const access = (isOperator = false, users = []) => ({ user_id: id(2), operator: isOperator, expires_at_utc: future(60),
  scopes: { actions: ['read'], capability_flags: [], operator_scope: isOperator ? 'deployment_operator' : 'none' },
  users, service_accounts: [], agents: [], credentials: [], groups: [], memberships: [], projects: [], space_projects: [],
  grants: [], spaces: [{ space_id: 'demo', actions: ['read'] }], personal_spaces: [], providers: [], delegated_reductions_available: false });

// `local` is the fake server's pending step: 'totp' after start, 'enroll' after enroll or a recovery code.
async function harness(page, initial = {}) {
  const state = { providers: [GOOGLE], session: null, access: access(false), local: null, requests: [], posts: [], accounts: [], members: [], ...initial };
  const portal = await routePortal(page, { permissions: ['read'] });
  page.on('request', request => state.requests.push(`${request.method()} ${new URL(request.url()).pathname}`));
  await page.route(`${ORIGIN}/`, route => route.fulfill({ contentType: 'text/html', body: ENTRY }));
  // The legacy token probe ends the shell's startup (showLogin). `spacesGate` holds its answer (#3076).
  await page.route(`${ORIGIN}/api/spaces`, async route => {
    if (state.spacesGate) await state.spacesGate;
    return route.fulfill({ status: 401, json: {} });
  });
  await page.addInitScript(theme => localStorage.setItem('hivemind.portal.theme', theme), state.theme || 'light');
  const refused = (route, status = 403, error = 'local_auth_refused') => route.fulfill({ status, json: { error } });
  await page.route(`${ORIGIN}/api/auth17/browser/**`, async route => {
    const endpoint = new URL(route.request().url()).pathname.split('/browser/')[1];
    const body = route.request().method() === 'POST' ? route.request().postDataJSON() : null;
    if (endpoint === 'providers') {
      if (state.providersGate) await state.providersGate;
      if (state.providersAbort) return route.abort();
      if (state.providersStatus) return route.fulfill({ status: state.providersStatus, json: { error: 'auth_runtime_state' } });
      return route.fulfill({ json: { providers: state.providers } });
    }
    if (endpoint === 'session') return state.session ? route.fulfill({ json: state.session }) : route.fulfill({ status: 403, json: { error: 'browser_auth_refused' } });
    if (endpoint === 'access') return route.fulfill({ json: state.access });
    if (endpoint === 'logout') { state.session = null; return route.fulfill({ json: { status: 'ok' } }); }
    state.posts.push({ endpoint, body });
    if (endpoint === 'local/start') {
      if (body.password !== PASSWORD) return refused(route);
      state.local = 'totp'; state.operation = body.operation || 'signin'; return route.fulfill({ json: { stage: 'totp' } });
    }
    if (endpoint === 'local/enroll') {
      if (body.access === 'used.access') return refused(route);
      state.local = 'enroll'; return route.fulfill({ json: { stage: 'enroll', seed: SEED, uri: URI } });
    }
    if (endpoint === 'local/finish') {
      // A confirmed step issues a new session. This fake keeps the session's tenant (#1740: a step that leaves
      // the session in another tenant is covered by the R8/R9 cases).
      const issued = () => localSession(state.session && Object.hasOwn(state.session, 'tenant_id')
        ? { tenant_id: state.session.tenant_id, tenant_name: state.session.tenant_name } : {});
      if (state.local === 'totp' && body.code === RECOVERY) { state.local = 'enroll'; return route.fulfill({ json: { stage: 'enroll', seed: SEED, uri: URI } }); }
      if (state.local === 'totp' && body.code === '123456') {
        if (state.operation === 'replace') { state.local = 'enroll'; return route.fulfill({ json: { stage: 'enroll', seed: SEED, uri: URI } }); }
        state.session = state.operation === 'signin' && state.signInSession ? state.signInSession : issued();
        return route.fulfill({ json: state.operation === 'codes' ? { status: 'ok', recovery_codes: CODES } : { status: 'ok' } });
      }
      if (state.local === 'enroll' && body.code === '654321') { state.session = issued(); return route.fulfill({ json: { status: 'ok', recovery_codes: CODES } }); }
      return refused(route);
    }
    if (endpoint === 'local/accounts') {
      state.accounts.push(body);
      if (body.mode === 'create' && body.account.email === 'taken@example.org') return refused(route, 409, 'local_identifier_conflict');
      // #3326: each created user has its own ID and is listed, pending, in the next read of the access view, like the server's.
      if (body.mode === 'create') {
        const created = user(70 + state.access.users.length, body.account.email, { local: 'setup', external: 0 }, { status: 'pending', source: 'local' });
        state.access.users.push(created);
        return route.fulfill({ json: { user_id: created.user_id, access: 'setup.accessvalue' } });
      }
      return route.fulfill({ json: body.mode === 'disable' ? { user_id: id(7) } : { user_id: id(7), access: 'setup.accessvalue' } });
    }
    // #3326: the group drawer's Add member route. `memberOutcomes[group_id]`: 'refused' (403 control_authority, nothing
    // written), 'lost' (no answer reaches the browser, nothing written), 'committed-lost' (written, then the answer is
    // lost) or 'duplicate' (another operator added the user first: the same 403, though the user is a member);
    // otherwise the membership is committed and listed.
    if (endpoint === 'access/actions' && body.route === 'members') {
      state.members.push(body);
      const outcome = state.memberOutcomes?.[body.request.group_id];
      if (outcome === 'refused') return route.fulfill({ status: 403, json: { error: 'control_authority' } });
      if (outcome === 'lost') return route.abort('failed');
      const membership = { membership_id: `m-${body.request.group_id}-${body.request.member_id}`, group_id: body.request.group_id,
        member_kind: 'user', member_id: body.request.member_id, status: 'active' };
      state.access.memberships.push(membership);
      if (outcome === 'committed-lost') return route.abort('failed');
      if (outcome === 'duplicate') return route.fulfill({ status: 403, json: { error: 'control_authority' } });
      return route.fulfill({ json: { status: 'committed', parent_request_id: body.parent_request_id, membership } });
    }
    return route.fulfill({ status: 403, json: { error: 'browser_auth_refused' } });
  });
  state.portal = portal;
  return state;
}

// Below 1024px the navigation is a drawer: open it like a person would before using its entries.
// #1682: Account (the person's own security) and Users & Groups (the operator's Users) are routed screens.
async function openIdentity(page, screen = 'identity') {
  const menu = page.getByRole('button', { name: 'Menu', exact: true }).first();
  if (await page.evaluate(() => innerWidth < 1024) && await menu.getAttribute('aria-expanded') !== 'true') await menu.click();
  await page.getByRole('link', { name: screen === 'identity' ? 'Users & Groups' : 'Account', exact: true }).click();
  if (screen === 'account') await page.getByRole('tab', { name: 'Security', exact: true }).click();
}
const overlayHidden = page => expect(page.locator('#loginOverlay')).toHaveClass(/hidden/);
// #1939 R1-F1: every row change is acknowledged first. A bind revokes any unused setup access of that user,
// and the list may be stale, so nothing is sent before the acknowledgement.
async function acknowledge(page, title) {
  const dialog = page.getByRole('dialog', { name: title });
  await dialog.getByRole('checkbox', { name: 'I understand this takes effect immediately' }).check();
  await dialog.getByRole('button', { name: 'Confirm change', exact: true }).click();
  await expect(dialog).toHaveCount(0);
}
// The one-time setup access dialog closes only once the operator says it was handed over.
async function handOver(page) {
  const dialog = page.getByRole('dialog', { name: 'Hand over this setup access' });
  await dialog.getByRole('checkbox', { name: 'I have handed it over' }).check();
  await dialog.getByRole('button', { name: 'Done', exact: true }).click();
  await expect(dialog).toHaveCount(0);
}
const signInForm = page => page.getByRole('form', { name: 'Sign in with email' });
async function passwordStep(page, password = PASSWORD) {
  await signInForm(page).getByLabel('Email').fill('ada@example.org');
  await signInForm(page).getByLabel('Password').fill(password);
  await page.getByRole('button', { name: 'Sign in with email', exact: true }).click();
}
const reachesPortal = async page => {
  await overlayHidden(page);
  await expect(page.locator('#dashPage')).toBeVisible();
  await expect(page.locator('#identityBlock')).toContainText('ada@example.org');
  expect(await page.locator('#loginToken').isVisible()).toBe(false);
};

test('local and Google sign-in share one page; a delayed provider list never blocks local login', async ({ page }) => {
  let release;
  const state = await harness(page, { providersGate: new Promise(resolve => { release = resolve; }) });
  let documentLoads = 0;
  page.on('request', request => {
    if (request.isNavigationRequest() && request.frame() === page.mainFrame()) documentLoads += 1;
  });
  await page.goto(`${ORIGIN}/`);
  // Providers are still pending: local sign-in is already complete and usable.
  await expect(page.getByRole('status').filter({ hasText: 'Checking sign-in options' })).toBeVisible();
  await passwordStep(page);
  const code = page.getByRole('form', { name: 'Enter your code' });
  await expect(code.getByText('Signing in as ada@example.org')).toBeVisible();
  expect(state.session).toBeNull(); // password alone issues no session
  await code.getByLabel('Authenticator code').fill(' 123 456 ');
  await code.getByRole('button', { name: 'Continue', exact: true }).click();
  await reachesPortal(page);
  // One login, two factors: no operator activation step, no token probe, no provider call.
  expect(state.posts.map(post => post.endpoint)).toEqual(['local/start', 'local/finish']);
  expect(state.posts[1].body).toEqual({ code: '123456' });
  // The anonymous token probe ran before sign-in; after the code, the session boots the Portal without it.
  expect(state.requests.slice(state.requests.indexOf('POST /api/auth17/browser/local/finish'))).not.toContain('GET /api/spaces');
  expect(documentLoads).toBe(1);
  release();
});

for (const failure of ['a failed session read', 'an interrupted Portal boot']) {
  test(`#2805 an ended Account session reopens after TOTP and ${failure}`, async ({ page }) => {
    const state = await harness(page, {
      session: localSession({ session_id: id(30), operator_sign_in_required: true }),
      signInSession: localSession({ session_id: id(31), operator_scope: 'deployment_operator', operator_available: true }),
    });
    const expires_at_utc = state.session.expires_at_utc;
    await page.route(`${ORIGIN}/api/auth17/browser/activity`, route => route.fulfill({ json: { expires_at_utc } }));
    let unavailable = false;
    await page.route(`${ORIGIN}/api/auth17/browser/session`, route => unavailable
      ? route.fulfill({ status: 503, json: { error: 'auth_runtime_state' } }) : route.fallback());
    await page.goto(`${ORIGIN}/#/dashboard`);
    await reachesPortal(page);
    await expect(page.getByText('Operator access is ready', { exact: true })).toBeVisible();
    await expect(page.getByRole('link', { name: 'Users & Groups', exact: true })).toHaveCount(0);
    await page.evaluate(() => { window.__samePortalDocument = true; });

    state.session = null;
    await page.getByRole('link', { name: 'Account', exact: true }).click();
    await expect(page.locator('#loginOverlay').getByText('Your session has ended. Sign in again.', { exact: true }).locator('visible=true')).toBeVisible();
    await expect(page.locator('#identityPage')).toHaveCount(0);
    await passwordStep(page);
    const code = page.getByRole('form', { name: 'Enter your code' });
    await code.getByLabel('Authenticator code').fill('123456');
    if (failure === 'a failed session read') unavailable = true;
    else await page.evaluate(() => {
      const focus = HTMLElement.prototype.focus;
      HTMLElement.prototype.focus = function (...args) {
        if (this.id === 'content') {
          HTMLElement.prototype.focus = focus;
          throw new Error('Test interruption while the Portal opens');
        }
        return focus.apply(this, args);
      };
    });
    await code.getByRole('button', { name: 'Continue', exact: true }).click();
    const failedRead = page.getByRole('region', { name: 'Sign in', exact: true });
    await expect(failedRead.getByText('Sign-in could not be verified', { exact: true })).toBeVisible();
    const retry = failedRead.getByRole('button', { name: 'Retry', exact: true });
    await expect(retry).toBeFocused();

    unavailable = false;
    await retry.press('Enter');
    await overlayHidden(page);
    await expect(page.locator('#identityPage')).toContainText('ada@example.org');
    await expect(page.getByRole('link', { name: 'Users & Groups', exact: true })).toBeVisible();
    await expect(page.getByText('Operator access is ready', { exact: true })).toHaveCount(0);
    await expect(page).toHaveURL(/#\/account$/);
    await expect(page.locator('#content')).toBeFocused();
    expect(await page.evaluate(() => window.__samePortalDocument)).toBe(true);
    expect(state.posts.map(post => post.endpoint)).toEqual(['local/start', 'local/finish']);
  });
}

test('OAuth local sign-in returns to the same consent request only after TOTP', async ({ page }) => {
  const state = await harness(page, { session: localSession() });
  const target = '/oauth/authorize?client_id=connector&state=a%2BB%26c';
  const entry = `${ORIGIN}/#/oauth-local-login/`;
  const consent = `${ORIGIN}${target}`;
  await page.route(consent, route => route.fulfill({ body: 'OAuth consent' }));

  // An invalid continuation must not offer sign-in or get passed to browser navigation.
  await page.goto(entry + encodeURIComponent('/other?client_id=connector'));
  await expect(page.getByRole('heading', { name: 'Sign in to connect' })).toBeVisible();
  await expect(signInForm(page)).toHaveCount(0);
  expect(state.posts).toEqual([]);

  await page.goto(entry + encodeURIComponent(target));
  await page.reload();
  await expect(page.getByRole('heading', { name: 'Sign in to connect' })).toBeVisible();
  const email = signInForm(page).getByLabel('Email');
  const field = await email.boundingBox();
  await page.mouse.click(field.x + field.width / 2, field.y - 1);
  await expect(email).toBeFocused();
  await passwordStep(page);
  const code = page.getByRole('form', { name: 'Enter your code' });
  const factor = code.getByLabel('Authenticator code');
  await expect(factor).toBeFocused();
  await factor.fill('654321');
  await code.getByRole('button', { name: 'Continue', exact: true }).click();
  await expect(code.getByText('That code was not accepted.', { exact: false })).toBeVisible();
  await expect(factor).toBeFocused();
  await expect(page).toHaveURL(entry + encodeURIComponent(target));
  await factor.fill('123456');
  await code.getByRole('button', { name: 'Continue', exact: true }).click();
  await expect(page).toHaveURL(consent);
  expect(state.posts.map(post => post.endpoint)).toEqual(['local/start', 'local/finish', 'local/finish']);
  expect(state.requests).not.toContain('GET /api/auth17/browser/session');
  expect(state.requests.filter(request => request === 'GET /oauth/authorize')).toHaveLength(1);
});

test('both methods are visible together once providers answer', async ({ page }) => {
  fs.mkdirSync(EVIDENCE, { recursive: true });
  await harness(page);
  for (const view of views) {
    await page.setViewportSize(view);
    await page.goto(`${ORIGIN}/`);
    await expect(signInForm(page)).toBeVisible();
    await expect(page.getByRole('button', { name: 'Continue with Google', exact: true })).toBeVisible();
    // The operator provider setup is not pushed on people who only want to sign in.
    await expect(page.getByRole('button', { name: 'Install Google sign-in' })).toBeHidden();
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
    await page.screenshot({ path: path.join(EVIDENCE, `login-${view.width}.png`), fullPage: true, animations: 'disabled' });
  }
});

test('an unreachable provider list leaves local sign-in working and offers a retry', async ({ page }) => {
  const state = await harness(page, { providersAbort: true });
  await page.goto(`${ORIGIN}/`);
  await expect(page.getByText('Single sign-on status unavailable')).toBeVisible();
  await expect(page.getByRole('button', { name: 'Retry', exact: true })).toBeVisible();
  await passwordStep(page);
  await page.getByRole('form', { name: 'Enter your code' }).getByLabel('Authenticator code').fill('123456');
  await page.getByRole('button', { name: 'Continue', exact: true }).click();
  await reachesPortal(page);
  expect(state.session.email_authority).toBe('local');
});

test('first use: password, QR or setup key, one confirmation, recovery codes shown once', async ({ page }) => {
  const state = await harness(page);
  await page.goto(`${ORIGIN}/`);
  await page.getByRole('button', { name: 'First time here? Set up your account', exact: true }).click();
  const setup = page.getByRole('form', { name: 'Set up your account' });
  await setup.getByLabel('Setup access').fill('setup.access');
  await setup.getByLabel('New password', { exact: true }).fill(PASSWORD);
  await setup.getByLabel('Repeat the password').fill('another password entirely');
  await setup.getByRole('button', { name: 'Continue', exact: true }).click();
  await expect(setup.getByText('The two passwords differ')).toBeVisible();
  expect(state.posts).toEqual([]); // nothing sent for a mismatch
  await setup.getByLabel('Repeat the password').fill(PASSWORD);
  await setup.getByRole('button', { name: 'Continue', exact: true }).click();
  const confirm = page.getByRole('form', { name: 'Set up your authenticator' });
  await expect(confirm.getByRole('img', { name: /QR code/ })).toBeVisible();
  await confirm.getByText('Can’t scan? Enter the setup key instead').click();
  await expect(confirm.getByLabel('Setup key')).toHaveText('JBSW Y3DP EHPK 3PXP');
  await confirm.getByLabel('Code from your authenticator').fill('000000');
  await confirm.getByRole('button', { name: 'Confirm authenticator', exact: true }).click();
  await expect(confirm.getByText('That code was not accepted')).toBeVisible();
  await confirm.getByLabel('Code from your authenticator').fill('654321');
  await confirm.getByRole('button', { name: 'Confirm authenticator', exact: true }).click();
  const codes = page.getByRole('region', { name: 'Recovery codes' });
  await expect(codes.getByRole('listitem')).toHaveCount(8);
  await expect(page.getByRole('button', { name: 'Open the Portal', exact: true })).toBeDisabled();
  await page.getByRole('checkbox', { name: 'I have saved these recovery codes' }).check();
  await page.getByRole('button', { name: 'Open the Portal', exact: true }).click();
  await reachesPortal(page);
  // Nothing saved stays on the page once the Portal opens.
  const text = await page.locator('body').innerText();
  expect([SEED, ...CODES, PASSWORD].filter(secret => text.includes(secret))).toEqual([]);
  expect(await page.evaluate(() => JSON.stringify([localStorage, sessionStorage]))).not.toContain(SEED);
});

test('a recovery code starts a new authenticator and never signs in by itself', async ({ page }) => {
  const state = await harness(page);
  await page.goto(`${ORIGIN}/`);
  await passwordStep(page);
  const code = page.getByRole('form', { name: 'Enter your code' });
  await code.getByRole('button', { name: 'Use a recovery code instead', exact: true }).click();
  await code.getByLabel('Recovery code').fill(RECOVERY);
  await code.getByRole('button', { name: 'Continue', exact: true }).click();
  const confirm = page.getByRole('form', { name: 'Set up a new authenticator' });
  await expect(confirm.getByText('Your recovery code was accepted')).toBeVisible();
  expect(state.session).toBeNull();
  await confirm.getByLabel('Code from your authenticator').fill('654321');
  await confirm.getByRole('button', { name: 'Confirm authenticator', exact: true }).click();
  await page.getByRole('checkbox', { name: 'I have saved these recovery codes' }).check();
  await page.getByRole('button', { name: 'Open the Portal', exact: true }).click();
  await reachesPortal(page);
});

test('refusals are actionable, uniform, and "use a different account" restarts', async ({ page }) => {
  const state = await harness(page);
  await page.goto(`${ORIGIN}/`);
  await passwordStep(page, 'not the password');
  await expect(page.getByText('Sign-in refused. Check your email and password.')).toBeVisible();
  await passwordStep(page);
  const code = page.getByRole('form', { name: 'Enter your code' });
  await code.getByLabel('Authenticator code').fill('999999');
  await code.getByRole('button', { name: 'Continue', exact: true }).click();
  await expect(code.getByText('That code was not accepted')).toBeVisible();
  expect(state.session).toBeNull();
  await code.getByRole('button', { name: 'Use a different account', exact: true }).click();
  await expect(signInForm(page)).toBeVisible();
  await expect(signInForm(page).getByLabel('Password')).toHaveValue('');
});

test('operators see sign-in methods in the one Users list and hand over a one-time setup access', async ({ page }) => {
  fs.mkdirSync(EVIDENCE, { recursive: true });
  const users = [user(2, 'ada@example.org', { local: 'active', external: 1 }), user(3, 'bo@example.org', { local: 'setup', external: 0 }),
    user(4, 'cy@example.org', { local: null, external: 1 }), user(5, 'di@example.org', { local: 'disabled', external: 0 })];
  const state = await harness(page, { session: localSession({ operator_scope: 'deployment_operator', operator_available: true }), access: access(true, users) });
  await page.setViewportSize({ width: 1440, height: 1700 });
  await page.goto(`${ORIGIN}/`);
  await overlayHidden(page);
  await openIdentity(page);
  await page.getByRole('tab', { name: 'Users', exact: true }).click();
  const table = usersTable(page);
  await expect(table.getByText('Local password + TOTP')).toBeVisible();
  await expect(table.getByText('Local setup pending')).toBeVisible();
  await expect(table.getByText('Local disabled')).toBeVisible();
  await expect(table.getByText('OIDC', { exact: true })).toHaveCount(2);
  // The Users list has no Actions column any more (#2228): a user is managed in the drawer of its row.
  await expect(table.getByRole('columnheader', { name: 'Actions' })).toHaveCount(0);
  await expect(table.getByRole('button')).toHaveCount(0);
  await page.screenshot({ path: path.join(EVIDENCE, 'users-1440.png'), fullPage: true, animations: 'disabled' });
  // An operator cannot reset or disable their own local access from their drawer (no self-lockout).
  const own = await openUser(page, 'ada@example.org');
  expect(await drawerActions(own)).toEqual(['End all sessions…']);
  await expect(own.getByRole('button', { name: /local/i })).toHaveCount(0);
  await page.keyboard.press('Escape');
  await expect(own).toHaveCount(0);
  // Explicit bind on an OIDC-only user: a one-time setup access, shown once, with the trust boundary stated.
  let drawer = await openUser(page, 'cy@example.org');
  await drawer.getByRole('button', { name: 'Add local sign-in', exact: true }).click();
  expect(state.accounts).toEqual([]);
  await acknowledge(page, 'Add local sign-in');
  expect(state.accounts.at(-1)).toEqual({ mode: 'bind', account: { email: 'cy@example.org', user_id: id(4) } });
  const dialog = page.getByRole('dialog', { name: 'Hand over this setup access' });
  await expect(dialog.getByText('Whoever holds this setup access')).toBeVisible();
  await expect(dialog.getByRole('button', { name: 'Done', exact: true })).toBeDisabled();
  await dialog.getByRole('checkbox', { name: 'I have handed it over' }).check();
  await dialog.getByRole('button', { name: 'Done', exact: true }).click();
  await expect(dialog).toHaveCount(0);
  await closeUser(page, drawer);
  // An identifier conflict is actionable and creates or links nothing.
  await page.getByRole('button', { name: 'Create local user', exact: true }).click();
  const creation = page.getByRole('dialog', { name: 'Create local user' });
  // #3326: with no group to offer, the dialog is the one without groups, word for word.
  await expect(creation.getByText('Creates the user and a one-use setup access for them. It grants no rights: grant access and, if needed, the operator capability separately.', { exact: true })).toBeVisible();
  await expect(creation.getByRole('group', { name: 'Groups' })).toHaveCount(0);
  await expect(creation.getByRole('checkbox')).toHaveCount(0);
  await creation.getByLabel('Email').fill('taken@example.org');
  await creation.getByRole('button', { name: 'Create local user', exact: true }).click();
  // The refusal stays in the still-open form and creates or links nothing.
  await expect(creation.getByRole('alert').filter({ hasText: 'Accounts are never merged by email' })).toBeVisible();
  await expect(creation.getByLabel('Email')).toHaveValue('taken@example.org');
  await creation.getByRole('button', { name: 'Cancel', exact: true }).click();
  // Reset is confirmed first (#1939: a setup still in progress is replaced, never reset; see below).
  drawer = await openUser(page, 'di@example.org');
  await drawer.getByRole('button', { name: 'Re-enable with new setup…', exact: true }).click();
  expect(state.accounts.filter(body => body.mode === 'reset')).toEqual([]);
  const confirm = page.getByRole('dialog', { name: 'Reset local access' });
  await confirm.getByRole('checkbox').check();
  await confirm.getByRole('button', { name: 'Confirm change', exact: true }).click();
  expect(state.accounts.at(-1)).toEqual({ mode: 'reset', account: { user_id: id(5) } });
  await handOver(page);
  await closeUser(page, drawer);
  // A setup still valid is replaced through bind (refused once a credential exists), after a confirmation.
  const before = state.accounts.length;
  drawer = await openUser(page, 'bo@example.org');
  await drawer.getByRole('button', { name: 'Replace setup access…', exact: true }).click();
  expect(state.accounts.length).toBe(before);
  const replace = page.getByRole('dialog', { name: 'Replace setup access' });
  await replace.getByRole('checkbox').check();
  await replace.getByRole('button', { name: 'Confirm change', exact: true }).click();
  expect(state.accounts.at(-1)).toEqual({ mode: 'bind', account: { email: 'bo@example.org', user_id: id(3) } });
});

// #3326: Create local user offers the active groups this operator may add members to, and only those. Each chosen group
// is joined after the creation through the group drawer's own Add member request (route `members`), so the server checks
// and audits it the same way; the hand-over of the one-time setup access is unchanged whatever the groups' outcome, and a
// group not added is named, never reported as a complete success.
test('#3326 a local user is created in the groups chosen; a group not added is named; the setup access is handed over', async ({ page }) => {
  const group = (n, name, extra = {}) => ({ group_id: id(n), display_name: name, status: 'active', source: 'local', can_manage_members: true, effective_rights: [], ...extra });
  const groups = [group(20, 'Support'), group(21, 'Engineering'), group(22, 'Finance', { can_manage_members: false }),
    group(23, 'Archive', { status: 'deleted' }), group(24, 'Design')];
  const state = await harness(page, { session: localSession({ operator_scope: 'deployment_operator', operator_available: true }),
    access: { ...access(true, [user(2, 'ada@example.org', { local: 'active', external: 0 })]), groups } });
  await page.setViewportSize({ width: 1440, height: 1700 });
  await page.goto(`${ORIGIN}/`);
  await overlayHidden(page);
  await openIdentity(page);
  await page.getByRole('tab', { name: 'Users', exact: true }).click();
  const creation = page.getByRole('dialog', { name: 'Create local user' });
  const handOverDialog = page.getByRole('dialog', { name: 'Hand over this setup access' });
  const choices = creation.getByRole('group', { name: 'Groups' });
  async function create(email, chosen) {
    await page.getByRole('button', { name: 'Create local user', exact: true }).click();
    // Offered: the active groups this person may add a member to, by name; nothing is ticked when the dialog opens.
    await expect(choices.getByRole('checkbox')).toHaveCount(3);
    for (const name of ['Design', 'Engineering', 'Support']) await expect(choices.getByRole('checkbox', { name, exact: true })).not.toBeChecked();
    await expect(choices).toHaveText(/Design.*Engineering.*Support/s);
    await expect(creation.getByText(/Finance|Archive/)).toHaveCount(0);
    // Each choice keeps a 44px pointer region, its label (screen gate 2.2).
    expect(await smallTouchTargets(page, '[role="dialog"] [role="group"] label:has([role="checkbox"])')).toEqual([]);
    await creation.getByLabel('Email').fill(email);
    for (const name of chosen) await choices.getByRole('checkbox', { name, exact: true }).check();
    await creation.getByRole('button', { name: 'Create local user', exact: true }).click();
    await expect(handOverDialog).toBeVisible();
    await expect(creation).toHaveCount(0);
    // The hand-over itself is unchanged: the value, copy, trust boundary, and Done only once handed over.
    await expect(handOverDialog.getByLabel('One-time setup access')).toHaveValue('setup.accessvalue');
    await expect(handOverDialog.getByText('Whoever holds this setup access')).toBeVisible();
    await expect(handOverDialog.getByRole('button', { name: 'Done', exact: true })).toBeDisabled();
  }
  const membership = (group_id, member_id) => ({ route: 'members', request: { group_id, member_kind: 'user', member_id,
    expected_association_revision: null, purpose: 'Chosen when the user was created' } });
  const sent = () => state.members.map(({ parent_request_id, ...rest }) => rest);

  // No group chosen: the creation alone, as without groups; no group outcome is shown.
  await create('none@example.org', []);
  expect(state.accounts).toEqual([{ mode: 'create', account: { email: 'none@example.org' } }]);
  expect(state.members).toEqual([]);
  await expect(handOverDialog.getByText(/Added to its group|Not added to every group/)).toHaveCount(0);
  await handOver(page);

  // Several groups: one Add member request each, in the order shown, then the hand-over names them all as added.
  await create('two@example.org', ['Support', 'Engineering']);
  const two = state.access.users.find(row => row.display_email === 'two@example.org').user_id;
  expect(state.accounts.at(-1)).toEqual({ mode: 'create', account: { email: 'two@example.org' } });
  expect(sent()).toEqual([membership(id(21), two), membership(id(20), two)]);
  expect(new Set(state.members.map(body => body.parent_request_id)).size).toBe(2);
  await expect(handOverDialog.getByText('Added to its groups', { exact: true })).toBeVisible();
  await expect(handOverDialog.getByText('Member of Engineering, Support.', { exact: true })).toBeVisible();
  await expect(handOverDialog.getByRole('status').filter({ hasText: 'Added to its groups' })).toBeVisible();
  await expect(handOverDialog.getByText('Not added to every group')).toHaveCount(0);
  await handOver(page);
  // The memberships are the user's after the refresh: the user drawer shows them.
  const drawer = await openUser(page, 'two@example.org');
  await expect(drawer.locator('[data-slot="badge"]').filter({ hasText: /^(Engineering|Support)$/ })).toHaveCount(2);
  await closeUser(page, drawer);

  // A refused group and one whose outcome never came back are named as not added; the one added is named; the setup
  // access is still handed over.
  state.members.length = 0;
  state.memberOutcomes = { [id(21)]: 'refused', [id(20)]: 'lost' };
  await create('three@example.org', ['Support', 'Design', 'Engineering']);
  const three = state.access.users.find(row => row.display_email === 'three@example.org').user_id;
  expect(sent()).toEqual([membership(id(24), three), membership(id(21), three), membership(id(20), three)]);
  await expect(handOverDialog.getByText('Not added to every group', { exact: true })).toBeVisible();
  await expect(handOverDialog.getByRole('alert').filter({ hasText: 'Not added to every group' })).toBeVisible();
  for (const line of ['Not added to Engineering: the change was refused.',
    'Not confirmed for Support: open the group and check its members before adding them again.',
    'Member of Design. Add the missing memberships from each group’s drawer.']) await expect(handOverDialog.getByText(line, { exact: true })).toBeVisible();
  await expect(handOverDialog.getByText('Added to its group', { exact: true })).toHaveCount(0);
  await expect(handOverDialog.getByLabel('One-time setup access')).toHaveValue('setup.accessvalue');
  await handOver(page);

  // R1-F2: the only addition may have been written although its answer was lost: the dialog never says "no group".
  state.members.length = 0;
  state.memberOutcomes = { [id(20)]: 'committed-lost' };
  await create('four@example.org', ['Support']);
  const four = state.access.users.find(row => row.display_email === 'four@example.org').user_id;
  expect(sent()).toEqual([membership(id(20), four)]);
  await expect(handOverDialog.getByRole('alert').filter({ hasText: 'Not added to every group' })).toBeVisible();
  for (const line of ['Not confirmed for Support: open the group and check its members before adding them again.',
    'No membership confirmed. Add the missing memberships from each group’s drawer.']) await expect(handOverDialog.getByText(line, { exact: true })).toBeVisible();
  await expect(handOverDialog.getByText(/Member of no group/)).toHaveCount(0);
  await handOver(page);

  // #3473 R1-F1: a refusal does not prove the user is outside the group (another operator may have added them first, and
  // the server refuses a duplicate): with nothing confirmed by this creation, the dialog never says "no group".
  state.members.length = 0;
  state.memberOutcomes = { [id(20)]: 'duplicate' };
  await create('five@example.org', ['Support']);
  const five = state.access.users.find(row => row.display_email === 'five@example.org').user_id;
  expect(sent()).toEqual([membership(id(20), five)]);
  for (const line of ['Not added to Support: the change was refused.',
    'No membership confirmed. Add the missing memberships from each group’s drawer.']) await expect(handOverDialog.getByText(line, { exact: true })).toBeVisible();
  await expect(handOverDialog.getByText(/Member of no group/)).toHaveCount(0);
  await handOver(page);
  expect(state.accounts.map(body => body.account.email)).toEqual(['none@example.org', 'two@example.org', 'three@example.org', 'four@example.org', 'five@example.org']);
});

// #1939: a pending user (imported from 1.6, or created here and never signed in) gets local sign-in from the
// drawer, through the existing bind and its one-time hand-over; a setup still valid is replaced only after a
// confirmation that says so; suspended and deleted users get no local action; every drawer keeps its other actions.
test('#1939 pending users get local sign-in from their drawer; a live setup is replaced only once confirmed', async ({ page }) => {
  const users = [user(2, 'ada@example.org', { local: 'active', external: 1 }),
    user(10, 'eve@outside.example', { local: null, external: 0 }, { status: 'pending', source: 'oidc' }),
    user(11, 'fay@example.org', { local: null, external: 0 }, { status: 'pending', source: 'oidc' }),
    user(12, 'gus@example.org', { local: 'setup', external: 0 }, { status: 'pending', source: 'oidc' }),
    user(13, 'hal@example.org', { local: 'active', external: 1 }, { status: 'suspended', source: 'local' }),
    user(14, 'ivy@example.org', { local: null, external: 0 }, { status: 'deleted' }),
    user(15, 'jo@example.org', { local: 'active', external: 0 }, { source: 'local' }),
    user(16, 'kim@example.org', { local: null, external: 1 })];
  const state = await harness(page, { session: localSession({ operator_scope: 'deployment_operator', operator_available: true }), access: access(true, users) });
  await page.goto(`${ORIGIN}/`);
  await overlayHidden(page);
  await openIdentity(page);
  await page.getByRole('tab', { name: 'Users', exact: true }).click();
  const table = usersTable(page);
  await expect(table.getByRole('row').filter({ hasText: 'gus@example.org' }).getByText('Local setup pending')).toBeVisible();
  // The actions of a drawer, in its order: profile edits, local sign-in, sessions, deployment role, then the footer
  // (Delete user… before Suspend user…). The same availability rules as the former row menu.
  const actions = async email => { const drawer = await openUser(page, email); const names = await drawerActions(drawer); await closeUser(page, drawer); return names; };
  expect(await actions('eve@outside.example')).toEqual(['Add local sign-in', 'End all sessions…', 'Delete user…']);
  expect(await actions('gus@example.org')).toEqual(['Replace setup access…', 'Disable local sign-in…', 'End all sessions…', 'Delete user…']);
  expect(await actions('hal@example.org')).toEqual(['End all sessions…', 'Delete user…']);
  expect(await actions('ivy@example.org')).toEqual([]);
  expect(await actions('jo@example.org')).toEqual(['Reset local access…', 'Disable local sign-in…', 'End all sessions…', 'Delete user…', 'Suspend user…']);
  expect(await actions('kim@example.org')).toEqual(['Add local sign-in', 'End all sessions…', 'Delete user…', 'Suspend user…']);
  // An imported pending user outside the provider's domains: the exact account, one-time access. The row says
  // no setup exists, but another operator may have issued one since it was read (R1-F1): nothing is sent until
  // the operator acknowledges that an unused access would stop working, and cancel sends nothing.
  let drawer = await openUser(page, 'eve@outside.example');
  await drawer.getByRole('button', { name: 'Add local sign-in', exact: true }).click();
  const add = page.getByRole('dialog', { name: 'Add local sign-in' });
  await expect(add.getByText('Any unused one issued earlier stops working.')).toBeVisible();
  await expect(add.getByRole('button', { name: 'Confirm change', exact: true })).toBeDisabled();
  await add.getByRole('button', { name: 'Cancel', exact: true }).click();
  await expect(add).toHaveCount(0);
  expect(state.accounts).toEqual([]);
  // Cancelling leaves the drawer open and sends nothing.
  await expect(drawer).toBeVisible();
  await drawer.getByRole('button', { name: 'Add local sign-in', exact: true }).click();
  expect(state.accounts).toEqual([]);
  await acknowledge(page, 'Add local sign-in');
  expect(state.accounts).toEqual([{ mode: 'bind', account: { email: 'eve@outside.example', user_id: id(10) } }]);
  await handOver(page);
  await closeUser(page, drawer);
  // A pending user whose setup access expired (the server no longer reports a setup): issued again.
  drawer = await openUser(page, 'fay@example.org');
  await drawer.getByRole('button', { name: 'Add local sign-in', exact: true }).click();
  await acknowledge(page, 'Add local sign-in');
  expect(state.accounts.at(-1)).toEqual({ mode: 'bind', account: { email: 'fay@example.org', user_id: id(11) } });
  await handOver(page);
  await closeUser(page, drawer);
  // A setup still valid: nothing is sent until the operator confirms the replacement, and cancel sends nothing.
  drawer = await openUser(page, 'gus@example.org');
  await drawer.getByRole('button', { name: 'Replace setup access…', exact: true }).click();
  const replace = page.getByRole('dialog', { name: 'Replace setup access' });
  await expect(replace.getByText('The current one stops working, even if already handed over.')).toBeVisible();
  await expect(replace.getByRole('button', { name: 'Confirm change', exact: true })).toBeDisabled();
  await replace.getByRole('button', { name: 'Cancel', exact: true }).click();
  await expect(replace).toHaveCount(0);
  expect(state.accounts).toHaveLength(2);
  await drawer.getByRole('button', { name: 'Replace setup access…', exact: true }).click();
  await replace.getByRole('checkbox', { name: 'I understand this takes effect immediately' }).check();
  await replace.getByRole('button', { name: 'Confirm change', exact: true }).click();
  expect(state.accounts.at(-1)).toEqual({ mode: 'bind', account: { email: 'gus@example.org', user_id: id(12) } });
  await handOver(page);
  expect(state.accounts).toHaveLength(3);
});

test('a signed-in local person finds Account security; no provider copy claims all users are external', async ({ page }) => {
  await harness(page, { session: localSession(), access: access(false, [user(2, 'ada@example.org', { local: 'active', external: 0 })]) });
  await page.goto(`${ORIGIN}/`);
  await overlayHidden(page);
  await openIdentity(page, 'account');
  await expect(page.getByText('Signed in with your password and authenticator.')).toBeVisible();
  // #1741: the local factors are an always-open DS section of Security, not a fold.
  await expect(page.getByRole('heading', { name: 'Password and authenticator', exact: true })).toBeVisible();
  for (const name of ['Change password', 'Replace authenticator', 'Regenerate recovery codes']) await expect(page.getByRole('button', { name, exact: true })).toBeVisible();
  await expect(page.getByText(/operator must reset your access/)).toBeVisible();
  await expect(page.getByText('Change email', { exact: true })).toHaveCount(0);
  await expect(page.getByText(/admitted by the configured provider|through a configured identity provider\. This does not create/)).toHaveCount(0);
});

test('account security: regenerate codes, replace the authenticator and change the password each re-prove first', async ({ page }) => {
  // #1740 R2: a store session with two tenants, so the tenant switch is offered (the sidebar's tenant menu, #2191).
  const state = await harness(page, { session: localSession({ tenant_id: id(201), tenant_name: 'Lesur research' }), access: access(false, [user(2, 'ada@example.org', { local: 'active', external: 0 })]) });
  let releaseSwitch;
  const switchHeld = new Promise(resolve => { releaseSwitch = resolve; });
  await page.route(`${ORIGIN}/api/auth17/browser/tenant`, async route => {
    if (route.request().method() === 'GET') return route.fulfill({ json: { tenants: [{ tenant_id: id(201), name: 'Lesur research' }, { tenant_id: id(202), name: 'Partner pilot' }] } });
    await switchHeld;
    return route.fulfill({ status: 403, json: { error: 'control_authority' } });
  });
  await page.goto(`${ORIGIN}/`);
  await overlayHidden(page);
  await openIdentity(page, 'account');
  const tenant = tenantMenu(page);
  await expect(tenant.getByRole('button', { name: 'Tenant Lesur research, switch tenant', exact: true })).toBeEnabled();
  // #1741: the local factors are an always-open DS section of Security, not a fold.
  await expect(page.getByRole('heading', { name: 'Password and authenticator', exact: true })).toBeVisible();
  // R3-2: a pending switch holds the session, so no security change can start until it settles.
  await switchTo(page, 'Partner pilot');
  for (const name of ['Change password', 'Replace authenticator', 'Regenerate recovery codes']) await expect(page.getByRole('button', { name, exact: true })).toBeDisabled();
  releaseSwitch();
  await expect(tenant.getByRole('alert')).toContainText('does not authorize');
  for (const name of ['Change password', 'Replace authenticator', 'Regenerate recovery codes']) await expect(page.getByRole('button', { name, exact: true })).toBeEnabled();
  const reprove = async (name, label = name) => {
    await page.getByRole('button', { name, exact: true }).click();
    const form = page.getByRole('form', { name: label });
    await form.getByLabel('Current password').fill(PASSWORD);
    return form;
  };
  // Regenerate recovery codes: password, then a fresh code, then the new codes once.
  let form = await reprove('Regenerate recovery codes');
  await form.getByRole('button', { name: 'Continue', exact: true }).click();
  await page.getByLabel('Authenticator code').fill('123456');
  await page.getByRole('button', { name: 'Continue', exact: true }).click();
  await expect(page.getByRole('region', { name: 'Recovery codes' }).getByRole('listitem')).toHaveCount(8);
  // #1740 R2: a tenant switch reloads the page, so it waits while the codes are shown.
  await expect(tenant.getByRole('button', { name: 'Tenant Lesur research, switch tenant', exact: true })).toBeDisabled();
  // R1-F1 (#1682): the codes are shown once, so neither a tab change nor an in-app link may drop them
  // before they are saved. Nothing is written to storage.
  await page.getByRole('tab', { name: 'Personal space', exact: true }).click();
  // R2-F2: the kept panel is really hidden on another tab, not only mounted.
  await expect(page.getByRole('region', { name: 'Recovery codes' })).toBeHidden();
  await page.getByRole('tab', { name: 'Security', exact: true }).click();
  await expect(page.getByRole('region', { name: 'Recovery codes' }).getByRole('listitem')).toHaveCount(8);
  // R2-F1: the shell's Refresh re-dispatches the route, which would rebuild the screen.
  await page.locator('#portalRefresh').click();
  await expect(page.getByText('Finish this step first')).toBeVisible();
  await expect(page.getByRole('region', { name: 'Recovery codes' }).getByRole('listitem')).toHaveCount(8);
  await page.getByRole('link', { name: 'Spaces', exact: true }).click();
  await expect(page).toHaveURL(/#\/account\/security$/);
  await expect(page.getByRole('region', { name: 'Recovery codes' }).getByRole('listitem')).toHaveCount(8);
  await page.getByRole('checkbox', { name: 'I have saved these recovery codes' }).check();
  await page.getByRole('button', { name: 'Done', exact: true }).click();
  await expect(page.getByText('New recovery codes saved. The previous ones no longer work.')).toBeVisible();
  expect(state.posts.filter(post => post.endpoint === 'local/start').at(-1).body).toEqual({ email: 'ada@example.org', password: PASSWORD, operation: 'codes' });
  // Replace the authenticator: old code first, then the new seed is confirmed.
  form = await reprove('Replace authenticator');
  await form.getByRole('button', { name: 'Continue', exact: true }).click();
  await page.getByLabel('Authenticator code').fill('123456');
  await page.getByRole('button', { name: 'Continue', exact: true }).click();
  const confirm = page.getByRole('form', { name: 'Set up the new authenticator' });
  await expect(confirm.getByText('Your current authenticator keeps working until this one is confirmed.')).toBeVisible();
  await confirm.getByLabel('Code from your authenticator').fill('654321');
  await confirm.getByRole('button', { name: 'Confirm authenticator', exact: true }).click();
  await page.getByRole('checkbox', { name: 'I have saved these recovery codes' }).check();
  await page.getByRole('button', { name: 'Done', exact: true }).click();
  await expect(page.getByText('Authenticator replaced.')).toBeVisible();
  // Change password: a mismatch is caught before anything is sent.
  await page.getByRole('button', { name: 'Change password', exact: true }).click();
  form = page.getByRole('form', { name: 'Change password' });
  await form.getByLabel('Current password').fill(PASSWORD);
  await form.getByLabel('New password', { exact: true }).fill('a brand new password value');
  await form.getByLabel('Repeat the new password').fill('a different password value');
  const before = state.posts.length;
  await form.getByRole('button', { name: 'Continue', exact: true }).click();
  await expect(form.getByText('The two new passwords differ')).toBeVisible();
  expect(state.posts.length).toBe(before);
});

// #1740 R8/R9: identity writes carry the CSRF token of the session the screen read. A confirmed security change
// issues this tab a new session, and another tab may switch it before the reply body arrives: the screen writes
// nothing until it has read the session again, then it shows that session and writes as it.
test('R8/R9 (#1740): after a confirmed password change the Account screen reads its session again before writing', async ({ page }) => {
  // The session cookies are Secure, which the synthetic http origin cannot hold: the test serves the readable CSRF cookie.
  await page.addInitScript(() => {
    const native = Object.getOwnPropertyDescriptor(Document.prototype, 'cookie');
    window.__csrf = 'csrf-before';
    Object.defineProperty(Document.prototype, 'cookie', { configurable: true,
      get() { return [native.get.call(this), `__Host-hivemind_csrf=${window.__csrf}`].filter(Boolean).join('; '); },
      set(value) { native.set.call(this, value); } });
  });
  const state = await harness(page, { session: localSession({ tenant_id: id(201), tenant_name: 'Lesur research' }), access: access(false, [user(2, 'ada@example.org', { local: 'active', external: 0 })]) });
  let reads = null, answerReads = null;
  await page.route(`${ORIGIN}/api/auth17/browser/session`, async route => {
    if (reads) await reads;
    return route.fulfill({ json: state.session });
  });
  await page.route(`${ORIGIN}/api/auth17/browser/local/finish`, async route => {
    state.posts.push({ endpoint: 'local/finish', body: route.request().postDataJSON() });
    // The confirmed change ends the other sessions and issues this one anew; before its reply body arrives,
    // another tab switches that new session to Partner pilot, so the shared jar holds Partner pilot's cookies.
    state.session = localSession({ tenant_id: id(202), tenant_name: 'Partner pilot' });
    await page.evaluate(() => { window.__csrf = 'csrf-partner'; });
    reads = new Promise(resolve => { answerReads = resolve; });
    return route.fulfill({ json: { status: 'ok' } });
  });
  const sent = [];
  await page.route(`${ORIGIN}/api/auth17/browser/tenant`, route => {
    if (route.request().method() === 'GET') return route.fulfill({ json: { tenants: [{ tenant_id: id(201), name: 'Lesur research' }, { tenant_id: id(202), name: 'Partner pilot' }] } });
    sent.push(route.request().headers()['x-hivemind-csrf']);
    return route.fulfill({ status: 403, json: { error: 'control_authority' } });
  });
  const accessReads = () => state.requests.filter(request => request === 'GET /api/auth17/browser/access').length;
  const sessionReads = () => state.requests.filter(request => request === 'GET /api/auth17/browser/session').length;
  await page.goto(`${ORIGIN}/`);
  await overlayHidden(page);
  await openIdentity(page, 'account');
  // #1741: the local factors are an always-open DS section of Security, not a fold.
  await expect(page.getByRole('heading', { name: 'Password and authenticator', exact: true })).toBeVisible();
  await page.getByRole('button', { name: 'Change password', exact: true }).click();
  const form = page.getByRole('form', { name: 'Change password' });
  await form.getByLabel('Current password').fill(PASSWORD);
  await form.getByLabel('New password', { exact: true }).fill('a brand new password value');
  await form.getByLabel('Repeat the new password').fill('a brand new password value');
  await form.getByRole('button', { name: 'Continue', exact: true }).click();
  await page.getByLabel('Authenticator code').fill('123456');
  const readsBefore = sessionReads();
  await page.getByRole('button', { name: 'Continue', exact: true }).click();
  await expect(page.getByText('Password changed. Your other sessions have ended.')).toBeVisible();
  // The session is being read again: a write from the screen still showing Lesur research is refused here.
  await expect.poll(sessionReads).toBeGreaterThan(readsBefore);
  const before = accessReads();
  const tenant = tenantMenu(page);
  await expect(tenant).toContainText('Lesur research');
  await switchTo(page, 'Partner pilot');
  await expect(tenant.getByRole('alert')).toContainText('reading it again');
  expect(sent).toEqual([]);
  // Once read, the shell and the screen show the session the cookie carries, and writes follow it.
  reads = null; answerReads();
  await expect(page.locator('#identityBlock')).toContainText('Partner pilot');
  await expect(tenant.getByRole('button', { name: 'Tenant Partner pilot, switch tenant', exact: true })).toBeVisible();
  await expect.poll(accessReads).toBeGreaterThan(before);
  await switchTo(page, 'Lesur research');
  await expect(tenant.getByRole('alert')).toContainText('does not authorize');
  expect(sent).toEqual(['csrf-partner']);
});

// #1740 R9: without another tab, the replaced session stays in the same tenant: once read again, the screen
// writes as it (it is not left refusing every write).
test('R9 (#1740): after a confirmed password change in the same tenant the Account screen writes as the new session', async ({ page }) => {
  await page.addInitScript(() => {
    const native = Object.getOwnPropertyDescriptor(Document.prototype, 'cookie');
    window.__csrf = 'csrf-before';
    Object.defineProperty(Document.prototype, 'cookie', { configurable: true,
      get() { return [native.get.call(this), `__Host-hivemind_csrf=${window.__csrf}`].filter(Boolean).join('; '); },
      set(value) { native.set.call(this, value); } });
  });
  const state = await harness(page, { session: localSession({ tenant_id: id(201), tenant_name: 'Lesur research' }), access: access(false, [user(2, 'ada@example.org', { local: 'active', external: 0 })]) });
  await page.route(`${ORIGIN}/api/auth17/browser/local/finish`, async route => {
    state.posts.push({ endpoint: 'local/finish', body: route.request().postDataJSON() });
    state.session = localSession({ tenant_id: id(201), tenant_name: 'Lesur research' });
    await page.evaluate(() => { window.__csrf = 'csrf-after'; });
    return route.fulfill({ json: { status: 'ok' } });
  });
  const sent = [];
  await page.route(`${ORIGIN}/api/auth17/browser/tenant`, route => {
    if (route.request().method() === 'GET') return route.fulfill({ json: { tenants: [{ tenant_id: id(201), name: 'Lesur research' }, { tenant_id: id(202), name: 'Partner pilot' }] } });
    sent.push(route.request().headers()['x-hivemind-csrf']);
    return route.fulfill({ status: 403, json: { error: 'control_authority' } });
  });
  await page.goto(`${ORIGIN}/`);
  await overlayHidden(page);
  await openIdentity(page, 'account');
  // #1741: the local factors are an always-open DS section of Security, not a fold.
  await expect(page.getByRole('heading', { name: 'Password and authenticator', exact: true })).toBeVisible();
  await page.getByRole('button', { name: 'Change password', exact: true }).click();
  const form = page.getByRole('form', { name: 'Change password' });
  await form.getByLabel('Current password').fill(PASSWORD);
  await form.getByLabel('New password', { exact: true }).fill('a brand new password value');
  await form.getByLabel('Repeat the new password').fill('a brand new password value');
  await form.getByRole('button', { name: 'Continue', exact: true }).click();
  await page.getByLabel('Authenticator code').fill('123456');
  await page.getByRole('button', { name: 'Continue', exact: true }).click();
  await expect(page.getByText('Password changed. Your other sessions have ended.')).toBeVisible();
  const tenant = tenantMenu(page);
  await expect(async () => {
    await switchTo(page, 'Partner pilot');
    await expect(tenant.getByRole('alert')).toContainText('does not authorize', { timeout: playwrightTimeout(1000) });
  }).toPass();
  expect(sent).toEqual(['csrf-after']);
});

// Design-reference comparison record (Dashboard gate): the whole sign-in journey at the three reference
// widths in both themes. Heights are tall because the card scrolls inside the overlay and a full-page
// capture would cut it; states: anonymous, refused password, code step, refused code, QR + key, recovery
// codes, and the operator dialog over the Users list.
for (const width of [1440, 768, 390]) for (const theme of ['light', 'dark']) {
  test(`design evidence: sign-in journey ${width} ${theme}`, async ({ page }) => {
    fs.mkdirSync(EVIDENCE, { recursive: true });
    await page.setViewportSize({ width, height: 2400 });
    await harness(page, { theme });
    const shot = async name => {
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
      await page.screenshot({ path: path.join(EVIDENCE, `${name}-${width}-${theme}.png`), animations: 'disabled' });
    };
    await page.goto(`${ORIGIN}/`);
    await expect(signInForm(page)).toBeVisible();
    await shot('1-anonymous');
    await passwordStep(page, 'not the password');
    await expect(page.getByText('Sign-in refused. Check your email and password.')).toBeVisible();
    await shot('2-password-refused');
    await passwordStep(page);
    const code = page.getByRole('form', { name: 'Enter your code' });
    await code.getByLabel('Authenticator code').fill('999999');
    await code.getByRole('button', { name: 'Continue', exact: true }).click();
    await expect(code.getByText('That code was not accepted')).toBeVisible();
    await shot('3-code-refused');
    await code.getByRole('button', { name: 'Use a different account', exact: true }).click();
    await page.getByRole('button', { name: 'First time here? Set up your account', exact: true }).click();
    const setup = page.getByRole('form', { name: 'Set up your account' });
    await setup.getByLabel('Setup access').fill('setup.access');
    await setup.getByLabel('New password', { exact: true }).fill(PASSWORD);
    await setup.getByLabel('Repeat the password').fill(PASSWORD);
    await setup.getByRole('button', { name: 'Continue', exact: true }).click();
    const confirm = page.getByRole('form', { name: 'Set up your authenticator' });
    await confirm.getByText('Can’t scan? Enter the setup key instead').click();
    await expect(confirm.getByLabel('Setup key')).toBeVisible();
    await shot('4-qr-and-key');
    await confirm.getByLabel('Code from your authenticator').fill('654321');
    await confirm.getByRole('button', { name: 'Confirm authenticator', exact: true }).click();
    await expect(page.getByRole('region', { name: 'Recovery codes' })).toBeVisible();
    await shot('5-recovery-codes');
  });

  test(`design evidence: operator Users and setup-access dialog ${width} ${theme}`, async ({ page }) => {
    fs.mkdirSync(EVIDENCE, { recursive: true });
    await page.setViewportSize({ width, height: 2400 });
    const users = [user(2, 'ada@example.org', { local: 'active', external: 1 }), user(3, 'bo@example.org', { local: 'setup', external: 0 }),
      user(4, 'cy@example.org', { local: null, external: 1 }),
      user(10, 'eve@outside.example', { local: null, external: 0 }, { status: 'pending', source: 'oidc' }),
      user(12, 'gus@example.org', { local: 'setup', external: 0 }, { status: 'pending', source: 'oidc' })];
    await harness(page, { theme, session: localSession({ operator_scope: 'deployment_operator', operator_available: true }), access: access(true, users) });
    await page.goto(`${ORIGIN}/`);
    await overlayHidden(page);
    await openIdentity(page);
    await page.getByRole('tab', { name: 'Users', exact: true }).click();
    // #1939: pending rows with their sign-in methods, the pending user's drawer, then the replace confirmation.
    await expect(usersTable(page).getByText('Local setup pending')).toHaveCount(2);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
    await page.screenshot({ path: path.join(EVIDENCE, `7-users-pending-${width}-${theme}.png`), animations: 'disabled' });
    const pending = await openUser(page, 'eve@outside.example');
    await page.screenshot({ path: path.join(EVIDENCE, `8-pending-user-drawer-${width}-${theme}.png`), animations: 'disabled' });
    await closeUser(page, pending);
    const setup = await openUser(page, 'gus@example.org');
    await setup.getByRole('button', { name: 'Replace setup access…', exact: true }).click();
    const replace = page.getByRole('dialog', { name: 'Replace setup access' });
    await expect(replace).toBeVisible();
    await page.screenshot({ path: path.join(EVIDENCE, `9-replace-setup-dialog-${width}-${theme}.png`), animations: 'disabled' });
    await replace.getByRole('button', { name: 'Cancel', exact: true }).click();
    await expect(replace).toHaveCount(0);
    await closeUser(page, setup);
    const oidc = await openUser(page, 'cy@example.org');
    await oidc.getByRole('button', { name: 'Add local sign-in', exact: true }).click();
    await expect(page.getByRole('dialog', { name: 'Add local sign-in' })).toBeVisible();
    await page.screenshot({ path: path.join(EVIDENCE, `10-add-local-dialog-${width}-${theme}.png`), animations: 'disabled' });
    await acknowledge(page, 'Add local sign-in');
    await expect(page.getByRole('dialog', { name: 'Hand over this setup access' })).toBeVisible();
    await page.screenshot({ path: path.join(EVIDENCE, `6-setup-access-dialog-${width}-${theme}.png`), animations: 'disabled' });
  });

  // #1741: the same one-time regions inside Account Security: the always-open local card, a re-proof, the
  // new authenticator's QR code and setup key, then the new recovery codes.
  test(`design evidence: Account security steps ${width} ${theme}`, async ({ page }) => {
    fs.mkdirSync(EVIDENCE, { recursive: true });
    await page.setViewportSize({ width, height: 2400 });
    await harness(page, { theme, session: localSession(), access: access(false, [user(2, 'ada@example.org', { local: 'active', external: 0 })]) });
    const shot = async name => {
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
      await page.screenshot({ path: path.join(EVIDENCE, `${name}-${width}-${theme}.png`), fullPage: true, animations: 'disabled' });
    };
    await page.goto(`${ORIGIN}/`);
    await overlayHidden(page);
    await openIdentity(page, 'account');
    await expect(page.getByRole('heading', { name: 'Password and authenticator', exact: true })).toBeVisible();
    await shot('7-account-security');
    await page.getByRole('button', { name: 'Replace authenticator', exact: true }).click();
    const form = page.getByRole('form', { name: 'Replace authenticator' });
    await form.getByLabel('Current password').fill(PASSWORD);
    await shot('8-account-reprove');
    await form.getByRole('button', { name: 'Continue', exact: true }).click();
    await page.getByLabel('Authenticator code').fill('123456');
    await page.getByRole('button', { name: 'Continue', exact: true }).click();
    const confirm = page.getByRole('form', { name: 'Set up the new authenticator' });
    await confirm.getByText('Can’t scan? Enter the setup key instead').click();
    await expect(confirm.getByLabel('Setup key')).toBeVisible();
    await shot('9-account-new-authenticator');
    await confirm.getByLabel('Code from your authenticator').fill('654321');
    await confirm.getByRole('button', { name: 'Confirm authenticator', exact: true }).click();
    await expect(page.getByRole('region', { name: 'Recovery codes' })).toBeVisible();
    await shot('10-account-recovery-codes');
  });
}

test('keyboard: the local form is reachable in order and submits from the keyboard', async ({ page }) => {
  // #3076: the card is usable before the shell ends its startup. The legacy probe answers only once the person is in the form,
  // as on a busy machine, and the end of startup must leave their focus where it is.
  let answerProbe;
  await harness(page, { spacesGate: new Promise(resolve => { answerProbe = resolve; }) });
  await page.goto(`${ORIGIN}/`);
  await signInForm(page).getByLabel('Email').focus();
  await expect(signInForm(page).getByLabel('Email')).toBeFocused();
  // showLogin() remounts the shell under a new session key: wait for that commit, then for the effects after it.
  await page.locator('#content').evaluate(node => { node.dataset.beforeProbe = ''; });
  answerProbe();
  await expect(page.locator('#content[data-before-probe]')).toHaveCount(0);
  await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
  await expect(signInForm(page).getByLabel('Email')).toBeFocused();
  await page.keyboard.type('ada@example.org');
  await page.keyboard.press('Tab');
  await expect(signInForm(page).getByLabel('Password')).toBeFocused();
  await page.keyboard.type(PASSWORD);
  await page.keyboard.press('Enter');
  const field = page.getByRole('form', { name: 'Enter your code' }).getByLabel('Authenticator code');
  await expect(field).toBeFocused(); // the next step takes focus: no mouse needed
  await page.keyboard.type('123456');
  await page.keyboard.press('Enter');
  await reachesPortal(page);
});

test('R1-F1: a provider HTTP error arriving during enrollment keeps the displayed setup (the setup access is already consumed)', async ({ page }) => {
  let release;
  const state = await harness(page, { providersGate: new Promise(resolve => { release = resolve; }), providersStatus: 503 });
  await page.goto(`${ORIGIN}/`);
  await page.getByRole('button', { name: 'First time here? Set up your account', exact: true }).click();
  const setup = page.getByRole('form', { name: 'Set up your account' });
  await setup.getByLabel('Setup access').fill('setup.access');
  await setup.getByLabel('New password', { exact: true }).fill(PASSWORD);
  await setup.getByLabel('Repeat the password').fill(PASSWORD);
  await setup.getByRole('button', { name: 'Continue', exact: true }).click();
  const confirm = page.getByRole('form', { name: 'Set up your authenticator' });
  await expect(confirm.getByRole('img', { name: /QR code/ })).toBeVisible();
  // The late provider answer is an HTTP error: it must not discard the only copy of the seed.
  release();
  await expect.poll(() => state.requests.filter(request => request.endsWith('/browser/providers')).length).toBeGreaterThan(0);
  await page.waitForTimeout(300);
  await expect(confirm.getByRole('img', { name: /QR code/ })).toBeVisible();
  await expect(confirm.getByText('Your setup access is already used.')).toBeVisible();
  await expect(page.getByRole('button', { name: 'Start over', exact: true })).toHaveCount(0);
  await confirm.getByLabel('Code from your authenticator').fill('654321');
  await confirm.getByRole('button', { name: 'Confirm authenticator', exact: true }).click();
  await expect(page.getByRole('region', { name: 'Recovery codes' })).toBeVisible();
});

test('R1-F1 sibling: a recovery-code setup also cannot be abandoned from the page', async ({ page }) => {
  await harness(page);
  await page.goto(`${ORIGIN}/`);
  await passwordStep(page);
  const code = page.getByRole('form', { name: 'Enter your code' });
  await code.getByRole('button', { name: 'Use a recovery code instead', exact: true }).click();
  await code.getByLabel('Recovery code').fill(RECOVERY);
  await code.getByRole('button', { name: 'Continue', exact: true }).click();
  const confirm = page.getByRole('form', { name: 'Set up a new authenticator' });
  await expect(confirm.getByText('Your recovery code is already used and your old authenticator is revoked.')).toBeVisible();
  await expect(page.getByRole('button', { name: 'Start over', exact: true })).toHaveCount(0);
});

test('R1-F2: Account security never sends a recovery code (it would revoke the authenticator irreversibly)', async ({ page }) => {
  const state = await harness(page, { session: localSession(), access: access(false, [user(2, 'ada@example.org', { local: 'active', external: 0 })]) });
  await page.goto(`${ORIGIN}/`);
  await overlayHidden(page);
  await openIdentity(page, 'account');
  // #1741: the local factors are an always-open DS section of Security, not a fold.
  await expect(page.getByRole('heading', { name: 'Password and authenticator', exact: true })).toBeVisible();
  await page.getByRole('button', { name: 'Replace authenticator', exact: true }).click();
  const form = page.getByRole('form', { name: 'Replace authenticator' });
  await form.getByLabel('Current password').fill(PASSWORD);
  await form.getByRole('button', { name: 'Continue', exact: true }).click();
  await page.getByLabel('Authenticator code').fill(RECOVERY);
  await page.getByRole('button', { name: 'Continue', exact: true }).click();
  await expect(page.getByText('Recovery codes are used on the sign-in page')).toBeVisible();
  expect(state.posts.filter(post => post.endpoint === 'local/finish')).toEqual([]); // nothing was consumed
});

test('R1-F3: an OIDC-only operator can add local sign-in to their own account, but not reset or disable it', async ({ page }) => {
  const own = user(2, 'ada@example.org', { local: null, external: 1 });
  const state = await harness(page, { session: localSession({ email_authority: 'profile', email_verifier: GOOGLE.issuer, connection_id: GOOGLE.connection_id,
    operator_scope: 'deployment_operator', operator_available: true }), access: access(true, [own, user(3, 'bo@example.org', { local: 'active', external: 0 })]) });
  await page.goto(`${ORIGIN}/`);
  await overlayHidden(page);
  await openIdentity(page);
  await page.getByRole('tab', { name: 'Users', exact: true }).click();
  const drawer = await openUser(page, 'ada@example.org');
  expect(await drawerActions(drawer)).toEqual(['Add local sign-in', 'End all sessions…']);
  await expect(drawer.getByRole('button', { name: /Reset local access|Disable local/ })).toHaveCount(0);
  await drawer.getByRole('button', { name: 'Add local sign-in', exact: true }).click();
  await acknowledge(page, 'Add local sign-in');
  expect(state.accounts.at(-1)).toEqual({ mode: 'bind', account: { email: 'ada@example.org', user_id: id(2) } });
  await expect(page.getByRole('dialog', { name: 'Hand over this setup access' })).toBeVisible();
});
