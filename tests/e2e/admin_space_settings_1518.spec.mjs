import { test, expect } from '@playwright/test';
import fs from 'node:fs';
import path from 'node:path';
import { serveSpace, mountSpaceBase, ORIGIN, RENDERINGS, spaceContrast } from './fixtures/space-frame-781.mjs';
import { smallTouchTargets } from './fixtures/portal-entry.mjs';
import { compareDashboardDesignSystem } from './fixtures/dashboard-design-system.mjs';
const PROOF = process.env.HIVEMIND_QA1518_DIR;
const RULES = '# Memory Bank Rules\n\n## Consolidation\n\n- Keep decisions with their date.\n- Never drop open questions.\n\n## Files\n\n- projectbrief.md\n- activeContext.md\n- progress.md\n';
const YAML = 'name: software-development\ndescription: Models software projects, their architecture, decisions and dependencies.\nentity_types:\n  - name: Project\n  - name: Decision\nrelation_types:\n  - name: DEPENDS_ON\n';
const calls = (s, tool) => s.calls.filter(c => c.tool === tool);
async function open(page, options = {}, tab = 'settings') {
  const state = await serveSpace(page, { entry: 'admin-react.html', ...options });
  state.rules = RULES;
  state.handlers = { space_rules: async () => ({ status: 'ok', rules: state.rules }),
    ontology_get: async a => ({ status: 'ok', scope: a.scope, kind: 'named', state: 'ready', frozen: true, name: 'software-development', content: YAML }),
    admin_list_tokens: async () => ({ status: 'ok', tokens: [
      { name: 'Claude Code', permissions: ['read', 'write'], space_ids: ['billing-api'], expires_at: null, hash: 'MUST_NOT_RENDER' },
      { name: 'Codex', permissions: ['manage'], space_ids: ['billing-api'], expires_at: '2099-12-01T09:00:00Z' },
      { name: 'Revoked', permissions: ['admin'], revoked: true }, { name: 'Other-space', permissions: ['read'], space_ids: ['other'] },
    ] }),
    backup_create: async () => ({ status: 'created', backup_id: 'billing-api/before-rules' }),
    space_update_rules: async a => { state.rules = a.rules; return { status: 'ok' }; },
    bank_compact: async () => ({ status: 'ok', dry_run: true, files_total: 3, files_over_limit: 1, total_size_before: 42000 }),
  };
  await page.goto(`${ORIGIN}/#/dashboard`);
  await expect(page.locator('#dashPage')).toBeVisible();
  expect(await mountSpaceBase(page, { tab, modules: ['settings'] })).toBe(true);
  if (tab === 'settings') await expect(page.getByRole('heading', { name: 'Consolidation rules', exact: true })).toBeVisible();
  return state;
}
async function capture(page, info, name) {
  const file = info.outputPath(`${name}.png`);
  await page.evaluate(() => window.scrollTo(0, 0));
  const stable = await page.addStyleTag({ content: '*,*::before,*::after{animation:none!important;transition:none!important}' });
  await page.screenshot({ path: file, fullPage: true });
  await stable.evaluate(node => node.remove());
  await info.attach(name, { path: file, contentType: 'image/png' });
  if (PROOF) { fs.mkdirSync(PROOF, { recursive: true }); fs.copyFileSync(file, path.join(PROOF, `${name}.png`)); }
}
const refresh = page => page.evaluate(() => window.__spaceBaseController.refresh().catch(() => {}));
async function draft(page, value = RULES + '\n- Preserve source references.\n') {
  await page.getByRole('button', { name: 'Edit', exact: true }).click();
  const input = page.getByRole('textbox', { name: 'Consolidation rules', exact: true });
  await expect(input).toBeFocused(); await input.fill(value);
  await page.getByRole('button', { name: 'Review changes', exact: true }).click();
}

