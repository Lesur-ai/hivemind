import { test, expect } from '@playwright/test';
import fs from 'node:fs';
import path from 'node:path';
import { serveSpace, mountSpaceBase, ORIGIN, RENDERINGS, HOSTILE, spaceContrast, headingType, subHeading } from './fixtures/space-frame-781.mjs';
import { REACT_ENTRY, smallTouchTargets } from './fixtures/portal-entry.mjs';
import { compareDashboardDesignSystem } from './fixtures/dashboard-design-system.mjs';

test.skip(!REACT_ENTRY, 'Activity consumes the existing React composition');
const stamp = '2026-10-31T08:00:00Z';
const job = (job_id, status, more = {}) => ({ job_id, space_id: 'billing-api', status, agent: 'ops-lesur', requested_by: 'ops-lesur', scope_label: 'Agent: ops-lesur', requested_at: stamp, started_at: stamp, finished_at: status === 'running' ? null : '2026-10-31T08:01:00Z', ...more });
function lane() {
  const failed = job('retry-me', 'failed');
  return { space_id: 'billing-api', running_job: job('active-consol', 'running', { progress: { phase: 'batch_running', notes_total: 12, notes_done: 3 } }), queued_jobs: [],
    latest_jobs: [failed, job('completed-consol', 'succeeded'), job('active-consol', 'running')], manual_compaction: job('compact', 'succeeded', { kind: 'manual_compaction' }) };
}
async function open(page, options = {}) {
  const state = await serveSpace(page, { lane: lane(), responses: {
    graph_status: { status: 'ok', connected: true, reachable: true },
    long_ingest_list: { status: 'ok', jobs: [{ job_id: 'ingest', status: 'running', filename: 'release-notes.md', progress_percent: 38, current_step: 'extracting', created_at: stamp }], count: 1, total: 9, offset: 0 },
    long_ingest_status: { job_id: 'ingest', status: 'running' },
    // #3156: the operations ledger records the requester the Graph job lacks.
    space_activity_operations: { status: 'ok', rows: [{ family: 'long_document', op_id: `${'d'.repeat(32)}:ingest`, space_id: 'billing-api', requested_by: 'codex-indexer' }] },
    long_ingest_cancel: { job_id: 'ingest', status: 'cancelling' },
    bank_consolidate: { job_id: 'new-consol', space_id: 'billing-api', status: 'queued' },
    journal_query: { status: 'ok', partial: true, has_more: true, history_complete: false, entries: [{ consolidation_id: 'a'.repeat(64), recorded_at: stamp, application_status: 'applied',
      notes: [{ id: 'note.md', agent: 'ops-lesur', category: 'decision', status: 'integrated', content: HOSTILE }], edits: [{ file: 'activeContext.md', section: 'Next', notes: ['note.md'], operation: 'append', verification: 'verified' }] }] },
  }, ...options });
  await page.goto(`${ORIGIN}/#/dashboard`);
  await expect(page.locator('#loginOverlay')).toHaveCSS('opacity', '0');
  await expect(page.getByRole('heading', { name: 'Home', exact: true })).toBeVisible();
  expect(await mountSpaceBase(page, { tab: 'activity', activity: true })).toBe(true);
  await expect(page.getByRole('region', { name: 'Space activity', exact: true }).getByRole('table', { name: 'Activity', exact: true })).toBeVisible();
  return state;
}
async function capture(page, info, name) {
  await page.evaluate(() => document.fonts.ready);
  const file = info.outputPath(`${name}.png`);
  await page.screenshot({ path: file, fullPage: true });
  if (process.env.HIVEMIND_QA1513_DIR) { fs.mkdirSync(process.env.HIVEMIND_QA1513_DIR, { recursive: true }); fs.copyFileSync(file, path.join(process.env.HIVEMIND_QA1513_DIR, `${name}.png`)); }
  await info.attach(name, { path: file, contentType: 'image/png' });
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
}

