// Author proof: compiled product, real Core browser/local/native handlers and
// B1 journal. Only IdP network, time and unrelated public health are controlled.
import { chromium, expect } from '@playwright/test';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { smallTouchTargets } from './portal-entry.mjs';
const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../../..');
let input = ''; for await (const chunk of process.stdin) input += chunk;
const cfg = JSON.parse(input), origin = 'https://memory.example';
const evidence = path.join(root, '.artifacts/session-1660', cfg.method);
fs.mkdirSync(evidence, { recursive: true });
const proof = async (name, data = {}) => {
  const response = await fetch(`${cfg.upstream}/__proof/${name}`, { method: 'POST', body: JSON.stringify(data) });
  if (!response.ok) throw Error(`proof ${name} ${response.status}`);
  return response.json();
};
let browser, context, page, offline = false, now = cfg.now, stage = 'start';
const requests = [], errors = [];
async function open(saved) {
  browser = await chromium.launch({ headless: true });
  context = await browser.newContext({ storageState: saved, viewport: { width: 1440, height: 900 } });
  await context.route('https://id.example/**', async route => {
    const state = new URL(route.request().url()).searchParams.get('state');
    await proof('oidc', { state });
    return route.fulfill({ contentType: 'text/html', body: `<script>location.replace(${JSON.stringify(`${origin}/callback?state=${encodeURIComponent(state)}&code=browser-code`)})</script>` });
  });
  await context.route(origin + '/**', async route => {
    const request = route.request(), url = new URL(request.url());
    if (url.pathname.startsWith('/api/') || url.pathname === '/callback') {
      if (offline && url.pathname.endsWith('/session')) return route.abort('failed');
      const response = await route.fetch({ url: cfg.upstream + url.pathname + url.search,
        headers: { ...await request.allHeaders(), host: 'memory.example' }, maxRedirects: 0 });
      requests.push({ path: url.pathname, method: request.method(), status: response.status(),
        ...(url.pathname === '/api/tool' ? { tool: request.postDataJSON()?.tool } : {}) });
      if (url.pathname === '/callback' && response.status() === 303) {
        // Intercepted redirect chains bypass Playwright routing. Preserve the
        // real callback cookies; an HTML navigation re-enters the same entry.
        const headers = { ...response.headers() }; delete headers.location; delete headers['content-length'];
        return route.fulfill({ response, status: 200, headers, contentType: 'text/html',
          body: `<script>location.replace(${JSON.stringify(origin + response.headers().location)})</script>` });
      }
      return route.fulfill({ response });
    }
    if (url.pathname === '/health') return route.fulfill({ json: { status: 'ok', version: '1.7.0' } });
    const relative = ['/'].includes(url.pathname) ? 'admin-react.html' : url.pathname.replace(/^\/static\//, '');
    const file = path.resolve(root, 'src/live_mem/static', relative), base = path.join(root, 'src/live_mem/static') + path.sep;
    if (!file.startsWith(base) || !fs.existsSync(file) || !fs.statSync(file).isFile()) return route.fulfill({ status: 404, body: '' });
    const types = { '.html': 'text/html', '.js': 'text/javascript', '.css': 'text/css', '.svg': 'image/svg+xml', '.woff2': 'font/woff2' };
    return route.fulfill({ body: fs.readFileSync(file), contentType: types[path.extname(file)] || 'application/octet-stream' });
  });
  page = await context.newPage();
  page.on('pageerror', error => errors.push(error.message));
  page.on('requestfailed', r => requests.push({ failed: new URL(r.url()).pathname, reason: r.failure()?.errorText }));
  await page.clock.install({ time: new Date(now) });
}
async function tick(seconds) {
  const value = await proof('clock', { seconds }); now = value.now;
  let remaining = seconds;
  while (remaining > 0) { const step = Math.min(remaining, 7 * 86400); await page.clock.fastForward(step * 1000); remaining -= step; }
  // Long clock leaps may abort an in-flight timed probe. Reconcile the return
  // after all leaps, with no further time jump racing its transport timeout.
  await page.evaluate(() => document.dispatchEvent(new Event('visibilitychange')));
  return value;
}
try {
  await open();
  await page.goto(origin + '/#/spaces/ordinary/settings');
  if (cfg.method === 'local') {
    // Wait for this fixture's startup options to render before filling the
    // uncontrolled form; the initial provider response can replace its fields.
    await expect(page.locator('form').filter({ has: page.locator(`input[name=connection_id][value="${cfg.connection_id}"]`) })).toBeVisible();
    await page.getByRole('textbox', { name: 'Email', exact: true }).fill('local@example.org');
    await page.getByLabel('Password', { exact: true }).fill('A personal test password 1597');
    await page.getByRole('button', { name: 'Sign in with email', exact: true }).click();
    await page.getByLabel('Authenticator code', { exact: true }).fill(cfg.code);
    await page.getByRole('button', { name: 'Continue', exact: true }).click();
  } else {
    await page.locator('form').filter({ has: page.locator(`input[name=connection_id][value="${cfg.connection_id}"]`) }).getByRole('button', { name: /Continue with/ }).click();
  }
  await expect(page.getByRole('heading', { name: 'Consolidation rules', exact: true })).toBeVisible();
  expect(await page.locator('body').innerText()).not.toMatch(/session ends/i);
  const first = (await proof('state')).sessions[0];
  // Passive polling/visible tabs and nine hours of controlled time do not renew.
  stage = 'nine-hours'; await tick(9 * 3600);
  for (let n = 0; n < 3; n++) await page.evaluate(() => fetch('/api/auth17/browser/session'));
  expect((await proof('state')).sessions[0].expires_at_utc).toBe(first.expires_at_utc);
  await page.getByRole('button', { name: 'Edit description', exact: true }).click();
  await page.getByRole('textbox', { name: 'Space description', exact: true }).fill('Draft survives reauthentication');
  await expect.poll(async () => (await proof('state')).sessions[0].expires_at_utc).not.toBe(first.expires_at_utc);
  expect((await proof('state')).sessions[0].cap).toBe(first.cap);
  // A real browser process restart uses persistent cookie expiry, not a session cookie.
  stage = 'browser-restart'; const saved = await context.storageState();
  expect(saved.cookies.find(c => c.name === '__Host-hivemind_session').expires).toBeGreaterThan(0);
  await browser.close();
  await open(saved);
  await page.goto(origin + '/#/spaces/ordinary/settings');
  await expect(page.getByRole('heading', { name: 'Consolidation rules', exact: true })).toBeVisible();
  // sessionStorage is tab-scoped; browser restart need only preserve sign-in.
  // Recreate the supported draft for the unavoidable reauthentication proof.
  await page.getByRole('button', { name: 'Edit description', exact: true }).click();
  await page.getByRole('textbox', { name: 'Space description', exact: true }).fill('Draft survives reauthentication');
  stage = 'offline'; offline = true;
  await page.evaluate(() => document.dispatchEvent(new Event('visibilitychange')));
  await expect(page.getByRole('textbox', { name: 'Space description', exact: true })).toBeVisible();
  await expect(page.getByText('Connection unavailable. Your sign-in has not been checked. Retry when connected.', { exact: true })).toBeVisible();
  offline = false;
  // True inactivity expires; neither an idle tab nor polling extends the window.
  stage = 'expiry'; const clock = await tick(31 * 86400);
  await expect(page.getByText('Your session has ended. Sign in again.').locator('visible=true')).toHaveCount(1);
  if (cfg.method === 'local') {
    await page.getByRole('textbox', { name: 'Email', exact: true }).fill('local@example.org');
    await page.getByLabel('Password', { exact: true }).fill('A personal test password 1597');
    await page.getByRole('button', { name: 'Sign in with email', exact: true }).click();
    await page.getByLabel('Authenticator code', { exact: true }).fill(clock.code);
    await page.getByRole('button', { name: 'Continue', exact: true }).click();
  } else {
    await page.locator('form').filter({ has: page.locator(`input[name=connection_id][value="${cfg.connection_id}"]`) }).getByRole('button', { name: /Continue with/ }).click();
  }
  stage = 'draft-restored'; await expect(page.getByRole('textbox', { name: 'Space description', exact: true })).toHaveValue('Draft survives reauthentication');
  expect(page.url()).toContain('/spaces/ordinary/settings');
  // Reauthentication did not submit any mutation. User must explicitly Save.
  expect(requests.filter(r => ['space_update', 'space_update_rules', 'bank_write', 'mid_write'].includes(r.tool))).toEqual([]);
  await page.getByRole('button', { name: 'Cancel', exact: true }).click();
  stage = 'absolute-cap';
  await page.getByRole('button', { name: 'Edit description', exact: true }).click();
  const capped = (await proof('state')).sessions.at(-1);
  for (let leap = 0; leap < 3; leap++) {
    await tick(29 * 86400);
    await page.getByRole('textbox', { name: 'Space description', exact: true }).fill('Work at the absolute cap ' + leap);
    await expect.poll(async () => (await proof('state')).sessions.at(-1).expires_at_utc).toBe(
      new Date(Math.min(Date.parse(now) + 30 * 86400000, Date.parse(capped.cap))).toISOString().replace('Z', '000Z'));
    expect((await proof('state')).sessions.at(-1).cap).toBe(capped.cap);
  }
  const capClock = await tick(3 * 86400);
  await expect(page.getByText('Your session has ended. Sign in again.').locator('visible=true')).toHaveCount(1);
  if (cfg.method === 'local') {
    await page.getByRole('textbox', { name: 'Email', exact: true }).fill('local@example.org');
    await page.getByLabel('Password', { exact: true }).fill('A personal test password 1597');
    await page.getByRole('button', { name: 'Sign in with email', exact: true }).click();
    await page.getByLabel('Authenticator code', { exact: true }).fill(capClock.code);
    await page.getByRole('button', { name: 'Continue', exact: true }).click();
  } else {
    await page.locator('form').filter({ has: page.locator(`input[name=connection_id][value="${cfg.connection_id}"]`) }).getByRole('button', { name: /Continue with/ }).click();
  }
  await expect(page.getByRole('textbox', { name: 'Space description', exact: true })).toHaveValue('Work at the absolute cap 2');
  await page.getByRole('button', { name: 'Cancel', exact: true }).click();
  await proof('target-login');
  expect((await proof('state')).target_active).toBe(1);
  // Changed account and Users controls follow the accepted Dashboard geometry.
  stage = 'account'; await page.evaluate(() => document.dispatchEvent(new CustomEvent('portal:identity-access')));
  await expect(page.getByRole('button', { name: 'Sign out of all sessions', exact: true })).toBeVisible();
  for (const [width, height] of [[1440,900], [768,1024], [390,844]]) for (const theme of ['light', 'dark']) {
    await page.setViewportSize({ width, height });
    await page.evaluate(value => { document.documentElement.dataset.hmTheme = value; }, theme);
    await page.screenshot({ path: path.join(evidence, `account-${width}-${theme}.png`), fullPage: true });
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
    expect(await smallTouchTargets(page, 'button:has-text("Sign out of all sessions")')).toEqual([]);
  }
  // Step-up itself is #1665's proof; this journey tests persistent-session revocation.
  await proof('confirm', { cookie: (await context.cookies(origin)).find(c => c.name === '__Host-hivemind_session').value });
  stage = 'users-revoke-all';
  await page.getByRole('tab', { name: 'Users', exact: true }).click();
  const targetRow = page.getByRole('row').filter({ hasText: 'target@example.org' });
  await expect(targetRow.getByRole('button', { name: 'End all sessions', exact: true })).toBeVisible();
  for (const [width, height] of [[1440,900], [768,1024], [390,844]]) for (const theme of ['light', 'dark']) {
    await page.setViewportSize({ width, height });
    await page.evaluate(value => { document.documentElement.dataset.hmTheme = value; }, theme);
    await targetRow.scrollIntoViewIfNeeded();
    await page.screenshot({ path: path.join(evidence, `users-${width}-${theme}.png`), fullPage: true });
    await targetRow.getByRole('button', { name: 'End all sessions', exact: true }).scrollIntoViewIfNeeded();
    await page.screenshot({ path: path.join(evidence, `users-actions-${width}-${theme}.png`), fullPage: true });
    expect(await smallTouchTargets(page, 'button:has-text("End all sessions")')).toEqual([]);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
  }
  await targetRow.getByRole('button', { name: 'End all sessions', exact: true }).click();
  await expect(page.getByRole('dialog')).toContainText('target@example.org');
  await page.screenshot({ path: path.join(evidence, 'revoke-confirmation.png'), fullPage: true });
  await page.getByRole('checkbox', { name: 'I understand the access and revocation consequences' }).check();
  await page.getByRole('button', { name: 'Confirm change', exact: true }).click();
  await expect.poll(async () => (await proof('state')).target_active).toBe(0);
  await expect(page.getByRole('dialog', { name: 'End all sessions', exact: true })).toHaveCount(0);
  // Let the DS exit animation remove its backdrop under the controlled clock.
  await page.clock.runFor(1000);
  stage = 'self-logout-all';
  await page.getByRole('button', { name: 'Sign out of all sessions', exact: true }).click();
  await expect(page.getByRole('textbox', { name: 'Email', exact: true })).toBeVisible();
  expect((await proof('state')).sessions).toHaveLength(0);
  expect(errors).toEqual([]);
  fs.writeFileSync(path.join(evidence, 'result.json'), JSON.stringify({ method: cfg.method, requests, errors, browser: browser.version(), scenarios: ['actual-login', 'passive-nine-hours', 'editing-renewal', 'browser-process-restart', 'offline-not-logout', 'inactivity-reauth', 'absolute-cap-reauth', 'same-user-draft', 'Users-revoke-all', 'logout-all'] }, null, 2));
} catch (error) {
  await page?.screenshot({ path: path.join(evidence, 'failure.png'), fullPage: true });
  console.error('STAGE', stage, 'URL', new URL(page.url()).origin + new URL(page.url()).pathname, JSON.stringify(requests.slice(-15)), JSON.stringify(await proof('state')), String(error).slice(0, 1200));
  throw Error('Browser proof failed at ' + stage);
} finally { await browser?.close(); }
