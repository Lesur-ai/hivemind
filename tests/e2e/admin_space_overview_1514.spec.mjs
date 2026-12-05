import { playwrightTimeout } from './timeout-budget.mjs';
import { test, expect } from '@playwright/test';
import fs from 'node:fs';
import path from 'node:path';
import { serveSpace, mountSpaceBase, notes, ORIGIN as HTTP_ORIGIN, RENDERINGS, HOSTILE, spaceContrast } from './fixtures/space-frame-781.mjs';
import { REACT_ENTRY, smallTouchTargets } from './fixtures/portal-entry.mjs';
import { compareDashboardDesignSystem } from './fixtures/dashboard-design-system.mjs';

test.skip(!REACT_ENTRY, 'Overview consumes the existing React composition');
const ORIGIN = HTTP_ORIGIN.replace('http:', 'https:'); // real WebCrypto/localStorage in the intercepted secure document
const stamp = '2026-10-31T08:00:00Z';
// #2157: the live Overview reads the 24-hour hourly activity of the space (tokens, and the whole display of an older server).
const hours = fill => Array.from({ length: 24 }, (_, i) => fill(i));
function activity24() {
  return { status: 'ok', window: { name: '24h', timezone: 'UTC' }, scope: { spaces_count: 1, denied_spaces: [] }, filters: { space_ids: ['billing-api'] },
    coverage: { complete: true, pending_records: 0, dropped_records: 0, families: { short: { complete: true }, consolidation: { complete: true } } },
    series: { short: hours(i => i % 5 + 1), consolidation: hours(i => i % 6 === 0 ? 1 : 0) },
    families: { consolidation: { collected: true, executed: 4, tokens: { reported: 4, prompt: 120000, completion: 18000 } } },
    consolidation_activity: { collected: true, buckets: hours(i => i % 6 === 0
      ? { tokens_reported: 1, prompt_tokens: 30000, completion_tokens: 4500, notes_reported: 1, notes_processed: 16 } : { tokens_reported: 0, notes_reported: 0 }) } };
}
// #2158: the one-hour window, minute by minute. The first minutes are unmeasured (null): a gap, never a zero. Four
// consolidations finished (minutes 3, 18, 33, 48) and processed 12 notes each; 14 cycles of 0, 1, 2, 3 notes from minute 4.
const minutes = fill => Array.from({ length: 60 }, (_, i) => fill(i));
const CURSOR_ID = '00000000-0000-4000-8000-0000000000c1';
// #2170: the space's own model tokens and MID files written, minute by minute. Minutes 0-1 precede collection and the
// last minute belongs to a running job past its last report: unknown, never zero. Each consolidation spent 8,000
// tokens and wrote two files; an hourly summary spent 1,200 at minute 10; an agent wrote one file at minute 40.
function work60() {
  const tokens = minutes(i => i < 2 || i === 59 ? null : i % 15 === 3 ? 8000 : i === 10 ? 1200 : 0);
  return { collected: true, bucket: 'minute', buckets: 60, sources: ['consolidation', 'compaction', 'synthesis', 'document_answers'],
    not_counted: ['document_indexing'], tokens, prompt_tokens: tokens.map(n => n === null ? null : n * 0.9),
    completion_tokens: tokens.map(n => n === null ? null : n * 0.1),
    mid_files_written: minutes(i => i < 2 ? null : i % 15 === 3 ? 2 : i === 40 ? 1 : 0) };
}
// #2171: agent reads of SHORT, MID and LONG, minute by minute. Minutes 0-1 precede collection (unknown, never zero);
// then 0 to 5 reads a minute, and five more in the current minute: 154 in the hour.
function reads60() {
  const reads = minutes(i => i < 2 ? null : i % 6 + (i === 59 ? 5 : 0));
  return { collected: true, bucket: 'minute', buckets: 60, tiers: ['short', 'mid', 'long'], not_counted: ['portal'], reads,
    short: reads.map(n => n), mid: reads.map(n => n === null ? null : 0), long: reads.map(n => n === null ? null : 0) };
}
function activity60(shift = 0, { work = true, reads = true } = {}) {
  const done = i => i % 15 === 3;
  return { status: 'ok', window: { name: '1h', bucket: 'minute', timezone: 'UTC' }, scope: { spaces_count: 1, denied_spaces: [] }, filters: { space_ids: ['billing-api'] },
    coverage: { complete: true, pending_records: 0, dropped_records: 0, history_unverified_count: 0, families: { short: { complete: true }, consolidation: { complete: true } } },
    series: { short: minutes(i => i < 4 ? null : (i + shift) % 4), consolidation: minutes(i => i < 3 ? null : done(i) ? 1 : 0) },
    consolidation_activity: { collected: true, buckets: minutes(i => done(i) ? { operations: 1, notes_reported: 1, notes_processed: 12 } : { operations: 0, notes_reported: 0, notes_processed: null }) },
    agent_activity: { collected: true, bucket: 'minute', buckets: 60, limit: 32, omitted_agents: 0, unidentified_notes: 0, agents: [
      // by name (the fixture's notes carry no identity); the last 10 minutes: one note a minute, three in the very last
      { agent_id: '00000000-0000-4000-8000-0000000000a1', display_name: 'codex-billing', total: 5, notes: minutes(i => i < 4 ? null : i >= 50 ? (i === 59 ? 3 : 1) : 0) },
      // by stable id: its notes carry this id, and the name the server saw is another label
      { agent_id: CURSOR_ID, display_name: 'Cursor (old label)', total: 2, notes: minutes(i => i < 4 ? null : i === 20 || i === 21 ? 1 : 0) },
    ] }, ...(work ? { work_usage: work60() } : {}), ...(reads ? { memory_reads: reads60() } : {}) };
}
const job = (id, more = {}) => ({ job_id: id, space_id: 'billing-api', status: 'succeeded', agent: 'ops-lesur', requested_by: 'ops-lesur', scope_label: 'Agent: ops-lesur', requested_at: stamp, started_at: stamp, finished_at: stamp, ...more });
const captureRow = (spaceId, id, more = {}) => ({ preimage_id: `${spaceId}/${id}`, created_at: stamp, failures: 0, blocked: 0, pending_file_count: 1, files: [{ bank_path: 'activeContext.md' }], ...more });
const captures = () => ({ status: 'ok', captures: [], count: 0, capture_count: 0, file_count: 0, limit: 25, offset: 0, partial: false, has_more: false, read_at: stamp, automation: { archive_enabled: true } });
function responses() { return {
  system_whoami: { status: 'ok', client_name: 'ops-lesur', token_hash: 'synthetic-viewer-one', auth_type: 'token', permissions: ['read', 'write', 'manage', 'admin'], allowed_spaces: ['billing-api'] },
  space_summary: { status: 'ok', synthesis_only: true, space_id: 'billing-api', synthesis: '---\nconsolidated_at: "2026-10-11T08:14:00Z"\nnotes_processed: 64\nmode: surgical_edit\noperations_applied: 2\noperations_failed: 0\nauthorship_sources_version: 1\nauthorship_sources: [{"source":"source-note-1"}]\n---\n\n# Current focus\n\nThe billing migration preserves decimal amounts across services.\n\n## Next steps\n- Backfill legacy currencies\n- Enable EUR and GBP for pilot accounts\n- Close the retry-loop review' },
  graph_status: { status: 'ok', connected: true, reachable: true, graph_stats: { document_count: 27 }, mid_automation: { archive_enabled: true }, mid_archive_projection: { readable: true, blocked: 0, failures: 0, pending: 0 } },
  long_pending_list: captures(), long_ingest_list: { status: 'ok', jobs: [], count: 0, total: 0, offset: 0 },
  bank_consolidate: { status: 'queued', space_id: 'billing-api', job_id: 'accepted' }, long_push: { status: 'ok' },
}; }
// An older server refuses the one-hour window as an unknown value (#2158).
const REFUSED = { status: 'error', code: 'invalid_argument', message: 'window must be one of 24h, 7d, 30d' };
async function open(page, { oldServer = false, work = true, reads = true, mount = {}, ...options } = {}) {
  const feed = { '24h': activity24(), '1h': oldServer ? null : activity60(0, { work, reads }) };
  const state = await serveSpace(page, { origin: ORIGIN, lane: { space_id: 'billing-api', queued_jobs: [], latest_jobs: [job('recent-1'), job('recent-2'), job('recent-3'), job('recent-4'), job('recent-5')] }, responses: responses(),
    handlers: { space_activity_summary: args => feed[args.window] ?? REFUSED }, ...options });
  state.activity = feed;
  await page.goto(`${ORIGIN}/#/dashboard`);
  await expect(page.locator('#loginOverlay')).toHaveCSS('opacity', '0');
  await expect(page.locator('#dashPage')).toBeVisible(); // the initial host route must own its mount before the fixture replaces it
  expect(await mountSpaceBase(page, { overview: true, ...mount })).toBe(true);
  await expect(page.getByRole('region', { name: 'Space overview', exact: true })).toBeVisible();
  await expect.poll(() => page.evaluate(() => window.__spaceBaseController.snapshot().busy)).toBe(false);
  return state;
}
function allAlerts(state) {
  state.hive = 'unsafe'; state.automaticConsolidation = { state: 'blocked', pending_job: 'failed', reason: 'automatic_run_needs_attention' };
  state.lane = { space_id: 'billing-api', queued_jobs: [], latest_jobs: [job('failed', { status: 'failed' }), job('partial', { result: { status: 'partial' } })], manual_compaction: job('compact', { kind: 'manual_compaction', status: 'failed', result: { recovery_required: true } }) };
  state.responses.graph_status = { ...state.responses.graph_status, reachable: true, mid_automation: { archive_enabled: false }, mid_archive_projection: { readable: true, pending: 44, blocked: 9, failures: 3 } };
  state.responses.long_pending_list = { ...captures(), partial: true, has_more: true, count: 2, automation: { archive_enabled: false },
    captures: ['capture-a', 'capture-b'].map(id => captureRow('billing-api', id, { failures: 3, blocked: 1, error: 'inference_timeout', pending_file_count: 2 })) };
  state.responses.long_ingest_list = { status: 'ok', jobs: [{ job_id: 'failed-doc', filename: HOSTILE + ' release-notes.md', status: 'failed', finished_at: stamp }], count: 1, total: 400, offset: 0, limit: 25, guarantee: 'in_memory_best_effort' };
}
async function activateAllAlerts(page, state) {
  allAlerts(state); await refresh(page); // first observe the real failed-job page
  state.responses.graph_status.reachable = false; await refresh(page); // then a verified outage; retain labeled historical failures
}
// A phone shows one banner in the opening view (#1966); the others wait in the group, one activation away.
async function revealAlert(page, kind) {
  const alert = page.locator(`[data-alert-kind="${kind}"]`);
  if (await alert.isVisible()) return alert;
  await page.getByRole('button', { name: /^\d+ other space conditions?:/ }).click();
  await expect(alert).toBeVisible();
  return alert;
}
// The DS panel animates its height (200 ms): its contents already have their final positions but are clipped until it ends.
async function settledGroup(page) {
  const panel = page.locator('.hm-overview-alert-group [data-slot="collapsible-panel"]');
  await expect.poll(() => panel.evaluate(el => Math.abs(el.getBoundingClientRect().height - el.scrollHeight) < 1)).toBe(true);
}
async function refresh(page) { await page.evaluate(() => window.__spaceBaseController.refresh().catch(() => {})); }
async function refreshAlerts(page) {
  await page.evaluate(async () => {
    const controller = window.__spaceBaseController;
    // A refresh requested during a poll joins that poll, which can skip the alert reads.
    if (controller.snapshot().busy) await controller.refresh().catch(() => {});
    await controller.refresh().catch(() => {});
  });
}
async function scrollToTop(page) {
  await page.evaluate(() => {
    window.scrollTo(0, 0);
    document.querySelector('[data-slot="app-shell-main"]')?.scrollTo(0, 0);
  });
}
async function capture(page, info, name) {
  await page.evaluate(() => document.fonts.ready);
  const file = info.outputPath(`${name}.png`); await page.screenshot({ path: file, fullPage: true });
  if (process.env.HIVEMIND_QA1514_DIR) { fs.mkdirSync(process.env.HIVEMIND_QA1514_DIR, { recursive: true }); fs.copyFileSync(file, path.join(process.env.HIVEMIND_QA1514_DIR, `${name}.png`)); }
  await info.attach(name, { path: file, contentType: 'image/png' });
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
}
const overviewOf = page => page.getByRole('region', { name: 'Space overview', exact: true });
const feedRows = page => overviewOf(page).locator('.hm-live-notes > li');
const pulse = (page, label) => overviewOf(page).locator('.hm-live-pulse-item', { has: page.locator('dt', { hasText: new RegExp(`^${label}$`) }) });
const pulseValue = (page, label) => pulse(page, label).locator('.hm-live-pulse-value [role="img"]');
const box = locator => locator.evaluate(el => { const r = el.getBoundingClientRect(); return { x: Math.round(r.x), y: Math.round(r.y), w: Math.round(r.width), h: Math.round(r.height) }; });
async function columns(page) {
  const overview = overviewOf(page);
  return { dashboard: await box(overview.locator('.hm-live-dashboard')), feed: await box(overview.locator('.hm-live-center')),
    consolidation: await box(overview.locator('.hm-live-consolidations')) };
}
// #3102: stacked layouts keep the three blocks inside the page margin, without vertical overlap, and leave the
// Live feed title, both filters and the feed footer uncovered.
const covered = locator => locator.evaluate(el => {
  el.scrollIntoView({ block: 'center' });
  const text = el.querySelector('.hm-live-feed-title')?.lastChild;
  let area = el.getBoundingClientRect();
  if (text?.nodeType === Node.TEXT_NODE) { const range = document.createRange(); range.selectNodeContents(text); area = range.getBoundingClientRect(); }
  const missed = [];
  for (let x = area.left + 2; x < area.right - 1; x += 3) for (const y of [area.top + 3, area.top + area.height / 2, area.bottom - 3]) {
    if (!el.contains(document.elementFromPoint(x, y))) missed.push([Math.round(x), Math.round(y)]);
  }
  return missed;
});
async function stackedLayout(page, width, { withNotes }) {
  if (width > 1120) return;
  const overview = overviewOf(page);
  const [grid, feed, dashboard, consolidation] = await Promise.all(['.hm-live-grid', '.hm-live-center', '.hm-live-dashboard', '.hm-live-consolidations']
    .map(selector => overview.locator(selector).evaluate(el => { const r = el.getBoundingClientRect(); return { left: r.left, right: r.right, top: r.top, bottom: r.bottom }; })));
  // The grid is the page content box: every outer edge of the blocks is one of its edges.
  expect(grid.left).toBeGreaterThan(0);
  expect(grid.right).toBeLessThan(width);
  for (const [name, block] of Object.entries({ dashboard, consolidation, ...(width <= 720 ? { feed } : {}) })) expect(block.left, `${name} left`).toBeCloseTo(grid.left, 0);
  for (const [name, block] of Object.entries({ feed, consolidation, ...(width <= 720 ? { dashboard } : {}) })) expect(block.right, `${name} right`).toBeCloseTo(grid.right, 0);
  if (width <= 720) {
    expect(dashboard.top, 'dashboard below the feed').toBeGreaterThanOrEqual(feed.bottom - 0.5);
    expect(consolidation.top, 'consolidation below the dashboard').toBeGreaterThanOrEqual(dashboard.bottom - 0.5);
  } else {
    expect(feed.left, 'feed beside the dashboard').toBeGreaterThanOrEqual(dashboard.right - 0.5);
    expect(consolidation.top, 'consolidation below both columns').toBeGreaterThanOrEqual(Math.max(feed.bottom, dashboard.bottom) - 0.5);
  }
  expect(await covered(overview.locator('.hm-live-feed [data-slot="card-title"]')), 'Live feed title covered').toEqual([]);
  if (width <= 720) { // the filters sit under the title, on its left edge
    const [title, filters] = await Promise.all(['.hm-live-feed [data-slot="card-title"]', '.hm-live-filters'].map(selector => box(overview.locator(selector))));
    expect(filters.y).toBeGreaterThanOrEqual(title.y + title.h);
    expect(filters.x).toBe(title.x);
  }
  for (const name of ['Agent', 'Category']) {
    await overview.getByRole('combobox', { name, exact: true }).click();
    await expect(page.getByRole('listbox')).toBeVisible();
    await page.keyboard.press('Escape');
    await expect(page.getByRole('listbox')).toHaveCount(0);
  }
  if (!withNotes) return;
  await overview.getByRole('combobox', { name: 'Agent', exact: true }).click();
  await page.getByRole('option', { name: 'cursor-ui', exact: true }).click();
  await expect(feedRows(page)).toHaveCount(3);
  await overview.getByRole('combobox', { name: 'Agent', exact: true }).click();
  await page.getByRole('option', { name: 'All agents', exact: true }).click();
  await expect(feedRows(page)).toHaveCount(12);
  for (const part of ['.hm-live-feed-foot > p', '.hm-live-feed-foot button']) expect(await covered(overview.locator(part)), `${part} covered`).toEqual([]);
}
for (const rendering of RENDERINGS.slice(0, 3)) for (const theme of ['light', 'dark']) {
  test(`Overview actual build ${rendering.name} ${theme}`, async ({ page }, info) => {
    await page.setViewportSize(rendering); await page.addInitScript(theme => localStorage.setItem('hivemind.portal.theme', theme), theme);
    const state = await open(page), overview = overviewOf(page);
    // #2157: the former Overview content is gone; three columns replace it.
    await expect(overview.locator('.hm-overview-chart, .hm-overview-synthesis, .hm-overview-recent, .hm-overview-segment')).toHaveCount(0);
    await expect(overview.getByRole('button', { name: 'Consolidate', exact: true })).toHaveCount(0);
    const layout = await columns(page);
    if (rendering.width > 1120) {
      // Indicators, categories and agents | Live feed | Consolidation, side by side from the same top.
      expect(layout.dashboard.x + layout.dashboard.w).toBeLessThanOrEqual(layout.feed.x + 1);
      expect(layout.feed.x + layout.feed.w).toBeLessThanOrEqual(layout.consolidation.x + 1);
      expect(Math.abs(layout.dashboard.y - layout.consolidation.y)).toBeLessThan(40);
      // The feed rail runs to the bottom of the window.
      expect(layout.feed.y + layout.feed.h).toBeGreaterThanOrEqual(rendering.height - 2);
    } else if (rendering.width > 720) {
      // Option A (9 November 2026): dashboard left, feed right, consolidation full width below.
      expect(layout.dashboard.x + layout.dashboard.w).toBeLessThanOrEqual(layout.feed.x + 1);
      expect(layout.consolidation.w).toBeGreaterThan(rendering.width * 0.8);
    } else {
      // One column: Live feed, then indicators/categories/agents, then consolidation.
      expect(layout.feed.y).toBeLessThan(layout.dashboard.y);
      expect(layout.dashboard.y).toBeLessThan(layout.consolidation.y);
    }
    // Live feed: the latest notes, newest first, each row opening its note.
    await expect(feedRows(page)).toHaveCount(12);
    // The server counts 412 notes in SHORT; the feed loaded 12 of them (#2176: the footer gives the true count).
    await expect(overview.locator('.hm-live-feed-foot')).toContainText('Latest 12 of 412 notes');
    await expect(overview.getByRole('button', { name: 'See all notes in Short', exact: true })).toBeVisible();
    await expect(overview.locator('.hm-live-feed .hm-live-dot')).toBeVisible();
    await expect(overview.locator('.hm-live-status')).toHaveCount(0);
    // Indicators: notes, model tokens and MID files written over the last hour by minute (#2170); what this server does
    // not record is "—", never zero. Unknown minutes make the hour's sums partial.
    await expect(pulseValue(page, 'Notes · 1 h')).toHaveAttribute('aria-label', '84');
    await expect(pulse(page, 'Notes · 1 h')).toContainText('412 waiting consolidation');
    // #2245: the MID tile is the bank's total size; its files and the files written in the hour are the detail.
    await expect(pulseValue(page, 'MID file size')).toHaveAttribute('aria-label', '9.0 KB');
    await expect(pulse(page, 'MID file size')).toContainText('3 files · 9 written in 1 h · partial');
    await expect(overview.locator('dt', { hasText: /^MID files$/ })).toHaveCount(0);
    await expect(pulseValue(page, 'Tokens · 1 h')).toHaveAttribute('aria-label', '33.2k');
    await expect(pulse(page, 'Tokens · 1 h')).toContainText('Indexing not counted · partial');
    // Agent reads of the hour (#2171): Portal views are not counted; the first minutes are unknown, so partial.
    await expect(pulseValue(page, 'Reads · 1 h')).toHaveAttribute('aria-label', '154');
    await expect(pulse(page, 'Reads · 1 h')).toContainText('SHORT, MID and LONG · partial');
    await expect(pulseValue(page, 'Consolidations')).toHaveAttribute('aria-label', '7');
    await expect(pulse(page, 'Consolidations')).toContainText('4 in 1 h');
    await expect(pulse(page, 'Notes processed')).toContainText('48 in 1 h');
    await expect(overview.locator('.hm-live-spark')).toHaveCount(6); // notes, MID files, tokens, reads, consolidations, notes processed
    // Consolidation column (#2245): the two indicators on top, then the idle block holding the last consolidation and
    // the summary it wrote (shown once, nowhere lower), then the empty queue's quiet state.
    const column = overview.locator('.hm-live-consolidations');
    await expect(column.locator(':scope > *').first()).toHaveClass(/hm-live-consolidation-pulse/);
    expect((await box(column.locator('.hm-live-consolidation-pulse'))).y).toBeLessThan((await box(column.locator('.hm-live-flow-now'))).y);
    expect((await box(column.locator('.hm-live-flow-now'))).y).toBeLessThan((await box(column.locator('.hm-live-flow-queue'))).y);
    await expect(overview.locator('.hm-live-hero.is-idle')).toContainText(/Last consolidation · ended \d\d:\d\d/);
    await expect(overview.locator('.hm-live-hero.is-idle')).not.toContainText('No consolidation running');
    await expect(overview.locator('.hm-live-last')).toHaveCount(1);
    await expect(overview.locator('.hm-live-flow-now .hm-live-last')).toContainText('notes read');
    await expect(overview.locator('.hm-live-flow-queue')).not.toContainText('Nothing waiting');
    await expect(overview.locator('.hm-live-queue-empty')).toContainText('All caught up');
    await expect(overview.locator('.hm-live-queue-empty')).toContainText('Consolidations line up here while they wait their turn.');
    await expect(overview.locator('.hm-live-queue-empty svg')).toHaveCount(1);
    await expect(overview.locator('.hm-live-last-quote')).toContainText('The billing migration preserves decimal amounts across services.');
    await expect(overview.locator('.hm-live-last-quote')).not.toContainText('consolidated_at');
    // Categories and agents come from the loaded notes.
    await expect(overview.locator('.hm-live-category-list > li')).toHaveCount(6);
    await expect(overview.locator('.hm-live-agent-list > li')).toHaveCount(4);
    expect(state.calls.filter(c => c.tool === 'space_summary').map(c => c.arguments)).toEqual([{ synthesis_only: true, space_id: 'billing-api' }]);
    const activityCalls = state.calls.filter(c => c.tool === 'space_activity_summary').map(c => c.arguments);
    expect(activityCalls).toContainEqual({ window: '24h', families: 'short,consolidation', compare: false, space_ids: 'billing-api' });
    expect(activityCalls).toContainEqual({ window: '1h', families: 'short,consolidation', compare: false, space_ids: 'billing-api' });
    expect(activityCalls.filter(c => c.space_ids === 'billing-api' && !['1h', '24h'].includes(c.window))).toEqual([]);
    expect(await smallTouchTargets(page, '.hm-overview-live button')).toEqual([]);
    expect((await spaceContrast(page, '.hm-overview-live')).failures).toEqual([]);
    await capture(page, info, `2157-${rendering.name}-${theme}`);
    // The approved prototype (5b44adf2b) draws its three columns as flat surfaces, not cards, and its rows set the
    // type that avatars and badges inherit. Every other component keeps its catalogue paint.
    await compareDashboardDesignSystem(page, `2157-${rendering.name}-${theme}`, null, {
      scope: '.hm-overview-live .hm-coss:not([data-slot^="card"]):not([data-slot^="avatar"]):not([data-slot="badge"])', minimum: 5, screen: 'space',
      outputDir: process.env.HIVEMIND_QA1514_DIR });
    // After the paint checks: filtering fades the board rows.
    await stackedLayout(page, rendering.width, { withNotes: true });
    // A row opens its note in a drawer; closing it returns focus to the row.
    const row = feedRows(page).first().getByRole('button');
    await row.focus(); await page.keyboard.press('Enter');
    const drawer = page.getByRole('dialog', { name: 'Live note' });
    await expect(drawer).toContainText('Decimal');
    await capture(page, info, `2157-${rendering.name}-${theme}-note`);
    await page.keyboard.press('Escape'); await expect(drawer).toHaveCount(0);
    await expect(row).toBeFocused();
    // Agents and categories filter the feed, together.
    await overview.getByRole('button', { name: 'Show notes by cursor-ui', exact: true }).click();
    await expect(feedRows(page)).toHaveCount(3);
    await overview.getByRole('button', { name: 'Show decision notes', exact: true }).click();
    await expect(feedRows(page)).toHaveCount(1);
    await expect(feedRows(page).first()).toContainText('cursor-ui');
    await capture(page, info, `2157-${rendering.name}-${theme}-filtered`);
    await overview.getByRole('button', { name: 'Show decision notes', exact: true }).click();
    await overview.getByRole('button', { name: 'Show notes by cursor-ui', exact: true }).click();
    await expect(feedRows(page)).toHaveCount(12);
    allAlerts(state); await refresh(page);
    await revealAlert(page, 'documents-failed');
    await page.getByRole('button', { name: 'Show failed documents', exact: true }).click();
    await expect(page.getByRole('region', { name: 'Space activity', exact: true })).toContainText(HOSTILE);
    expect(await page.evaluate(() => window.__spaceBaseController.snapshot().route)).toMatchObject({
      tab: 'activity', activity: { source: 'documents', family: 'indexing', status: 'failed' },
    });
    expect(await page.evaluate(() => window.__portal781Xss)).toBeUndefined();
    await capture(page, info, `1514-${rendering.name}-${theme}-failed-documents`);
    await page.getByRole('tab', { name: 'Overview', exact: true }).click();
    await activateAllAlerts(page, state);
    await expect(page.locator('[data-alert-kind]')).toHaveCount(9);
    await expect(page.locator('[data-alert-kind="documents-failed"]')).toContainText('At least 1');
    // The previous tab click can leave the alerts under the sticky shell header.
    // Check the actual hit regions from the top of the Space, without occlusion.
    await scrollToTop(page);
    expect(await smallTouchTargets(page, '.hm-overview-alerts button')).toEqual([]);
    expect((await spaceContrast(page, '.hm-overview-alerts')).failures).toEqual([]);
    await capture(page, info, `1514-${rendering.name}-${theme}-alerts`);
    // #1966: a phone keeps the most severe condition in view and groups the other eight, losing none; wider layouts show all nine.
    const group = page.getByRole('button', { name: /^\d+ other space conditions?:/ });
    if (rendering.width <= 600) {
      // The group stays as the user left it across tabs; start from the default, closed state.
      if (await group.getAttribute('aria-expanded') === 'true') await group.click();
      await expect(page.locator('[data-alert-kind]:visible')).toHaveCount(1);
      await expect(page.locator('[data-alert-kind]:visible')).toHaveAttribute('data-alert-kind', 'consolidation-failed');
      // The opening view no longer depends on how many conditions exist: the whole tab strip fits above the fold.
      const strip = await page.evaluate(() => { const r = document.querySelector('.hm-space-base-tabs').getBoundingClientRect(); return { bottom: Math.round(r.bottom + scrollY) }; });
      expect(strip.bottom, 'tab strip inside the opening view with nine conditions').toBeLessThanOrEqual(rendering.height);
      await expect(group).toHaveText('8 other space conditions: 5 critical, 2 warning, 1 notice');
      await expect(group).toHaveAttribute('aria-expanded', 'false');
      await group.focus(); await page.keyboard.press('Enter');
      await expect(group).toHaveAttribute('aria-expanded', 'true');
      await expect(page.locator('[data-alert-kind]:visible')).toHaveCount(9);
      await settledGroup(page);
      // A grouped condition names what it concerns and since when, and keeps its own action and dismissal.
      const grouped = page.locator('[data-alert-kind="captures-blocked"]');
      await expect(grouped).toContainText('Concerns MID · LONG');
      await expect(grouped.getByRole('button', { name: 'Inspect retained captures', exact: true })).toBeVisible();
      await expect(grouped.getByRole('button', { name: 'Dismiss MID captures blocked', exact: true })).toBeVisible();
      expect(await smallTouchTargets(page, '.hm-overview-alerts button')).toEqual([]);
      expect((await spaceContrast(page, '.hm-overview-alerts')).failures).toEqual([]);
      await capture(page, info, `1514-${rendering.name}-${theme}-alerts-group-open`);
      await expect(group).toBeFocused(); await page.keyboard.press('Enter');
      await expect(group).toHaveAttribute('aria-expanded', 'false');
    } else {
      await expect(page.locator('[data-alert-kind]:visible')).toHaveCount(9);
      await expect(group).toHaveCount(0);
    }
    const releaseConditions = state.hold('graph_status');
    await page.getByRole('tab', { name: 'Short', exact: true }).click();
    await expect(page.locator('[data-alert-kind]')).toHaveCount(9);
    releaseConditions();
    await expect.poll(() => page.evaluate(() => window.__spaceBaseController.snapshot().busy)).toBe(false);
    for (const tab of ['Activity', 'Settings', 'Overview']) {
      await page.getByRole('tab', { name: tab, exact: true }).click();
      await expect(page.locator('[data-alert-kind]')).toHaveCount(9);
    }
    // #3133: a running consolidation held by an unsettled write, at every size and theme.
    state.lane = { space_id: 'billing-api', lane_state: 'running', latest_jobs: [], queued_jobs: [job('next', { status: 'queued', started_at: null, finished_at: null })],
      running_job: job('held', { status: 'running', agent: 'codex-billing', scope: 'agent', scope_label: 'Agent: codex-billing', finished_at: null,
        progress: { notes_done: 9, notes_total: 9, batch_size: 5, batches_done: 2, current_batch: 2, batches_total: 2, phase: 'compacting' },
        diagnostic: { cause: 'effect_unsettled', category: 'intervention', phase: 'settlement' } }) };
    await refresh(page);
    const flow = overview.locator('.hm-live-consolidation');
    await expect(flow.getByText('Needs attention', { exact: true })).toBeVisible();
    await expect(overview.locator('.hm-live-hero.is-running')).toContainText('Intervention required: unsettled write');
    await overview.locator('.hm-live-consolidations').scrollIntoViewIfNeeded();
    // The hero arms, then fades in: measure its settled colours, not a frame of its entrance.
    await expect.poll(() => page.evaluate(() => document.getAnimations()
      .filter(a => a.effect?.target?.closest?.('.hm-live-hero') && a.effect.getTiming().iterations !== Infinity)
      .every(a => a.playState !== 'running'))).toBe(true);
    await page.waitForTimeout(800);
    expect((await spaceContrast(page, '.hm-live-consolidations')).failures).toEqual([]);
    await capture(page, info, `3133-${rendering.name}-${theme}-held`);
    expect(state.errors).toEqual([]); expect(state.unexpected).toEqual([]);
  });
}
test('unreadable space conditions are a quiet line that keeps the safety sentence (#2156)', async ({ page }) => {
  const state = await open(page);
  const alerts = page.getByRole('region', { name: 'Space alerts', exact: true });
  await expect(page.locator('.hm-space-base-quiet')).toHaveCount(0);
  state.responses.graph_status = { status: 'error', message: 'private server body' };
  await refresh(page);
  const quiet = alerts.locator('.hm-space-base-quiet');
  await expect(quiet).toContainText('Some space conditions are unavailable.');
  await expect(quiet).toContainText('LONG condition read unavailable');
  await expect(quiet).toContainText('Missing reads do not establish a healthy space.');
  await expect(quiet).toHaveAttribute('role', 'status');
  await expect(alerts.locator('[data-slot="banner"]').filter({ hasText: 'Some space conditions are unavailable' })).toHaveCount(0);
  await expect(alerts).not.toContainText('private server body');
  state.responses.graph_status = responses().graph_status; await refresh(page);
  await expect(quiet).toHaveCount(0);
  expect(state.errors).toEqual([]);
});

