// #1608 changed-UI evidence: the first-operator lookup-to-grant control on the real
// built Portal. The native contract is exercised by tests/test_auth_lifecycle_surface.py.
// #3323: the control lives on its own page, `#/first-operator`, which the server's single anonymous
// answer (`GET /api/auth17/browser/first-operator`) opens or closes; the sign-in card no longer has it.
import fs from 'node:fs';
import path from 'node:path';
import { test, expect } from '@playwright/test';
import { ORIGIN, ROOT, routePortal } from './fixtures/portal-634.mjs';

const ENTRY = fs.readFileSync(path.join(ROOT, 'src/live_mem/static/admin-react.html'), 'utf8');
const id = n => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`;
const views = [{ width: 1440, height: 900 }, { width: 768, height: 1024 }, { width: 390, height: 844 }];
const USER = { user_id: id(7), display_email: 'new.operator@example.org', trust_domain_id: id(2), user_status: 'active', eligible: true, deployment_operator: false };

async function portal(page, theme, users, signedIn = false, { closeOnGrant = false } = {}) {
  // `session.on`: the browser session the server holds; a confirmed sign-out ends it.
  const session = { on: signedIn };
  await routePortal(page);
  await page.route(`${ORIGIN}/`, route => route.fulfill({ contentType: 'text/html', body: ENTRY }));
  await page.route(`${ORIGIN}/api/spaces`, route => route.fulfill({ status: 401, json: {} }));
  await page.addInitScript(value => localStorage.setItem('hivemind.portal.theme', value), theme);
  // What the server says about the setup: `open` flips once a grant is recorded when `closeOnGrant` (the real server).
  const setup = { open: true, reads: 0, answer: null };
  await page.route(`${ORIGIN}/api/auth17/browser/**`, route => {
    const endpoint = new URL(route.request().url()).pathname.split('/browser/')[1];
    if (endpoint === 'first-operator') {
      setup.reads += 1;
      return setup.answer ? setup.answer(route) : route.fulfill({ json: { open: setup.open } });
    }
    if (endpoint === 'providers') return route.fulfill({ json: { providers: signedIn ? [{ connection_id: id(6), issuer: 'https://accounts.google.com' }] : [] } });
    if (endpoint === 'logout') { session.on = false; return route.fulfill({ json: { status: 'ok' } }); }
    if (session.on && endpoint === 'session') return route.fulfill({ json: { user_id: USER.user_id, email: USER.display_email, email_authority: 'profile',
      email_verifier: 'https://accounts.google.com', expires_at_utc: '2099-01-01T00:00:00Z', operator_scope: 'none', connection_id: id(6), operator_available: false } });
    if (session.on && endpoint === 'access') return route.fulfill({ json: { user_id: USER.user_id, operator: false, expires_at_utc: '2099-01-01T00:00:00Z',
      scopes: { actions: [], capability_flags: [], operator_scope: 'none' }, users: [], service_accounts: [], agents: [], credentials: [], groups: [], memberships: [],
      projects: [], space_projects: [], grants: [], spaces: [], personal_spaces: [], providers: [], delegated_reductions_available: false } });
    return route.fulfill({ status: 401, json: { error: 'control_authority' } });
  });
  const calls = [];
  await page.route(`${ORIGIN}/api/auth17/native/**`, route => {
    const request = route.request();
    const name = new URL(request.url()).pathname.split('/native/')[1];
    const body = request.postDataJSON();
    calls.push({ name, body, authorization: request.headers().authorization });
    if (name === 'user-lookups') {
      const found = users[body.email];
      if (typeof found === 'number') return route.fulfill({ status: found, json: { error: 'control_authority' } });
      if (found === 'ambiguous') return route.fulfill({ status: 409, json: { status: 'ambiguous', error: 'lookup_ambiguous', count: 2, trust_domain_ids: [id(2), id(3)] } });
      return found ? route.fulfill({ json: { status: 'found', user: found } })
        : route.fulfill({ status: 404, json: { status: 'not_found', error: 'lookup_not_found' } });
    }
    if (name === 'deployment-grants') { if (closeOnGrant) setup.open = false; return route.fulfill({ json: { status: 'committed' } }); }
    return route.fulfill({ status: 404, json: {} });
  });
  calls.setup = setup;
  return calls;
}

// The page is reached by its address, with or without a session in this browser, and reads no session.
async function open(page) {
  await page.goto(`${ORIGIN}/#/first-operator`);
  await expect(page.getByRole('heading', { name: 'Assign the first operator', level: 1 })).toBeVisible();
  const form = page.getByRole('form', { name: 'Assign the first operator' });
  await expect(form).toBeVisible();
  return form;
}

// Same measure as admin_google_setup_1572.spec.mjs: 32/40px controls extend to a 44px hit region.
async function touchTargets(page, scope) {
  const small = await scope.locator(':is(button, input:not([type=hidden]), a[href])').evaluateAll(nodes => nodes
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
  test(`${viewport.width} ${theme}: lookup shows the exact identity before an explicit grant`, async ({ page }) => {
    await page.setViewportSize(viewport);
    const failures = [];
    page.on('pageerror', failure => failures.push(failure.message));
    const calls = await portal(page, theme, { [USER.display_email]: USER });
    const section = await open(page);
    await page.locator('html').evaluate((node, value) => node.setAttribute('data-hm-theme', value), theme);
    await section.getByLabel('Bootstrap credential').fill('bootstrap-secret');
    await section.getByLabel('User email', { exact: true }).fill(USER.display_email);
    await section.getByRole('button', { name: 'Find user', exact: true }).click();
    await expect(section.getByLabel('Matching user')).toContainText(USER.user_id);
    await expect(section.getByLabel('Matching user')).toContainText(USER.display_email);
    expect(calls.map(c => c.name)).toEqual(['user-lookups']);  // the lookup grants nothing
    expect(calls[0].body).toEqual({ email: USER.display_email });
    expect(calls[0].authorization).toBe('Bearer bootstrap-secret');
    expect(await page.evaluate(() => [document.documentElement.scrollWidth, innerWidth])).toEqual([viewport.width, viewport.width]);
    const output = path.join(ROOT, '.artifacts/first-operator-1608'); fs.mkdirSync(output, { recursive: true });
    await touchTargets(page, section);
    await section.scrollIntoViewIfNeeded();
    await page.screenshot({ path: path.join(output, `lookup-${viewport.width}-${theme}.png`), animations: 'disabled' });
    await section.getByRole('button', { name: `Grant operator to ${USER.display_email}`, exact: true }).click();
    await expect(section).toContainText('Operator grant recorded. Sign in with that account.');
    // #1731: no preparation round trip; the client generates the request ID once.
    expect(calls.map(c => c.name)).toEqual(['user-lookups', 'deployment-grants']);
    expect(calls[1].body).toEqual({ parent_request_id: expect.stringMatching(/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/),
      action: { target_kind: 'user', target_id: USER.user_id, purpose: 'first deployment operator' } });
    await expect(section.getByLabel('Bootstrap credential')).toHaveValue('');
    expect(failures).toEqual([]);
  });
}

test('missing, ambiguous and inactive users offer no grant', async ({ page }) => {
  const calls = await portal(page, 'light', {
    'gone@example.org': undefined, 'dup@example.org': 'ambiguous',
    'off@example.org': { ...USER, display_email: 'off@example.org', user_status: 'suspended', eligible: false },
    'op@example.org': { ...USER, display_email: 'op@example.org', deployment_operator: true },
    'unauthenticated@example.org': 401, 'forbidden@example.org': 403,
  });
  // The member's button, read from the sign-in page: the refusal must name it by its exact label.
  await page.goto(`${ORIGIN}/`);
  const member = (await page.getByRole('button', { name: /^First time here/ }).textContent()).trim();
  expect(member).toBe('First time here? Set up your account');
  const section = await open(page);
  // #3323: the field says who holds the value, so a member can tell it is not for them.
  await expect(section.getByLabel('Bootstrap credential')).toHaveAccessibleDescription(/Held by the person who deployed this server; members do not have one\./);
  await section.getByLabel('Bootstrap credential').fill('bootstrap-secret');
  const find = async email => {
    await section.getByLabel('User email', { exact: true }).fill(email);
    await section.getByRole('button', { name: 'Find user', exact: true }).click();
  };
  await find('gone@example.org');
  await expect(section).toContainText('No user has this email');
  await find('dup@example.org');
  await expect(section).toContainText(`${id(2)}, ${id(3)}`);
  await find('off@example.org');
  await expect(section).toContainText('not active, so no grant is possible');
  await find('op@example.org');
  await expect(section).toContainText('already holds the operator capability');
  // #3323: a refused credential (a member's setup access pasted here, say) is explained in plain words.
  for (const email of ['unauthenticated@example.org', 'forbidden@example.org']) {
    await find(email);
    await expect(section).toContainText('This is not a valid operator bootstrap credential: it may be wrong or expired.');
    await expect(section).toContainText(`If you received a setup access to create your account, go to the sign-in page and use “${member}”.`);
    await expect(section).not.toContainText(/finite/i);
  }
  await expect(section.getByRole('button', { name: /^Grant operator/ })).toHaveCount(0);
  expect(calls.every(c => c.name === 'user-lookups')).toBe(true);
});

// #3323: the page opens only while the server says no usable operator exists. The answer is read when the page
// loads and again after a grant; the sign-in card is never involved.
const noForm = async page => {
  await expect(page.getByRole('form')).toHaveCount(0);
  await expect(page.locator('input:not([type=hidden]), textarea, select')).toHaveCount(0);
  await expect(page.getByRole('button', { name: /Find user|Grant operator/ })).toHaveCount(0);
};

test('open: the note and the form are shown, after one read of the server and no session read', async ({ page }) => {
  const calls = await portal(page, 'light', {});
  const requests = [];
  page.on('request', request => requests.push(new URL(request.url()).pathname));
  const form = await open(page);
  await expect(page.getByText('Sign-in providers are configured by the deployment operator in the OIDC connections file.')).toBeVisible();
  await expect(form.getByLabel('Bootstrap credential')).toBeVisible();
  expect(calls.setup.reads).toBe(1);
  expect(requests.filter(route => route.startsWith('/api/auth17/browser/'))).toEqual(['/api/auth17/browser/first-operator']);
  // Nothing on this page leads to a sign-in the person did not ask for.
  await expect(page.getByRole('link', { name: 'Back to sign-in' })).toHaveCount(0);
});

test('closed on load: no form field, a neutral message and the way back to sign-in', async ({ page }) => {
  const calls = await portal(page, 'light', {});
  calls.setup.open = false;
  await page.goto(`${ORIGIN}/#/first-operator`);
  await expect(page.getByRole('heading', { name: 'Assign the first operator', level: 1 })).toBeVisible();
  await expect(page.getByText('An operator has already been assigned, so this page no longer offers the form.')).toBeVisible();
  await noForm(page);
  expect(calls.setup.reads).toBe(1);
  await page.getByRole('link', { name: 'Back to sign-in' }).click();
  await expect(page.getByRole('button', { name: 'First time here? Set up your account' })).toBeVisible();
  await expect(page.getByRole('form', { name: 'Assign the first operator' })).toHaveCount(0);
});

test('closed immediately after a grant: the form is gone, the result is shown and focused, the page re-reads', async ({ page }) => {
  const calls = await portal(page, 'light', { [USER.display_email]: USER }, false, { closeOnGrant: true });
  const form = await open(page);
  await form.getByLabel('Bootstrap credential').fill('bootstrap-secret');
  await form.getByLabel('User email', { exact: true }).fill(USER.display_email);
  await form.getByRole('button', { name: 'Find user', exact: true }).click();
  await form.getByRole('button', { name: `Grant operator to ${USER.display_email}`, exact: true }).click();
  const result = page.locator('.hm-operator-outcome');
  await expect(result).toContainText('Operator grant recorded. Sign in with that account.');
  await noForm(page);
  expect(calls.setup.reads).toBe(2);
  await expect(page.getByRole('link', { name: 'Back to sign-in' })).toBeVisible();
  // The focus left the removed button and the removed form for the result, with the design system's ring.
  await page.evaluate(() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(() => setTimeout(done, 100)))));
  await expect(result).toBeFocused();
  expect(calls.map(c => c.name)).toEqual(['user-lookups', 'deployment-grants']);
});

// A read that fails shows no form: the page cannot tell that setup is open, so it does not offer it.
const failures = {
  'a 503': route => route.fulfill({ status: 503, json: { error: 'auth_runtime_state' } }),
  'a refusal': route => route.fulfill({ status: 403, json: { error: 'browser_auth_refused' } }),
  'a body that is not JSON': route => route.fulfill({ status: 200, contentType: 'text/plain', body: 'open' }),
  'a body of another shape': route => route.fulfill({ json: { open: 'yes' } }),
  'an answer that carries more than the one fact': route => route.fulfill({ json: { open: true, operators: 1 } }),
  'no network': route => route.abort('connectionrefused'),
};
for (const [name, answer] of Object.entries(failures)) {
  test(`read failure, ${name}: no form, a status message and a retry that recovers`, async ({ page }) => {
    const calls = await portal(page, 'light', {});
    calls.setup.answer = answer;
    await page.goto(`${ORIGIN}/#/first-operator`);
    await expect(page.getByText('Setup status unavailable')).toBeVisible();
    await noForm(page);
    const retry = page.getByRole('button', { name: 'Retry', exact: true });
    // The server answers again: the form comes back, and the focus goes to it, not to the body.
    calls.setup.answer = null;
    await retry.focus();
    await retry.press('Enter');
    await expect(page.getByRole('form', { name: 'Assign the first operator' })).toBeVisible();
    await page.evaluate(() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(() => setTimeout(done, 100)))));
    await expect(page.getByLabel('Bootstrap credential')).toBeFocused();
    expect(calls.setup.reads).toBe(2);
  });
}

test('read failure, no answer in time: no form and a retry', async ({ page }) => {
  const calls = await portal(page, 'light', {});
  calls.setup.answer = () => new Promise(() => {});
  await page.goto(`${ORIGIN}/#/first-operator`);
  await expect(page.getByText('Checking whether first-operator setup is open…')).toBeVisible();
  await noForm(page);
  await expect(page.getByText('Setup status unavailable')).toBeVisible({ timeout: 15000 });
  await noForm(page);
  await expect(page.getByRole('button', { name: 'Retry', exact: true })).toBeVisible();
});

test('a retry that finds setup closed shows the neutral message with the focus on it', async ({ page }) => {
  const calls = await portal(page, 'light', {});
  calls.setup.answer = failures['a 503'];
  await page.goto(`${ORIGIN}/#/first-operator`);
  const retry = page.getByRole('button', { name: 'Retry', exact: true });
  await expect(retry).toBeVisible();
  calls.setup.answer = null;
  calls.setup.open = false;
  await retry.press('Enter');
  await expect(page.getByText('An operator has already been assigned')).toBeVisible();
  await page.evaluate(() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(() => setTimeout(done, 100)))));
  await expect(page.locator('.hm-operator-outcome')).toBeFocused();
  await noForm(page);
});

test('a grant whose answer cannot be read leaves no form and says so', async ({ page }) => {
  const calls = await portal(page, 'light', { [USER.display_email]: USER });
  const form = await open(page);
  await form.getByLabel('Bootstrap credential').fill('bootstrap-secret');
  await form.getByLabel('User email', { exact: true }).fill(USER.display_email);
  await form.getByRole('button', { name: 'Find user', exact: true }).click();
  calls.setup.answer = failures['a 503'];
  await form.getByRole('button', { name: `Grant operator to ${USER.display_email}`, exact: true }).click();
  await expect(page.getByText('Setup status unavailable')).toBeVisible();
  await expect(page.getByText('Operator grant recorded. Sign in with that account.')).toBeVisible();
  await noForm(page);
});

// #3329: Chromium moves the focus off a disabled control at a rendering step, so the loss is awaited while a
// request is held, and the focus is read two frames after it has settled.
const focusLost = page => expect.poll(() => page.evaluate(() => document.activeElement === document.body)).toBe(true);
async function expectFocus(page, target) {
  await page.evaluate(() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(() => setTimeout(done, 100)))));
  expect(await page.evaluate(() => document.activeElement === document.body)).toBe(false);
  await expect(target).toBeFocused();
  await expect(target).toBeVisible();
}

test('keyboard focus lands on a visible target after each lookup and grant', async ({ page }) => {
  const calls = await portal(page, 'light', { 'refused@example.org': 403, [USER.display_email]: USER });
  // Every native response is held until answered; the first grant is not confirmed.
  let release, gate, grants = 0;
  const hold = () => { gate = new Promise(resolve => { release = resolve; }); };
  hold();
  await page.route(`${ORIGIN}/api/auth17/native/**`, async route => {
    await gate;
    if (route.request().url().endsWith('deployment-grants') && ++grants === 1) return route.fulfill({ status: 503, json: {} });
    return route.fallback();
  });
  const section = await open(page);
  await section.getByLabel('Bootstrap credential').fill('bootstrap-secret');
  const email = section.getByLabel('User email', { exact: true });
  const find = section.getByRole('button', { name: 'Find user', exact: true });
  const grant = section.getByRole('button', { name: `Grant operator to ${USER.display_email}`, exact: true });
  const outcome = section.locator('.hm-operator-outcome');
  // Press Enter on a control, wait until the pending state has taken the focus, then let the server answer.
  const act = async (control, answered) => {
    hold();
    await control.press('Enter');
    await focusLost(page);
    release();
    await expect(section).toContainText(answered);
  };

  // Lookups: refused and not found, by Enter on the button; found, by Enter inside a field.
  await email.fill('refused@example.org');
  await act(find, 'This is not a valid operator bootstrap credential');
  await expectFocus(page, find);
  await email.fill('gone@example.org');
  await act(find, 'No user has this email');
  await expectFocus(page, find);
  await email.fill(USER.display_email);
  await act(email, USER.user_id);
  await expectFocus(page, find);

  // A focus the person moved elsewhere while the request ran is not taken back.
  const elsewhere = page.locator('#elsewhere');
  await page.evaluate(() => { const link = document.createElement('a'); link.id = 'elsewhere'; link.href = '#/first-operator'; link.textContent = 'elsewhere'; document.body.append(link); });
  hold();
  await find.press('Enter');
  await focusLost(page);
  await elsewhere.focus();
  release();
  await expect(grant).toBeVisible();
  await expectFocus(page, elsewhere);

  // Grant not confirmed: back on the grant button.
  await act(grant, 'The grant was not confirmed.');
  await expectFocus(page, grant);

  // Granted: the button is gone, so the focus lands on the result, with a visible ring.
  await act(grant, 'Operator grant recorded. Sign in with that account.');
  await expect(grant).toHaveCount(0);
  await expect(outcome).toContainText('Operator grant recorded.');
  await expectFocus(page, outcome);
  // The design system's focus colour, not another stylesheet's default ring.
  expect(await outcome.evaluate(node => {
    const probe = node.appendChild(document.createElement('i'));
    probe.style.color = 'var(--hm-color-border-focused)';
    const token = getComputedStyle(probe).color;
    probe.remove();
    const ring = getComputedStyle(node);
    return [ring.outlineStyle, ring.outlineColor === token];
  })).toEqual(['solid', true]);
  expect(calls.map(c => c.name)).toEqual(['user-lookups', 'user-lookups', 'user-lookups', 'user-lookups', 'deployment-grants']);
});

test('a just-admitted user already signed in in this browser can still be assigned', async ({ page }) => {
  const calls = await portal(page, 'light', { [USER.display_email]: USER }, true);
  const requests = [];
  page.on('request', request => requests.push(new URL(request.url()).pathname));
  const section = await open(page);
  await section.getByLabel('Bootstrap credential').fill('bootstrap-secret');
  await section.getByLabel('User email', { exact: true }).fill(USER.display_email);
  await section.getByRole('button', { name: 'Find user', exact: true }).click();
  await section.getByRole('button', { name: `Grant operator to ${USER.display_email}`, exact: true }).click();
  await expect(section).toContainText('Operator grant recorded. Sign in with that account.');
  expect(calls.map(c => c.name)).toEqual(['user-lookups', 'deployment-grants']);
  // The page has no session of its own: it never reads, resumes or ends the one this browser holds.
  expect(requests.filter(route => route.startsWith('/api/auth17/browser/') && !route.endsWith('/first-operator'))).toEqual([]);
});
