import { test, expect } from '@playwright/test';
import fs from 'node:fs';
import path from 'node:path';
import { serveSpace, ORIGIN } from './fixtures/space-frame-781.mjs';
import { smallTouchTargets } from './fixtures/portal-entry.mjs';
import { compareDashboardDesignSystem } from './fixtures/dashboard-design-system.mjs';
const PROOF = process.env.HIVEMIND_QA1649_DIR;
async function open(page, rights = ['manage', 'read', 'write'], space = 'billing-api', policy = {}) {
  const s = await serveSpace(page, { entry: 'admin-react.html', permissions: ['read', 'manage', 'write'] });
  s.responses.system_whoami = { status: 'ok', client_name: 'manager@example.org', auth_type: 'auth17', auth_mode: 'browser', user_id: 'u-1', permissions: ['read'], allowed_spaces: [space] };
  s.policy = { source: 'instance', threshold: 50, global_threshold: 50, space_created_at: '2026-09-01T10:00:00Z', authorization_id: null, authorized: false, state: 'disabled', reason: 'automation_not_authorized', pending_job: null, ...policy };
  s.handlers = {
    space_info: async a => ({ status: 'ok', space_id: a.space_id, description: 'Automatic maintenance', created_at: s.policy.space_created_at, live: { notes_count: 2 }, bank: { files_count: 1 }, hive_status_label: 'local_only', session_actions: rights, automatic_consolidation: s.policy }),
    space_auto_consolidation: async a => {
      expect(a.expected).toEqual({ source: s.policy.source, threshold: s.policy.threshold, space_created_at: s.policy.space_created_at, authorization_id: s.policy.authorization_id });
      s.policy = { ...s.policy, source: a.threshold === 'default' ? 'instance' : 'space', threshold: a.threshold === 'default' ? 50 : a.threshold, authorization_id: 'generation-1', authorized: true, state: a.threshold === 0 ? 'disabled' : 'waiting', reason: a.threshold === 0 ? 'disabled_by_policy' : 'below_threshold', ...(a.threshold === 0 ? { capacity: undefined } : {}) };
      return { status: 'ok', ...s.policy };
    },
  };
  await page.goto(`${ORIGIN}/#/spaces/${space}/settings`);
  await expect(page.getByRole('heading', { name: 'Automatic consolidation', exact: true })).toBeVisible();
  return s;
}
const save = p => p.getByRole('button', { name: 'Save overrides', exact: true });
async function editPolicy(p) {
  await expect(p.getByRole('button', { name: /^(Edit automatic policy|Close policy editor)$/ })).toBeVisible();
  const edit = p.getByRole('button', { name: 'Edit automatic policy', exact: true });
  if (await edit.count()) await edit.click();
}
async function override(p, threshold) {
  await editPolicy(p);
  await p.getByRole('combobox', { name: 'Policy', exact: true }).click();
  await p.getByRole('option', { name: 'Set override', exact: true }).click();
  await p.getByRole('textbox', { name: 'Eligible notes', exact: true }).fill(threshold);
}
test('same session saves disable, threshold and inheritance with generation CAS', async ({ page }) => {
  const s = await open(page);
  await expect(page.getByText('Automatic execution has not been authorized for this space.', { exact: true })).toBeVisible();
  await override(page, '0'); await save(page).click();
  await expect(page.getByText('Automatic execution is disabled.', { exact: true })).toBeVisible();
  await page.getByRole('textbox', { name: 'Eligible notes', exact: true }).fill('2'); await save(page).click();
  await expect(page.getByText('Automatic consolidation enabled', { exact: true })).toBeVisible();
  await page.getByRole('combobox', { name: 'Policy', exact: true }).click();
  await page.getByRole('option', { name: 'Inherit global', exact: true }).click(); await save(page).click();
  await expect(page.getByRole('textbox', { name: 'Eligible notes', exact: true })).toBeDisabled();
  expect(s.calls.filter(c => c.tool === 'space_auto_consolidation').map(c => c.arguments.threshold)).toEqual([0, 2, 'default']);
  expect(s.errors).toEqual([]); expect(s.unexpected).toEqual([]);
});
test('pending result, refusal and unknown save never retry implicitly', async ({ page }) => {
  const s = await open(page);
  s.policy = { ...s.policy, authorized: true, state: 'blocked', reason: 'automatic_run_needs_attention', pending_job: 'consol_pending', last_result: { status: 'partial', maintenance_status: 'error', notes_processed: 2, finished_at: '2026-11-01T12:00:00Z' } };
  await page.reload();
  await expect(page.getByText('Automatic consolidation needs attention', { exact: true })).toBeVisible();
  await page.getByRole('button', { name: 'Execution details', exact: true }).click();
  await expect(page.getByText(/Last automatic result: partial · 2 notes processed/)).toBeVisible();
  await expect(page.getByText(/Follow-up maintenance: error/)).toBeVisible();
  // Existing pending-result case also covers the optional legacy formatter.
  await page.evaluate(() => { window.savedTimestampFormatter = window.fmtTimestamp; window.fmtTimestamp = undefined; });
  await override(page, '2');
  await expect(page.getByText(/Last automatic result: partial · 2 notes processed/)).toBeVisible();
  await page.evaluate(() => { window.fmtTimestamp = window.savedTimestampFormatter; delete window.savedTimestampFormatter; });
  await expect(page.getByText(/Saving this policy does not retry the job/)).toBeVisible();
  for (const [reply, message] of [[{ status: 'error', reason: 'policy_conflict' }, 'The stored policy changed.'], [{ status: 'error', code: 'access_denied' }, 'You no longer have manage access'], [{ status: 'unknown', reason: 'automatic_state_unverified' }, 'Save outcome is unconfirmed']]) {
    s.handlers.space_auto_consolidation = async () => reply;
    await save(page).click(); await expect(page.getByText(message, { exact: false })).toBeVisible();
  }
  expect(s.calls.filter(c => c.tool === 'space_auto_consolidation')).toHaveLength(3);
});
// Search: the save/default/pending/read-only cases above did not exercise an
// active generation or permanently unsupported reasons. Keep these local to
// the existing policy harness, without another login or Dashboard matrix.
test('active policy edits wait while explicit zero remains available', async ({ page }) => {
  const s = await open(page);
  s.policy = { ...s.policy, authorized: true, state: 'running', reason: 'note_threshold', pending_job: 'consol_active' };
  await page.reload();
  await editPolicy(page);
  await page.getByRole('button', { name: 'Execution details', exact: true }).click();
  await expect(save(page)).toBeDisabled();
  await override(page, '3'); await expect(save(page)).toBeDisabled();
  await expect(page.getByText(/Saving 0 stops its next effects/)).toBeVisible();
  expect(s.calls.filter(c => c.tool === 'space_auto_consolidation')).toHaveLength(0);
  await page.getByRole('textbox', { name: 'Eligible notes', exact: true }).fill('0');
  await save(page).click();
  expect(s.calls.filter(c => c.tool === 'space_auto_consolidation').map(c => c.arguments.threshold)).toEqual([0]);
});
test('unsupported and uncertain policies explain the applicable action', async ({ page }) => {
  const s = await open(page);
  for (const [reason, message] of [
    ['native_maintenance_unqualified', 'Native automatic maintenance is unavailable on this deployment.'],
    ['local_maintenance_unqualified', 'authentication-off local mode'],
    ['direct_local_route_required', 'shared Mesh spaces are unsupported'],
    ['space_identity_unverified', 'The space identity could not be verified.'],
    ['automatic_state_unavailable', 'ask an operator to inspect the deployment'],
    ['automatic_state_unverified', 'The saved setting or execution outcome is uncertain.'],
    ['automation_authority_changed', 'Authorization changed before this job started.'],
  ]) {
    s.policy = { ...s.policy, source: 'unsupported', state: 'blocked', reason };
    await page.reload();
    await expect(page.getByText(message, { exact: false })).toBeVisible();
    await editPolicy(page); await expect(save(page)).toBeDisabled();
  }
  expect(s.calls.some(c => c.tool === 'space_auto_consolidation')).toBe(false);
});
test('finite capacity pause survives reload and explains manual priority', async ({ page }) => {
  const s = await open(page);
  s.policy = { ...s.policy, authorized: true, state: 'blocked', reason: 'automation_capacity',
    capacity: { available_tickets: 19, required_tickets: 22, runs_used: 3, runs_limit: 3 },
    last_result: { status: 'not_run', notes_processed: 0, maintenance_status: 'not_run',
      failure_reason: 'automation_capacity', finished_at: '2026-11-02T09:00:00Z' } };
  const panel = page.getByRole('tabpanel', { name: 'Settings' });
  for (let i = 0; i < 2; i++) {
    await page.reload();
    await expect(panel.getByText('Automatic consolidation needs attention', { exact: true })).toBeVisible();
    await expect(panel.getByText(/Automatic work is paused: its finite budget/)).toBeVisible();
    await expect(panel.getByText(/Manual maintenance keeps priority/)).toBeVisible();
    await panel.getByRole('button', { name: 'Execution details', exact: true }).click();
    await expect(panel.getByText(/19 tickets available · at least 22 required/)).toBeVisible();
    await expect(panel.getByText(/Attempts this authorization\/epoch: 3\/3/)).toBeVisible();
    await expect(panel.getByText(/Last automatic result: not_run · 0 notes processed/)).toBeVisible();
  }
  s.policy = { ...s.policy, capacity: { capacity_model: 'store_effect_budget',
    budget_units: 64, available_units: 64, required_units: 342,
    runs_used: 1, runs_limit: 3 } };
  await page.reload();
  await panel.getByRole('button', { name: 'Execution details', exact: true }).click();
  await expect(panel.getByText(/Store automatic budget: 64\/64 effect units available · 342 required/)).toBeVisible();
  await expect(panel.getByText(/Attempts for this consent: 1\/3/)).toBeVisible();
  expect(s.calls.some(c => c.tool === 'space_auto_consolidation')).toBe(false);
  await override(page, '0'); await save(page).click();
  expect(s.calls.filter(c => c.tool === 'space_auto_consolidation').map(c => c.arguments.threshold)).toEqual([0]);
});
test('current read-only rights hide policy mutation', async ({ page }) => {
  const s = await open(page, ['read']);
  await expect(save(page)).toHaveCount(0);
  await expect(page.getByText('Managing this policy requires manage access to this space.', { exact: true })).toBeVisible();
  expect(s.calls.some(c => c.tool === 'space_auto_consolidation')).toBe(false);
});
for (const existing of [false, true]) {
  test(`personal default is visible ${existing ? 'after upgrade' : 'on creation'} and stays off after explicit disable`, async ({ page }) => {
    const s = await open(page, undefined, existing ? 'personal-existing' : 'personal-new', {
      authorized: true, authorization_id: 'personal-default', state: 'waiting', reason: 'below_threshold',
      capacity: { capacity_model: 'store_effect_budget', budget_units: 342, available_units: 342,
        required_units: 342, runs_used: existing ? 4 : 0, runs_limit: null },
    });
    const panel = page.getByRole('tabpanel', { name: 'Settings' });
    await expect(panel.getByText('Automatic consolidation enabled', { exact: true })).toBeVisible();
    await expect(panel.getByText(/Effective threshold: 50 notes · Instance default/)).toBeVisible();
    await panel.getByRole('button', { name: 'Execution details', exact: true }).click();
    await expect(panel.getByText(/342\/342 effect units available/)).toBeVisible();
    await expect(panel.getByText(/Attempts for this consent/)).toHaveCount(0);
    if (PROOF) {
      fs.mkdirSync(PROOF, { recursive: true });
      const card = panel.getByRole('heading', { name: 'Automatic consolidation', exact: true }).locator('xpath=../..');
      await card.screenshot({ path: path.join(PROOF, existing ? 'personal-existing.png' : 'personal-new.png') });
    }
    expect(s.calls.filter(c => c.tool === 'space_auto_consolidation')).toHaveLength(0);
    await override(page, '0');
    await save(page).click();
    await expect(panel.getByText('Automatic consolidation disabled', { exact: true })).toBeVisible();
    await page.reload();
    await expect(panel.getByText(/Effective threshold: 0 notes · Space override/)).toBeVisible();
    expect(s.calls.filter(c => c.tool === 'space_auto_consolidation').map(c => c.arguments.threshold)).toEqual([0]);
  });
}
for (const [width, height] of [[1440, 900], [768, 1024], [390, 844]]) for (const theme of ['light', 'dark']) {
  test(`automatic policy Dashboard reference ${width} ${theme}`, async ({ page }) => {
    await page.setViewportSize({ width, height });
    await page.addInitScript(theme => localStorage.setItem('hivemind.portal.theme', theme), theme);
    await open(page); await override(page, '2');
    await save(page).focus(); await expect(save(page)).toBeFocused();
    await compareDashboardDesignSystem(page, `1649-automatic-${width}-${theme}`, null, { selector: '[data-space-settings] .hm-coss', screen: 'space', minimumNodes: 5, ...(PROOF ? { outputDir: path.join(PROOF, 'catalogue') } : {}) });
    expect(await smallTouchTargets(page, '[data-space-settings] button[data-slot=button]', { chrome: true })).toEqual([]);
    expect(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth)).toBe(false);
    if (PROOF) { fs.mkdirSync(PROOF, { recursive: true }); await page.screenshot({ path: path.join(PROOF, `automatic-${width}-${theme}.png`), fullPage: true }); }
  });
}