test('1948 compact reading keeps complete rules and scoped definitions without a Memory files card', async ({ page }, info) => {
  await page.addInitScript(() => { window.__copied = ''; Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText: async value => { window.__copied = value; } } }); });
  const s = await open(page, { automaticConsolidation: { source: 'space', threshold: 12, global_threshold: 50, authorized: true, state: 'idle', reason: 'below_threshold' } });
  const root = page.locator('[data-space-settings]');
  const headings = root.getByRole('heading', { level: 2 });
  await expect(headings.first()).toHaveText('Display name');
  await expect(headings.nth(1)).toHaveText('Description');
  // #3325: who created the space and when is read here, not in the header repeated on every tab.
  await expect(headings.nth(2)).toHaveText('About this space');
  const about = root.getByRole('region', { name: 'About this space', exact: true });
  await expect(about.locator('dt')).toHaveText(['Created by', 'Created']);
  await expect(about.locator('[data-created-by="recorded"]')).toHaveText('julien');
  await expect(about.locator('[data-created-by] [data-slot="avatar"]')).toBeVisible();
  await expect(page.getByRole('textbox', { name: 'Eligible notes', exact: true })).toHaveCount(0);
  await page.getByRole('button', { name: 'Edit automatic policy', exact: true }).click();
  await expect(root).toContainText('may incur costs');
  await expect(page.getByRole('textbox', { name: 'Eligible notes', exact: true })).toHaveValue('12');
  await page.getByRole('button', { name: 'Close policy editor', exact: true }).click();
  expect(calls(s, 'space_auto_consolidation')).toHaveLength(0);
  // #2120: MID file metadata is read in Memory (admin_space_base_1510); Settings has no Memory files card.
  const files = page.getByRole('table', { name: 'Memory files', exact: true });
  await expect(files).toHaveCount(0);
  await expect(root.getByRole('heading', { name: 'Memory files', exact: true })).toHaveCount(0);
  s.rules = RULES + '\n' + 'Keep the full source and every decision.\n'.repeat(100);
  await refresh(page);
  await page.getByRole('button', { name: 'Read all rules', exact: true }).click();
  const dialog = page.getByRole('dialog', { name: 'Consolidation rules', exact: true });
  await expect(dialog).toContainText('Never drop open questions');
  await capture(page, info, '1948-rules-reader');
  await dialog.getByRole('button', { name: 'Copy rules', exact: true }).click();
  expect(await page.evaluate(() => window.__copied)).toBe(s.rules);
  s.responses.space_rules = { status: 'access_denied' }; await refresh(page); await expect(dialog).not.toBeVisible();
  delete s.responses.space_rules; await refresh(page); await expect(dialog).not.toBeVisible();
  await page.getByRole('button', { name: 'Read all rules', exact: true }).click();
  await page.keyboard.press('Escape'); await expect(dialog).not.toBeVisible();
  await expect(page.getByRole('button', { name: 'Read all rules', exact: true })).toBeFocused();
  // #2121: Settings neither reads nor shows an ontology; the definition reader is proven in its content (1927 below).
  expect(calls(s, 'ontology_get')).toHaveLength(0);
  await expect(root.getByRole('heading', { name: /ontolog/i })).toHaveCount(0);
  await expect(root.getByRole('button', { name: /definition$/ })).toHaveCount(0);
  expect(s.errors).toEqual([]);
});