for (const kind of ['common', 'personal']) {
  test(`#2806 ${kind} space shows a transfer notice only for confirmed captures`, async ({ page }, info) => {
    const personal = kind === 'personal';
    const spaceId = personal ? 'personal-space' : 'billing-api';
    const permissions = personal ? ['read'] : ['read', 'write', 'manage'];
    await page.setViewportSize(personal ? { width: 390, height: 844 } : { width: 1440, height: 900 });
    await page.addInitScript(theme => localStorage.setItem('hivemind.portal.theme', theme), personal ? 'dark' : 'light');
    const initial = responses();
    const automation = { archive_enabled: false, archive_eligibility: personal ? 'space_disabled' : 'global_pause' };
    initial.graph_status.mid_automation = automation;
    initial.long_pending_list = { ...captures(), automation };
    initial.system_whoami = { ...initial.system_whoami, permissions, allowed_spaces: [spaceId] };
    initial.space_info = { status: 'ok', space_id: spaceId, kind, created_at: stamp, hive_status_label: 'local_only',
      display_name: personal ? 'Personal space' : 'Billing API', live: { notes_count: 0 }, bank: { files_count: 3 } };
    const state = await open(page, { spaceId, permissions, responses: initial, mount: { spaceId, activity: true } });

    const alerts = page.getByRole('region', { name: 'Space alerts', exact: true });
    const notice = alerts.locator('[data-alert-kind="transfer-off"]');
    await expect(notice).toHaveCount(0);
    await capture(page, info, `2806-${kind}-empty`);

    const inventory = { ...initial.long_pending_list, captures: [captureRow(spaceId, 'capture-a')],
      count: 1, capture_count: 1, file_count: 1 };
    state.responses.long_pending_list = inventory;
    await refreshAlerts(page);
    await expect(notice).toContainText(personal ? 'turned off for this space' : 'paused for this instance');
    await expect(notice.getByRole('button', { name: /send/i })).toHaveCount(0);
    const inspect = notice.getByRole('button', { name: 'View pending captures', exact: true });
    await expect(inspect).toBeVisible();
    expect(await smallTouchTargets(page, '[data-alert-kind="transfer-off"] button')).toEqual([]);
    expect((await spaceContrast(page, '[data-alert-kind="transfer-off"]')).failures).toEqual([]);
    await compareDashboardDesignSystem(page, `2806-${kind}`, null, {
      scope: '[data-alert-kind="transfer-off"] button', minimum: 1, screen: 'space' });
    await capture(page, info, `2806-${kind}-pending`);

    await notice.getByRole('button', { name: 'Dismiss MID transfer to LONG is off', exact: true }).focus();
    await page.keyboard.press('Enter');
    await expect(notice).toHaveCount(0);
    await expect(alerts).toBeFocused();
    await alerts.getByRole('button', { name: 'Show 1 dismissed' }).click();
    await inspect.focus();
    await page.keyboard.press('Enter');
    await expect(page.getByRole('region', { name: 'Space activity', exact: true })).toBeVisible();
    expect(await page.evaluate(() => window.__spaceBaseController.snapshot().route)).toMatchObject({ tab: 'activity', activity: { family: 'capture' } });
    await expect(page.getByRole('dialog')).toHaveCount(0);
    expect(state.calls.filter(c => ['long_push', 'mid_archive_retry'].includes(c.tool))).toEqual([]);

    state.responses.long_pending_list = { status: 'error' };
    await refreshAlerts(page);
    await expect(alerts).toContainText('MID capture inventory unavailable');
    await expect(notice).toHaveCount(0);

    state.responses.long_pending_list = { ...captures(), automation };
    await refreshAlerts(page);
    await expect(alerts).toBeHidden();
    await expect(notice).toHaveCount(0);
    expect(state.errors).toEqual([]);
    expect(state.refusals).toEqual([]);
  });
}

