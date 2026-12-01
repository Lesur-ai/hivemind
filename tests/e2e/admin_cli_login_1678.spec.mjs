// Real compiled Portal/DS, synthetic login API; native proof is separately exercised in Python.
// Reuses #1598 login fixture and #1199 catalogue comparison instead of duplicating their paint checks.
import fs from 'node:fs';
import path from 'node:path';
import { test, expect } from '@playwright/test';
import { ROOT, ORIGIN, routePortal } from './fixtures/portal-634.mjs';
import { REACT_ENTRY, smallTouchTargets } from './fixtures/portal-entry.mjs';
import { compareDashboardDesignSystem } from './fixtures/dashboard-design-system.mjs';

test.skip(!REACT_ENTRY, 'CLI sign-in uses the React entry');
const ID = 'a'.repeat(32);
const API = `/api/auth17/cli/request/${ID}`;
const QA = process.env.HM_CLI_QA_DIR;
async function open(page, { theme = 'light', width = 1440, height = 900, expired = false, stage = 'pending' } = {}) {
  const state = { stage, posts: [], requests: [] };
  const portal = await routePortal(page);
  await page.setViewportSize({ width, height });
  await page.addInitScript(value => localStorage.setItem('hivemind.portal.theme', value), theme);
  page.on('request', request => state.requests.push(new URL(request.url()).pathname));
  await page.route(`${ORIGIN}/api/auth17/browser/providers`, route => route.fulfill({ json: { providers: [{ connection_id: 'org', issuer: 'https://accounts.google.com' }] } }));
  await page.route(`${ORIGIN}${API}**`, async route => {
    const endpoint = new URL(route.request().url()).pathname.slice(API.length);
    if (expired) return route.fulfill({ status: 403, json: { error: 'cli_login_refused' } });
    if (route.request().method() === 'GET') return route.fulfill({ json: { status: state.stage, code: 'A1B2C3', ...(state.stage === 'authenticated' ? { email: 'ada@example.org' } : {}) } });
    const body = route.request().postDataJSON();state.posts.push({ endpoint, body });
    if (endpoint === '/local/start') return route.fulfill({ json: { stage: 'totp' } });
    if (endpoint === '/local/finish') { state.stage = 'authenticated';return route.fulfill({ json: { status: 'ok' } }); }
    if (endpoint === '/confirm') { state.stage = 'approved';return route.fulfill({ json: { status: 'ok', loopback_url: 'http://127.0.0.1:43210/callback?state=' + 's'.repeat(43) + '&proof=' + 'p'.repeat(43) } }); }
    return route.fulfill({ status: 403, json: { error: 'cli_login_refused' } });
  });
  await page.route('http://127.0.0.1:43210/callback**', route => route.fulfill({ contentType: 'text/plain', body: 'Browser confirmation received. Return to your terminal.' }));
  await page.goto(`${ORIGIN}/#/cli-login/${ID}`);
  await expect(page.getByRole('heading', { name: 'Connect your terminal' })).toBeVisible();
  return { ...state, state, portal };
}

test('fresh local login has an explicit terminal confirmation and does not bootstrap account data', async ({ page }) => {
  const { state, portal } = await open(page);
  await page.getByLabel('Email', { exact: true }).fill('ada@example.org');
  await page.getByLabel('Password', { exact: true }).fill('password only in browser');
  await page.getByRole('button', { name: 'Sign in with email' }).click();
  await page.getByRole('textbox', { name: /code/i }).fill('123456');
  await page.getByRole('button', { name: /confirm|verify|continue/i }).click();
  await expect(page.getByText('ada@example.org', { exact: true })).toBeVisible();
  expect(state.posts.map(p => p.endpoint)).toEqual(['/local/start', '/local/finish']);
  await page.getByRole('button', { name: 'Authorize this terminal' }).click();
  await expect(page).toHaveURL(/^http:\/\/127\.0\.0\.1:43210\/callback/);
  await expect(page.locator('body')).toContainText('Browser confirmation received');
  expect(state.posts.at(-1)).toEqual({ endpoint: '/confirm', body: {} });
  expect(state.requests).not.toContain('/api/auth17/browser/session');
  expect(state.requests).not.toContain('/api/auth17/browser/access');
  expect(portal.errors).toEqual([]);
});

for (const width of [1440, 768, 390]) for (const theme of ['light', 'dark']) for (const stage of ['pending','authenticated','expired']) {
  test(`CLI login uses the pinned DS ${width} ${theme} ${stage}`, async ({ page }, info) => {
    const { portal } = await open(page, { width, theme, height: 900, stage, expired: stage === 'expired' });
    if (stage === 'pending') await expect(page.getByRole('button', { name: 'Sign in with email' })).toBeVisible();
    else if (stage === 'authenticated') await expect(page.getByRole('button', { name: 'Authorize this terminal' })).toBeVisible();
    else await expect(page.getByRole('alert')).toBeVisible();
    await expect(page.locator('html')).toHaveAttribute('data-hm-theme', theme);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    expect(await smallTouchTargets(page,'.hm-cli-login button')).toEqual([]);
    await compareDashboardDesignSystem(page, `cli-login-${width}-${theme}-${stage}`, null, { scope: '.hm-cli-login [data-slot]', minimum: 3, screen: 'cli-login' });
    const file = info.outputPath(`cli-login-${width}-${theme}-${stage}.png`);
    await page.screenshot({ path: file, fullPage: true });
    if (QA) { fs.mkdirSync(QA, { recursive: true });fs.copyFileSync(file, path.join(QA, path.basename(file))); }
    expect(portal.errors).toEqual([]);
  });
}

test('expired request has no sign-in form or false authorization', async ({ page }) => {
  await open(page, { expired: true, width: 390 });
  await expect(page.getByRole('alert')).toContainText('Start login again from the CLI');
  await expect(page.getByRole('button', { name: 'Authorize this terminal' })).toHaveCount(0);
  await expect(page.getByLabel('Password', { exact: true })).toHaveCount(0);
});
