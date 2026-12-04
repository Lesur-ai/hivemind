// #1665 changed-UI evidence: one step-up prompt before a destructive/operator action, for an OIDC session
// (provider round trip on the same session) and a local session (password + TOTP), under controlled time.
// Real built bundle on the shared Portal fixture; the browser API is a faithful fake of the closed #1665
// interface (docs/AUTH17_STEP_UP.md), including the one allowed agent creation continuation.
import fs from 'node:fs';
import path from 'node:path';
import { test, expect } from '@playwright/test';
import { ORIGIN, ROOT, routePortal } from './fixtures/portal-634.mjs';
import { drawerActions, openUser } from './fixtures/user-drawer.mjs';

const ENTRY = fs.readFileSync(path.join(ROOT, 'src/live_mem/static/admin-react.html'), 'utf8');
const EVIDENCE = path.join(ROOT, '.artifacts/step-up-1665');
const PROVIDER = 'https://provider.e2e/step-up';
const id = n => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`;
const START = Date.parse('2026-11-01T09:00:00.000Z');
const WINDOW_MS = 15 * 60 * 1000;
const PASSWORD = 'correct horse battery staple';
const iso = ms => new Date(ms).toISOString();
const user = (n, email) => ({ user_id: id(n), display_email: email, status: 'active', source: 'jit', effective_rights: [],
  directory_managed: false, sign_in: { local: 'active', external: 0 } });

async function harness(page, method, theme = 'light', users = [user(2, 'ada@example.org'), user(3, 'bo@example.org')]) {
  const state = { now: START, until: null, accounts: [], posts: [], local: null, method, sessionId: id(4),
    returnFlow: id(41), rotateOnReturn: false, confirmOnReturn: true };
  const session = () => ({ user_id: id(2), session_id: state.sessionId, tenant_id: id(3), email: 'ada@example.org', email_authority: method === 'local' ? 'local' : 'profile',
    email_verifier: method === 'local' ? null : 'https://id.example', expires_at_utc: iso(state.now + 8 * 3600000),
    operator_scope: 'deployment_operator', operator_available: true, connection_id: method === 'local' ? null : id(6),
    permissions: ['read'], step_up: { method, window_seconds: 900, confirmed_until_utc: state.until && state.now < state.until ? iso(state.until) : null } });
  const access = { user_id: id(2), operator: true, expires_at_utc: iso(START + 3600000),
    scopes: { actions: ['read'], capability_flags: [], operator_scope: 'deployment_operator' },
    users, service_accounts: [], agents: [], credentials: [], groups: [],
    memberships: [], projects: [], space_projects: [], grants: [], spaces: [{ space_id: 'demo', actions: ['read'] }], personal_spaces: [],
    providers: [], delegated_reductions_available: false };
  state.agents = access.agents;
  const context = page.context();
  await routePortal(page, { permissions: ['read'] }, context);
  await page.clock.setFixedTime(new Date(state.now));
  await page.addInitScript(value => localStorage.setItem('hivemind.portal.theme', value), theme);
  await page.route(url => url.origin === ORIGIN && url.pathname === '/', route => route.fulfill({ contentType: 'text/html', body: ENTRY }));
  await page.route(`${ORIGIN}/api/spaces`, route => route.fulfill({ status: 401, json: {} }));
  // The provider confirms the same session and sends the browser back to the Portal; no cookie is set.
  await context.route(PROVIDER, route => {
    if (state.confirmOnReturn) state.until = state.now + WINDOW_MS;
    if (state.rotateOnReturn) state.sessionId = id(5);
    // Exercise a provider that severs the opener, followed by the normal Portal callback landing.
    return route.fulfill({ contentType: 'text/html', headers: { 'Cross-Origin-Opener-Policy': 'same-origin' },
      body: `<meta http-equiv="refresh" content="0;url=${ORIGIN}/?step_up_return=${state.returnFlow}">` });
  });
  await page.route(`${ORIGIN}/api/auth17/browser/**`, async route => {
    const endpoint = new URL(route.request().url()).pathname.split('/browser/')[1];
    const body = route.request().method() === 'POST' ? route.request().postDataJSON() : null;
    if (endpoint === 'providers') return route.fulfill({ json: { providers: [] } });
    if (endpoint === 'session') return route.fulfill({ json: session() });
    if (endpoint === 'access') return route.fulfill({ json: access });
    if (endpoint === 'activity') return route.fulfill({ json: { expires_at_utc: session().expires_at_utc } });
    if (body !== null) state.posts.push({ endpoint, body });
    const confirmed = !!(state.until && state.now < state.until);
    if (endpoint === 'local/accounts') {
      state.accounts.push({ ...body, confirmed });
      if (!confirmed) return route.fulfill({ status: 403, json: { error: 'step_up_required' } });
      return route.fulfill({ json: { user_id: id(7), access: 'setup.accessvalue' } });
    }
    if (endpoint === 'access/actions' && body.route === 'agents') {
      if (!confirmed) return route.fulfill({ status: 403, json: { error: 'step_up_required' } });
      access.agents.push({ agent_id: id(7), ...body.request, status: 'active', effective_rights: [] });
      return route.fulfill({ json: { status: 'committed', agent_id: id(7) } });
    }
    if (endpoint === 'access/actions' && body.route === 'self.credentials') {
      if (!confirmed) return route.fulfill({ status: 403, json: { error: 'step_up_required' } });
      return route.fulfill({ json: { status: 'committed', credential_id: id(8), secret: 'synthetic-test-token' } });
    }
    if (endpoint === 'step-up' && method === 'oidc') return route.fulfill({ json: { redirect: PROVIDER, flow_id: id(41) } });
    if (endpoint === 'local/start' && method === 'local' && body.operation === 'stepup') {
      if (body.password !== PASSWORD || body.email !== 'ada@example.org') return route.fulfill({ status: 403, json: { error: 'local_auth_refused' } });
      state.local = 'totp'; return route.fulfill({ json: { stage: 'totp' } });
    }
    if (endpoint === 'local/finish' && state.local === 'totp') {
      state.local = null;
      if (body.code !== '123456') return route.fulfill({ status: 403, json: { error: 'local_auth_refused' } });
      state.until = state.now + WINDOW_MS;
      return route.fulfill({ json: { status: 'ok', step_up: { confirmed_until_utc: iso(state.until) } } });
    }
    return route.fulfill({ status: 403, json: { error: 'browser_auth_refused' } });
  });
  state.advance = async ms => { state.now += ms; await page.clock.setFixedTime(new Date(state.now)); };
  return state;
}

async function openUsers(page) {
  const menu = page.getByRole('button', { name: 'Menu', exact: true }).first();
  if (await page.evaluate(() => innerWidth < 1024) && await menu.getAttribute('aria-expanded') !== 'true') await menu.click();
  await page.getByRole('link', { name: 'Users & Groups', exact: true }).click();
  await page.getByRole('tab', { name: 'Users', exact: true }).click();
}
// #1740: Create local user is a DS dialog opened from the Users section; it stays open on a refusal. The
// step-up prompt stacks over it and hides it from the accessibility tree, so it is found by its content.
const creation = page => page.locator('[data-slot="dialog-popup"]').filter({ hasText: 'Creates the user and a one-use setup access' });
async function createLocalUser(page, email) {
  if (!await creation(page).isVisible()) await page.getByRole('button', { name: 'Create local user', exact: true }).click();
  const field = creation(page).locator('input[name="email"]');
  if (email !== null) await field.fill(email);
  // Submitted from the keyboard: under the test's fixed clock the dialog's opening animation never settles.
  await field.press('Enter');
  return field;
}
const prompt = page => page.getByRole('dialog', { name: 'Confirm it is you' });
const confirmed = page => page.getByRole('dialog', { name: 'Identity confirmed' });

test('local session: one prompt, password and code on the same session, no replay, window expires', async ({ page }) => {
  fs.mkdirSync(EVIDENCE, { recursive: true });
  const state = await harness(page, 'local');
  await page.goto(`${ORIGIN}/`);
  await openUsers(page);
  const field = await createLocalUser(page, 'new@example.org');
  await expect(prompt(page)).toBeVisible();
  await expect(prompt(page).getByText('Change a local account needs a recent confirmation')).toBeVisible();
  // The caller's own message behind the modal prompt (inert while the prompt is open).
  await expect(creation(page).getByText('Confirm your identity to continue. Nothing was changed.')).toBeVisible();
  // The typed request is kept for the person to submit again.
  await expect(field).toHaveValue('new@example.org');
  await prompt(page).getByLabel('Current password').fill('not the password');
  await prompt(page).getByRole('button', { name: 'Continue', exact: true }).click();
  await expect(prompt(page).getByText('Not confirmed. Check your current password.')).toBeVisible();
  await prompt(page).getByLabel('Current password').fill(PASSWORD);
  await prompt(page).getByRole('button', { name: 'Continue', exact: true }).click();
  await prompt(page).getByRole('textbox', { name: 'Authenticator code' }).fill('123456');
  await prompt(page).getByRole('button', { name: 'Continue', exact: true }).click();
  await expect(confirmed(page).getByText('You can now change a local account.')).toBeVisible();
  await expect(confirmed(page).getByText(/Close this message and choose the action again: nothing was submitted for you/)).toBeVisible();
  await expect(confirmed(page).getByText(`before ${new Date(START + WINDOW_MS).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}`)).toBeVisible();
  // Confirmation used the session's own method and never re-sent the refused action.
  expect(state.posts.map(post => post.endpoint)).toEqual(['local/accounts', 'local/start', 'local/start', 'local/finish']);
  expect(state.posts[1].body).toEqual({ email: 'ada@example.org', password: 'not the password', operation: 'stepup' });
  await page.screenshot({ path: path.join(EVIDENCE, 'local-confirmed-1440-light.png'), animations: 'disabled' });
  await confirmed(page).getByRole('button', { name: 'Close', exact: true }).last().click();
  await createLocalUser(page, null);
  await expect(page.getByRole('dialog', { name: 'Hand over this setup access' })).toBeVisible();
  expect(state.accounts.map(a => a.confirmed)).toEqual([false, true]);
  await page.getByRole('dialog', { name: 'Hand over this setup access' }).getByRole('checkbox').check();
  await page.getByRole('button', { name: 'Done', exact: true }).click();
  // Controlled time: past the window the server refuses again and the same prompt returns.
  await state.advance(WINDOW_MS + 1000);
  await createLocalUser(page, 'later@example.org');
  await expect(prompt(page)).toBeVisible();
  expect(state.accounts.map(a => a.confirmed)).toEqual([false, true, false]);
});

// #1939: a user imported from 1.6 stays pending until a first sign-in; outside the provider's domains, local
// sign-in is the way in. The drawer's bind is step-up gated like any account change, never replayed, and its
// one-time setup access is shown once.
test('#1939 pending imported user: Add local sign-in honours step-up and shows the setup access once', async ({ page }) => {
  const pending = { ...user(9, 'guest@outside.example'), status: 'pending', source: 'oidc', sign_in: { local: null, external: 0 } };
  const state = await harness(page, 'local', 'light', [user(2, 'ada@example.org'), pending]);
  await page.goto(`${ORIGIN}/`);
  await openUsers(page);
  const drawer = await openUser(page, 'guest@outside.example');
  expect(await drawerActions(drawer)).toEqual(['Add local sign-in', 'End all sessions…', 'Delete user…']);
  await drawer.getByRole('button', { name: 'Add local sign-in', exact: true }).click();
  // Acknowledged first (#1939 R1-F1); the acknowledgement survives the step-up so the operator only confirms again.
  const add = page.getByRole('dialog', { name: 'Add local sign-in' });
  await add.getByRole('checkbox', { name: 'I understand this takes effect immediately' }).check();
  const confirmChange = () => add.getByRole('button', { name: 'Confirm change', exact: true }).click();
  expect(state.accounts).toEqual([]);
  await confirmChange();
  await expect(prompt(page)).toBeVisible();
  await prompt(page).getByLabel('Current password').fill(PASSWORD);
  await prompt(page).getByRole('button', { name: 'Continue', exact: true }).click();
  await prompt(page).getByRole('textbox', { name: 'Authenticator code' }).fill('123456');
  await prompt(page).getByRole('button', { name: 'Continue', exact: true }).click();
  await expect(confirmed(page)).toBeVisible();
  expect(state.posts.map(post => post.endpoint)).toEqual(['local/accounts', 'local/start', 'local/finish']);
  await confirmed(page).getByRole('button', { name: 'Close', exact: true }).last().click();
  await confirmChange();
  const bind = { mode: 'bind', account: { email: 'guest@outside.example', user_id: id(9) } };
  expect(state.accounts).toEqual([{ ...bind, confirmed: false }, { ...bind, confirmed: true }]);
  const dialog = page.getByRole('dialog', { name: 'Hand over this setup access' });
  await expect(dialog.getByRole('textbox', { name: 'One-time setup access' })).toHaveValue('setup.accessvalue');
  await dialog.getByRole('checkbox', { name: 'I have handed it over' }).check();
  await dialog.getByRole('button', { name: 'Done', exact: true }).click();
  await expect(dialog).toHaveCount(0);
  // Shown once: nothing keeps it in the page or in browser storage after the dialog closes.
  expect(await page.evaluate(() => [document.documentElement.outerHTML, JSON.stringify({ ...localStorage }), JSON.stringify({ ...sessionStorage })]
    .some(text => text.includes('setup.accessvalue')))).toBe(false);
});

test('OIDC session: provider round trip keeps the entered form and waits for explicit resubmission', async ({ page }) => {
  fs.mkdirSync(EVIDENCE, { recursive: true });
  const state = await harness(page, 'oidc');
  await page.goto(`${ORIGIN}/`);
  await openUsers(page);
  await createLocalUser(page, 'new@example.org');
  await expect(prompt(page)).toBeVisible();
  await expect(prompt(page).getByLabel('Current password')).toHaveCount(0);
  await page.screenshot({ path: path.join(EVIDENCE, 'oidc-prompt-1440-light.png'), animations: 'disabled' });
  const provider = prompt(page).getByRole('button', { name: 'Continue with your identity provider', exact: true });
  await page.evaluate(() => { window.openProviderForTest = window.open; window.open = () => null; });
  await provider.click();
  await expect(prompt(page).getByText(/Allow pop-ups for Hivemind/)).toBeVisible();
  expect(state.posts.map(post => post.endpoint)).toEqual(['local/accounts']);
  await page.evaluate(() => { window.open = window.openProviderForTest; });
  await provider.click();
  await expect(confirmed(page)).toBeVisible();
  await expect(confirmed(page).getByText('You can now change a local account.')).toBeVisible();
  await expect(confirmed(page).getByText(/Close this message and choose the action again: nothing was submitted for you/)).toBeVisible();
  await expect(confirmed(page).getByText(`before ${new Date(START + WINDOW_MS).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}`)).toBeVisible();
  // One refused attempt and the step-up start: nothing replayed after the round trip.
  expect(state.posts.map(post => post.endpoint)).toEqual(['local/accounts', 'step-up']);
  expect(await page.evaluate(() => sessionStorage.getItem('hivemind.portal.step-up'))).toBeNull();
  await confirmed(page).getByRole('button', { name: 'Close', exact: true }).last().click();
  await expect(creation(page).getByLabel('Email')).toHaveValue('new@example.org');
  await createLocalUser(page, null);
  await expect(page.getByRole('dialog', { name: 'Hand over this setup access' })).toBeVisible();
  expect(state.accounts.map(a => a.confirmed)).toEqual([false, true]);
});

test('OIDC Account token: cancel preserves duration and confirmation never issues the token itself', async ({ page }) => {
  const state = await harness(page, 'oidc');
  state.agents.push({ agent_id: id(7), display_name: 'Research assistant', association_kind: 'user',
    associated_principal_id: id(2), status: 'active', effective_rights: [] });
  await page.goto(`${ORIGIN}/#/account/agents`);
  await page.getByRole('button', { name: 'Manage Research assistant' }).click();
  await page.getByRole('button', { name: 'Issue API token', exact: true }).click();
  const tokenForm = page.getByRole('dialog', { name: 'Issue API token', exact: true });
  const description = tokenForm.getByRole('textbox', { name: 'Description', exact: true });
  await description.fill('Research pipeline');
  await tokenForm.getByRole('combobox', { name: 'Duration' }).click();
  await page.getByRole('option', { name: 'Custom', exact: true }).click();
  const days = tokenForm.getByRole('spinbutton', { name: 'Number of days' });
  await days.fill('45');
  const issue = tokenForm.getByRole('button', { name: 'Issue API token', exact: true });
  const continueWithProvider = prompt(page).getByRole('button', { name: 'Continue with your identity provider' });
  await issue.click();
  const waitingProvider = route => route.fulfill({ contentType: 'text/html', body: '<h1>Provider sign-in</h1>' });
  await page.context().route(PROVIDER, waitingProvider);
  const opened = page.context().waitForEvent('page');
  await continueWithProvider.click();
  const providerWindow = await opened;
  await expect(providerWindow.getByRole('heading', { name: 'Provider sign-in' })).toBeVisible();
  expect(await providerWindow.evaluate(() => window.opener === null)).toBe(true);
  await expect(prompt(page).getByText(/Complete confirmation in the window that opened/)).toBeVisible();
  await page.screenshot({ path: path.join(EVIDENCE, 'oidc-waiting-account-token.png'), animations: 'disabled' });
  await prompt(page).getByRole('button', { name: 'Cancel', exact: true }).click();
  await expect(days).toHaveValue('45');
  await expect(description).toHaveValue('Research pipeline');
  // A browser can sever the window handle. Even a late return from that window
  // must leave this cancelled confirmation and its original action untouched.
  if (!providerWindow.isClosed()) {
    await providerWindow.goto(`${ORIGIN}/?step_up_return=${id(41)}`).catch(error => {
      if (!providerWindow.isClosed()) throw error;
    });
  }
  await expect(confirmed(page)).toHaveCount(0);
  expect(state.posts.map(post => post.endpoint)).toEqual(['access/actions', 'step-up']);

  await page.context().unroute(PROVIDER, waitingProvider);
  await issue.click();
  await continueWithProvider.click();
  await expect(confirmed(page)).toBeVisible();
  expect(state.posts.map(post => post.endpoint)).toEqual(['access/actions', 'step-up', 'access/actions', 'step-up']);
  await confirmed(page).getByRole('button', { name: 'Close', exact: true }).last().click();
  await expect(days).toHaveValue('45');
  await issue.click();
  await expect(page.getByRole('dialog', { name: 'Save this credential now' }).getByLabel('One-time token'))
    .toHaveValue('synthetic-test-token');
  expect(state.posts.filter(post => post.endpoint === 'access/actions').map(post => post.body.request))
    .toEqual(Array.from({ length: 3 }, () => ({ agent_id: id(7), resources: [], flags: [], expires_in_days: 45, description: 'Research pipeline' })));
});

for (const returned of ['matching', 'another flow', 'rotated session', 'missing confirmation']) {
  test(`OIDC agent creation: ${returned} return`, async ({ page }) => {
    const state = await harness(page, 'oidc');
    if (returned === 'another flow') state.returnFlow = id(42);
    if (returned === 'rotated session') state.rotateOnReturn = true;
    if (returned === 'missing confirmation') state.confirmOnReturn = false;
    await page.goto(`${ORIGIN}/#/identity/agents`);
    await page.getByRole('button', { name: 'Create agent', exact: true }).click();
    const form = page.getByRole('dialog', { name: 'Create agent', exact: true });
    const field = form.getByRole('textbox', { name: 'Agent name', exact: true });
    await field.fill('Research agent');
    for (const [name, value] of [['Association', 'User'], ['Associated principal (only for a linked agent)', 'bo@example.org'],
      ['Resource', 'demo'], ['Access level', 'Read and write']]) {
      await form.getByRole('combobox', { name, exact: true }).click();
      await page.getByRole('option', { name: value, exact: true }).click();
    }
    await field.press('Enter');
    await expect(prompt(page)).toBeVisible();
    const original = state.posts[0].body;
    expect(original).toMatchObject({ route: 'agents', request: { display_name: 'Research agent',
      association_kind: 'user', associated_principal_id: id(3), delegations: [
        { resource_kind: 'space', resource_id: 'demo', actions: ['read', 'write'] },
      ] } });
    await prompt(page).getByRole('button', { name: 'Continue with your identity provider' }).click();
    await expect(page).toHaveURL(`${ORIGIN}/#/identity/agents`);
    if (returned === 'matching') {
      await expect(page.getByRole('table', { name: 'Agents', exact: true })).toContainText('Research agent');
      await expect(page.getByText('Change confirmed. Current access has been refreshed.')).toBeVisible();
      expect(state.posts.map(post => post.endpoint)).toEqual(['access/actions', 'step-up', 'access/actions']);
      expect(state.posts[2].body).toEqual(original);
    } else {
      await expect(prompt(page).getByText(/The provider did not confirm|This session was not confirmed/)).toBeVisible();
      expect(state.posts.map(post => post.endpoint)).toEqual(['access/actions', 'step-up']);
    }
    expect(await page.evaluate(() => sessionStorage.getItem('hivemind.portal.step-up'))).toBeNull();
    await page.reload();
    await expect(page.getByRole('button', { name: 'Create agent', exact: true })).toBeEnabled();
    expect(state.posts.filter(post => post.endpoint === 'access/actions')).toHaveLength(returned === 'matching' ? 2 : 1);
  });
}

// #3324: one wording for the confirmed message, whether the confirmation completed in this dialog or the
// Portal consumed a full-page return on load: it names the action, says what to do next and explains the time.
test('confirmed message after a full-page return names the action, the next step and the time', async ({ page }) => {
  const state = await harness(page, 'oidc');
  state.until = state.now + WINDOW_MS;
  // A pending record as a Portal version that left the original tab would have saved it.
  await page.addInitScript(pending => sessionStorage.setItem('hivemind.portal.step-up', JSON.stringify(pending)),
    { user_id: id(2), session_id: id(4), tenant_id: id(3), at: START, action: 'accounts', flow_id: id(41), destination: '' });
  await page.goto(`${ORIGIN}/?step_up_return=${id(41)}`);
  await expect(confirmed(page)).toBeVisible();
  await expect(confirmed(page).getByText('You can now change a local account.')).toBeVisible();
  await expect(confirmed(page).getByText(/Close this message and choose the action again: nothing was submitted for you/)).toBeVisible();
  await expect(confirmed(page).getByText(`Hivemind will not ask again on this session before ${new Date(state.until).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}`)).toBeVisible();
  // The one-use return is consumed: the pending record and the URL marker are gone.
  expect(await page.evaluate(() => sessionStorage.getItem('hivemind.portal.step-up'))).toBeNull();
  expect(page.url()).not.toContain('step_up_return');
});

for (const [width, height] of [[1440, 900], [768, 1024], [390, 844]]) for (const theme of ['light', 'dark']) {
  test(`design evidence: confirmed dialog ${width} ${theme}`, async ({ page }) => {
    fs.mkdirSync(EVIDENCE, { recursive: true });
    await page.setViewportSize({ width, height });
    await harness(page, 'local', theme);
    await page.goto(`${ORIGIN}/`);
    await openUsers(page);
    await createLocalUser(page, 'new@example.org');
    await expect(prompt(page)).toBeVisible();
    await prompt(page).getByLabel('Current password').fill(PASSWORD);
    await prompt(page).getByRole('button', { name: 'Continue', exact: true }).click();
    await prompt(page).getByRole('textbox', { name: 'Authenticator code' }).fill('123456');
    await prompt(page).getByRole('button', { name: 'Continue', exact: true }).click();
    await expect(confirmed(page)).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
    await page.screenshot({ path: path.join(EVIDENCE, `confirmed-local-${width}-${theme}.png`), animations: 'disabled' });
  });
}

for (const width of [1440, 768, 390]) for (const theme of ['light', 'dark']) for (const method of ['oidc', 'local']) {
  test(`design evidence: step-up prompt ${method} ${width} ${theme}`, async ({ page }) => {
    fs.mkdirSync(EVIDENCE, { recursive: true });
    await page.setViewportSize({ width, height: width === 390 ? 844 : width === 768 ? 1024 : 900 });
    await harness(page, method, theme);
    await page.goto(`${ORIGIN}/`);
    await openUsers(page);
    await createLocalUser(page, 'new@example.org');
    await expect(prompt(page)).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
    await page.screenshot({ path: path.join(EVIDENCE, `prompt-${method}-${width}-${theme}.png`), animations: 'disabled' });
  });
}