// #2240: Ombeline removed every grey information line above the alerts, including the LONG freshness one that the review
// of #2166 had kept. The automatic cycle still reuses the last explicit LONG read; it just says nothing about it at the top.
const GREY_LINES = [
  'LONG condition status is from the last explicit read. Refresh to verify it.',
  'LONG will bind on the first ingestion.', 'No LONG destination is configured.', 'Document history is not available yet.',
  'Condition coverage is partial.',
];
test('automatic refresh on Overview shows no LONG freshness line while it reuses the last explicit read (#2156, #2240)', async ({ page }) => {
  await page.clock.install();
  const state = await open(page);
  const alerts = page.locator('.hm-overview-alerts');
  const reads = state.calls.filter(call => call.tool === 'graph_status' && call.arguments.include_graph === true).length;
  // #2157: on the Overview, space conditions are read again automatically once a minute (LIVE_BUDGET.alertsMs).
  await page.clock.runFor(61_000);
  await page.evaluate(() => window.__spaceBaseController.refresh({ automatic: true }).catch(() => {}));
  await expect.poll(() => page.evaluate(() => window.__spaceBaseController.snapshot().sections.overviewAlerts?.data?.graphAutomatic)).toBe(true);
  for (const line of GREY_LINES) await expect(page.getByText(line)).toHaveCount(0);
  await expect(alerts.locator('.hm-overview-muted')).toHaveCount(0);
  // The cached observation is reused: the automatic cycle makes no new explicit LONG read.
  expect(state.calls.filter(call => call.tool === 'graph_status' && call.arguments.include_graph === true)).toHaveLength(reads);
  await refresh(page);
  for (const line of GREY_LINES) await expect(page.getByText(line)).toHaveCount(0);
  expect(state.errors).toEqual([]);
});
test('no grey information line tops any tab, and what each one said stays in its tab (#2240)', async ({ page }) => {
  const state = await open(page, { mount: { overview: true, activity: { limit: 50, monitor: true }, memory: true, modules: ['long', 'graph'] } });
  const alerts = page.locator('.hm-overview-alerts');
  const tab = name => page.getByRole('tab', { name, exact: true });
  const quiet = async () => { for (const line of GREY_LINES) await expect(page.getByText(line)).toHaveCount(0); await expect(alerts.locator('.hm-overview-muted')).toHaveCount(0); };
  // LONG not bound yet, and capture pages that cannot give global totals: the two lines that used to stack above the alerts.
  state.responses.graph_status = { status: 'ok', connected: false, embedded: true, bound: false };
  state.responses.long_pending_list = { ...captures(), partial: true, has_more: true };
  await refresh(page);
  await page.evaluate(() => window.__spaceBaseController.refresh({ automatic: true }).catch(() => {}));
  for (const name of ['Overview', 'Short', 'Mid', 'Long', 'Documents', 'Activity']) {
    await tab(name).click();
    await expect(tab(name)).toHaveAttribute('aria-selected', 'true');
    await expect.poll(() => page.evaluate(() => window.__spaceBaseController.snapshot().busy)).toBe(false);
    await quiet();
  }
  // Their information, in the tab each one concerns.
  await tab('Long').click();
  await expect(page.locator('.hm-lmem')).toContainText('No long-memory graph yet');
  await expect(page.locator('.hm-lmem')).toContainText('The long-memory graph is generated automatically at the first MID memory compaction. You can already start ingesting documents.');
  await tab('Activity').click();
  await page.getByRole('button', { name: 'Available history and coverage' }).click();
  const coverage = page.locator('.hm-activity-coverage');
  await expect(coverage).toContainText('No readable LONG destination reported. Indexing history is unavailable.');
  await expect(coverage).toContainText('Partial totals are unknown.');
  await expect(page.getByRole('navigation', { name: 'Retained capture pages' })).toContainText('Current totals unknown');
  // The same, once LONG has no destination at all.
  state.responses.graph_status = { status: 'ok', connected: false };
  await refresh(page);
  await tab('Long').click();
  await expect(page.locator('.hm-lmem')).toContainText('LONG is not connected');
  await quiet();
  expect(state.errors).toEqual([]);
});
test('dismissal survives remount, recovery/new occurrence, viewer/space isolation and denied storage', async ({ page }, info) => {
  const state = await open(page); await activateAllAlerts(page, state);
  const alert = page.locator('[data-alert-kind="consolidation-failed"]');
  await alert.getByRole('button', { name: 'Dismiss Consolidation failed', exact: true }).click();
  await expect(alert).toHaveCount(0); await expect(page.getByRole('button', { name: 'Show 1 dismissed', exact: true })).toBeVisible();
  await expect(page.getByRole('region', { name: 'Space alerts', exact: true })).toBeFocused();
  expect(await mountSpaceBase(page, { overview: true })).toBe(true); await expect(page.getByRole('button', { name: 'Show 1 dismissed', exact: true })).toBeVisible();
  state.lane.latest_jobs[0] = job('new-failure', { status: 'failed' }); await refresh(page); await expect(alert).toBeVisible();
  await alert.getByRole('button', { name: 'Dismiss Consolidation failed', exact: true }).click();
  await page.getByRole('button', { name: /^Show \d+ dismissed$/, exact: true }).click(); await expect(alert).toBeVisible();
  const stored = await page.evaluate(() => Object.entries(localStorage).filter(([key]) => key.startsWith('hivemind.space-alerts')));
  expect(stored.length).toBeGreaterThan(0); expect(JSON.stringify(stored)).not.toContain('billing-api'); expect(JSON.stringify(stored)).not.toContain('failed');
  await page.evaluate(() => {
    HivemindLegacyHost.session.setIdentity({ client_name: 'ops-lesur', token_hash: 'synthetic-viewer-two', permissions: ['read'], auth_type: 'token' });
  });
  state.permissions = ['read'];
  expect(await mountSpaceBase(page, { overview: true })).toBe(true); await expect(alert).toBeVisible();
  await expect(page.locator('.hm-live-last-quote')).toContainText('The billing migration');
  expect(state.refusals).toEqual([]);
  await expect(page.getByRole('button', { name: /Retry consolidation…|Retry shown captures…|Send to LONG…|Consolidate/ })).toHaveCount(0);
  await alert.getByRole('button', { name: 'Dismiss Consolidation failed', exact: true }).click(); await expect(alert).toHaveCount(0);
  state.spaceId = 'another-space'; state.lane = { ...state.lane, space_id: state.spaceId, latest_jobs: state.lane.latest_jobs.map(j => ({ ...j, space_id: state.spaceId })) };
  expect(await mountSpaceBase(page, { overview: true, spaceId: state.spaceId })).toBe(true); await expect(alert).toBeVisible();
  await page.evaluate(() => Object.defineProperty(window, 'localStorage', { configurable: true, get() { throw Error('storage denied'); } }));
  expect(await mountSpaceBase(page, { overview: true, spaceId: state.spaceId })).toBe(true); await expect(alert).toBeVisible();
  await alert.getByRole('button', { name: 'Dismiss Consolidation failed', exact: true }).click(); await expect(alert).toHaveCount(0);
  await capture(page, info, '1514-storage-denied'); expect(state.errors).toEqual([]);
});
test('loading, empty, unknown, running, long content and session disposal', async ({ page }, info) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const state = await open(page);
  // A pending read keeps what is shown: nothing blanks, nothing says "Loading" once data exist.
  const release = state.hold('live_read');
  await page.evaluate(() => { void window.__spaceBaseController.refresh().catch(() => {}); });
  await expect(feedRows(page)).toHaveCount(12);
  await expect(overviewOf(page)).not.toContainText('Loading');
  release();
  await expect.poll(() => page.evaluate(() => window.__spaceBaseController.snapshot().busy)).toBe(false);
  state.notes = []; state.hasMore = false; state.responses.space_summary.synthesis = null;
  state.lane = { space_id: 'billing-api', lane_state: 'idle', latest_jobs: [], queued_jobs: [] };
  // #2178: a space that never consolidated (no last consolidation, a count of zero). #2245: and holds no note.
  state.lastConsolidation = null; state.consolidationCount = 0; state.notesCount = 0;
  const partial = activity24(); partial.status = 'partial'; partial.coverage.complete = false;
  partial.series.short = hours(() => 0); partial.series.consolidation = hours(() => 0);
  partial.families.consolidation = { collected: true, executed: 1, tokens: { reported: 0 } };
  partial.consolidation_activity.buckets = hours(() => ({ tokens_reported: 0, notes_reported: 0 }));
  // Records were lost in the hour: its empty minutes prove nothing, so they are unknown, not zero.
  const lost = activity60(); lost.status = 'partial'; lost.coverage = { ...lost.coverage, complete: false, dropped_records: 2 };
  lost.series = { short: minutes(() => 0), consolidation: minutes(() => 0) };
  lost.consolidation_activity.buckets = minutes(() => ({ operations: 0, notes_reported: 0, notes_processed: null }));
  lost.agent_activity.agents = [{ agent_id: CURSOR_ID, display_name: 'cursor-ui', total: 0, notes: minutes(() => 0) }];
  // The server answers null for every minute of tokens and files it cannot vouch for.
  lost.work_usage = { ...lost.work_usage, tokens: minutes(() => null), prompt_tokens: minutes(() => null),
    completion_tokens: minutes(() => null), mid_files_written: minutes(() => null) };
  lost.memory_reads = { ...lost.memory_reads, reads: minutes(() => null), short: minutes(() => null), mid: minutes(() => null), long: minutes(() => null) };
  state.activity['24h'] = partial; state.activity['1h'] = lost;
  await refresh(page);
  const overview = overviewOf(page);
  await expect(overview.getByRole('heading', { name: 'No live notes' })).toBeVisible();
  await expect(overview.locator('.hm-live-hero.is-idle')).toContainText('Nothing has run yet');
  // #2245: no note anywhere: connect an agent, from the Account page's Agents tab.
  await expect(overview.locator('.hm-live-hero.is-idle')).toContainText('Connect an agent and start filling the memory');
  await expect(overview.getByRole('link', { name: 'Open Agents in Account' })).toHaveAttribute('href', '#/account/agents');
  await expect(overview.getByRole('button', { name: 'Consolidate now' })).toHaveCount(0);
  await expect(overview.locator('.hm-live-last')).toHaveCount(0);
  await expect(overview.locator('.hm-live-last-quote')).toHaveCount(0);
  // #2178: a space that consolidated before, whose lane no longer holds the receipt (seen on dev with 824 runs), never
  // says that nothing finished: it says when the last run ended.
  state.lastConsolidation = '2026-10-11T08:14:00Z'; state.consolidationCount = 824;
  await refresh(page);
  await expect(overview.locator('.hm-live-hero.is-idle')).toContainText(/Last consolidation · ended \d\d:\d\d/);
  await expect(overview.locator('.hm-live-hero.is-idle')).not.toContainText('Nothing has run yet');
  await expect(overview.locator('.hm-live-last')).toContainText('Details of this run are no longer available');
  await expect(overview.locator('.hm-live-hero.is-idle')).not.toContainText('Connect an agent');
  state.lastConsolidation = null; state.consolidationCount = 0;
  await refresh(page);
  for (const label of ['Notes · 1 h', 'Tokens · 1 h', 'Reads · 1 h']) await expect(pulseValue(page, label)).toHaveAttribute('aria-label', '—');
  await expect(pulse(page, 'Reads · 1 h')).toContainText('SHORT, MID and LONG · partial');
  await expect(pulse(page, 'MID file size')).toContainText('3 files · — written in 1 h · partial');
  await expect(pulse(page, 'Consolidations')).toContainText('All time');
  await expect(overview.locator('.hm-live-spark')).toHaveCount(0);
  await capture(page, info, '2157-empty-unknown');
  state.activity['24h'] = state.activity['1h'] = { status: 'unavailable' };
  await refresh(page);
  await expect(pulseValue(page, 'Notes · 1 h')).toHaveAttribute('aria-label', '—');
  // Failed reads keep the last answer: the hour's tokens stay unknown, never zero.
  await expect(pulseValue(page, 'Tokens · 1 h')).toHaveAttribute('aria-label', '—');
  await expect(pulse(page, 'Tokens · 1 h')).toContainText('Indexing not counted');
  state.activity['24h'] = activity24(); state.activity['1h'] = activity60();
  // A running job: whose notes, how far, its notes as squares.
  state.notes = notes();
  state.lane = { space_id: 'billing-api', lane_state: 'running', latest_jobs: [], queued_jobs: [],
    running_job: job('running', { status: 'running', agent: 'codex-billing', scope: 'agent', scope_label: 'Agent: codex-billing', finished_at: null,
      progress: { notes_done: 5, notes_total: 9, batch_size: 5, batches_done: 1, current_batch: 2, batches_total: 2, phase: 'batch_running' } }) };
  await refresh(page);
  const hero = overview.locator('.hm-live-hero.is-running');
  await expect(hero).toContainText('codex-billing');
  await expect(hero.locator('.hm-live-hero-pct [role="img"]')).toHaveAttribute('aria-label', '56');
  await expect(hero).toContainText('5 / 9 notes');
  await expect(hero).toContainText('Batch 2 of 2');
  // The run's note count comes from the shared model: one square per note (#2174), as the Home's lanes draw it.
  await expect(hero.locator('.consol-tile')).toHaveCount(9);
  await expect(overview.getByRole('progressbar', { name: "Consolidating codex-billing's notes" })).toHaveAttribute('aria-valuenow', '56');
  // #2176: its notes stay in the feed while it runs, as long as SHORT holds them.
  await expect(overview.getByRole('button', { name: /^Read note by codex-billing/ })).toHaveCount(3);
  await capture(page, info, '2157-running');
  await hero.getByRole('button', { name: "Inspect the running consolidation of codex-billing's notes" }).click();
  await expect(page.getByRole('dialog', { name: 'Consolidation details' })).toBeVisible();
  await page.keyboard.press('Escape');
  // #3133: the same running job held by an unsettled write says so, instead of only looking 56 % done.
  state.lane.running_job = { ...state.lane.running_job, diagnostic: { cause: 'effect_unsettled', category: 'intervention', phase: 'settlement' } };
  await refresh(page);
  const flow = overview.locator('.hm-live-consolidation');
  await expect(flow.getByText('Needs attention', { exact: true })).toBeVisible();
  await expect(hero.getByRole('status').or(hero.locator('[data-status="warning"], .hm-banner')).first()).toContainText('Intervention required: unsettled write');
  await expect(hero).toContainText('A consolidation stays running and later jobs of its space wait');
  await expect(hero).toContainText('5 / 9 notes');
  await capture(page, info, '3133-held');
  state.lane.running_job = { ...state.lane.running_job, diagnostic: undefined };
  await refresh(page);
  await expect(hero).not.toContainText('Intervention required');
  await expect(flow.getByText('Running', { exact: true })).toBeVisible();
  state.lane = { space_id: 'billing-api', lane_state: 'idle', latest_jobs: [], queued_jobs: [] };
  const graphs = state.responses.graph_status;
  for (const graph of [{ status: 'ok', connected: false }, { status: 'ok', connected: false, bound: false, embedded: true }]) {
    const reads = state.calls.filter(call => call.tool === 'long_ingest_list').length;
    state.responses.graph_status = graph;
    await refresh(page);
    await expect(page.locator('[data-alert-kind="long-unreachable"]')).toHaveCount(0);
    await expect(page.locator('[data-alert-kind="documents-failed"]')).toHaveCount(0);
    // #2240: no grey line above the alerts; the Long and Activity tabs hold this information.
    await expect(page.locator('.hm-overview-alerts')).not.toContainText('Document history is not available yet');
    await expect(page.locator('.hm-overview-alerts .hm-overview-muted')).toHaveCount(0);
    expect(state.calls.filter(call => call.tool === 'long_ingest_list')).toHaveLength(reads);
  }
  state.responses.graph_status = graphs;
  // Hostile, long content stays text and stays short.
  state.lane = { space_id: 'billing-api', lane_state: 'idle', queued_jobs: [], latest_jobs: [job('done', { result: { notes_processed: 12, bank_files_updated: 3, notes_discarded_count: 2 } })] };
  state.notes = [{ ...notes(1)[0], agent: HOSTILE, content: `${HOSTILE} ${'LongUnbrokenContent'.repeat(40)}` }, ...notes().slice(1)];
  state.responses.space_summary.synthesis = `---\nconsolidated_at: "2026-10-06T08:14:00+00:00"\n---\n\n# Current focus\n\n${HOSTILE} ${'LongUnbrokenContent'.repeat(40)}`;
  await refresh(page);
  await expect(overview.locator('.hm-live-last-quote')).toContainText(HOSTILE);
  expect((await overview.locator('.hm-live-last-quote blockquote').textContent()).length).toBeLessThan(260);
  await expect(overview.locator('.hm-live-last')).toContainText('dropped');
  await expect(feedRows(page).first()).toContainText(HOSTILE.slice(0, 20));
  await expect(overview.locator('img[src="x"]')).toHaveCount(0);
  expect(await page.evaluate(() => window.__portal781Xss)).toBeUndefined();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
  await capture(page, info, '2157-long-content');
  // The way to every note: the Short tab, offered while more notes exist than the feed shows.
  state.hasMore = true; await refresh(page);
  await overview.getByRole('button', { name: 'See all notes in Short', exact: true }).click();
  expect(await page.evaluate(() => window.__spaceBaseController.snapshot().route)).toMatchObject({ tab: 'memory', tier: 'short' });
  await page.getByRole('tab', { name: 'Overview', exact: true }).click();
  expect(await mountSpaceBase(page, { overview: true, activity: { limit: 50 }, memory: true, modules: ['recovery'] })).toBe(true);
  await page.getByRole('tab', { name: 'Short', exact: true }).click();
  await expect(page.getByRole('table', { name: 'Live notes', exact: true })).toBeVisible();
  await page.getByRole('tab', { name: 'Activity', exact: true }).click();
  await expect(page.getByRole('region', { name: 'Space activity', exact: true })).toBeVisible();
  await page.getByRole('tab', { name: 'Settings', exact: true }).click();
  const recovery = page.locator('[data-space-recovery]');
  await expect(recovery.getByRole('heading', { name: 'Backups', exact: true })).toBeVisible();
  await page.route('**/api/tool', route => route.request().postDataJSON().tool === 'space_delete' ? route.abort('failed') : route.fallback());
  await recovery.getByRole('button', { name: 'Delete space', exact: true }).click();
  await page.getByRole('dialog').getByLabel('Type billing-api to confirm').fill('billing-api');
  await page.getByRole('dialog').getByRole('button', { name: 'Delete space', exact: true }).click();
  await expect(page.getByRole('dialog')).toContainText('Space deletion outcome unknown');
  await page.getByRole('dialog').getByRole('button', { name: 'Close', exact: true }).last().click();
  await page.getByRole('tab', { name: 'Overview', exact: true }).click();
  await expect(page.locator('.hm-overview-live')).toBeVisible();
  await expect(page.locator('[data-recovery-receipt="unknown"]')).toContainText('Space deletion outcome unknown');
  // Let the tab's admitted read settle before changing the synthetic server.
  // refresh() deliberately joins an existing flight rather than reading twice.
  await expect.poll(() => page.evaluate(() => window.__spaceBaseController.snapshot().busy)).toBe(false);
  state.responses.graph_status.mid_automation.archive_enabled = false;
  state.responses.long_pending_list = { ...captures(), automation: { archive_enabled: false },
    captures: [captureRow('billing-api', 'capture-a')], count: 1, capture_count: 1, file_count: 1 };
  await refreshAlerts(page);
  await expect(page.locator('[data-alert-kind="transfer-off"]')).toBeVisible();
  await expect(page.locator('[data-recovery-receipt="unknown"]')).toBeVisible();
  await page.evaluate(() => showLogin('Session expired.'));
  await expect(page.locator('[data-space-base]')).toHaveCount(0);
  expect(state.errors).toEqual([]); expect(state.refusals).toEqual([]);
});
// #2245: a space that never consolidated but holds notes offers "Consolidate now" to a session allowed to consolidate,
// through the Short tab's own action and confirmation; a read-only session reads the same sentence without the button.
// A failed first run stays visible above the offer; a first run already queued offers nothing more.
for (const theme of ['light', 'dark']) test(`never consolidated with notes: Consolidate now, read-only and a failed first run, ${theme} (#2245)`, async ({ page }, info) => {
  await page.setViewportSize({ width: 1440, height: 900 }); await page.addInitScript(theme => localStorage.setItem('hivemind.portal.theme', theme), theme);
  const lane = { space_id: 'billing-api', lane_state: 'idle', queued_jobs: [], latest_jobs: [] };
  const state = await open(page, { lane, lastConsolidation: null, consolidationCount: 0, mount: { memoryComposition: true } });
  const overview = overviewOf(page), hero = overview.locator('.hm-live-flow-now');
  await expect(hero).toContainText('Nothing has run yet');
  await expect(hero).toContainText('412 notes are waiting in SHORT');
  await expect(hero).not.toContainText('Connect an agent');
  await expect(overview.locator('.hm-live-last')).toHaveCount(0);
  const start = overview.getByRole('button', { name: 'Consolidate now', exact: true });
  await expect(start).toBeEnabled();
  expect(await smallTouchTargets(page, '.hm-overview-live button')).toEqual([]);
  expect((await spaceContrast(page, '.hm-overview-live')).failures).toEqual([]);
  await capture(page, info, `2245-first-run-${theme}`);
  // The Short tab's confirmation, unchanged: its scope, its count, its request.
  await start.click();
  const dialog = page.getByRole('dialog', { name: 'Consolidate SHORT notes into MID' });
  await expect(dialog).toBeVisible();
  await expect(dialog.getByTestId('consolidate-scope')).toContainText('412 notes are waiting in this space');
  expect(state.calls.filter(c => c.tool === 'bank_consolidate')).toEqual([]);
  await dialog.getByRole('button', { name: 'Consolidate', exact: true }).click();
  await expect(dialog).toContainText('Consolidation queued');
  expect(state.calls.filter(c => c.tool === 'bank_consolidate').map(c => c.arguments.agent)).toEqual(['ops-lesur']);
  await dialog.getByRole('button', { name: 'Close', exact: true }).last().click(); // the footer's, not the corner icon
  await expect(dialog).toHaveCount(0);
  await expect(start).toBeFocused();
  // The first run is queued: nothing more is offered while it waits.
  state.lane = { ...lane, lane_state: 'queued', queued_count: 1, queued_jobs: [job('first', { status: 'queued', finished_at: null, started_at: null })] };
  await refresh(page);
  await expect(hero).toContainText('Nothing has run yet');
  await expect(start).toHaveCount(0);
  await expect(hero).not.toContainText('waiting in SHORT');
  // It fails: the failure stays visible above the offer, and opens its details.
  state.lane = { ...lane, lane_state: 'failed', latest_jobs: [job('first', { status: 'failed' })] };
  await refresh(page);
  const failed = hero.locator('.hm-live-hero-failed');
  await expect(failed).toHaveText(/^Last run failed \d\d:\d\d$/);
  await expect(start).toBeVisible();
  expect((await box(failed)).y).toBeLessThan((await box(start)).y);
  await capture(page, info, `2245-first-run-failed-${theme}`);
  await failed.click();
  await expect(page.getByRole('dialog', { name: 'Consolidation details' })).toBeVisible();
  await page.keyboard.press('Escape');
  // A read-only session reads the same sentence, without the button.
  await page.evaluate(() => {
    HivemindLegacyHost.session.setIdentity({ client_name: 'ops-lesur', token_hash: 'synthetic-viewer-two', permissions: ['read'], auth_type: 'token' });
  });
  state.permissions = ['read']; state.lane = lane;
  expect(await mountSpaceBase(page, { overview: true, memoryComposition: true })).toBe(true);
  await expect(overviewOf(page).locator('.hm-live-flow-now')).toContainText('412 notes are waiting in SHORT');
  await expect(overviewOf(page).getByRole('button', { name: 'Consolidate now', exact: true })).toHaveCount(0);
  expect(state.refusals).toEqual([]);
  expect(state.errors).toEqual([]);
});

