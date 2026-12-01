// Focused author proof: the real shared session, policy handler, producer,
// queue and conditional storage. Only static assets use the reviewed disk build.
import { chromium, expect } from '@playwright/test';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../../..');
let input = ''; for await (const chunk of process.stdin) input += chunk;
const { upstream, delivery, now } = JSON.parse(input);
const origin = 'https://memory.example', evidence = path.join(root, '.artifacts/1649/browser');
fs.mkdirSync(evidence, { recursive: true });
const browser = await chromium.launch({ headless: true });
const context = await browser.newContext({ viewport: { width: 1440, height: 900 } });
const results = [], errors = [];
try {
  await context.addCookies([
    { name: '__Host-hivemind_session', value: delivery.cookie, url: origin, secure: true, httpOnly: true, sameSite: 'Strict' },
    { name: '__Host-hivemind_csrf', value: delivery.csrf, url: origin, secure: true, sameSite: 'Strict' },
  ]);
  const page = await context.newPage(); page.on('pageerror', e => errors.push(e.message));
  await page.clock.install({ time: new Date(now) });
  await page.route(origin + '/**', async route => {
    const request = route.request(), url = new URL(request.url());
    if (url.pathname.startsWith('/api/')) {
      const response = await route.fetch({ url: upstream + url.pathname + url.search, headers: { ...await request.allHeaders(), host: 'memory.example' }, maxRedirects: 0 });
      if (url.pathname === '/api/tool') {
        const tool = request.postDataJSON()?.tool;
        if (['space_auto_consolidation', 'space_info'].includes(tool)) {
          const result = await response.json();
          results.push({ tool, status: response.status(), result: tool === 'space_info' ? result.automatic_consolidation : result });
        }
      }
      return route.fulfill({ response });
    }
    if (url.pathname === '/health') return route.fulfill({ json: { status: 'ok', version: '1.7.0' } });
    const relative = url.pathname === '/' ? 'admin-react.html' : url.pathname.replace(/^\/static\//, '');
    const file = path.resolve(root, 'src/live_mem/static', relative), base = path.join(root, 'src/live_mem/static') + path.sep;
    if (!file.startsWith(base) || !fs.existsSync(file) || !fs.statSync(file).isFile()) return route.fulfill({ status: 404, body: '' });
    const types = { '.html': 'text/html', '.js': 'text/javascript', '.css': 'text/css', '.svg': 'image/svg+xml', '.woff2': 'font/woff2' };
    return route.fulfill({ body: fs.readFileSync(file), contentType: types[path.extname(file)] || 'application/octet-stream' });
  });
  await page.goto(origin + '/#/spaces/ordinary/settings');
  const save = page.getByRole('button', { name: 'Save overrides', exact: true });
  await expect(save).toBeEnabled();
  await page.getByRole('combobox', { name: 'Policy', exact: true }).click();
  await page.getByRole('option', { name: 'Set override', exact: true }).click();
  await page.getByRole('textbox', { name: 'Eligible notes', exact: true }).fill('0'); await save.click();
  await expect(page.getByText('Automatic execution is disabled.', { exact: true })).toBeVisible();
  await page.getByRole('combobox', { name: 'Policy', exact: true }).click();
  await page.getByRole('option', { name: 'Inherit global', exact: true }).click(); await save.click();
  await expect(page.getByRole('textbox', { name: 'Eligible notes', exact: true })).toHaveValue('50');
  await expect(page.getByRole('tabpanel', { name: 'Settings' }).getByText(/Automatic work is paused: its finite budget/)).toBeVisible();
  await expect(page.getByText(/64 tickets available · at least 342 required/)).toBeVisible();
  await page.reload();
  await expect(page.getByRole('tabpanel', { name: 'Settings' }).getByText(/Automatic work is paused: its finite budget/)).toBeVisible();
  await page.getByRole('combobox', { name: 'Policy', exact: true }).click();
  await page.getByRole('option', { name: 'Set override', exact: true }).click();
  await page.getByRole('textbox', { name: 'Eligible notes', exact: true }).fill('2'); await save.click();
  // Admission can already be running when the save refresh arrives. Assert
  // the stable saved policy, then observe its actual durable outcome below.
  await expect(page.getByText(/Effective threshold: 2 notes/)).toBeVisible();
  // Bounded author observation through the existing Refresh action. The UI
  // itself does not poll, retry a save or launch consolidation.
  await expect(async () => {
    await page.getByRole('button', { name: 'Refresh', exact: true }).click();
    await expect(page.getByText(/Last automatic result: ok · 2 notes processed/)).toBeVisible({ timeout: 1000 });
  }).toPass({ timeout: 20000 });
  await page.reload();
  await expect(page.getByText(/Last automatic result: ok · 2 notes processed/)).toBeVisible();
  await page.screenshot({ path: path.join(evidence, 'native-automatic-result.png'), fullPage: true });
  expect(results.filter(r => r.tool === 'space_auto_consolidation').map(r => r.result.threshold)).toEqual([0, 50, 2]);
  expect(results.filter(r => r.tool === 'space_auto_consolidation').every(r => r.status === 200 && r.result.status === 'ok')).toBe(true);
  expect(errors).toEqual([]);
  fs.writeFileSync(path.join(evidence, 'results.json'), JSON.stringify({ results, errors }, null, 2) + '\n');
  console.log('Native automatic Browser: one session, disable/default/threshold, actual producer and durable two-note result after reload verified.');
} finally { await context.close(); await browser.close(); }
