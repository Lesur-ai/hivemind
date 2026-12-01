import { test, expect } from '@playwright/test';
import fs from 'node:fs';
import path from 'node:path';
import { serveSpace, mountSpaceBase, ORIGIN, RENDERINGS, spaceContrast } from './fixtures/space-frame-781.mjs';
import { smallTouchTargets } from './fixtures/portal-entry.mjs';
import { compareDashboardDesignSystem } from './fixtures/dashboard-design-system.mjs';
const PROOF = process.env.HIVEMIND_QA1612_DIR;

// #1612: description and rules edited through the shared browser session. The session is
// the #1592/#1593 identity (browser, read tier); the space's own current actions come with
// space_info. Every control calls the existing tool; the server decides each right.
// #2120: MID file content belongs to consolidation. Settings offers no Memory files card,
// file dialog or direct bank_read/bank_write/bank_delete call, even with manage.
const calls = (s, tool) => s.calls.filter(c => c.tool === tool);
const SESSION = { status: 'ok', client_name: 'user@example.org', auth_type: 'auth17', auth_mode: 'browser', user_id: 'u-1',
  permissions: ['read'], allowed_spaces: ['billing-api'] };

async function open(page, actions) {
  // `permissions` only lets the fixture's legacy token tier through; the identity the
  // Portal sees is the browser session's read tier, as on a real deployment.
  const state = await serveSpace(page, { entry: 'admin-react.html', permissions: ['read', 'write', 'manage'] });
  state.rules = '# Rules\n\n- Keep decisions.\n';
  state.responses.system_whoami = SESSION;
  state.handlers = {
    space_info: async a => ({ status: 'ok', space_id: a.space_id, description: state.description, owner: state.owner,
      created_at: '2026-09-01T10:00:00Z', live: { notes_count: 4, total_size: 100 }, bank: { files_count: Object.keys(state.bank).length, total_size: 100 },
      hive_status_label: 'local_only', session_actions: actions }),
    space_rules: async () => ({ status: 'ok', rules: state.rules }),
    space_update_rules: async a => { state.rules = a.rules; return { status: 'ok' }; },
    space_update: async a => { state.description = a.description; return { status: 'ok' }; },
    bank_read: async a => ({ status: 'ok', filename: a.filename, content: state.bank[a.filename] ?? '' }),
    bank_write: async a => { state.bank[a.filename] = a.content; return { status: 'ok', action: 'created' }; },
    bank_delete: async a => { delete state.bank[a.filename]; return { status: 'deleted', files_deleted: 1 }; },
    ontology_get: async () => ({ status: 'ok', scope: 'document', kind: 'chosen', state: 'ready', frozen: true, name: 'x', content: 'name: x\n' }),
  };
  await page.goto(`${ORIGIN}/#/dashboard`);
  await expect(page.locator('#dashPage')).toBeVisible();
  expect(await mountSpaceBase(page, { tab: 'settings', modules: ['settings'] })).toBe(true);
  await expect(page.getByRole('heading', { name: 'Consolidation rules', exact: true })).toBeVisible();
  return state;
}

async function expectNoFileManagement(page, s) {
  expect(Object.keys(s.bank).length).toBeGreaterThan(0);
  const root = page.locator('[data-space-settings]');
  await expect(root.getByRole('heading', { name: 'Memory files', exact: true })).toHaveCount(0);
  await expect(root.getByRole('table', { name: 'Memory files', exact: true })).toHaveCount(0);
  for (const name of ['New file', 'Save file', 'Delete file']) await expect(page.getByRole('button', { name, exact: true })).toHaveCount(0);
  for (const file of Object.keys(s.bank)) await expect(page.getByRole('button', { name: new RegExp(`^(Edit|Delete) ${file.replace('.', '\\.')}$`) })).toHaveCount(0);
  // The Settings tree still lists the same MID files read-only.
  await expect(root.getByRole('heading', { name: /Memory Bank structure/ })).toBeVisible();
}

test('a manager session edits the description and rules but is offered no MID file management', async ({ page }) => {
  const s = await open(page, ['manage', 'read', 'write']);
  // Description (space_update, write level).
  await page.getByRole('button', { name: 'Edit description', exact: true }).click();
  await page.getByRole('textbox', { name: 'Space description', exact: true }).fill('Billing, from the portal');
  await page.getByRole('button', { name: 'Save description', exact: true }).click();
  await expect.poll(() => calls(s, 'space_update').length).toBe(1);
  expect(calls(s, 'space_update')[0].arguments).toEqual({ description: 'Billing, from the portal', space_id: 'billing-api' });
  // #2120: the space has MID files and the session has manage, yet no file management is offered.
  await expectNoFileManagement(page, s);
  // Rules (space_update_rules, manage level).
  await page.getByRole('button', { name: 'Edit', exact: true }).click();
  await page.getByRole('textbox', { name: 'Consolidation rules', exact: true }).fill('# Rules\n\n- Keep decisions.\n- From the session.\n');
  await page.getByRole('button', { name: 'Review changes', exact: true }).click();
  await page.getByRole('checkbox', { name: 'Create a backup of billing-api before saving', exact: true }).uncheck();
  await page.getByRole('button', { name: 'Save rules without backup', exact: true }).click();
  await expect.poll(() => calls(s, 'space_update_rules').length).toBe(1);
  // No token, no second login, no unexpected request, no script error, no direct MID call.
  for (const tool of ['bank_read', 'bank_write', 'bank_delete']) expect(calls(s, tool)).toHaveLength(0);
  expect(s.unexpected).toEqual([]);
  expect(s.errors).toEqual([]);
});