for (const rendering of RENDERINGS.slice(0, 3)) for (const theme of ['light', 'dark']) {
  test(`Activity actual build ${rendering.name} ${theme}`, async ({ page }, info) => {
    await page.setViewportSize(rendering);
    await page.addInitScript(theme => localStorage.setItem('hivemind.portal.theme', theme), theme);
    const state = await open(page);
    const activity = page.getByRole('region', { name: 'Space activity', exact: true });
    await expect(activity.getByRole('region', { name: 'In progress' })).toContainText('3 of 12 notes processed');
    await expect(activity).toContainText('Progress: 38%');
    await expect(activity).toContainText('Coverage is limited');
    expect(await smallTouchTargets(page, '.hm-activity button')).toEqual([]);
    expect((await spaceContrast(page, '.hm-activity')).failures).toEqual([]);
    // #2031: "In progress" keeps its #1555 label type (Product Designer decision), not a section heading.
    expect(await headingType(activity.getByRole('heading', { name: /^In progress/ }))).toMatchObject({ family: 'Instrument Sans', weight: '500', size: '12px' });
    await capture(page, info, `1513-${rendering.name}-${theme}`);
    // #3156: one ledger page, pinned to the space (Home reads its own global page); the indexing row names its requester.
    expect(state.calls.filter(c => c.tool === 'space_activity_operations' && c.arguments.families === 'long_document').map(c => c.arguments)).toEqual([{ window: '30d', families: 'long_document', limit: 100, space_ids: 'billing-api' }]);
    await activity.getByRole('region', { name: 'In progress' }).getByRole('button', { name: /^Details release-notes\.md/ }).click();
    await expect(page.getByRole('dialog')).toContainText(/Requested by\s*codex-indexer/);
    await page.keyboard.press('Escape'); await expect(page.getByRole('dialog')).toHaveCount(0);
    await compareDashboardDesignSystem(page, `1513-${rendering.name}-${theme}`, null, { scope: '.hm-activity .hm-coss', minimum: 10, screen: 'space', outputDir: process.env.HIVEMIND_QA1513_DIR });
    await activity.getByRole('button', { name: 'Details Agent: ops-lesur', exact: true }).nth(1).click();
    const dialog = page.getByRole('dialog');
    await expect(dialog).toContainText('bounded operation time window');
    await dialog.getByRole('button', { name: 'Read journal', exact: true }).click();
    await expect(dialog).toContainText('Limited or partial history');
    await dialog.locator('.hm-activity-journal summary').click();
    await expect(dialog).toContainText(HOSTILE);
    expect(await page.evaluate(() => window.__portal781Xss)).toBeUndefined();
    // #2031: a detail heading in the operation dialog is a DS sub-heading, not the browser's bold h3.
    const journalHeading = await headingType(dialog.getByRole('heading', { name: 'What happened to each note', exact: true }));
    expect(journalHeading).toMatchObject(subHeading(journalHeading));
    await capture(page, info, `1513-${rendering.name}-${theme}-journal`);
    await page.keyboard.press('Escape'); await expect(dialog).toHaveCount(0);
    await activity.getByRole('searchbox', { name: 'Search activity' }).fill('does-not-exist');
    await expect(activity).toContainText('No operation matches');
    await activity.getByRole('button', { name: 'Clear search and filters' }).click();
    await activity.getByRole('button', { name: 'Filter', exact: true }).click();
    await page.getByRole('option', { name: 'Operation', exact: true }).click();
    await page.getByRole('option', { name: 'Compaction', exact: true }).click();
    await page.keyboard.press('Escape');
    await expect(activity).toContainText('1 of 3 recent operations');
    await capture(page, info, `1513-${rendering.name}-${theme}-filtered`);
    await activity.getByRole('button', { name: 'Remove Operation filter', exact: true }).click();
    const firstRow = activity.getByRole('table').getByRole('row').nth(1);
    await firstRow.focus(); await page.keyboard.press('Enter');
    await expect(page.getByRole('dialog')).toBeVisible();
    await page.keyboard.press('Escape');
    await expect(firstRow).toBeFocused();
    // #2157: Activity no longer publishes a Recent activity block into the Overview (the live Overview owns that tab).
    await page.getByRole('tab', { name: 'Overview', exact: true }).click();
    await expect(page.getByRole('tab', { name: 'Overview', exact: true })).toHaveAttribute('aria-selected', 'true');
    await expect(page.getByRole('region', { name: 'Recent activity', exact: true })).toHaveCount(0);
    expect(state.calls.filter(c => c.tool === 'long_ingest_list').every(c => c.arguments.limit <= 50)).toBe(true);
    expect(state.errors).toEqual([]); expect(state.unexpected).toEqual([]);
  });
}