// #2245 R1-F1: the idle block at its tallest (a newer failure, every figure, a summary filling its lines) and a small
// run share one height, so the queue below never moves when a run starts or ends.
for (const size of [{ width: 1440, height: 900 }, { width: 768, height: 1024 }, { width: 390, height: 844 }]) test(`the tallest idle block and a small run share one height, ${size.width} (#2245)`, async ({ page }, info) => {
  await page.setViewportSize(size);
  const lane = { space_id: 'billing-api', lane_state: 'failed', queued_jobs: [], latest_jobs: [
    job('done', { result: { notes_processed: 1234, bank_files_updated: 128, notes_discarded_count: 56 } }),
    job('late', { status: 'failed', finished_at: '2026-10-31T09:30:00Z' })] };
  const state = await open(page, { lane });
  state.responses.space_summary.synthesis = '# Current focus\n\n' + 'The billing migration preserves decimal amounts across services while legacy currencies are backfilled, pilot accounts move to EUR and GBP, and the retry-loop review closes before the next release window. '.repeat(3);
  await refresh(page);
  const overview = overviewOf(page);
  await expect(overview.locator('.hm-live-hero-failed')).toBeVisible();
  await expect(overview.locator('.hm-live-last-quote')).toBeVisible();
  await expect(overview.locator('.hm-live-last-stat.is-dropped')).toBeVisible();
  // Measured within the column: the page's own alert banner (a failed run) comes and goes above it.
  const place = async () => ({ block: (await box(overview.locator('.hm-live-flow-now'))).h,
    queue: (await box(overview.locator('.hm-live-flow-queue'))).y - (await box(overview.locator('.hm-live-consolidations'))).y });
  // Nothing of the idle block is cut: its content fits the frame it shares with a run.
  expect(await overview.locator('.hm-live-flow-now').evaluate(el => el.scrollHeight <= el.clientHeight + 1)).toBe(true);
  const idle = await place();
  await capture(page, info, `2245-tallest-idle-${size.width}`);
  state.lane = { ...lane, lane_state: 'running', latest_jobs: [], running_job: job('small', { status: 'running', finished_at: null, agent: 'codex-billing', scope_label: 'Agent: codex-billing',
    progress: { notes_done: 1, notes_total: 3, batch_size: 3, batches_done: 0, current_batch: 1, batches_total: 1, phase: 'batch_running' } }) };
  await refresh(page);
  await expect(overview.locator('.hm-live-hero.is-running')).toBeVisible();
  await expect(overview.locator('.hm-live-hero')).not.toHaveAttribute('data-phase', /.+/, { timeout: playwrightTimeout(5000) });
  expect(await place()).toEqual(idle);
  state.lane = lane;
  await refresh(page);
  await expect(overview.locator('.hm-live-hero.is-idle')).toBeVisible();
  expect(await place()).toEqual(idle);
  expect(state.errors).toEqual([]);
});

test('grouped retry partial outcomes, read-only guards, stale confirmation and unavailable reads', async ({ page }, info) => {
  const state = await open(page); await activateAllAlerts(page, state);
  state.responses.graph_status.mid_automation.archive_enabled = true;
  state.responses.long_pending_list.automation.archive_enabled = true;
  await refreshAlerts(page);
  let holdReply = null, markDispatched = null;
  await page.route('**/api/tool', async route => {
    const req = route.request().postDataJSON();
    if (req.tool !== 'mid_archive_retry') return route.fallback();
    state.calls.push(req);
    if (holdReply) { markDispatched(); await holdReply; holdReply = null; }
    const value = req.arguments.preimage_id.endsWith('capture-a') ? { status: 'ok', outcome: 'accepted', resumed: true } : { status: 'error', outcome: 'refused', resumed: false };
    return route.fulfill({ contentType: 'application/json', body: JSON.stringify(value) });
  });
  await page.getByRole('button', { name: 'Retry shown captures…', exact: true }).click();
  await page.getByRole('dialog').getByRole('button', { name: 'Confirm request', exact: true }).click();
  await expect(page.getByRole('region', { name: 'Space alerts', exact: true })).toContainText('Some requests were not confirmed');
  await expect(page.getByRole('region', { name: 'Space alerts', exact: true })).toContainText('capture-b: refused');
  expect(state.calls.filter(c => c.tool === 'mid_archive_retry')).toHaveLength(2);
  await capture(page, info, '1514-grouped-partial');
  state.hive = 'local_only'; await refresh(page);
  for (const c of state.responses.long_pending_list.captures) c.failures += 1;
  await refresh(page);
  let releaseReply; holdReply = new Promise(resolve => { releaseReply = resolve; });
  const dispatched = new Promise(resolve => { markDispatched = resolve; });
  await page.getByRole('button', { name: 'Retry shown captures…', exact: true }).click();
  await page.getByRole('dialog').getByRole('button', { name: 'Confirm request', exact: true }).click();
  await dispatched; await refresh(page); releaseReply();
  await expect(page.getByRole('region', { name: 'Space alerts', exact: true })).toContainText('capture-b: not_resent');
  await expect(page.getByRole('region', { name: 'Space alerts', exact: true })).toContainText('capture-a: accepted');
  expect(state.calls.filter(c => c.tool === 'mid_archive_retry')).toHaveLength(3);
  await capture(page, info, '1514-grouped-refresh-contained');
  await page.getByRole('button', { name: 'Inspect consolidation', exact: true }).click();
  await page.getByRole('button', { name: 'Retry consolidation…', exact: true }).click(); await refresh(page);
  await expect(page.getByRole('dialog')).toHaveCount(0); expect(state.tools().includes('bank_consolidate')).toBe(false);
  await page.evaluate(() => window.__spaceBaseController.select('overview'));
  state.responses.graph_status.reachable = true;
  await refreshAlerts(page);
  // Manual transfer remains covered beside the Vault in admin_space_switch_1520.
  await expect(page.getByRole('button', { name: 'Send to LONG…', exact: true })).toHaveCount(0);
  expect(state.calls.filter(call => call.tool === 'long_push')).toHaveLength(0);
  // #2157: an unavailable activity summary or synthesis stays in its own place: no Overview banner.
  const overview = overviewOf(page);
  state.activity['24h'] = state.activity['1h'] = { status: 'unavailable' }; state.responses.space_summary = { status: 'access_denied' };
  await refresh(page);
  // A failed read keeps the last values in place (no flicker); a page opened without them shows "—".
  await expect(pulseValue(page, 'Notes · 1 h')).toHaveAttribute('aria-label', '84');
  expect(await mountSpaceBase(page, { overview: true })).toBe(true);
  await expect(overview).toBeVisible();
  await expect.poll(() => page.evaluate(() => window.__spaceBaseController.snapshot().busy)).toBe(false);
  await expect(pulseValue(page, 'Notes · 1 h')).toHaveAttribute('aria-label', '—');
  await expect(overview.locator('.hm-live-last-quote')).toHaveCount(0);
  await expect(overview).not.toContainText('Overview is incomplete or stale');
  await expect(feedRows(page)).toHaveCount(12);
  await capture(page, info, '2157-unavailable');
  state.responses.space_info = { status: 'error', message: 'Access denied to space billing-api' }; await refresh(page);
  await expect(page.locator('.hm-overview-live')).toHaveCount(0); await expect(page.locator('[data-alert-kind]')).toHaveCount(0);
  await capture(page, info, '1514-unauthorized');
  expect(state.errors).toEqual([]);
});