test('a write-only session may edit the description but nothing that needs manage', async ({ page }) => {
  const s = await open(page, ['read', 'write']);
  await expect(page.getByRole('heading', { name: 'Description', exact: true })).toBeVisible();
  await expect(page.getByRole('button', { name: 'New file', exact: true })).toHaveCount(0);
  await expect(page.getByRole('heading', { name: 'Memory files', exact: true })).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'Edit description', exact: true })).toBeVisible();
  await expect(page.getByRole('button', { name: 'Edit', exact: true })).toHaveCount(0); // not the rules (manage)
  expect(calls(s, 'bank_write')).toHaveLength(0);
});

test('a read-only session sees no editing control and sends no mutation', async ({ page }) => {
  const s = await open(page, ['read']);
  await expect(page.getByRole('button', { name: 'Edit', exact: true })).toHaveCount(0);
  await expect(page.getByRole('heading', { name: 'Description', exact: true })).toHaveCount(0);
  await expect(page.getByRole('heading', { name: 'Memory files', exact: true })).toHaveCount(0);
  for (const tool of ['bank_write', 'bank_delete', 'space_update', 'space_update_rules']) expect(calls(s, tool)).toHaveLength(0);
});

test('a refused change is explained without asking for a token or another login', async ({ page }) => {
  const s = await open(page, ['manage', 'read', 'write']);
  s.handlers.space_update = async () => ({ status: 'error', code: 'access_denied', message: "Access denied to space 'billing-api'" });
  await page.getByRole('button', { name: 'Edit description', exact: true }).click();
  await page.getByRole('textbox', { name: 'Space description', exact: true }).fill('Late change');
  await page.getByRole('button', { name: 'Save description', exact: true }).click();
  const card = page.locator('[data-space-settings]');
  const refusal = card.getByRole('alert').filter({ hasText: 'Description not saved' });
  await expect(refusal).toContainText('You no longer have the right to change this space. Nothing was changed.');
  await expect(refusal).not.toContainText(/token|sign in again/i);
  s.handlers.space_update = async () => ({ status: 'error', code: 'auth17_session_unavailable', message: "'space_update' is not yet available to a signed-in browser session" });
  await page.getByRole('button', { name: 'Save description', exact: true }).click();
  await expect(card).toContainText('This change is not available yet with your sign-in.');
});

async function capture(page, info, name) {
  const file = info.outputPath(`${name}.png`);
  await page.evaluate(() => window.scrollTo(0, 0));
  await page.screenshot({ path: file, fullPage: true });
  await info.attach(name, { path: file, contentType: 'image/png' });
  if (PROOF) { fs.mkdirSync(PROOF, { recursive: true }); fs.copyFileSync(file, path.join(PROOF, `${name}.png`)); }
}

// Dashboard-reference comparison (DESIGN/.../dashboard-reference/README.md): the real build,
// light and dark at the three accepted viewports, with the description and rules cards and no
// Memory files card (#2120).
for (const rendering of RENDERINGS.slice(0, 3)) for (const theme of ['light', 'dark']) {
  test(`session editing controls actual build ${rendering.name} ${theme}`, async ({ page }, info) => {
    await page.setViewportSize(rendering);
    await page.addInitScript(theme => localStorage.setItem('hivemind.portal.theme', theme), theme);
    const s = await open(page, ['manage', 'read', 'write']);
    await expectNoFileManagement(page, s);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
    expect(await spaceContrast(page, '[data-space-settings]')).toEqual({ failures: [], samples: expect.any(Number) });
    expect(await smallTouchTargets(page, '[data-space-settings] button[data-slot=button]')).toEqual([]);
    await compareDashboardDesignSystem(page, `1612-settings-${rendering.name}-${theme}`, null, { selector: '[data-space-settings] .hm-coss', screen: 'space', minimumNodes: 20, ...(PROOF ? { outputDir: path.join(PROOF, 'catalogue') } : {}) });
    await capture(page, info, `1612-settings-${rendering.name}-${theme}`);
    expect(s.errors).toEqual([]);
  });
}
