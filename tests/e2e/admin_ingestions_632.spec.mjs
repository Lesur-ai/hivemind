// #632/#1204 retained guarantees on the public Activity monitor. Density,
// visual/zoom, empty/filter/error and read-only matrices are owned by the
// migrated admin_portal_634*, admin_space_switch_1520 and read-only suites.
import { readFileSync, writeFileSync } from 'node:fs';
import { createHash } from 'node:crypto';
import { execFileSync } from 'node:child_process';
import { test, expect } from '@playwright/test';
import { smallTouchTargets } from './fixtures/portal-entry.mjs';
import { spaceContrast } from './fixtures/space-frame-781.mjs';
import { compareDashboardDesignSystem } from './fixtures/dashboard-design-system.mjs';
import { openSpaceSwitch } from './fixtures/space-switch-1520.mjs';
const statuses = ['running', 'queued', 'failed', 'succeeded', 'cancelled', 'skipped'];
const jobs50 = () => Array.from({ length: 50 }, (_, i) => ({
    job_id: `ing_632_${i}`, filename: ['projectbrief.md', 'techContext.md', 'research-notes.md', 'systemPatterns.md', 'cancelled.md', 'unchanged.md'][i % 6],
    status: statuses[i % 6], current_step: ['llm_extract', 'queued', 'failed', 'done', 'cancelled', 'skipped'][i % 6],
    ...(i % 6 === 0 ? { progress_percent: 62 } : i % 6 === 3 ? { progress_percent: 100 } : {}),
    created_entities: i % 6 === 3 ? 41 : 0, created_relations: i % 6 === 3 ? 32 : 0,
    ...(i % 6 === 1 ? { queue_position: i + 1 } : {}),
    updated_at: '2026-09-30T15:13:00Z', polling: { recommended: false },
    ...(i % 6 === 2 ? { error: 'Ontology validation failed <img src=x onerror=window.__xss=1>', ontology_diagnostics: {
        entity_other: { count: 0, denominator: 12, rate: 0 },
        relation_related_to: { count: 2, denominator: 8, rate: 0.25 },
        '<script>': { reported_type: '<img src=x onerror=window.__xss=1>', message: 'Type is absent from the selected ontology.' },
    } } : {}),
}));


