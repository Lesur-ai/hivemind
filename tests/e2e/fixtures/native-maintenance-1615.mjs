// Author-only proof against the real session/API/worker/commit owner.
// Only static assets and the unrelated public health summary are served here.
import { chromium, expect } from '@playwright/test';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../../..');
let input = '';
for await (const chunk of process.stdin) input += chunk;
const { upstream, delivery, now } = JSON.parse(input);
const origin = 'https://memory.example', evidence = path.join(root, '.artifacts/native-maintenance-1615/browser');
fs.mkdirSync(evidence, { recursive: true });
const browser = await chromium.launch({ headless: true });
const context = await browser.newContext();
const results = [], errors = [];
try {
  await context.addCookies([
    { name: '__Host-hivemind_session', value: delivery.cookie, url: origin, secure: true, httpOnly: true, sameSite: 'Strict' },
    { name: '__Host-hivemind_csrf', value: delivery.csrf, url: origin, secure: true, sameSite: 'Strict' },
  ]);
  const page = await context.newPage();
  page.on('pageerror', e => errors.push(e.message));
  await page.clock.install({ time: new Date(now) });
  await page.route(origin + '/**', async route => {
    const request = route.request(), url = new URL(request.url());
    if (url.pathname.startsWith('/api/')) {
      const response = await route.fetch({ url: upstream + url.pathname + url.search,
        headers: { ...await request.allHeaders(), host: 'memory.example' }, maxRedirects: 0 });
      if (url.pathname === '/api/tool') results.push({ tool: request.postDataJSON()?.tool, status: response.status(), result: await response.json() });
      return route.fulfill({ response });
    }
    if (url.pathname === '/health') return route.fulfill({ json: { status: 'ok', version: '1.7.0' } });
    const relative = url.pathname === '/' ? 'admin-react.html' : url.pathname.replace(/^\/static\//, '');
    const file = path.resolve(root, 'src/live_mem/static', relative), base = path.join(root, 'src/live_mem/static') + path.sep;
    if (!file.startsWith(base) || !fs.existsSync(file) || !fs.statSync(file).isFile()) return route.fulfill({ status: 404, body: '' });
    const types = { '.html': 'text/html', '.js': 'text/javascript', '.css': 'text/css', '.svg': 'image/svg+xml', '.woff2': 'font/woff2' };
    return route.fulfill({ body: fs.readFileSync(file), contentType: types[path.extname(file)] || 'application/octet-stream' });
  });
  const settings = async () => { await page.goto(origin + '/#/spaces/ordinary/settings'); await expect(page.getByRole('button', { name: 'Check size', exact: true })).toBeVisible(); };
  const close = () => page.getByRole('dialog').getByRole('button', { name: 'Close', exact: true }).last().click();
  await settings();
  await page.getByRole('button', { name: 'Check files', exact: true }).click();
  await expect(page.getByRole('dialog')).toContainText('1 files to move');
  await page.getByRole('button', { name: 'Apply repairs', exact: true }).click();
  await expect(page.getByRole('dialog')).toContainText('Maintenance complete');
  await page.screenshot({ path: path.join(evidence, 'repair.png'), fullPage: true });
  await close();
  await page.getByRole('button', { name: 'Check size', exact: true }).click();
  await expect(page.getByRole('button', { name: 'Compact bank', exact: true })).toBeVisible();
  await page.getByRole('button', { name: 'Compact bank', exact: true }).click();
  await expect(page.getByRole('dialog')).toContainText('Maintenance complete');
  await expect(page.getByRole('dialog')).toContainText('Retained preimage:');
  await page.screenshot({ path: path.join(evidence, 'compact.png'), fullPage: true });
  await close();
  await page.goto(origin + '/#/spaces/ordinary/memory/short');
  // #1943: a browser session's all-agent action names the waiting total when it is known.
  await page.getByRole('button', { name: /^Consolidate( \d+ notes?)?$/ }).click();
  await expect(page.getByRole('radio', { name: 'All agents', exact: true })).toBeChecked();
  await expect(page.getByRole('radio', { name: 'My notes', exact: true })).toHaveCount(0);
  await page.screenshot({ path: path.join(evidence, 'consolidation.png'), fullPage: false });
  await page.getByRole('dialog').getByRole('button', { name: 'Consolidate', exact: true }).click();
  await expect(page.getByRole('dialog')).toContainText(/Consolidation (running|queued)/);
  const job = results.findLast(r => ['bank_consolidate', 'mid_consolidate'].includes(r.tool)).result;
  // Bounded author proof of the actual status path; product polling is unchanged.
  let completed;
  await expect.poll(async () => {
    completed = await page.evaluate(async ({ job, csrf }) => (await fetch('/api/tool', { method: 'POST', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json', 'X-Hivemind-CSRF': csrf },
      body: JSON.stringify({ tool: 'bank_consolidation_status', arguments: { job_id: job.job_id } }) })).json(), { job, csrf: delivery.csrf });
    return completed.status;
  }, { timeout: 30000 }).toBe('succeeded');
  expect(completed.result.notes_deleted).toBe(2);
  await settings();
  await page.getByRole('button', { name: 'Review trash', exact: true }).click();
  await expect(page.getByRole('button', { name: 'Select note', exact: true })).toHaveCount(2);
  await page.getByRole('button', { name: 'Select note', exact: true }).first().click();
  await page.getByRole('button', { name: 'Restore original note', exact: true }).click();
  await expect(page.getByRole('dialog')).toContainText('Original note restored.');
  await page.screenshot({ path: path.join(evidence, 'restore.png'), fullPage: true });
  await close();
  await page.goto(origin + '/#/spaces/ordinary');
  await page.getByRole('button', { name: 'Retry shown captures…', exact: true }).click();
  await page.getByRole('button', { name: 'Confirm request', exact: true }).click();
  await expect.poll(() => results.filter(r => r.tool === 'mid_archive_retry').length).toBe(1);
  expect(results.findLast(r => r.tool === 'mid_archive_retry').result.outcome).toBe('accepted');
  await page.screenshot({ path: path.join(evidence, 'retry.png'), fullPage: true });
  for (const name of ['bank_compact', 'bank_repair', 'bank_consolidate', 'short_trash_restore', 'mid_archive_retry']) {
    expect(results.some(r => r.tool === name && r.status === 200)).toBe(true);
  }
  expect(errors).toEqual([]);
  // No cookie/CSRF is retained in the report; only public synthetic operation receipts.
  fs.writeFileSync(path.join(evidence, 'results.json'), JSON.stringify({ results, completed, errors }, null, 2) + '\n');
  console.log('Native maintenance Browser: all five real handlers, user session and durable results/status verified.');
} finally { await context.close(); await browser.close(); }