// #2157: the live behaviour, on a controlled page clock. A tick is the Overview's own six-second refresh.
const T0 = Date.parse('2026-10-11T12:10:00Z');
async function liveClock(page, options) {
  await page.clock.install({ time: new Date(T0) });
  const api = [];
  page.on('request', request => { if (new URL(request.url()).pathname.startsWith('/api/')) api.push(request); });
  const state = await open(page, options);
  // From here the page clock moves only when the test moves it.
  await page.clock.pauseAt(new Date(T0 + 60_000));
  await settle(page);
  return { state, api };
}
async function settle(page) {
  await expect.poll(() => page.evaluate(() => window.__spaceBaseController.snapshot().busy)).toBe(false);
}
async function tick(page, ms = 6000) { await page.clock.runFor(ms); await settle(page); }
const pageNow = page => page.evaluate(() => Date.now());
// Moves the page clock only until the feed is read again, so a departure (0.9 s) is observed as it starts.
async function nextRead(page, state) {
  const reads = () => state.calls.filter(call => call.tool === 'live_read').length, before = reads();
  for (let i = 0; i < 80 && reads() === before; i++) await page.clock.runFor(100);
  await settle(page);
}
// A durable agent-scoped job, as space_info projects it: the server adds the selected agent's display name.
const running = (id, agent, at, more = {}) => ({ job_id: id, space_id: 'billing-api', status: 'running', agent, scope: 'agent', scope_label: `Agent: ${agent}`,
  selected_agent: { kind: 'owned', display_name: agent },
  requested_by: 'ops-lesur', guarantee: 'durable', requested_at: at, queued_at: at, started_at: at, progress: { notes_total: 3, notes_done: 0 }, ...more });
const queued = (id, agent, at) => ({ ...running(id, agent, at), status: 'queued', started_at: null, progress: {} });
// A running job's batch counters, consistent for the shared tile model: `done` batches of `size` written out of `total` notes.
const batches = (total, size, done) => ({ phase: 'batch_running', notes_total: total, batch_size: size, batches_total: Math.ceil(total / size),
  batches_done: done, notes_done: Math.min(done * size, total), current_batch: done + 1 });
const byAgent = (page, agent) => overviewOf(page).getByRole('button', { name: new RegExp(`^Read note by ${agent},`) });

// #2158: the three curves cover the last hour by minute, each active agent has twelve 5-minute bars, a minute that was
// not measured is a gap (never a zero), and the curves move forward as the server's minutes do.
const curve = (page, label) => pulse(page, label).locator('.hm-live-spark path');
const points = async locator => (await locator.getAttribute('d')).split(/(?=[ML])/).length;
test('minute curves, agent bars and unmeasured minutes', async ({ page }, info) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  // cursor-ui's notes carry its stable id; the server saw it under another label, so only the id can match its bars.
  const state = await open(page, { notes: notes().map(note => note.agent === 'cursor-ui' ? { ...note, agent_id: CURSOR_ID } : note) }), overview = overviewOf(page);
  await expect(pulse(page, 'Notes · 1 h').locator('.hm-live-spark')).toHaveAttribute('aria-label', 'Notes received per minute, last hour');
  await expect(pulse(page, 'Consolidations').locator('.hm-live-spark')).toHaveAttribute('aria-label', 'Consolidations finished per minute, last hour');
  await expect(pulse(page, 'Notes processed').locator('.hm-live-spark')).toHaveAttribute('aria-label', 'Notes processed per minute, last hour');
  // Notes: unmeasured minutes 0-3 leave the curve out (it starts at minute 4); 56 measured points follow.
  await expect(curve(page, 'Notes · 1 h')).toHaveAttribute('d', /^M6\.78,/);
  expect(await points(curve(page, 'Notes · 1 h'))).toBe(56);
  await expect(curve(page, 'Consolidations')).toHaveAttribute('d', /^M5\.08,/);
  expect(await points(curve(page, 'Consolidations'))).toBe(57);
  // Notes processed: a measured zero where nothing finished, unknown where consolidations were not measured.
  expect(await points(curve(page, 'Notes processed'))).toBe(57);
  // Tokens and MID files written by minute (#2170): the minutes before collection and the running job's last minute
  // are gaps, never zeros.
  await expect(pulse(page, 'Tokens · 1 h').locator('.hm-live-spark')).toHaveAttribute('aria-label', 'Model tokens per minute, last hour');
  await expect(pulse(page, 'MID file size').locator('.hm-live-spark')).toHaveAttribute('aria-label', 'MID files written per minute, last hour');
  await expect(curve(page, 'Tokens · 1 h')).toHaveAttribute('d', /^M3\.39,/);
  expect(await points(curve(page, 'Tokens · 1 h'))).toBe(57);
  expect(await points(curve(page, 'MID file size'))).toBe(58);
  await expect(pulse(page, 'MID file size').locator('.hm-live-spark-now')).toHaveCount(1);
  await expect(pulse(page, 'Tokens · 1 h').locator('.hm-live-spark-now')).toHaveCount(0); // the last minute is unknown
  // Reads by minute (#2171): the two minutes before collection are a gap, then 58 measured points up to now.
  await expect(pulse(page, 'Reads · 1 h').locator('.hm-live-spark')).toHaveAttribute('aria-label', 'Memory reads per minute, last hour');
  await expect(pulse(page, 'Reads · 1 h').locator('.hm-live-spark')).toHaveClass(/is-reads/);
  expect(await points(curve(page, 'Reads · 1 h'))).toBe(58);
  await expect(pulse(page, 'Reads · 1 h').locator('.hm-live-spark-now')).toHaveCount(1);
  // Twelve 5-minute bars per agent: codex-billing by name, cursor-ui by its stable id, the others from the loaded notes.
  const bars = agent => overview.locator('.hm-live-agent-list > li', { hasText: agent }).locator('.hm-live-agent-bars > span');
  for (const agent of ['codex-billing', 'cursor-ui', 'claude-review', 'ops-lesur']) await expect(bars(agent)).toHaveCount(12);
  const filled = async agent => await bars(agent).evaluateAll(nodes => nodes.map(node => node.classList.contains('is-empty') ? 0 : Math.round(parseFloat(node.style.height))));
  // Minutes 50-54 hold 5 notes (bar 10), minutes 55-59 hold 7 (bar 11); every earlier bar is empty.
  const codex = await filled('codex-billing');
  expect(codex.map(Boolean)).toEqual([false, false, false, false, false, false, false, false, false, false, true, true]);
  expect(codex[11]).toBeGreaterThan(codex[10]);
  // The unmeasured first minutes alone never make a bar: bar 0 (minutes 0-4) holds one measured zero, so it is empty too.
  expect((await filled('cursor-ui')).map(Boolean).filter(Boolean)).toHaveLength(1);
  await capture(page, info, '2158-minute-curves');
  expect(state.errors).toEqual([]);
});

test('minute data move forward as the server minutes do', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  const { state } = await liveClock(page);
  await expect(pulseValue(page, 'Notes · 1 h')).toHaveAttribute('aria-label', '84');
  const before = await curve(page, 'Notes · 1 h').getAttribute('d');
  state.activity['1h'] = activity60(1); // the same hour one minute later: other minutes carry the counts
  state.activity['1h'].series.short[59] = 3;
  await tick(page, 36_000);
  await expect(pulseValue(page, 'Notes · 1 h')).not.toHaveAttribute('aria-label', '84');
  expect(await curve(page, 'Notes · 1 h').getAttribute('d')).not.toBe(before);
  // A read that fails keeps the curve in place rather than blanking it.
  state.activity['1h'] = { status: 'unavailable' };
  await tick(page, 36_000);
  expect(await points(curve(page, 'Notes · 1 h'))).toBe(56);
});

test('an older server keeps the 24-hour display and is asked for the hour once', async ({ page }, info) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  const { state, api } = await liveClock(page, { oldServer: true });
  const overview = overviewOf(page);
  await expect(pulseValue(page, 'Notes · 24 h')).toHaveAttribute('aria-label', '70');
  await expect(pulse(page, 'Consolidations')).toContainText('4 in 24 h');
  await expect(pulse(page, 'Notes processed')).toContainText('64 in 24 h');
  await expect(overview.locator('.hm-live-spark')).toHaveCount(4);
  expect(await points(curve(page, 'Notes · 24 h'))).toBe(24);
  // Tokens stay the 24-hour consolidation figures; MID shows the bank size and its files, with no curve (#2245).
  await expect(pulseValue(page, 'Tokens · 24 h')).toHaveAttribute('aria-label', '138k');
  await expect(pulse(page, 'Tokens · 24 h')).toContainText('Consolidations only');
  await expect(pulse(page, 'MID file size').locator('.hm-live-spark')).toHaveCount(0);
  await expect(pulseValue(page, 'MID file size')).toHaveAttribute('aria-label', '9.0 KB');
  await expect(pulse(page, 'MID file size').locator('dd.hm-live-muted')).toHaveText('3 files');
  await expect(overview).not.toContainText('Overview is incomplete or stale');
  const minutes = [];
  for (let minute = 0; minute < 3; minute++) {
    const before = api.length;
    for (let i = 0; i < 10; i++) await tick(page);
    minutes.push(api.length - before);
  }
  expect(Math.max(...minutes), `api calls per minute ${minutes}`).toBeLessThanOrEqual(30);
  info.annotations.push({ type: 'api calls per minute (older server)', description: minutes.join(', ') });
  const windows = state.calls.filter(call => call.tool === 'space_activity_summary').map(call => call.arguments.window);
  // One refusal, then no more minute reads; the 24-hour display keeps its 30 s pace.
  expect(windows.filter(w => w === '1h')).toHaveLength(1);
  expect(windows.filter(w => w === '24h').length).toBeGreaterThanOrEqual(6);
  expect(state.errors).toEqual([]);
});

test('a server with the hour but without work usage or reads keeps the 24-hour tokens (#2170, #2171)', async ({ page }, info) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  const state = await open(page, { work: false, reads: false }), overview = overviewOf(page);
  // A server that does not count reads keeps today's tile.
  await expect(pulseValue(page, 'Reads · 24 h')).toHaveAttribute('aria-label', '—');
  await expect(pulse(page, 'Reads · 24 h')).toContainText('Not recorded by this server');
  await expect(pulse(page, 'Reads · 24 h').locator('.hm-live-spark')).toHaveCount(0);
  await expect(pulseValue(page, 'Notes · 1 h')).toHaveAttribute('aria-label', '84');
  await expect(pulseValue(page, 'Tokens · 24 h')).toHaveAttribute('aria-label', '138k');
  await expect(pulse(page, 'Tokens · 24 h')).toContainText('Consolidations only');
  await expect(pulse(page, 'Tokens · 24 h').locator('.hm-live-spark')).toHaveAttribute('aria-label', 'Consolidation tokens per hour, last 24 hours');
  await expect(pulse(page, 'MID file size').locator('.hm-live-spark')).toHaveCount(0);
  await expect(pulse(page, 'MID file size').locator('dd.hm-live-muted')).toHaveText('3 files');
  await expect(overview.locator('dt', { hasText: 'Tokens · 1 h' })).toHaveCount(0);
  // Work usage the server does not collect is stated as such: the tile falls back, it never shows zero.
  state.activity['1h'] = { ...activity60(), work_usage: { collected: false, reason: 'not_collected', sources: [], not_counted: ['document_indexing'] },
    memory_reads: { collected: false, reason: 'not_collected', tiers: ['short', 'mid', 'long'], not_counted: ['portal'] } };
  await refresh(page);
  await expect(pulseValue(page, 'Tokens · 24 h')).toHaveAttribute('aria-label', '138k');
  await expect(pulseValue(page, 'Reads · 24 h')).toHaveAttribute('aria-label', '—');
  await expect(pulse(page, 'Reads · 24 h')).toContainText('Not recorded by this server');
  await capture(page, info, '2170-without-work-usage');
  expect(state.errors).toEqual([]);
});

test('live ticks: arrival, launch without a feed move, batch departure, failure, fixed heights, pause, hidden tab and call budget', async ({ page }, info) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  const { state, api } = await liveClock(page);
  const overview = overviewOf(page);
  // Call budget: one open Overview, ten minutes of ticks, under 30 /api calls in any minute.
  const minutes = [];
  for (let minute = 0; minute < 3; minute++) {
    const before = api.length;
    for (let i = 0; i < 10; i++) await tick(page);
    minutes.push(api.length - before);
  }
  expect(Math.max(...minutes), `api calls per minute ${minutes}`).toBeLessThanOrEqual(30);
  info.annotations.push({ type: 'api calls per minute', description: minutes.join(', ') });
  // The one-hour window is read every 30 s; the 24-hour window, only for tokens, every two minutes (#2158).
  const windows = state.calls.filter(call => call.tool === 'space_activity_summary').map(call => call.arguments.window);
  info.annotations.push({ type: 'activity reads by window', description: JSON.stringify({ '1h': windows.filter(w => w === '1h').length, '24h': windows.filter(w => w === '24h').length }) });
  expect(windows.filter(w => w === '24h').length).toBeLessThan(windows.filter(w => w === '1h').length);
  const lastMinute = api.slice(-minutes[2]).map(request => request.postDataJSON()?.tool || new URL(request.url()).pathname);
  info.annotations.push({ type: 'last minute by call', description: JSON.stringify(Object.fromEntries(
    [...new Set(lastMinute)].map(name => [name, lastMinute.filter(item => item === name).length]))) });
  // A note written now enters at the head of the feed with the arrival cue.
  const now = await pageNow(page);
  state.notes = [{ filename: 'note-new.md', timestamp: new Date(now).toISOString(), agent: 'cursor-ui', category: 'decision', tags: [], content: 'Fresh decision.' }, ...state.notes];
  await tick(page);
  await expect(feedRows(page).first()).toContainText('Fresh decision.');
  await expect(feedRows(page).first()).toHaveClass(/is-new/);
  await expect(feedRows(page).nth(1)).not.toHaveClass(/is-new/);
  // The consolidation block and the queue box keep one height in every state.
  // #2245: the indicators on top and the queue below keep their places too, idle (the last consolidation) or running.
  const heights = async () => ({ hero: (await box(overview.locator('.hm-live-flow-now'))).h, queue: (await box(overview.locator('.hm-live-queue-slots'))).h,
    pulseTop: (await box(overview.locator('.hm-live-consolidation-pulse'))).y, queueTop: (await box(overview.locator('.hm-live-flow-queue'))).y });
  const idle = await heights();
  const at = new Date(await pageNow(page)).toISOString();
  for (const lane of [
    { lane_state: 'queued', queued_count: 2, queued_jobs: [queued('q1', 'ops-lesur', at), queued('q2', 'claude-review', at)] },
    { lane_state: 'queued', queued_count: 7, queued_jobs: Array.from({ length: 7 }, (_, i) => queued(`q${i}`, ['ops-lesur', 'claude-review'][i % 2], at)) },
  ]) {
    state.lane = { space_id: 'billing-api', latest_jobs: state.lane?.latest_jobs || [], ...lane };
    await tick(page);
    expect(await heights()).toEqual(idle);
  }
  await expect(overview.locator('.hm-live-flow-queue .hm-live-agent-list > li')).toHaveCount(5);
  await expect(overview.locator('.hm-live-queue-more')).toHaveText('+2 more');
  await capture(page, info, '2157-queue-seven');
  // Launch (#2176): no note leaves the feed; only the hero moves, arming for a beat, then its bar fills and its squares pop.
  const codex = await byAgent(page, 'codex-billing').count();
  expect(codex).toBeGreaterThan(0);
  const rowsBefore = await feedRows(page).count();
  const started = new Date(await pageNow(page)).toISOString();
  state.lane = { space_id: 'billing-api', lane_state: 'running', latest_jobs: [], queued_count: 0, queued_jobs: [],
    running_job: running('run-1', 'codex-billing', started, { progress: batches(codex, 2, 0) }) };
  await tick(page);
  await expect(overview.locator('.hm-live-hero')).toHaveAttribute('data-phase', 'arming');
  await expect(byAgent(page, 'codex-billing')).toHaveCount(codex);
  await expect(feedRows(page)).toHaveCount(rowsBefore);
  await expect(overview.locator('.hm-live-notes > li.is-leaving')).toHaveCount(0);
  expect(await heights()).toEqual(idle);
  await page.clock.runFor(250);
  await expect(overview.locator('.hm-live-hero')).toHaveAttribute('data-phase', 'launch');
  await expect(byAgent(page, 'codex-billing')).toHaveCount(codex);
  await capture(page, info, '2176-launch-run');
  await page.clock.runFor(1600);
  await expect(overview.locator('.hm-live-hero')).not.toHaveAttribute('data-phase', /.+/);
  expect(await heights()).toEqual(idle);
  // A batch is written: the server deletes its notes from SHORT. Those on screen slide out by the right edge and their
  // squares turn done; the run's other notes stay. Nothing else moves.
  const codexNotes = state.notes.filter(note => note.agent === 'codex-billing');
  const firstBatch = new Set(codexNotes.slice(-2).map(note => note.filename));
  state.notes = state.notes.filter(note => !firstBatch.has(note.filename));
  state.lane = { ...state.lane, running_job: running('run-1', 'codex-billing', started, { progress: batches(codex, 2, 1) }) };
  await nextRead(page, state);
  const leaving = overview.locator('.hm-live-notes > li.is-leaving');
  await expect(leaving).toHaveCount(2);
  expect(await leaving.evaluateAll(rows => rows.map(row => row.dataset.key).sort())).toEqual([...firstBatch].sort());
  await expect(overview.locator('.hm-live-hero-squares .consol-tile-done')).toHaveCount(2);
  await capture(page, info, '2176-batch-leaving');
  await page.clock.runFor(1000); await settle(page);
  await expect(leaving).toHaveCount(0);
  await expect(byAgent(page, 'codex-billing')).toHaveCount(codex - 2);
  // The run fails: SHORT keeps the rest of its notes, so none leaves; the notes stay where they are.
  state.lane = { space_id: 'billing-api', lane_state: 'failed', queued_count: 0, queued_jobs: [],
    latest_jobs: [{ ...running('run-1', 'codex-billing', started), status: 'failed', finished_at: new Date(await pageNow(page)).toISOString() }] };
  for (let i = 0; i < 3; i++) await tick(page);
  await expect(byAgent(page, 'codex-billing')).toHaveCount(codex - 2);
  await expect(overview.locator('.hm-live-notes > li.is-leaving, .hm-live-notes > li.is-new')).toHaveCount(0);
  // #2178: the block says the last run failed and when, its state is "Failed", and the line opens the failure.
  const failedAt = overview.locator('.hm-live-hero.is-idle .hm-live-hero-failed');
  await expect(failedAt).toHaveText(/^Last run failed \d\d:\d\d$/);
  await expect(overview.locator('.hm-live-consolidation [data-slot="card-header"]')).toContainText('Failed');
  await expect(overview.locator('.hm-live-hero.is-idle')).not.toContainText('Nothing has run yet');
  await expect(overview.locator('.hm-live-last')).not.toContainText('No consolidation finished yet');
  await capture(page, info, '2176-failure-kept');
  await failedAt.click();
  await expect(page.getByRole('dialog', { name: 'Consolidation details' })).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(failedAt).toBeFocused();
  // A run that succeeds: its notes stay listed until the server's read no longer holds them, even after the run ends.
  await tick(page, 3000);
  const second = new Date(await pageNow(page)).toISOString();
  const cursor = await byAgent(page, 'cursor-ui').count();
  state.lane = { space_id: 'billing-api', lane_state: 'running', latest_jobs: [], queued_count: 0, queued_jobs: [], running_job: running('run-2', 'cursor-ui', second) };
  await tick(page); await page.clock.runFor(1900);
  await expect(byAgent(page, 'cursor-ui')).toHaveCount(cursor);
  state.lane = { space_id: 'billing-api', lane_state: 'idle', queued_count: 0, queued_jobs: [],
    latest_jobs: [{ ...running('run-2', 'cursor-ui', second), status: 'succeeded', finished_at: new Date(await pageNow(page)).toISOString(), result: { notes_processed: 4, bank_files_updated: 2 } }] };
  await tick(page);
  await expect(byAgent(page, 'cursor-ui')).toHaveCount(cursor);
  // Its last batch lands in the feed one read after the run ended: those notes still leave by the right edge.
  state.notes = state.notes.filter(note => note.agent !== 'cursor-ui' || Date.parse(note.timestamp) > Date.parse(second));
  await nextRead(page, state);
  await expect(overview.locator('.hm-live-notes > li.is-leaving')).toHaveCount(cursor);
  await page.clock.runFor(1000); await settle(page);
  await expect(byAgent(page, 'cursor-ui')).toHaveCount(0);
  await expect(overview.locator('.hm-live-last')).toContainText('cursor-ui');
  // Three failed refreshes: "Paused"; the next good one resumes.
  state.responses.space_info = { status: 'error', message: 'Unavailable' };
  for (let i = 0; i < 3; i++) await tick(page);
  await expect(overview.locator('.hm-live-status')).toContainText('Paused');
  await expect(feedRows(page)).not.toHaveCount(0);
  await capture(page, info, '2157-paused');
  delete state.responses.space_info;
  await tick(page, 12_000);
  await expect(overview.locator('.hm-live-status')).toHaveCount(0);
  // A hidden browser tab reads nothing; back in view, it reads at once.
  await page.evaluate(() => {
    Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => 'hidden' });
    Object.defineProperty(document, 'hidden', { configurable: true, get: () => true });
    document.dispatchEvent(new Event('visibilitychange'));
  });
  const hidden = api.length;
  await page.clock.runFor(120_000);
  expect(api.length - hidden).toBe(0);
  await page.evaluate(() => {
    Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => 'visible' });
    Object.defineProperty(document, 'hidden', { configurable: true, get: () => false });
    document.dispatchEvent(new Event('visibilitychange'));
  });
  await page.clock.runFor(10); await settle(page);
  expect(api.length).toBeGreaterThan(hidden);
  expect(state.errors).toEqual([]);
});

