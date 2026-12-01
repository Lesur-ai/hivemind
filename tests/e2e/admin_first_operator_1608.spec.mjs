// #1608 changed-UI evidence: the first-operator lookup-to-grant control on the real
// built Portal. The native contract is exercised by tests/test_auth_lifecycle_surface.py.
import fs from 'node:fs';
import path from 'node:path';
import { test, expect } from '@playwright/test';
import { ORIGIN, ROOT, routePortal } from './fixtures/portal-634.mjs';

const ENTRY = fs.readFileSync(path.join(ROOT, 'src/live_mem/static/admin-react.html'), 'utf8');
const id = n => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`;
const views = [{ width: 1440, height: 900 }, { width: 768, height: 1024 }, { width: 390, height: 844 }];
const USER = { user_id: id(7), display_email: 'new.operator@example.org', trust_domain_id: id(2), user_status: 'active', eligible: true, deployment_operator: false };

async function portal(page, theme, users, signedIn = false) {
  // `session.on`: the browser session the server holds; a confirmed sign-out ends it.
  const session = { on: signedIn };
  await routePortal(page);
  await page.route(`${ORIGIN}/`, route => route.fulfill({ contentType: 'text/html', body: ENTRY }));
  await page.route(`${ORIGIN}/api/spaces`, route => route.fulfill({ status: 401, json: {} }));
  await page.addInitScript(value => localStorage.setItem('hivemind.portal.theme', value), theme);
  await page.route(`${ORIGIN}/api/auth17/browser/**`, route => {
    const endpoint = new URL(route.request().url()).pathname.split('/browser/')[1];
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
      if (found === 'ambiguous') return route.fulfill({ status: 409, json: { status: 'ambiguous', error: 'lookup_ambiguous', count: 2, trust_domain_ids: [id(2), id(3)] } });
      return found ? route.fulfill({ json: { status: 'found', user: found } })
        : route.fulfill({ status: 404, json: { status: 'not_found', error: 'lookup_not_found' } });
    }
    if (name === 'deployment-grants') return route.fulfill({ json: { status: 'committed' } });
    return route.fulfill({ status: 404, json: {} });
  });
  return calls;
}

async function open(page, signedIn = false) {
  await page.goto(`${ORIGIN}/`);
  // #1593/#1682: a signed-in person is in the Portal and never sees the sign-in card. The first-time setup
  // lives on that card, so they sign out to reach it; the account they just created stays assignable.
  if (signedIn) {
    await expect(page.locator('#loginOverlay')).toHaveClass(/hidden/);
    if (!await page.locator('#logoutBtn').isVisible()) await page.getByRole('button', { name: 'Menu', exact: true }).first().click();
    await page.locator('#logoutBtn').click();
  }
  // One First-time setup entry holds where providers are configured and the first operator; open by default
  // only when no provider is configured.
  const setup = page.getByRole('button', { name: 'First-time setup', exact: true });
  await expect(setup).toBeVisible();
  if (await setup.getAttribute('aria-expanded') !== 'true') await setup.click();
  await page.getByRole('button', { name: 'Assign the first operator', exact: true }).click();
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
  });
  const section = await open(page);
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
  await expect(section.getByRole('button', { name: /^Grant operator/ })).toHaveCount(0);
  expect(calls.every(c => c.name === 'user-lookups')).toBe(true);
});

test('a just-admitted user already signed in in this browser can still be assigned', async ({ page }) => {
  const calls = await portal(page, 'light', { [USER.display_email]: USER }, true);
  const section = await open(page, true);
  await section.getByLabel('Bootstrap credential').fill('bootstrap-secret');
  await section.getByLabel('User email', { exact: true }).fill(USER.display_email);
  await section.getByRole('button', { name: 'Find user', exact: true }).click();
  await section.getByRole('button', { name: `Grant operator to ${USER.display_email}`, exact: true }).click();
  await expect(section).toContainText('Operator grant recorded. Sign in with that account.');
  expect(calls.map(c => c.name)).toEqual(['user-lookups', 'deployment-grants']);
});