test('exact row cancel/retry, stale confirmation and unknown response', async ({ page }, info) => {
  const state = await open(page);
  const activity = page.getByRole('region', { name: 'Space activity', exact: true });
  await activity.getByRole('button', { name: 'Cancel indexing…', exact: true }).click();
  expect(state.tools().includes('long_ingest_cancel')).toBe(false);
  await page.evaluate(() => window.__spaceBaseController.refresh());
  await expect(page.getByRole('dialog')).toHaveCount(0);
  expect(state.tools().includes('long_ingest_cancel')).toBe(false);
  await activity.getByRole('button', { name: 'Cancel indexing…', exact: true }).click();
  await page.getByRole('dialog').getByRole('button', { name: 'Confirm request' }).click();
  await expect(activity).toContainText('Request acknowledged');
  expect(state.calls.filter(c => c.tool === 'long_ingest_cancel').map(c => c.arguments)).toEqual([{ space_id: 'billing-api', job_id: 'ingest' }]);
  state.responses.bank_consolidate = { status: 'unknown' };
  await activity.getByRole('button', { name: 'Retry consolidation…', exact: true }).click();
  await page.getByRole('dialog').getByRole('button', { name: 'Confirm request' }).click();
  await expect(activity).toContainText('Result not confirmed');
  await capture(page, info, '1513-unknown-action');
  await activity.getByRole('button', { name: 'Retry consolidation…', exact: true }).click();
  await page.getByRole('dialog').getByRole('button', { name: 'Confirm request' }).click();
  await expect(activity).toContainText('blocked');
  expect(state.calls.filter(c => c.tool === 'bank_consolidate')).toHaveLength(1);
  expect(state.errors).toEqual([]);
});

test('partial/error/empty/loading/refused/session state matrix', async ({ page }, info) => {
  const state = await open(page, { permissions: ['read'] });
  const activity = page.getByRole('region', { name: 'Space activity', exact: true });
  await expect(activity.getByRole('button', { name: /Cancel indexing|Retry consolidation/ })).toHaveCount(0);
  state.responses.long_ingest_list = { status: 'error' };
  await page.locator('#portalRefresh').click();
  await expect(activity).toContainText('Partial activity history');
  await capture(page, info, '1513-partial-read-only');
  state.lane = { space_id: 'billing-api', running_job: null, latest_jobs: [], queued_jobs: [] };
  state.responses.graph_status = { status: 'ok', connected: false };
  await page.locator('#portalRefresh').click();
  await expect(activity).toContainText('No recent operation reported');
  await expect(activity).toContainText('This does not mean your preserved memory is empty.');
  await expect(activity.getByText('Activity shows recent work.', { exact: false })).toBeVisible();
  // #1989: the coverage disclosure is the DS Collapsible, collapsed first and keyboard operable.
  const coverage = activity.getByRole('button', { name: 'Available history and coverage', exact: true });
  const coverageLimit = activity.getByText('Coverage is limited', { exact: false });
  const coverageRows = activity.locator('.hm-activity-coverage [data-slot="collapsible-panel"] li');
  await expect(activity.locator('summary', { hasText: 'Available history and coverage' })).toHaveCount(0);
  await expect(activity.locator('.hm-activity-coverage [data-slot="collapsible"]')).toHaveCount(1);
  await expect(coverage).toHaveAttribute('data-slot', 'collapsible-trigger');
  await expect(coverage).toHaveAttribute('aria-expanded', 'false');
  await expect(coverageLimit).not.toBeVisible();
  await coverage.focus(); await page.keyboard.press('Enter');
  await expect(coverage).toHaveAttribute('aria-expanded', 'true');
  await expect(coverage).toBeFocused();
  await expect(coverageLimit).toBeVisible();
  await expect(coverageRows.filter({ hasText: 'up to 10 recent jobs, 50 queued observations and the latest manual compaction' })).toBeVisible();
  await capture(page, info, '1513-empty');
  // Without any described coverage the disclosure keeps its text, lists no rows and the partial warning stays adjacent.
  state.responses.space_info = { status: 'error', message: 'Temporarily unavailable' };
  state.responses.graph_status = { status: 'error' };
  await page.locator('#portalRefresh').click();
  await expect(activity).toContainText('Partial activity history');
  await expect(activity).toContainText('Consolidation history unavailable. LONG status unavailable.');
  await expect(coverage).toHaveAttribute('aria-expanded', 'true');
  await expect(coverageLimit).toBeVisible();
  await expect(coverageRows).toHaveCount(0);
  await capture(page, info, '1513-no-coverage-rows');
  delete state.responses.space_info;
  state.responses.graph_status = { status: 'ok', connected: false };
  const release = state.hold('graph_status');
  await page.locator('#portalRefresh').click();
  await expect(activity).toContainText('Reading activity');
  await capture(page, info, '1513-loading');
  release();
  await expect(activity).not.toContainText('Reading activity');
  state.responses.space_info = { status: 'error', message: 'Access denied to space billing-api' };
  await page.locator('#portalRefresh').click();
  await expect(activity).toHaveCount(0);
  await capture(page, info, '1513-unauthorized');
  await page.evaluate(() => showLogin('Session expired.'));
  await expect(page.locator('[data-space-base]')).toHaveCount(0);
  expect(state.refusals).toEqual([]); expect(state.errors).toEqual([]);
});