// #2176: Ombeline on dev, an all-agents consolidation of 347 notes: the feed said "No matching notes" while hundreds of
// notes waited. The feed reads the 100 newest notes (live_read limit 100) and lists 20; an all-agents run takes every
// note written before it started, so every loaded note was hidden for the whole run. The feed now lists what SHORT holds.
test('an all-agents consolidation of 347 notes keeps the feed populated, batch by batch (#2176)', async ({ page }, info) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  const { state, api } = await liveClock(page, { notes: notes(347), realLimits: true });
  // space_info counts what SHORT holds, as the server does.
  Object.defineProperty(state, 'notesCount', { configurable: true, get: () => state.notes.length });
  await tick(page);
  const overview = overviewOf(page), foot = overview.locator('.hm-live-feed-foot');
  const leaving = overview.locator('.hm-live-notes > li.is-leaving');
  expect(state.calls.filter(call => call.tool === 'live_read').at(-1).arguments.limit).toBe(100);
  await expect(feedRows(page)).toHaveCount(20);
  const listed = () => feedRows(page).evaluateAll(rows => rows.map(row => row.dataset.key));
  const before = await listed();
  // The run starts: nothing leaves and nothing is hidden; only the hero arms, then fills its bar.
  const started = new Date(await pageNow(page)).toISOString();
  const run = done => ({ space_id: 'billing-api', lane_state: 'running', latest_jobs: [], queued_count: 0, queued_jobs: [],
    running_job: running('run-all', '', started, { scope: 'all_agents', scope_label: 'All agents', selected_agent: undefined, progress: batches(347, 5, done) }) });
  state.lane = run(0);
  await tick(page);
  await expect(overview.locator('.hm-live-hero')).toHaveAttribute('data-phase', 'arming');
  expect(await listed(), 'no note leaves at launch').toEqual(before);
  await page.clock.runFor(2400); await settle(page);
  expect(await listed(), 'the feed keeps every note still in SHORT').toEqual(before);
  await expect(leaving).toHaveCount(0);
  await expect(overview.getByRole('heading', { name: 'No matching notes' })).toHaveCount(0);
  await expect(foot).toContainText('Latest 20 of 347 notes');
  await capture(page, info, '2176-all-agents-launch');
  // Batches 1 to 20 write the 100 oldest notes, out of the feed's sight: the feed keeps its rows, the count drops.
  const minute = api.length;
  for (let done = 1; done <= 10; done++) {
    state.notes = state.notes.slice(0, -10);
    state.lane = run(2 * done);
    await tick(page);
  }
  expect(api.length - minute, 'api calls in one minute of a running consolidation').toBeLessThanOrEqual(30);
  expect(await listed()).toEqual(before);
  await expect(leaving).toHaveCount(0);
  await expect(foot).toContainText('Latest 20 of 247 notes');
  await expect(overview.locator('.hm-live-hero-bar')).toHaveAttribute('aria-valuenow', String(Math.round(100 * 100 / 347)));
  // A note written during the run enters as usual, at the head, with the arrival cue.
  const fresh = { filename: 'note-during.md', timestamp: new Date(await pageNow(page)).toISOString(), agent: 'cursor-ui', category: 'decision', tags: [], content: 'Written during the run.' };
  state.notes = [fresh, ...state.notes];
  await tick(page);
  await expect(feedRows(page).first()).toContainText('Written during the run.');
  await expect(feedRows(page).first()).toHaveClass(/is-new/);
  await expect(foot).toContainText('Latest 20 of 248 notes');
  // The run's last batches reach the notes on screen: those slide out by the right edge, the others stay.
  const doneTiles = overview.locator('.hm-live-hero-squares .consol-tile-done');
  const greenBefore = await doneTiles.count();
  const lastBatch = before.slice(0, 5);
  state.notes = state.notes.filter(note => !lastBatch.includes(note.filename));
  state.lane = run(21);
  await nextRead(page, state);
  expect(await leaving.evaluateAll(rows => rows.map(row => row.dataset.key))).toEqual(lastBatch);
  await expect(feedRows(page).first()).toContainText('Written during the run.');
  await expect(feedRows(page).first()).not.toHaveClass(/is-leaving/);
  expect(await doneTiles.count()).toBeGreaterThan(greenBefore);
  await capture(page, info, '2176-all-agents-batch-leaving');
  await page.clock.runFor(1000); await settle(page);
  await expect(leaving).toHaveCount(0);
  await expect(feedRows(page)).toHaveCount(20);
  await expect(foot).toContainText('Latest 20 of 243 notes');
  // The note written during the run is not the run's: when maintenance deletes it, it just goes.
  state.notes = state.notes.filter(note => note.filename !== fresh.filename);
  await tick(page);
  await expect(leaving).toHaveCount(0);
  await expect(overview.locator('.hm-live-notes > li[data-key="note-during.md"]')).toHaveCount(0);
  // The run fails: nothing more leaves SHORT, so nothing more leaves the feed.
  const kept = await listed();
  state.lane = { space_id: 'billing-api', lane_state: 'failed', queued_count: 0, queued_jobs: [],
    latest_jobs: [{ ...run(21).running_job, status: 'failed', finished_at: new Date(await pageNow(page)).toISOString() }] };
  for (let i = 0; i < 3; i++) await tick(page);
  expect(await listed()).toEqual(kept);
  await expect(overview.locator('.hm-live-notes > li.is-leaving, .hm-live-notes > li.is-new')).toHaveCount(0);
  await expect(foot).toContainText('Latest 20 of 242 notes');
  // #2178: the space's count describes the current read only while its own refresh succeeds. When SHORT is read but
  // space_info fails, the kept count is stale: the footer falls back to the loaded notes, then recovers.
  await page.route('**/api/tool', route => route.request().postDataJSON().tool === 'space_info' ? route.abort('failed') : route.fallback());
  state.notes = state.notes.slice(0, -100);
  await tick(page);
  await expect(foot).not.toContainText('of 242');
  await expect(foot).toContainText('Latest 20 of 100 loaded notes');
  // A retry still loading keeps the count stale: the old total never comes back before an answer.
  await page.unroute('**/api/tool');
  let answer;
  state.defer.set('space_info', { promise: new Promise(resolve => { answer = resolve; }) });
  await page.clock.runFor(6000);
  await expect.poll(() => state.defer.has('space_info'), 'the retry is in flight').toBe(false);
  await expect(foot).not.toContainText('of 242');
  await expect(foot).toContainText('Latest 20 of 100 loaded notes');
  // A tab round trip remounts the Overview while the retry is pending: the count stays unconfirmed.
  let again;
  const held = new Promise(resolve => { again = resolve; });
  await page.route('**/api/tool', async route => {
    if (route.request().postDataJSON().tool === 'space_info') await held;
    return route.fallback();
  });
  await page.getByRole('tab', { name: 'Short', exact: true }).click();
  await page.getByRole('tab', { name: 'Overview', exact: true }).click();
  await expect(foot).toBeVisible();
  await expect(foot).not.toContainText('of 242');
  await expect(foot).toContainText('loaded notes');
  answer(); again(); await settle(page);
  await page.unroute('**/api/tool');
  await tick(page);
  await expect(foot).toContainText(`Latest 20 of ${state.notes.length} notes`);
  expect(state.errors).toEqual([]);
});

// #2174: the running block draws one square per note, like the Home's lanes. It grows to hold every square, changes
// height only when a run starts or ends, keeps the idle height at rest and keeps the bar alone for a run too large to draw.
// Search for equivalents before adding: the 9-note case above and the fixed-heights case in the live ticks test own the
// small run and the queue box; neither draws a run of hundreds of notes, a too-large run or the animation's duration.
const bigRun = (id, at, { total = 347, size = 5, doneLots = 0 } = {}) => running(id, 'codex-billing', at, { progress: {
  notes_total: total, notes_done: Math.min(doneLots * size, total), batch_size: size, batches_total: Math.ceil(total / size),
  batches_done: doneLots, current_batch: doneLots + 1, phase: 'batch_running' } });
const squaresOf = overview => overview.locator('.hm-live-hero.is-running .hm-live-hero-squares > .consol-tile');
// Every square lies inside the box that holds it (nothing clipped, nothing overflowing).
const unclipped = overview => overview.locator('.hm-live-hero-squares').evaluate(el => {
  const outer = el.getBoundingClientRect(), squares = [...el.children].map(child => child.getBoundingClientRect());
  return { clipped: getComputedStyle(el).overflow !== 'visible' && el.scrollHeight > el.clientHeight + 1,
    outside: squares.filter(r => r.top < outer.top - 0.5 || r.bottom > outer.bottom + 0.5).length, count: squares.length };
});
test('consolidation block: one square per note, never clipped, one height while a run progresses', async ({ page }, info) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  const { state } = await liveClock(page);
  const overview = overviewOf(page);
  const heights = async () => ({ block: (await box(overview.locator('.hm-live-flow-now'))).h, squares: (await box(overview.locator('.hm-live-hero-squares'))).h });
  // #2245: the idle block shows the last consolidation, without squares; its frame is the block's height.
  const idleBlock = async () => ({ block: (await box(overview.locator('.hm-live-flow-now'))).h });
  const idle = await idleBlock();
  await expect(overview.locator('.hm-live-hero-squares')).toHaveCount(0);
  const startedAt = async () => new Date(await pageNow(page)).toISOString();
  // 347 notes, batch 2 of 70 (the run seen on dev): 347 squares, the block grows, the squares appear.
  const started = await startedAt();
  state.lane = { space_id: 'billing-api', lane_state: 'running', latest_jobs: [], queued_count: 0, queued_jobs: [], running_job: bigRun('run-347', started, { doneLots: 1 }) };
  await tick(page);
  await expect(squaresOf(overview)).toHaveCount(347);
  await expect(overview.locator('.hm-live-hero')).toContainText('5 / 347 notes');
  await expect(overview.locator('.hm-live-hero')).toContainText('Batch 2 of 70');
  // The launch: the squares' entrance lasts under a second however many there are (delay capped, not per square).
  await page.clock.runFor(250);
  await expect(overview.locator('.hm-live-hero')).toHaveAttribute('data-phase', 'launch');
  const entrance = await overview.locator('.hm-live-hero-squares > .consol-tile').evaluateAll(items => {
    const seconds = value => parseFloat(value) * (value.endsWith('ms') ? 0.001 : 1);
    const last = getComputedStyle(items[items.length - 1]);
    return { delay: seconds(last.animationDelay), duration: seconds(last.animationDuration), name: last.animationName };
  });
  expect(entrance.name).toBe('hm-live-square-in');
  expect(entrance.delay + entrance.duration, `entrance ${JSON.stringify(entrance)}`).toBeLessThanOrEqual(1);
  await page.clock.runFor(1600);
  await expect(overview.locator('.hm-live-hero')).not.toHaveAttribute('data-phase', /.+/);
  await settle(page);
  const grown = await heights();
  expect(grown.squares).toBeGreaterThan(28 * 2);
  expect(grown.block).toBeGreaterThan(idle.block);
  expect(await unclipped(overview)).toEqual({ clipped: false, outside: 0, count: 347 });
  await expect(overview.locator('.hm-live-hero-squares > .consol-tile-done')).toHaveCount(5);
  await expect(overview.locator('.hm-live-hero-squares > .consol-tile-active')).toHaveCount(5);
  await expect(overview.locator('.hm-live-hero-squares > .consol-tile-pending')).toHaveCount(337);
  await capture(page, info, '2174-347-notes');
  // Progress never changes the height, whatever the batch.
  for (const doneLots of [2, 9, 40, 69]) {
    state.lane.running_job = bigRun('run-347', started, { doneLots });
    await tick(page);
    await expect(squaresOf(overview)).toHaveCount(347);
    await expect(overview.locator('.hm-live-hero-squares > .consol-tile-done')).toHaveCount(Math.min(doneLots * 5, 347));
    expect(await heights()).toEqual(grown);
  }
  expect(await unclipped(overview)).toEqual({ clipped: false, outside: 0, count: 347 });
  // The run ends: the block comes back to its idle height.
  state.lane = { space_id: 'billing-api', lane_state: 'idle', latest_jobs: [], queued_count: 0, queued_jobs: [] };
  await tick(page);
  await expect(overview.locator('.hm-live-hero.is-idle')).toBeVisible();
  expect(await idleBlock()).toEqual(idle);
  // Too large to draw as squares: the bar alone, as on the Home; the block keeps its idle height.
  state.lane = { space_id: 'billing-api', lane_state: 'running', latest_jobs: [], queued_count: 0, queued_jobs: [],
    running_job: bigRun('run-1500', await startedAt(), { total: 1500, doneLots: 3 }) };
  await tick(page);
  await page.clock.runFor(1900);
  await settle(page);
  await expect(overview.locator('.hm-live-hero.is-running')).toContainText('15 / 1500 notes');
  await expect(squaresOf(overview)).toHaveCount(0);
  await expect(overview.getByRole('progressbar', { name: "Consolidating codex-billing's notes" })).toHaveAttribute('aria-valuenow', '1');
  expect((await heights()).squares).toBe(28);
  expect((await heights()).block).toBe(idle.block);
  await capture(page, info, '2174-too-many');
  // #2178: a job seen while it still selects its notes (no count yet) keeps the idle height; its plan is the run's
  // visual start. A later snapshot without usable progress for the same job keeps its squares and its height.
  state.lane = { space_id: 'billing-api', lane_state: 'idle', latest_jobs: [], queued_count: 0, queued_jobs: [] };
  await tick(page);
  const late = await startedAt();
  const selecting = { ...bigRun('run-late', late), progress: { phase: 'running' } };
  state.lane = { space_id: 'billing-api', lane_state: 'running', latest_jobs: [], queued_count: 0, queued_jobs: [], running_job: selecting };
  await tick(page);
  await page.clock.runFor(1900); await settle(page);
  await expect(overview.locator('.hm-live-hero.is-running')).toBeVisible();
  await expect(squaresOf(overview)).toHaveCount(0);
  expect((await heights()).squares).toBe(28);
  state.lane.running_job = bigRun('run-late', late, { doneLots: 1 });
  await tick(page); await settle(page);
  await expect(squaresOf(overview)).toHaveCount(347);
  const planned = await heights();
  expect(planned).toEqual(grown);
  state.lane.running_job = selecting;
  await tick(page); await settle(page);
  await expect(squaresOf(overview)).toHaveCount(347);
  expect(await heights()).toEqual(planned);
  state.lane.running_job = bigRun('run-late', late, { doneLots: 2 });
  await tick(page); await settle(page);
  await expect(overview.locator('.hm-live-hero-squares > .consol-tile-done')).toHaveCount(10);
  expect(await heights()).toEqual(planned);
  expect(state.errors).toEqual([]);
});