test('lazy authorized reads, safe projection, effective definition and dry-run maintenance', async ({ page }) => {
  const s = await open(page, {}, 'overview');
  expect(calls(s, 'ontology_get')).toHaveLength(0); expect(calls(s, 'admin_list_tokens')).toHaveLength(0);
  await page.getByRole('tab', { name: 'Settings', exact: true }).click();
  await expect(page.getByRole('table', { name: 'Space access' })).toContainText('Claude Code');
  expect(calls(s, 'admin_list_tokens').at(-1).arguments).toEqual({ include_revoked: false });
  expect(calls(s, 'ontology_get')).toHaveLength(0);
  await expect(page.locator('[data-space-settings]')).not.toContainText('MUST_NOT_RENDER');
  await expect(page.locator('[data-space-settings]')).not.toContainText('Revoked');
  await expect(page.locator('[data-space-settings]')).not.toContainText('Other-space');
  // #1874: the retired token console is explained, never linked or remapped to agent revocation.
  const access = page.locator('[data-settings-section="access"]');
  await expect(access).toContainText('Token administration, revocation and purge are no longer available in the Portal.');
  await expect(access).toContainText('A signed-in operator manages who may use this space in Users & Groups.');
  await expect(page.locator('[data-space-settings] a[href="#/access"], [data-space-settings] a[href="#/identity/tokens"]')).toHaveCount(0);
  await expect(access.getByRole('link')).toHaveCount(0);
  // #2121: no ontology card, control, dialog or focus target remains in Settings.
  await expect(page.locator('[data-space-settings] :is([data-ontology-context], [data-settings-section="ontology"], [data-settings-section="vault-ontology"], .hm-ontology-summary)')).toHaveCount(0);
  await expect(page.getByRole('region', { name: 'Ontologies' })).toHaveCount(0);
  await expect(page.locator('[data-space-settings]')).not.toContainText(/ontology/i);
  await page.getByRole('button', { name: 'Check size', exact: true }).click();
  await expect(page.getByRole('dialog', { name: 'Memory Bank size' })).toContainText('3 files checked · 1 files over the limit');
  expect(calls(s, 'bank_compact').at(-1).arguments).toEqual({ dry_run: true, space_id: 'billing-api' });
  await page.getByRole('button', { name: 'Close', exact: true }).last().click();
  expect(s.errors).toEqual([]);
});

// #1874: a signed-in session manages who may use the space natively, in the
// destination its rights open: Memory Operations for an operator (#2195), Account otherwise.
for (const [label, session, href, name] of [
  ['operator', { operator_scope: 'deployment_operator' }, '#/operator/memory', 'Open Memory Operations'],
  ['member', {}, '#/account/projects', 'Open Account'],
]) test(`signed-in ${label} access destination`, async ({ page }) => {
  const s = await serveSpace(page, { entry: 'admin-react.html' });
  s.responses.system_whoami = { status: 'ok', client_name: 'user@example.org', auth_type: 'auth17', auth_mode: 'browser', user_id: 'u-1', permissions: ['read'], allowed_spaces: ['billing-api'], ...session };
  s.handlers = { space_info: async a => ({ status: 'ok', space_id: a.space_id, description: 'Access', created_at: '2026-09-01T10:00:00Z', live: { notes_count: 1 }, bank: { files_count: 0 }, hive_status_label: 'local_only', session_actions: ['read', 'write', 'manage'] }) };
  // #2122: `#/spaces/<id>/access` opens the Space Access section, no longer this card.
  await page.goto(`${ORIGIN}/#/spaces/billing-api/settings`);
  const access = page.locator('[data-settings-section="access"]');
  await expect(access).toBeVisible();
  await access.getByRole('button', { name, exact: true }).click();
  await expect(page).toHaveURL(url => url.hash === href);
  await expect(access.getByRole('table')).toHaveCount(0);
  expect(calls(s, 'admin_list_tokens')).toHaveLength(0);
  expect(s.errors).toEqual([]);
});

test('inline Rules reviews safe diff and preview before the complete backup transaction', async ({ page }) => {
  const s = await open(page); await draft(page, RULES + '\n<script>window.__xss=1</script>\n');
  await expect(page.locator('[data-inline-rules]')).toContainText('<script>');
  await page.getByRole('button', { name: 'Preview', exact: true }).click();
  expect(await page.evaluate(() => window.__xss)).toBeUndefined();
  const before = s.calls.length;
  await page.getByRole('button', { name: 'Back up & save rules', exact: true }).click();
  await expect(page.locator('[data-inline-rules]')).toHaveCount(0);
  expect(s.calls.slice(before, before + 4).map(c => c.tool)).toEqual(['space_rules', 'backup_create', 'space_rules', 'space_update_rules']);
  expect(s.errors).toEqual([]);
});