const activity = page => page.getByRole('region', { name: 'Space activity', exact: true });
const row = (page, id) => activity(page).locator(`[data-activity-key="indexing:primary:${id}"]`);
const details = (page, id) => row(page, id).getByRole('button', { name: /^Details / });
const inspector = page => page.getByRole('dialog', { name: 'Indexing', exact: true });
const refresh = page => page.evaluate(() => PortalRefresh.refresh().catch(() => {}));
async function setup(page, options = {}) {
  const state = { jobs: jobs50(), total: 51, cancel: { status: 'cancelling', message: 'Stops at the next phase boundary.' }, ...options };
  const s = await openSpaceSwitch(page, options.route || '/documents/jobs', { permissions: options.permissions || ['admin'], handlers: {
    long_ingest_list: async args => {
      if (state.list) return typeof state.list === 'function' ? state.list(args) : state.list;
      const filtered = state.jobs.filter(j => (!args.status || j.status === args.status) && (!args.batch_id || j.batch_id === args.batch_id));
      const jobs = args.offset === 50 && !args.status && !args.batch_id ? state.jobs.slice(-1) : filtered.slice(args.offset, args.offset + args.limit);
      return { status: 'ok', jobs, count: jobs.length, total: args.status || args.batch_id ? filtered.length : state.total, offset: args.offset, limit: args.limit };
    },
    long_ingest_status: async args => state.detail || state.jobs.find(j => j.job_id === args.job_id) || { status: 'not_found', job_id: args.job_id },
    long_ingest_cancel: async args => { state.afterCancel?.(); return { job_id: args.job_id, ...state.cancel }; },
  } });
  Object.assign(state, { calls: s.calls, errors: s.errors });
  await expect(activity(page)).toContainText(options.readyText || 'projectbrief.md');
  return state;
}
// Retain #632's six public-route visual witnesses. The #1513 matrix covers
// the smaller dormant composition, which does not paint monitor criteria.
for (const viewport of [{ width: 1440, height: 900 }, { width: 768, height: 1024 }, { width: 390, height: 844 }]) for (const theme of ['light', 'dark']) {
  test(`632 real bundle selection and visual proof ${viewport.width} ${theme}`, async ({ page }, info) => {
    await page.setViewportSize(viewport);
    await page.addInitScript(theme => localStorage.setItem('hivemind.portal.theme', theme), theme);
    const state = await setup(page);
    await expect(activity(page).locator('[data-activity-key^="indexing:primary:"]')).toHaveCount(50);
    expect(await smallTouchTargets(page, '.hm-activity button')).toEqual([]);
    expect((await spaceContrast(page, '.hm-activity')).failures).toEqual([]);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
    const label = `1896-public-activity-${viewport.width}-${theme}`;
    await compareDashboardDesignSystem(page, label, null, { scope: '.hm-activity .hm-coss', minimum: 20, screen: 'space', outputDir: process.env.HIVEMIND_QA1896_DIR });
    await page.screenshot({ path: info.outputPath(label + '.png'), fullPage: true });
    await details(page, 'ing_632_2').focus(); await page.keyboard.press('Enter');
    const dialog = inspector(page);
    await expect(dialog).toContainText('Ontology validation failed <img');
    await expect(dialog.locator('img')).toHaveCount(0);
    await dialog.getByText('Ontology diagnostics', { exact: true }).click();
    await expect(dialog).toContainText('Type is absent from the selected ontology.');
    expect((await spaceContrast(page, '.hm-activity-dialog-body')).failures).toEqual([]);
    await page.screenshot({ path: info.outputPath(label + '-selected.png') });
    await page.keyboard.press('Escape'); await expect(details(page, 'ing_632_2')).toBeFocused();
    const sha = value => createHash('sha256').update(value).digest('hex');
    let sourceHead = null, functionalDiffSha256 = null;
    try {
      sourceHead = execFileSync('git', ['rev-parse', 'HEAD'], { encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'] }).trim();
      functionalDiffSha256 = sha(execFileSync('git', ['diff', 'HEAD', '--', 'frontend/portal', 'src/live_mem/static/portal', 'tests/e2e', 'tests/js'], { stdio: ['ignore', 'pipe', 'ignore'] }));
    } catch { /* CI serves a portable source tar; its outer shard receipt owns SOURCE_SHA. */ }
    if (process.env.HIVEMIND_QA1896_DIR) expect(sourceHead).not.toBeNull();
    const receipt = { sourceHead, functionalDiffSha256, provenance: sourceHead ? 'git' : 'portable-source-tar',
      manifest: JSON.parse(readFileSync(new URL('../../src/live_mem/static/portal/manifest.json', import.meta.url))),
      dsArchiveSha256: sha(readFileSync(new URL('../../third_party/hivemind-ui/hivemind-ui.tgz', import.meta.url))),
      viewport, theme, route: page.url(), calls: state.calls, errors: state.errors,
      screenshots: [label + '.png', label + '-selected.png'].map(file => ({ file, sha256: sha(readFileSync(info.outputPath(file))) })) };
    writeFileSync(info.outputPath(label + '-receipt.json'), JSON.stringify(receipt, null, 2));
    expect(state.errors).toEqual([]);
  });
}
test('632 status filter labels preserve API values', async ({ page }) => {
  const state = await setup(page);
  await page.getByRole('combobox', { name: 'History status', exact: true }).click();
  await expect(page.getByRole('option')).toHaveText(['Any status', 'Queued', 'Running', 'Succeeded', 'Failed', 'Cancelled', 'Skipped', 'Changed · skipped', 'On hold']);
  await page.getByRole('option', { name: 'Changed · skipped', exact: true }).click();
  const apply = page.getByRole('button', { name: 'Apply criteria', exact: true });
  await apply.focus(); await page.keyboard.press('Enter');
  await expect.poll(() => state.calls.filter(c => c.tool === 'long_ingest_list').at(-1).arguments.status).toBe('changed_skipped');
  await expect(apply).not.toBeDisabled();
  await expect(apply).toBeFocused();
});
for (const total of [40, 0]) test(`642 explicit first-page recovery after total shrinks to ${total}`, async ({ page }) => {
  let shrunk = false;
  const state = await setup(page, { route: '/activity?source=documents&family=indexing&status=failed', readyText: 'page.md',
    list: args => ({ status: 'ok', jobs: shrunk ? [] : [{ job_id: 'page', filename: 'page.md', status: 'failed' }],
      count: shrunk ? 0 : 1, total: shrunk ? total : 51, offset: args.offset }) });
  const pager = page.getByRole('navigation', { name: 'Documents ingestion pages' });
  const next = pager.getByRole('button', { name: 'Next jobs', exact: true });
  await next.focus(); await page.keyboard.press('Enter');
  await expect(page).toHaveURL(/offset=50/);
  await expect(activity(page).getByText('Reading activity…', { exact: true })).toHaveCount(0);
  await expect(next).toBeFocused();
  shrunk = true; await refresh(page);
  const reads = state.calls.length;
  const recovery = pager.getByRole('button', { name: 'Back to first job page', exact: true });
  await expect(recovery).toBeVisible(); expect(state.calls).toHaveLength(reads);
  shrunk = false; await recovery.focus(); await page.keyboard.press('Enter');
  await expect(page).not.toHaveURL(/offset=50/);
  await expect(activity(page)).toContainText('page.md');
  await expect(page.getByRole('combobox', { name: 'History status', exact: true })).toBeFocused();
  expect(state.calls.filter(c => c.tool === 'long_ingest_list').at(-1).arguments.offset).toBe(0);
});
test('642 readable stage, single failure stage and honest active position', async ({ page }) => {
  await setup(page, { jobs: [{ ...jobs50()[0], current_step: 'ontology_construction', queue_position: 1 }, jobs50()[2]], total: 2 });
  await expect(row(page, 'ing_632_0')).toContainText('Building ontology');
  await expect(row(page, 'ing_632_0')).toContainText('Active (position 1)');
  await expect(row(page, 'ing_632_0')).not.toContainText('ontology_construction');
  await details(page, 'ing_632_2').click();
  await expect(inspector(page).locator('.hm-activity-progress')).not.toContainText('Failed');
});
test('632 progress and optional fields are honest', async ({ page }) => {
  await setup(page, { jobs: [{ job_id: 'sparse', status: 'skipped' }, { job_id: 'bad', status: 'failed', progress_percent: 101, created_entities: -1, updated_at: 'not a date' }],
    total: 2, readyText: 'sparse' });
  await expect(activity(page).getByRole('progressbar')).toHaveCount(0);
  await expect(activity(page)).not.toContainText('not a date');
  await details(page, 'sparse').click();
  await expect(inspector(page)).not.toContainText('Entities created');
  await expect(inspector(page)).not.toContainText('Ontology diagnostics');
  await page.keyboard.press('Escape'); await details(page, 'bad').click();
  await expect(inspector(page).getByRole('progressbar')).toHaveCount(0);
  await expect(inspector(page).locator('.hm-activity-facts')).not.toContainText('Entities created');
  await expect(inspector(page).locator('.hm-activity-facts')).not.toContainText('not a date');
});
for (const outcome of ['cancelling', 'cancelled', 'not_found', 'noop', 'error']) test(`632 cancellation confirms the exact job and reports ${outcome} without replay`, async ({ page }) => {
  const state = await setup(page, { cancel: { status: outcome, message: '<server cancellation outcome>' } });
  const outcomeRegion = activity(page).getByRole('status', { name: 'Operation request outcome', exact: true });
  await expect(outcomeRegion).toBeAttached();
  await expect(outcomeRegion).toHaveText('');
  const cancel = () => row(page, 'ing_632_0').getByRole('button', { name: 'Cancel indexing…', exact: true }).click();
  const confirmation = page.getByRole('dialog', { name: 'Cancel indexing', exact: true });
  await cancel(); await expect(confirmation).toContainText('ing_632_0');
  expect(state.calls.filter(c => c.tool === 'long_ingest_cancel')).toHaveLength(0);
  await confirmation.getByRole('button', { name: 'Confirm request', exact: true }).click();
  await expect(confirmation).toHaveCount(0);
  await expect(outcomeRegion).toContainText('<server cancellation outcome>');
  await expect(activity(page).locator('img')).toHaveCount(0);
  expect(state.calls.filter(c => c.tool === 'long_ingest_cancel').map(c => c.arguments)).toEqual([{ space_id: 'billing-api', job_id: 'ing_632_0' }]);
  await cancel(); await confirmation.getByRole('button', { name: 'Confirm request', exact: true }).click();
  await expect(activity(page)).toContainText('blocked');
  expect(state.calls.filter(c => c.tool === 'long_ingest_cancel')).toHaveLength(1);
});
test('632 Running filter keeps an explicitly refreshed terminal outcome honest', async ({ page }) => {
  const state = await setup(page, { jobs: [jobs50()[0]], total: 1, route: '/activity?source=documents&family=indexing&status=running' });
  await details(page, 'ing_632_0').click();
  await inspector(page).getByRole('button', { name: 'Cancel indexing…', exact: true }).click();
  state.afterCancel = () => { state.jobs[0].status = 'cancelled'; };
  await page.getByRole('dialog', { name: 'Cancel indexing', exact: true }).getByRole('button', { name: 'Confirm request', exact: true }).click();
  await inspector(page).getByRole('button', { name: 'Refresh operation', exact: true }).click();
  await expect(inspector(page)).toContainText('Cancelled');
  expect(state.calls.filter(c => c.tool === 'long_ingest_cancel')).toHaveLength(1);
  await page.keyboard.press('Escape');
  await expect(activity(page).getByRole('region', { name: 'In progress', exact: true })).toHaveCount(0);
});
for (const session of [false, true]) test(`1204 a late jobs response cannot restore presentation after ${session ? 'session end' : 'navigation'}`, async ({ page }) => {
  const state = await setup(page);
  let release; const delayed = new Promise(resolve => { release = resolve; });
  state.list = async args => { await delayed; return { status: 'ok', jobs: [{ job_id: 'late', filename: 'LATE-JOB', status: 'running' }], count: 1, total: 1, offset: args.offset }; };
  await page.locator('#portalRefresh').click(); await expect(activity(page)).toContainText('Reading activity');
  if (session) await page.evaluate(() => showLogin('Session ended'));
  else {
    const short = page.getByRole('tab', { name: 'Short', exact: true });
    await short.click();
    await expect(short).toHaveAttribute('aria-selected', 'true');
  }
  await expect(activity(page)).toHaveCount(0); release();
  await expect(page.locator('#content')).not.toContainText('LATE-JOB');
  expect(state.errors).toEqual([]);
});
test('1204 long hostile names and unknown statuses stay honest', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const name = '<img src=x onerror=window.__xss=1>' + 'long-name-'.repeat(50);
  const state = await setup(page, { jobs: [{ job_id: 'unknown', filename: name, status: '__proto__' }], total: 1, readyText: name });
  await expect(row(page, 'unknown')).toContainText('Unknown');
  await expect(activity(page).getByRole('progressbar')).toHaveCount(0);
  await expect(activity(page).locator('img, script')).toHaveCount(0);
  expect(await page.evaluate(() => window.__xss)).toBeUndefined();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  expect(state.errors).toEqual([]);
});
test('1204 a reordered history keeps focus on the same job action', async ({ page }) => {
  const state = await setup(page);
  const action = details(page, 'ing_632_2'); await action.focus();
  state.jobs = [state.jobs[2], state.jobs[0], state.jobs[1]]; state.total = 3;
  await refresh(page);
  await expect(activity(page).getByRole('button', { name: /^Details / })).toHaveCount(3);
  await expect(action).toBeFocused();
});
test('1204 cancellation confirmation cannot survive source route or session disposal', async ({ page }) => {
  const state = await setup(page);
  const cancel = () => row(page, 'ing_632_0').getByRole('button', { name: 'Cancel indexing…', exact: true }).click();
  const confirm = () => page.getByRole('dialog', { name: 'Cancel indexing', exact: true });
  await cancel();
  await page.evaluate(() => { location.hash = '#/spaces/billing-api/activity?source=vault&family=indexing'; });
  await expect(confirm()).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'Cancel indexing…', exact: true })).toHaveCount(0);
  await page.evaluate(() => { location.hash = '#/spaces/billing-api/documents/jobs'; });
  await cancel(); await page.evaluate(() => { location.hash = '#/spaces'; });
  await expect(confirm()).toHaveCount(0);
  await page.evaluate(() => { location.hash = '#/spaces/billing-api/documents/jobs'; });
  await cancel(); await page.evaluate(() => showLogin('Session ended'));
  await expect(confirm()).toHaveCount(0);
  expect(state.calls.filter(c => c.tool === 'long_ingest_cancel')).toHaveLength(0);
});