for (const theme of ['light', 'dark']) test(`consolidation block at every layout width, ${theme}: every square of 347 notes inside the block`, async ({ page }, info) => {
  await page.addInitScript(theme => localStorage.setItem('hivemind.portal.theme', theme), theme);
  const { state } = await liveClock(page);
  const overview = overviewOf(page);
  for (const [width, height] of [[1440, 900], [1100, 800], [768, 1024], [700, 900], [390, 844]]) {
    await page.setViewportSize({ width, height });
    state.lane = { space_id: 'billing-api', lane_state: 'running', latest_jobs: [], queued_count: 0, queued_jobs: [],
      running_job: bigRun(`run-${width}`, new Date(await pageNow(page)).toISOString(), { doneLots: 1 }) };
    await tick(page);
    await page.clock.runFor(1900);
    await settle(page);
    await expect(squaresOf(overview)).toHaveCount(347);
    expect(await unclipped(overview), `width ${width}`).toEqual({ clipped: false, outside: 0, count: 347 });
    const hero = await box(overview.locator('.hm-live-hero'));
    const last = await box(overview.locator('.hm-live-hero-squares > .consol-tile').last());
    expect(last.y + last.h, `width ${width}`).toBeLessThanOrEqual(hero.y + hero.h);
    await overview.locator('.hm-live-hero').scrollIntoViewIfNeeded();
    await capture(page, info, `2174-347-${width}x${height}-${theme}`);
  }
  expect(state.errors).toEqual([]);
});

test('consolidation block with reduced motion: 347 squares, nothing moves', async ({ page }) => {
  await page.emulateMedia({ reducedMotion: 'reduce' });
  await page.setViewportSize({ width: 1440, height: 900 });
  const { state } = await liveClock(page);
  const overview = overviewOf(page);
  state.lane = { space_id: 'billing-api', lane_state: 'running', latest_jobs: [], queued_count: 0, queued_jobs: [],
    running_job: bigRun('run-347', new Date(await pageNow(page)).toISOString(), { doneLots: 1 }) };
  await tick(page);
  await expect(squaresOf(overview)).toHaveCount(347);
  await expect(overview.locator('.hm-live-hero')).not.toHaveAttribute('data-phase', /.+/);
  expect(await page.evaluate(() => document.getAnimations().filter(a => a.effect?.target?.closest?.('.hm-overview-live')
    && a.playState === 'running').length)).toBe(0);
  expect(await unclipped(overview)).toEqual({ clipped: false, outside: 0, count: 347 });
  expect(state.errors).toEqual([]);
});

// R1 (#2165): a native job keys its agent by id while notes show a display name; garbage collection is no consolidation.
test('native agent identities and garbage collection in the consolidation column', async ({ page }, info) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  const { state } = await liveClock(page);
  const overview = overviewOf(page);
  const AGENT_ID = '7c1d2e3f-4a5b-4c6d-8e9f-0a1b2c3d4e5f';
  state.notes = state.notes.map(note => note.agent === 'codex-billing' ? { ...note, agent_id: AGENT_ID } : { ...note, agent_id: `other-${note.agent}` });
  await tick(page);
  const codex = await byAgent(page, 'codex-billing').count(), total = await feedRows(page).count();
  expect(codex).toBeGreaterThan(0);
  // Queued for that agent without a projected name: the name comes from its notes, the count from its identity.
  const at = new Date(await pageNow(page)).toISOString();
  // #2178: a durable request is keyed by the requester's id; an id the page cannot name is not shown at all.
  const REQUESTER = '1458da4e-d5c4-5cff-9344-6f1e2d3c4b5a';
  const { selected_agent: _unnamed, ...anonymous } = { ...queued('q-native', AGENT_ID, at), requested_by: REQUESTER };
  state.lane = { space_id: 'billing-api', lane_state: 'queued', latest_jobs: [], queued_count: 1, queued_jobs: [anonymous] };
  await tick(page);
  const row = overview.locator('.hm-live-flow-queue .hm-live-agent-list > li').first();
  await expect(row).toContainText('codex-billing');
  await expect(row).toContainText(new RegExp(`${codex}\\+? notes?$`));
  await expect(row).not.toContainText('Requested by');
  await expect(overview).not.toContainText(AGENT_ID);
  await expect(overview).not.toContainText(REQUESTER);
  // Running: the hero names the agent; its notes stay listed (#2176). When the server deletes them, they are the ones
  // that leave by the right edge, matched on identity: another agent's note deleted at the same time just goes.
  const started = new Date(await pageNow(page)).toISOString();
  state.lane = { space_id: 'billing-api', lane_state: 'running', latest_jobs: [], queued_count: 0, queued_jobs: [],
    running_job: running('run-native', AGENT_ID, started, { selected_agent: { kind: 'owned', display_name: 'codex-billing' }, requested_by: AGENT_ID }) };
  await tick(page);
  await page.clock.runFor(1900); await settle(page);
  // The agent asked for its own run: the requester's id is named by the job's selected agent.
  await expect(overview.locator('.hm-live-hero-kicker')).toContainText('requested by codex-billing');
  await expect(byAgent(page, 'codex-billing')).toHaveCount(codex);
  const other = state.notes.find(note => note.agent === 'cursor-ui').filename;
  state.notes = state.notes.filter(note => note.agent !== 'codex-billing' && note.filename !== other);
  await nextRead(page, state);
  await expect(overview.locator('.hm-live-notes > li.is-leaving')).toHaveCount(codex);
  await expect(overview.locator(`.hm-live-notes > li[data-key="${other}"]`)).toHaveCount(0);
  await page.clock.runFor(1000); await settle(page);
  await expect(byAgent(page, 'codex-billing')).toHaveCount(0);
  await expect(overview.locator('.hm-live-hero-subject')).toContainText('codex-billing');
  await expect(overview).not.toContainText(AGENT_ID);
  await capture(page, info, '2157-native-agent-run');
  // Garbage collection runs on the same lane: no launch, no note leaves the feed, and it is not called a consolidation.
  state.lane = { space_id: 'billing-api', lane_state: 'idle', queued_count: 0, queued_jobs: [],
    latest_jobs: [{ ...running('run-native', AGENT_ID, started), status: 'succeeded', finished_at: started }] };
  await tick(page); await tick(page); await tick(page);
  const before = await feedRows(page).count();
  const gcAt = new Date(await pageNow(page)).toISOString();
  state.lane = { space_id: 'billing-api', lane_state: 'running', latest_jobs: [], queued_count: 0, queued_jobs: [],
    running_job: { ...running('gc-1', '', gcAt), kind: 'gc', agent: '', scope: 'all_agents', scope_label: 'All agents', selected_agent: undefined } };
  await tick(page);
  await expect(overview.locator('.hm-live-notes > li.is-leaving')).toHaveCount(0);
  await expect(overview.locator('.hm-live-hero')).not.toHaveAttribute('data-phase', /.+/);
  await expect(overview.locator('.hm-live-hero-kicker')).toContainText('Garbage collection running');
  await expect(overview.locator('.hm-live-hero-kicker')).not.toContainText('Consolidating');
  await page.clock.runFor(3800); await settle(page);
  expect(await feedRows(page).count()).toBe(before);
  expect(total).toBeGreaterThanOrEqual(before);
  // Garbage collection deletes notes by age: they stop being listed without the consolidation exit.
  const collected = state.notes.at(-1).filename;
  state.notes = state.notes.slice(0, -1);
  await tick(page);
  await expect(overview.locator('.hm-live-notes > li.is-leaving')).toHaveCount(0);
  await expect(overview.locator(`.hm-live-notes > li[data-key="${collected}"]`)).toHaveCount(0);
  await capture(page, info, '2157-gc-running');
  expect(state.errors).toEqual([]);
});

test('reduced motion: nothing moves', async ({ page }, info) => {
  await page.emulateMedia({ reducedMotion: 'reduce' });
  await page.setViewportSize({ width: 1440, height: 900 });
  const { state } = await liveClock(page);
  const overview = overviewOf(page);
  const moving = () => page.evaluate(() => document.getAnimations().filter(a => a.effect?.target?.closest?.('.hm-overview-live')
    && a.playState === 'running').length);
  const now = await pageNow(page);
  state.notes = [{ filename: 'note-new.md', timestamp: new Date(now).toISOString(), agent: 'cursor-ui', category: 'decision', tags: [], content: 'Fresh decision.' }, ...state.notes];
  await tick(page);
  await expect(feedRows(page).first()).toContainText('Fresh decision.');
  expect(await moving()).toBe(0);
  state.lane = { space_id: 'billing-api', lane_state: 'running', latest_jobs: [], queued_count: 0, queued_jobs: [],
    running_job: running('run-1', 'codex-billing', new Date(now).toISOString(), { progress: { notes_total: 3, notes_done: 1 } }) };
  const codex = await byAgent(page, 'codex-billing').count();
  await tick(page);
  await expect(byAgent(page, 'codex-billing')).toHaveCount(codex);
  await expect(overview.locator('.hm-live-hero')).not.toHaveAttribute('data-phase', /.+/);
  expect(await moving()).toBe(0);
  // A batch deletes its notes: they are gone at once, without the slide (#2176).
  state.notes = state.notes.filter(note => note.agent !== 'codex-billing');
  await tick(page);
  await expect(overview.locator('.hm-live-notes > li.is-leaving')).toHaveCount(0);
  await expect(byAgent(page, 'codex-billing')).toHaveCount(0);
  await expect(feedRows(page)).not.toHaveCount(0);
  expect(await moving()).toBe(0);
  await capture(page, info, '2157-reduced-motion');
  expect(state.errors).toEqual([]);
});

// #2159: the server's roster of the space's agents (space_info.agents), on the same six-second read.
const CODEX = '7c1d2e3f-4a5b-4c6d-8e9f-0a1b2c3d4e5f', REVIEW = '1a2b3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d', NIGHT = '9f8e7d6c-5b4a-4c3d-8e2f-1a0b9c8d7e6f';
function rosterOf(state, { people = true } = {}) {
  // Each agent's newest note in the fixture feed, as the server reads it from SHORT.
  const last = name => state.notes.filter(note => note.agent === name).map(note => note.timestamp).sort().pop();
  const person = fields => people ? fields : {};
  return {
    status: 'ok', as_of: new Date(T0).toISOString(), history_from: '2026-08-10T00:00:00.000Z', total: 5, truncated: false,
    notes_pending: state.notes.length, users_count: people ? 1 : null, queue: state.rosterQueue || [],
    agents: [
      { name: 'codex-billing', agent_id: CODEX, last_note_at: last('codex-billing'), notes_total: 120, notes_pending: 3, ...person({ owned_by_viewer: true }) },
      { name: 'claude-review', agent_id: REVIEW, last_note_at: last('claude-review'), notes_total: 48, notes_pending: 3, ...person({ owner_display_name: 'Camille Durand' }) },
      { name: 'cursor-ui', last_note_at: last('cursor-ui'), notes_total: 30, notes_pending: 3 },
      { name: 'ops-lesur', last_note_at: last('ops-lesur'), notes_total: 9, notes_pending: 3 },
      { name: 'night-batch', agent_id: NIGHT, last_note_at: '2026-10-08T03:00:00.000Z', notes_total: 210, notes_pending: 0, ...person({ owner_display_name: 'Camille Durand' }) },
    ].sort((a, b) => b.last_note_at.localeCompare(a.last_note_at)),
  };
}
async function withRoster(page, options = {}) {
  const { state, api } = await liveClock(page);
  const ids = { 'codex-billing': CODEX, 'claude-review': REVIEW };
  state.notes = state.notes.map(note => ids[note.agent] ? { ...note, agent_id: ids[note.agent] } : note);
  state.agents = () => rosterOf(state, options);
  await tick(page);
  return { state, api };
}
const stats = page => overviewOf(page).locator('.hm-live-agent-stats [role="img"]').evaluateAll(items => items.map(item => item.getAttribute('aria-label')));
const activeRows = page => overviewOf(page).locator('.hm-live-dashboard .hm-live-agent-list:not(.is-asleep) > li');
const asleepCount = page => overviewOf(page).locator('.hm-live-agent-group.is-asleep [role="img"]');
const asleepRows = page => overviewOf(page).locator('.hm-live-agent-list.is-asleep > li');
const agentRow = (page, name) => overviewOf(page).locator('.hm-live-dashboard .hm-live-agent-list > li', { has: page.getByRole('button', { name: `Show notes by ${name}`, exact: true }) });
const agentStatus = (page, name) => agentRow(page, name).locator('.hm-live-agent-name .hm-live-muted');