test('backup failure and concurrent change preserve the draft and receipt; opt-out remains explicit', async ({ page }) => {
  const s = await open(page); await draft(page);
  s.responses.backup_create = { status: 'error' };
  await page.getByRole('button', { name: 'Back up & save rules', exact: true }).click();
  await expect(page.locator('[data-inline-rules]')).toContainText('Backup failed'); expect(calls(s, 'space_update_rules')).toHaveLength(0);
  delete s.responses.backup_create;
  s.handlers.backup_create = async () => { s.rules += '\n- Concurrent edit.\n'; return { status: 'created', backup_id: 'billing-api/concurrent' }; };
  await page.getByRole('button', { name: 'Back up & save rules', exact: true }).click();
  await expect(page.locator('[data-inline-rules]')).toContainText('stored rules changed');
  await expect(page.locator('[data-rules-backup-id]')).toContainText('billing-api/concurrent'); expect(calls(s, 'space_update_rules')).toHaveLength(0);
  await page.getByRole('checkbox', { name: 'Create a backup of billing-api before saving', exact: true }).uncheck();
  await page.getByRole('button', { name: 'Save rules without backup', exact: true }).click();
  await expect(page.locator('[data-inline-rules]')).toHaveCount(0); expect(calls(s, 'space_update_rules')).toHaveLength(1);
});

test('read-only Settings never requests access inventory or shows mutation controls', async ({ page }) => {
  const s = await open(page, { permissions: ['read'] });
  await expect(page.locator('[data-space-settings]')).toContainText('Token metadata requires an admin session');
  // #3325: a read-only session still reads who created the space.
  await expect(page.getByRole('region', { name: 'About this space', exact: true }).locator('[data-created-by="recorded"]')).toHaveText('julien');
  expect(calls(s, 'admin_list_tokens')).toHaveLength(0);
  await expect(page.getByRole('button', { name: 'Edit', exact: true })).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'Check size', exact: true })).toHaveCount(0);
  expect(s.refusals).toEqual([]);
});

test('ontology pending/error/stale/refusal states and access refusal never become empty success', async ({ page }, info) => {
  const s = await open(page);
  await expect(page.getByRole('table', { name: 'Space access' })).toContainText('Claude Code');
  s.responses.admin_list_tokens = { status: 'access_denied', tokens: [{ name: 'REJECTED', permissions: ['admin'] }] };
  await refresh(page); await expect(page.getByRole('table', { name: 'Space access' })).toHaveCount(0);
  await expect(page.locator('[data-space-settings]')).not.toContainText('REJECTED');
  await expect(page.locator('[data-space-settings]')).not.toContainText('Claude Code');
  await capture(page, info, '1518-unauthorized');
  // #2121: the documentary ontology states are proven where that ontology is shown, in Documents.
  await page.goto(`${ORIGIN}/#/spaces/billing-api/documents`);
  const card = page.locator('[data-ontology-context="document"]');
  // SU-ONTOLOGY (#2698): the Documents line shows a "Model" badge, then the model's name.
  await expect(card.locator('.hm-ontology-line')).toContainText('Model');
  await expect(card.locator('.hm-ontology-line-name')).toHaveText('software-development');
  s.responses.ontology_get = { status: 'ok', scope: 'document', kind: 'automatic', state: 'pending', content: '', frozen: false };
  await page.locator('#portalRefresh').click(); await expect(card).toContainText('Awaiting first corpus');
  s.responses.ontology_get = { status: 'error' }; await page.locator('#portalRefresh').click();
  await expect(card).toContainText('Showing the last available snapshot');
  await capture(page, info, '1518-stale');
  s.responses.ontology_get = { status: 'access_denied', content: 'REJECTED' }; await page.locator('#portalRefresh').click();
  await expect(card).toContainText('Access unavailable');
  await expect(card).not.toContainText('REJECTED');
  await expect(card.getByRole('definition')).toHaveCount(0);
});