test('agents roster: people, asleep group, wake-up, exact queue counts and the older-server fallback', async ({ page }, info) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  const { state, api } = await withRoster(page);
  const overview = overviewOf(page);
  // Total, active in the last hour, people behind the agents.
  expect(await stats(page)).toEqual(['5', '3', '1']);
  await expect(overview.locator('.hm-live-agent-stats > span').nth(2)).toHaveText(/ user$/);
  await expect(activeRows(page)).toHaveCount(3);
  await expect(activeRows(page).locator('.hm-live-agent-live')).toHaveCount(3);
  await expect(asleepCount(page)).toHaveAttribute('aria-label', '2');
  await expect(asleepRows(page)).toHaveCount(2);
  await expect(asleepRows(page).locator('.hm-live-agent-live, .hm-live-agent-bars')).toHaveCount(0);
  // The person is the server's: "You" for the viewer's own agent, the owner's name otherwise, nothing when absent.
  await expect(agentStatus(page, 'codex-billing')).toHaveText(/^You · \d+ min ago · 120 notes$/);
  await expect(agentStatus(page, 'claude-review')).toHaveText(/^Camille Durand · \d+ min ago · 48 notes$/);
  await expect(agentStatus(page, 'cursor-ui')).toHaveText(/^\d+ min ago · 30 notes$/);
  await expect(agentStatus(page, 'night-batch')).toHaveText('Camille Durand · Idle 3 d');
  await expect(agentRow(page, 'night-batch').locator('.hm-live-agent-total')).toHaveText('210 notes');
  await expect(agentRow(page, 'ops-lesur').locator('.hm-live-agent-total')).toHaveText('9 notes');
  await expect(overview).not.toContainText(CODEX);
  // The minute series (#2158) draws the roster rows' bars: by name for codex-billing, by the roster's id for a
  // series whose observed label differs.
  const filledBars = name => agentRow(page, name).locator('.hm-live-agent-bars > span:not(.is-empty)');
  await expect(filledBars('codex-billing')).toHaveCount(2);
  state.activity['1h'].agent_activity.agents.push({ agent_id: REVIEW, display_name: 'Claude (old label)', total: 2, notes: minutes(i => i === 30 || i === 58 ? 1 : 0) });
  await expect(filledBars('claude-review')).toHaveCount(1); // its one loaded note, 26 minutes ago
  await tick(page, 36_000);
  await expect(filledBars('claude-review')).toHaveCount(2);
  // Agents already consolidated still filter the feed: an asleep agent without loaded notes empties it.
  await overview.getByRole('button', { name: 'Show notes by night-batch', exact: true }).click();
  await expect(feedRows(page)).toHaveCount(0);
  // #2176: the only empty feed while notes remain is a filter that matches nothing, and it says so.
  await expect(overview.getByRole('heading', { name: 'No matching notes' })).toBeVisible();
  await expect(overview.locator('.hm-live-feed')).toContainText('night-batch');
  await expect(overview.locator('.hm-live-feed')).not.toContainText('value:');
  await overview.getByRole('button', { name: 'Show notes by night-batch', exact: true }).click();
  await expect(feedRows(page)).toHaveCount(12);
  await capture(page, info, '2159-agents-roster');
  // Call budget: the roster rides the space read; one open Overview stays under 30 /api calls a minute.
  const before = api.length;
  for (let i = 0; i < 10; i++) await tick(page);
  expect(api.length - before, 'api calls in one minute').toBeLessThanOrEqual(30);
  info.annotations.push({ type: 'api calls per minute with the roster', description: String(api.length - before) });
  // A viewer the server shows no person to: names only, and the number of users is unknown.
  state.agents = () => rosterOf(state, { people: false });
  await tick(page);
  await expect(overview.locator('.hm-live-dashboard')).not.toContainText('Camille Durand');
  await expect(overview.locator('.hm-live-dashboard')).not.toContainText('You · ');
  expect(await stats(page)).toEqual(['5', '3', '—']);
  // History the server could not establish: totals are unknown, never the loaded notes' count.
  state.agents = () => { const roster = rosterOf(state); return { ...roster, status: 'partial', agents: roster.agents.map(agent => ({ ...agent, notes_total: null })) }; };
  await tick(page);
  await expect(agentStatus(page, 'codex-billing')).toHaveText(/^You · \d+ min ago · — notes$/);
  await expect(agentRow(page, 'night-batch').locator('.hm-live-agent-total')).toHaveText('— notes');
  state.agents = () => rosterOf(state);
  await tick(page);
  // ops-lesur writes: its row leaves the asleep group and wakes up in the active list.
  const now = await pageNow(page);
  state.notes = [{ filename: 'note-wake.md', timestamp: new Date(now).toISOString(), agent: 'ops-lesur', category: 'progress', tags: [], content: 'Back at it.' }, ...state.notes];
  await tick(page);
  const woke = agentRow(page, 'ops-lesur');
  await expect(woke).toHaveClass(/is-waking/);
  await expect(woke.locator('.hm-live-agent-live')).toHaveCount(1);
  expect(await woke.evaluate(row => row.closest('.hm-live-agent-list').classList.contains('is-asleep'))).toBe(false);
  expect(await woke.evaluate(row => row.getAnimations({ subtree: true }).length)).toBeGreaterThan(0);
  expect(await stats(page)).toEqual(['5', '4', '1']);
  await expect(asleepCount(page)).toHaveAttribute('aria-label', '1');
  await capture(page, info, '2159-agent-waking');
  await page.clock.runFor(3000); await settle(page);
  await expect(woke).not.toHaveClass(/is-waking/);
  // Queue: the server's exact count per queued consolidation, even when the feed holds only part of the notes.
  state.hasMore = true;
  const at = new Date(await pageNow(page)).toISOString();
  state.lane = { space_id: 'billing-api', lane_state: 'queued', latest_jobs: [], queued_count: 3,
    queued_jobs: [queued('q-codex', CODEX, at), { ...queued('q-all', '', at), agent: '', scope: 'all_agents', scope_label: 'All agents', selected_agent: undefined, requested_by: REVIEW }, queued('q-new', REVIEW, at)] };
  state.rosterQueue = [{ job_id: 'q-codex', notes_waiting: 37 }, { job_id: 'q-all', notes_waiting: 412 }, { job_id: 'q-new', notes_waiting: null }];
  await tick(page);
  const queueRows = overview.locator('.hm-live-flow-queue .hm-live-agent-list > li');
  // #2178: a requester's id that the space's roster knows is shown by its agent's name.
  await expect(queueRows.nth(1)).toContainText('Requested by claude-review');
  await expect(overview).not.toContainText(REVIEW);
  await expect(queueRows.nth(0).locator('.hm-live-agent-total')).toHaveText('37 notes');
  await expect(queueRows.nth(1).locator('.hm-live-agent-total')).toHaveText('412 notes');
  // A job the server cannot count exactly (a run on the same notes, a deferred publication note) stays unknown:
  // never a guess from the loaded notes, even when every note is loaded.
  await expect(queueRows.nth(2).locator('.hm-live-agent-total')).toHaveText('—');
  state.hasMore = false;
  await tick(page);
  await expect(queueRows.nth(2).locator('.hm-live-agent-total')).toHaveText('—');
  // A job queued after the server counted is not in its list: unknown too.
  state.rosterQueue = [{ job_id: 'q-codex', notes_waiting: 37 }];
  await tick(page);
  await expect(queueRows.nth(1).locator('.hm-live-agent-total')).toHaveText('—');
  state.hasMore = true;
  await capture(page, info, '2159-queue-exact');
  // An older server without the roster: the LIVE-2 board (authors of the loaded notes, one list) and lower bounds.
  state.agents = undefined;
  await tick(page);
  await expect(overview.locator('.hm-live-agent-group, .hm-live-agent-list.is-asleep')).toHaveCount(0);
  await expect(overview.locator('.hm-live-dashboard .hm-live-agent-list > li')).toHaveCount(4);
  await expect(overview.locator('.hm-live-agent-stats')).not.toContainText('user');
  await expect(overview.locator('.hm-live-dashboard')).not.toContainText('night-batch');
  await expect(queueRows.nth(0).locator('.hm-live-agent-total')).toHaveText(/^\d+\+ notes$/);
  expect(state.errors).toEqual([]);
});

test('agents roster without notes, and reduced motion: the wake-up does not move', async ({ page }, info) => {
  await page.emulateMedia({ reducedMotion: 'reduce' });
  await page.setViewportSize({ width: 1440, height: 900 });
  const { state } = await withRoster(page);
  const overview = overviewOf(page);
  const moving = () => page.evaluate(() => document.getAnimations().filter(a => a.effect?.target?.closest?.('.hm-overview-live')
    && a.playState === 'running').length);
  const now = await pageNow(page);
  state.notes = [{ filename: 'note-wake.md', timestamp: new Date(now).toISOString(), agent: 'ops-lesur', category: 'progress', tags: [], content: 'Back at it.' }, ...state.notes];
  await tick(page);
  await expect(agentRow(page, 'ops-lesur')).toHaveClass(/is-waking/);
  expect(await moving()).toBe(0);
  await expect(asleepCount(page)).toHaveAttribute('aria-label', '1');
  // A space whose notes are all consolidated still lists its agents, all asleep, from the roster.
  const roster = rosterOf(state);
  state.notes = [];
  state.agents = { ...roster, notes_pending: 0, agents: roster.agents.map(agent => ({ ...agent, last_note_at: '2026-10-10T08:00:00.000Z', notes_pending: 0 })) };
  await tick(page);
  await expect(feedRows(page)).toHaveCount(0);
  await expect(overview.locator('.hm-live-dashboard')).toContainText('No notes');
  await expect(asleepCount(page)).toHaveAttribute('aria-label', '5');
  await expect(overview.locator('.hm-live-dashboard .hm-live-agent-none')).toContainText('No agent wrote in the last hour.');
  expect(await moving()).toBe(0);
  await capture(page, info, '2159-agents-all-asleep');
  // #2243: from an empty SHORT, an asleep agent that writes again wakes without moving.
  const at = await pageNow(page);
  state.notes = [{ filename: 'note-back.md', timestamp: new Date(at).toISOString(), agent: 'night-batch', agent_id: NIGHT, category: 'progress', tags: [], content: 'Back.' }];
  state.agents = { ...state.agents, agents: state.agents.agents.map(agent => agent.name === 'night-batch' ? { ...agent, last_note_at: new Date(at).toISOString(), notes_pending: 1 } : agent) };
  await tick(page);
  await expect(agentRow(page, 'night-batch')).toHaveClass(/is-waking/);
  await expect(asleepCount(page)).toHaveAttribute('aria-label', '4');
  expect(await moving()).toBe(0);
  expect(state.errors).toEqual([]);
});

// #2243, dev 2026-11-10: once a consolidation emptied SHORT the Agents block vanished, counters included, and the left
// column read "Categories and agents · No notes". The block never depends on notes being in SHORT.
test('agents stay listed when SHORT is empty, a just-consolidated agent stays active and an asleep one wakes (#2243)', async ({ page }, info) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  const { state, api } = await withRoster(page);
  const overview = overviewOf(page);
  const now = await pageNow(page);
  // codex-billing wrote four minutes ago; a consolidation took every note since. The server still lists every agent.
  const roster = rosterOf(state);
  const consolidated = agents => ({ ...roster, notes_pending: 0, agents });
  state.notes = [];
  state.agents = consolidated(roster.agents.map(agent => ({ ...agent, notes_pending: 0,
    last_note_at: agent.name === 'codex-billing' ? new Date(now - 4 * 60_000).toISOString() : '2026-10-10T08:00:00.000Z',
    notes_total: agent.name === 'ops-lesur' ? null : agent.notes_total })));
  await tick(page);
  await expect(feedRows(page)).toHaveCount(0);
  await expect(overview.locator('.hm-live-dashboard h3', { hasText: /^Categories/ })).toHaveText('Categories');
  await expect(overview.locator('.hm-live-dashboard')).toContainText('No notes');
  expect(await stats(page)).toEqual(['5', '1', '1']);
  await expect(activeRows(page)).toHaveCount(1);
  await expect(agentStatus(page, 'codex-billing')).toHaveText(/^You · \d+ min ago · 120 notes$/);
  await expect(asleepCount(page)).toHaveAttribute('aria-label', '4');
  // A total the server could not establish stays unknown, never estimated.
  await expect(agentRow(page, 'ops-lesur').locator('.hm-live-agent-total')).toHaveText('— notes');
  await capture(page, info, '2243-short-empty-agents');
  // ops-lesur writes again: it leaves the asleep group with the wake-up animation.
  const at = await pageNow(page);
  state.notes = [{ filename: 'note-wake.md', timestamp: new Date(at).toISOString(), agent: 'ops-lesur', category: 'progress', tags: [], content: 'Back at it.' }];
  state.agents = consolidated(state.agents.agents.map(agent => agent.name === 'ops-lesur'
    ? { ...agent, last_note_at: new Date(at).toISOString(), notes_pending: 1 } : agent));
  await tick(page);
  const woke = agentRow(page, 'ops-lesur');
  await expect(woke).toHaveClass(/is-waking/);
  expect(await woke.evaluate(row => row.closest('.hm-live-agent-list').classList.contains('is-asleep'))).toBe(false);
  expect(await woke.evaluate(row => row.getAnimations({ subtree: true }).length)).toBeGreaterThan(0);
  expect(await stats(page)).toEqual(['5', '2', '1']);
  await expect(asleepCount(page)).toHaveAttribute('aria-label', '3');
  // Call budget: one open Overview with an empty SHORT stays under 30 /api calls a minute.
  const before = api.length;
  for (let i = 0; i < 10; i++) await tick(page);
  expect(api.length - before, 'api calls in one minute').toBeLessThanOrEqual(30);
  info.annotations.push({ type: 'api calls per minute with an empty SHORT', description: String(api.length - before) });
  // No agent known: the block stays, with its counters, and says so.
  state.notes = [];
  state.agents = { ...roster, total: 0, notes_pending: 0, users_count: null, agents: [] };
  await tick(page);
  expect(await stats(page)).toEqual(['0', '0', '—']);
  await expect(overview.locator('.hm-live-dashboard .hm-live-agent-none')).toHaveText('No agent has written in this space since 10 Aug.');
  await expect(overview.locator('.hm-live-dashboard')).not.toContainText('Categories and agents');
  await capture(page, info, '2243-no-agent');
  // A partial history may miss writers: no dated claim then, with or without its start.
  state.agents = { ...state.agents, status: 'partial' };
  await tick(page);
  await expect(overview.locator('.hm-live-dashboard .hm-live-agent-none')).toHaveText('No agent activity known yet.');
  state.agents = { ...state.agents, history_from: null };
  await tick(page);
  await expect(overview.locator('.hm-live-dashboard .hm-live-agent-none')).toHaveText('No agent activity known yet.');
  expect(state.errors).toEqual([]);
});

// The left column alone: full-page captures put the sticky header over a scrolled column.
async function captureColumn(page, info, name) {
  const file = info.outputPath(`${name}.png`);
  await overviewOf(page).locator('.hm-live-dashboard').screenshot({ path: file });
  if (process.env.HIVEMIND_QA1514_DIR) fs.copyFileSync(file, path.join(process.env.HIVEMIND_QA1514_DIR, `${name}.png`));
  await info.attach(name, { path: file, contentType: 'image/png' });
}
// spaceContrast multiplies the computed opacity of every ancestor, so it must read the settled paint. CSS transitions
// advance with the frames the browser renders, not with the page clock this test moves: a row fading back from a
// cleared selection (opacity .4 to 1, .25 s) was sampled part-way. waitForFunction polls on animation frames, so it
// renders until every finite animation and transition has ended; endless ones (the live dot) never settle.
async function stillPaint(page) {
  await page.waitForFunction(() => document.getAnimations().every(animation => animation.playState !== 'running'
    || animation.effect?.getTiming().iterations === Infinity));
}
for (const rendering of RENDERINGS.slice(0, 3)) for (const theme of ['light', 'dark']) {
  test(`agents roster actual build ${rendering.name} ${theme}`, async ({ page }, info) => {
    await page.setViewportSize(rendering); await page.addInitScript(theme => localStorage.setItem('hivemind.portal.theme', theme), theme);
    await page.clock.install({ time: new Date(T0) });
    const ids = { 'codex-billing': CODEX, 'claude-review': REVIEW };
    const loaded = notes().map(note => ids[note.agent] ? { ...note, agent_id: ids[note.agent] } : note);
    const state = await open(page, { notes: loaded, agents: () => rosterOf({ notes: loaded }) });
    const overview = overviewOf(page);
    await expect(asleepCount(page)).toHaveAttribute('aria-label', '2');
    expect(await stats(page)).toEqual(['5', '3', '1']);
    expect(await smallTouchTargets(page, '.hm-overview-live button')).toEqual([]);
    await stillPaint(page);
    expect((await spaceContrast(page, '.hm-overview-live')).failures).toEqual([]);
    await overview.locator('.hm-live-dashboard .hm-live-agent-list').first().scrollIntoViewIfNeeded();
    await capture(page, info, `2159-${rendering.name}-${theme}`);
    await compareDashboardDesignSystem(page, `2159-${rendering.name}-${theme}`, null, {
      scope: '.hm-overview-live .hm-coss:not([data-slot^="card"]):not([data-slot^="avatar"]):not([data-slot="badge"])', minimum: 5, screen: 'space',
      outputDir: process.env.HIVEMIND_QA1514_DIR });
    // A selected asleep agent takes the design system's selected fill, as active rows do.
    await overview.getByRole('button', { name: 'Show notes by night-batch', exact: true }).click();
    await expect(agentRow(page, 'night-batch')).toHaveClass(/is-selected/);
    await capture(page, info, `2159-${rendering.name}-${theme}-selected`);
    await overview.getByRole('button', { name: 'Show notes by night-batch', exact: true }).click();
    // #2243: SHORT emptied by a consolidation keeps the Agents block; with no agent known it says so.
    const roster = rosterOf({ notes: loaded });
    state.notes = [];
    state.agents = { ...roster, notes_pending: 0, agents: roster.agents.map(agent => ({ ...agent, notes_pending: 0 })) };
    await page.clock.runFor(6000); await settle(page);
    await expect(overview.locator('.hm-live-dashboard')).toContainText('No notes');
    expect(await stats(page)).toEqual(['5', '3', '1']);
    await stackedLayout(page, rendering.width, { withNotes: false });
    expect(await smallTouchTargets(page, '.hm-overview-live button')).toEqual([]);
    await stillPaint(page);
    expect((await spaceContrast(page, '.hm-overview-live')).failures).toEqual([]);
    await overview.locator('.hm-live-dashboard .hm-live-agent-list').first().scrollIntoViewIfNeeded();
    await capture(page, info, `2243-${rendering.name}-${theme}-short-empty`);
    await captureColumn(page, info, `2243-${rendering.name}-${theme}-short-empty-column`);
    state.agents = { ...roster, total: 0, notes_pending: 0, users_count: null, agents: [] };
    await page.clock.runFor(6000); await settle(page);
    await expect(overview.locator('.hm-live-dashboard .hm-live-agent-none')).toHaveText('No agent has written in this space since 10 Aug.');
    expect(await stats(page)).toEqual(['0', '0', '—']);
    // The counters roll to zero before the capture.
    await stillPaint(page);
    expect((await spaceContrast(page, '.hm-overview-live')).failures).toEqual([]);
    await overview.locator('.hm-live-dashboard .hm-live-agent-none').scrollIntoViewIfNeeded();
    await capture(page, info, `2243-${rendering.name}-${theme}-no-agent`);
    await captureColumn(page, info, `2243-${rendering.name}-${theme}-no-agent-column`);
    expect(state.errors).toEqual([]);
  });
}