test('loading, empty, facade refusal and size dialog states remain explicit', async ({ page }, info) => {
  const s = await open(page);
  // refresh() coalesces into a flight still running from the mount; settle it
  // so the held read belongs to the explicit refresh below.
  await refresh(page);
  const release = s.hold('space_rules');
  const work = refresh(page);
  await expect(page.locator('[data-space-settings]')).toContainText('Refreshing…');
  await capture(page, info, '1518-loading'); release(); await work;
  s.responses.space_rules = { status: 'not_found' };
  s.responses.bank_list = { status: 'ok', files: [] };
  s.responses.admin_list_tokens = { status: 'ok', tokens: [] };
  await refresh(page); await expect(page.locator('[data-space-settings]')).toContainText('No rules.');
  await expect(page.locator('[data-space-settings]')).toContainText('No active token grants');
  await capture(page, info, '1518-empty');
  s.responses.space_rules = { status: 'error', message: 'Access denied to space billing-api', rules: 'REJECTED RULES' };
  await refresh(page); await expect(page.locator('[data-space-settings]')).not.toContainText('No rules.');
  await expect(page.locator('[data-space-settings]')).not.toContainText('REJECTED RULES');
  await capture(page, info, '1518-rules-denied');
  await page.getByRole('button', { name: 'Check size', exact: true }).click();
  await expect(page.getByRole('dialog', { name: 'Memory Bank size' })).toContainText('3 files checked');
  await capture(page, info, '1518-check-size');
  expect(s.errors).toEqual([]);
});

test('MID See files tree targets the single integrated Settings tree', async ({ page }) => {
  await open(page, {}, 'overview');
  expect(await mountSpaceBase(page, { tab: 'memory', tier: 'mid', modules: ['settings'], memoryComposition: true })).toBe(true);
  await page.getByRole('button', { name: 'See files tree', exact: true }).click();
  await expect(page.getByRole('tab', { name: 'Settings', exact: true })).toHaveAttribute('aria-selected', 'true');
  await expect(page.locator('#hmSpaceMidBankTree')).toBeFocused();
  await expect(page.getByRole('tree', { name: 'Memory Bank structure' })).toHaveCount(1);
});

test('a late backup continuation cannot write after the tab changes', async ({ page }) => {
  const s = await open(page); await draft(page);
  const release = s.hold('backup_create');
  await page.getByRole('button', { name: 'Back up & save rules', exact: true }).click();
  await expect.poll(() => calls(s, 'backup_create').length).toBe(1);
  await page.getByRole('tab', { name: 'Activity', exact: true }).click(); release();
  await page.getByRole('tab', { name: 'Settings', exact: true }).click();
  await expect(page.locator('[data-inline-rules]')).toContainText('backup outcome is unknown');
  expect(calls(s, 'space_update_rules')).toHaveLength(0);
});

for (const rendering of RENDERINGS.slice(0, 3)) for (const theme of ['light', 'dark']) {
 test(`Settings actual build ${rendering.name} ${theme}`, async ({ page }, info) => {
  await page.setViewportSize(rendering); await page.addInitScript(theme => localStorage.setItem('hivemind.portal.theme', theme), theme);
  const s = await open(page);
  await expect(page.getByRole('table', { name: 'Space access' })).toContainText('Claude Code');
  await expect(page.getByRole('tree', { name: 'Memory Bank structure' })).toBeVisible();
  expect(await page.getByRole('heading', { name: /Memory Bank structure/ }).count()).toBe(1);
  const columns = await page.locator('[data-space-settings]').evaluate(el => getComputedStyle(el).gridTemplateColumns.split(' ').length);
  expect(columns).toBe(rendering.width > 900 ? 2 : 1);
  // #2121: the ontology pair left Settings; its metric baseline is proven on the contextual cards (1927 below).
  await expect(page.locator('[data-space-settings] .hm-ontology-facts')).toHaveCount(0);

  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
  expect(await spaceContrast(page, '[data-space-settings]')).toEqual({ failures: [], samples: expect.any(Number) });
  expect(await smallTouchTargets(page, '[data-space-settings] button[data-slot=button]')).toEqual([]);
  await capture(page, info, `1518-settings-${rendering.name}-${theme}`);
  await draft(page);
  await compareDashboardDesignSystem(page, `1518-settings-${rendering.name}-${theme}`, null, { selector: '[data-space-settings] .hm-coss', screen: 'space', minimumNodes: 20, ...(PROOF ? { outputDir: path.join(PROOF, 'catalogue') } : {}) });
  await capture(page, info, `1518-rules-${rendering.name}-${theme}`);
  await page.getByRole('button', { name: 'Preview', exact: true }).click(); await capture(page, info, `1518-preview-${rendering.name}-${theme}`);
  await page.getByRole('button', { name: 'Cancel', exact: true }).click();
  expect(s.errors).toEqual([]);
 });
}

// #1927: actual public journey; deliberately different definitions expose wrong-corpus routing.
for (const theme of ['light', 'dark']) for (const rendering of RENDERINGS.filter(r => r.name !== 'zoom-200')) {
 test(`1927 Vault ontology keeps its content context ${theme} ${rendering.name}`, async ({ page }, info) => {
  await page.setViewportSize(rendering);
  const state = await serveSpace(page, { entry: 'admin-react.html' });
  let mode = 'ready', documentCount = 0, countsFail = false;
  const vaultYaml = 'name: auto_vault\nentity_types:\n' + Array.from({ length: 17 }, (_, i) => `  - name: VaultType${i}\n`).join('')
    + 'relation_types:\n' + Array.from({ length: 33 }, (_, i) => `  - name: VaultRelation${i}\n`).join('');
  state.handlers = {
   graph_status: async a => countsFail ? { status: 'error' } : ({ status: 'ok', connected: true, reachable: true, embedded: true, bound: true,
    graph_stats: { document_count: a.archive ? 4 : documentCount, entity_count: a.archive ? 1017 : 0, relation_count: a.archive ? 637 : 0 },
    graph_view: { status: 'ok', nodes: a.archive ? [{ id: 'dbaas', label: 'DBaaS', type: 'Service' }, { id: 'backup', label: 'pgBackRest', type: 'Tool' }] : [], edges: a.archive ? [{ from: 'dbaas', to: 'backup', type: 'USES' }] : [], truncated: a.archive === true } }),
   ontology_get: async a => a.scope !== 'mid_archive' ? { status: 'ok', scope: 'document', kind: 'named', state: 'ready', frozen: false, name: 'general', content: YAML }
    : mode === 'error' ? { status: 'error' } : mode === 'refused' ? { status: 'access_denied' }
    : mode === 'mismatch' ? { status: 'ok', scope: 'document', kind: 'named', content: YAML, name: 'WRONG_DOCUMENT' }
    : { status: mode === 'partial' ? 'partial' : 'ok', scope: 'mid_archive', kind: 'automatic', state: mode === 'pending' ? 'pending' : 'ready', frozen: mode !== 'pending', name: 'auto_vault', content: mode === 'pending' ? '' : vaultYaml },
   admin_list_tokens: async () => ({ status: 'ok', tokens: [] }),
  };
  await page.addInitScript(theme => localStorage.setItem('hivemind.portal.theme', theme), theme);
  await page.addInitScript(() => { window.__copied = ''; Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText: async value => { window.__copied = value; } } }); });
  // Historical deep link remains compatible: #2121 opens the Memory Vault content, which shows its ontology.
  await page.goto(`${ORIGIN}/#/spaces/billing-api/long/ontology`);
  await expect(page.locator('.hm-space-base-properties')).toContainText('Documents');
  const card = page.locator('[data-ontology-context="mid_archive"]');
  const documentCard = page.locator('[data-ontology-context="document"]');
  await expect(page.getByRole('tab', { name: 'Long', exact: true })).toHaveAttribute('aria-selected', 'true');
  await expect(page.locator('[data-space-settings]')).toHaveCount(0);
  // #2699: Long shows the Vault's ontology as the compact line on top of the tab, like the Documents tab. The tab names
  // the corpus; an automatic ontology shows its "Automatic" badge, its identifier and type counts are in the definition,
  // and the settled "Fixed" state shows no lozenge. The Vault's graph totals are the header's.
  const line = card.locator('.hm-ontology-line');
  await expect(page.locator('.hm-lmem > .hm-long-ontology > [data-ontology-context="mid_archive"]')).toHaveCount(1);
  await expect(card.getByRole('heading', { name: 'Ontology', exact: true })).toBeVisible();
  await expect(line).toHaveCount(1);
  await expect(line).toContainText('Automatic');
  await expect(card.getByRole('definition')).toHaveCount(0);
  await expect(line.locator('[data-slot="lozenge"]')).toHaveCount(0);
  expect(calls(state, 'ontology_get').map(c => c.arguments.scope)).toEqual(['mid_archive']);
  await expect(card.locator('pre')).not.toBeVisible();
  await expect(card).not.toContainText('general');

  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  expect(await spaceContrast(page, '[data-ontology-context="mid_archive"]')).toEqual({ failures: [], samples: expect.any(Number) });
  await compareDashboardDesignSystem(page, `1927-${rendering.name}-${theme}`, null, { selector: '[data-ontology-context="mid_archive"] .hm-coss', screen: 'space', minimumNodes: 1,
    ...(PROOF ? { outputDir: path.join(PROOF, 'catalogue') } : {}) });
  await card.scrollIntoViewIfNeeded();
  await capture(page, info, `1927-vault-${rendering.name}-${theme}`);
  await card.getByRole('button', { name: 'View definition', exact: true }).click();
  const reader = page.getByRole('dialog', { name: 'Memory Vault ontology', exact: true });
  await expect(reader).toContainText('auto_vault');
  await expect(reader).toContainText('17 entity types, 33 relation types');
  await expect(reader.getByRole('table', { name: 'Entity types', exact: true })).toBeVisible();
  await expect(reader.getByRole('table', { name: 'Relation types', exact: true })).toBeVisible();
  // SU-ONTOLOGY (#2698): no YAML accordion any more; "Copy YAML" hands over the exact definition.
  await expect(reader.getByText('View definition (YAML)', { exact: true })).toHaveCount(0);
  await expect(reader.locator('pre')).toHaveCount(0);
  await reader.getByRole('button', { name: 'Copy YAML', exact: true }).click();
  await expect.poll(() => page.evaluate(() => window.__copied)).toBe(vaultYaml);
  await page.keyboard.press('Escape');
  if (rendering.width > 900 && theme === 'light') {
    // Memory → Long keeps the Vault's line whatever the documents hold or the graph read answers (#2699: no count here).
    documentCount = 12; await page.locator('#portalRefresh').click();
    await expect(line).toContainText('Automatic');
    countsFail = true; await page.locator('#portalRefresh').click();
    await expect(line).toContainText('Automatic'); await expect(card.getByRole('definition')).toHaveCount(0);
    countsFail = false; documentCount = 0;
  }
  await page.reload();
  await expect(line).toContainText('Automatic');
  mode = 'pending'; await page.reload();
  await expect(card).toContainText('Awaiting first capture');
  await expect(card.getByText('Fixed', { exact: true })).toHaveCount(0);
  await expect(line.locator('[data-slot="lozenge"]')).toHaveText('Awaiting first capture');
  await capture(page, info, `1927-pending-${rendering.name}-${theme}`);
  mode = 'partial'; await page.reload(); await expect(card).toContainText('Partial response');
  mode = 'error'; await page.reload(); await expect(card).toContainText('Couldn’t load this section');
  mode = 'ready'; await page.reload(); await expect(line).toContainText('Automatic'); await expect(line.locator('[data-slot="lozenge"]')).toHaveCount(0);
  mode = 'error'; await page.locator('#portalRefresh').click(); await expect(card).toContainText('Showing the last available snapshot');
  mode = 'refused'; await page.locator('#portalRefresh').click(); await expect(card).toContainText('Access unavailable');
  await expect(card.getByRole('definition')).toHaveCount(0);
  mode = 'mismatch'; await page.reload(); await expect(card).toContainText('Access unavailable');
  await expect(card).not.toContainText('WRONG_DOCUMENT');
  // #2121: Settings shows and reads neither ontology.
  const readsBeforeSettings = calls(state, 'ontology_get').length;
  await page.evaluate(() => { location.hash = '#/spaces/billing-api/settings'; });
  await expect(page.getByRole('heading', { name: 'Consolidation rules', exact: true })).toBeVisible();
  await expect(page.locator('[data-space-settings] :is([data-ontology-context], .hm-ontology-summary)')).toHaveCount(0);
  await expect(page.locator('[data-space-settings]')).not.toContainText(/ontology/i);
  expect(calls(state, 'ontology_get')).toHaveLength(readsBeforeSettings);
  mode = 'ready';
  await page.goBack(); await expect(line).toContainText('Automatic');
  await page.goForward(); await expect(page.locator('[data-space-settings]')).toBeVisible();
  await page.evaluate(() => { location.hash = '#/spaces/billing-api/documents/ontology'; });
  // The tab already names the corpus: the line is titled "Ontology".
  await expect(documentCard.getByRole('heading', { name: 'Ontology', exact: true })).toBeVisible();
  await expect(documentCard.locator('.hm-ontology-line')).toContainText('Model');
  await expect(documentCard.locator('.hm-ontology-line-name')).toHaveText('general');
  await expect(documentCard).not.toContainText('built from memory');
  await expect(documentCard).not.toContainText('Chosen');
  // #1946: Documents summarises its ontology on one line; the indexed count lives in the documents Diagnostics.
  await expect(documentCard.locator('.hm-ontology-line')).toHaveCount(1);
  await expect(documentCard.getByRole('definition')).toHaveCount(0);
  const indexedDocuments = async expected => {
    await page.locator('[data-lstat="documents"]').getByRole('button', { name: 'Diagnostics', exact: true }).click();
    const inventory = page.getByRole('dialog', { name: 'Documents diagnostics', exact: true }).getByLabel('Document graph inventory', { exact: true });
    await expect(inventory.getByRole('definition').first()).toHaveText(expected);
    await page.keyboard.press('Escape');
    await expect(page.getByRole('dialog', { name: 'Documents diagnostics', exact: true })).toHaveCount(0);
  };
  await indexedDocuments('0');
  expect(calls(state, 'ontology_get').at(-1).arguments.scope).toBe('document');
  await capture(page, info, `1927-documents-${rendering.name}-${theme}`);
  if (rendering.width > 900 && theme === 'light') {
    documentCount = 12; await page.locator('#portalRefresh').click();
    await indexedDocuments('12');
    countsFail = true; await page.locator('#portalRefresh').click();
    // A failed status read never shows a count: the status says it is unread and offers no diagnostics.
    await expect(page.locator('[data-lstat="documents"]')).not.toHaveAttribute('data-lstat-state', 'ready');
    await expect(page.locator('[data-lstat="documents"]').getByRole('button', { name: 'Diagnostics', exact: true })).toHaveCount(0);
    countsFail = false; documentCount = 0; await page.locator('#portalRefresh').click();
    await indexedDocuments('0');
  }
  await page.getByRole('button', { name: 'View definition', exact: true }).click();
  const documentReader = page.getByRole('dialog', { name: 'Document ontology', exact: true });
  await expect(documentReader.locator('.hm-ontology-id')).toHaveText('general');
  await expect(documentReader.locator('dl.hm-ontology-properties')).toContainText('Model');
  await expect(documentReader).toContainText('2 entity types');
  await expect(documentReader).not.toContainText('VaultType');
  await expect(documentReader.getByText('View definition (YAML)', { exact: true })).toHaveCount(0);
  await documentReader.getByRole('button', { name: 'Copy YAML', exact: true }).click();
  await expect.poll(() => page.evaluate(() => window.__copied)).toBe(YAML);
  await expect(page).toHaveURL(/\/documents\/ontology$/);
  // Formerly proven on the Settings reader (1948): a refused refresh closes the open definition, and it stays closed.
  // The modal covers the shell's Refresh button; activate that same button without a pointer.
  const refreshUnderDialog = () => page.evaluate(() => document.getElementById('portalRefresh').click());
  state.responses.ontology_get = { status: 'access_denied' }; await refreshUnderDialog(); await expect(documentReader).not.toBeVisible();
  delete state.responses.ontology_get; await page.locator('#portalRefresh').click(); await expect(documentReader).not.toBeVisible();
  await expect(documentCard.locator('.hm-ontology-line-name')).toHaveText('general');
  await page.getByRole('tab', { name: 'Short', exact: true }).click();
  await page.getByRole('tab', { name: 'Settings', exact: true }).click();
  await expect(page.locator('[data-space-settings]')).not.toContainText(/ontology/i);
  expect(state.errors).toEqual([]);
  expect(calls(state, 'ontology_get').every(c => c.arguments.space_id === 'billing-api')).toBe(true);
 });
}
