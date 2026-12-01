/** The TV display's production entry, the former Supervisor address (#2157) and the MID reader oracles. */
import { playwrightTimeout } from './timeout-budget.mjs';
import { test, expect } from '@playwright/test';
import path from 'node:path';
import { serveSpace, ORIGIN as fixtureOrigin } from './fixtures/space-frame-781.mjs';

const ORIGIN = fixtureOrigin.replace('http:', 'https:');
const SPACE = 'billing-api';
const ROOT = `#/spaces/${SPACE}`;
const time = '2026-11-09T10:00:00Z';
// Match the served Portal's policy for the legacy Markdown and race oracles.
const htmlHeaders = { 'content-security-policy': "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
  + "img-src 'self' data:; connect-src 'self'; font-src 'self'; frame-ancestors 'none'; object-src 'none'; form-action 'self'; base-uri 'self'" };

const names = ['Space dashboard', 'Live feed', 'In progress', 'Consolidation queue', 'Latest consolidation'];
const completed = { space_id: SPACE, job_id: 'completed', kind: 'consolidation', status: 'succeeded',
  finished_at: time, result: { notes_processed: 12, notes_discarded_count: 1, bank_files_updated: 4 } };
const running = { space_id: SPACE, job_id: 'running', kind: 'consolidation', status: 'running', requested_by: 'codex', started_at: time,
  progress: { phase: 'batch_running', notes_total: 36, batch_size: 9, batches_total: 4, batches_done: 2, current_batch: 3, notes_done: 18 } };
const queued = { space_id: SPACE, job_id: 'queued', kind: 'consolidation', status: 'queued', queue_position: 2, requested_by: 'claude', queued_at: time };

function spaceInfo(lane) {
  return { status: 'ok', space_id: SPACE, display_name: 'Billing API', description: 'Scoped activity',
    created_by: { source: 'recorded', kind: 'user', id: 'u-1', name: 'Ombeline' }, created_at: time, last_consolidation: time, consolidation_count: 12, total_notes_processed: 269,
    live: { notes_count: 12, total_size: 6080 }, bank: { files_count: 2, total_size: 250, files: ['alpha.md', 'beta.md'] },
    hive_status_label: 'local_only', consolidation_queue: lane };
}
async function boot(page, options = {}) {
  const lane = { space_id: SPACE, lane_state: 'running', running_job: running, queued_jobs: [queued], queued_count: 1, latest_jobs: [completed] };
  return serveSpace(page, { origin: ORIGIN, htmlHeaders, permissions: ['read'], hasMore: false,
    notes: Array.from({ length: 8 }, (_, i) => ({ filename: `note-${i}.md`, agent: i % 2 ? 'claude' : 'codex',
      timestamp: `2026-11-09T10:0${i}:00Z`, category: 'progress',
      content: `Space update ${i}. The latest billing checks are available for the team to review. The consolidated records are ready for the next reconciliation and audit.` })),
    bank: { 'alpha.md': 'Initial Alpha', 'beta.md': 'Initial Beta' },
    responses: {
      space_info: spaceInfo(lane),
      space_summary: { status: 'ok', synthesis_only: true, space_id: SPACE, synthesis: '---\nconsolidated_at: 2026-11-09T10:00:00Z\n---\n\nThe last consolidation kept the billing decision.' },
      space_rules: { status: 'ok', rules: 'Preserve the billing constraints in the memory bank.' },
      graph_status: { status: 'ok', connected: true, reachable: true, config: { memory_id: 'billing-docs', url: 'https://user:secret@graph.invalid?token=private#hidden' }, push_count: 4 },
      bank_consolidation_status: completed,
    }, ...options });
}
async function open(page) {
  await page.goto(`${ORIGIN}/${ROOT}/live/tv`);
  const view = page.getByRole('region', { name: 'TV mode', exact: true });
  await expect(view.getByRole('heading', { name: 'Billing API', exact: true })).toBeVisible();
  return view;
}
// The MID reader of the Memory tab: the files list on the left, the open file on the right; the first file opens on arrival.
async function openMid(page) {
  await page.goto(`${ORIGIN}/${ROOT}/memory/mid`);
  await expect(page.locator('[data-mid-file="alpha.md"]')).toBeVisible();
}
const updatedCount = (state, name) => state.calls.filter(call => call.tool === name).length;

test('TV shortcut only, the former Supervisor address opens the Overview, TV fullscreen and live queue updates', async ({ page }) => {
  await page.setViewportSize({ width: 3840, height: 2160 });
  await page.clock.install();
  const state = await boot(page);
  // #2157: Supervisor mode is the Space Overview; its old address opens it.
  await page.goto(`${ORIGIN}/${ROOT}/live`);
  await expect(page).toHaveURL(new RegExp(`#/spaces/${SPACE}$`));
  await expect(page.getByRole('region', { name: 'Space overview', exact: true })).toBeVisible();
  await expect(page.getByRole('region', { name: 'Supervisor mode' })).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'Open Supervisor mode' })).toHaveCount(0);
  const tv = page.getByRole('button', { name: 'Open TV mode' });
  await expect(tv).toBeVisible();
  await tv.click();
  const view = page.getByRole('region', { name: 'TV mode', exact: true });
  await expect(view).toBeVisible();
  await expect.poll(() => page.evaluate(() => !!document.fullscreenElement)).toBe(true);
  await expect(page.getByRole('navigation')).toHaveCount(0);
  await expect(view.getByRole('button')).toHaveCount(0);
  for (const name of names) await expect(view.getByRole('heading', { name, exact: true })).toBeInViewport();
  await expect(view.getByRole('heading', { name: 'Memory bank', exact: true })).toHaveCount(0);
  await expect(view.getByRole('heading', { name: 'Space rules', exact: true })).toHaveCount(0);
  await expect(view.locator('.hm-live-notes li')).toHaveCount(7);
  await expect(view.getByText('Space update 7.', { exact: false })).toBeInViewport();
  await expect(view.getByText('Space update 1.', { exact: false })).toBeInViewport();
  await expect(view.getByText('The last consolidation kept the billing decision.')).toBeInViewport();
  await expect(view.getByText('269')).toBeInViewport();
  await expect(view.locator('.consol-tile-grid .consol-tile')).toHaveCount(36);
  const footer = await view.locator('.hm-live-footer').boundingBox();
  for (const name of names) {
    const panel = await view.getByRole('region', { name, exact: true }).boundingBox();
    expect(panel.y + panel.height).toBeLessThanOrEqual(footer.y + 1);
  }
  if (process.env.HIVEMIND_LIVE_QA_DIR) await page.screenshot({ path: path.join(process.env.HIVEMIND_LIVE_QA_DIR, 'tv-4k.png') });
  await expect(view).not.toContainText('secret');
  await expect(view).not.toContainText('hidden');
  const before = updatedCount(state, 'space_info');
  const rulesBefore = updatedCount(state, 'space_rules');
  state.responses.space_info.consolidation_queue = { space_id: SPACE, lane_state: 'idle', queued_count: 0, queued_jobs: [], latest_jobs: [completed] };
  // #2157: the TV reads the synthesis again once a consolidation finished (at most every 30 s), not every tick.
  state.responses.space_info.last_consolidation = '2026-11-09T10:30:00Z';
  state.responses.space_summary.synthesis = 'The refreshed synthesis is now visible.';
  state.notes.push({ filename: 'new.md', timestamp: '2026-11-09T11:00:00Z', agent: 'codex', category: 'progress', content: 'New scoped note' });
  await expect(view.getByText('New scoped note')).toBeVisible();
  await expect(view.getByText('The refreshed synthesis is now visible.')).toHaveCount(0);
  await page.clock.runFor(31_000);
  await expect(view.getByText('The refreshed synthesis is now visible.')).toBeVisible();
  await expect(view.getByText('No consolidation in progress')).toBeVisible();
  await expect(view.getByText('No jobs queued')).toBeVisible();
  // This display-only fixture verifies density without changing production
  // queue admission, which still owns the per-space running limit.
  const queueTop = (await view.getByRole('region', { name: 'Consolidation queue' }).boundingBox()).y;
  state.responses.space_info.consolidation_queue = { space_id: SPACE, lane_state: 'running', running_job: running,
    latest_jobs: [{ ...running, job_id: 'second' }], queued_jobs: [], queued_count: 0 };
  await expect(view.getByRole('region', { name: 'In progress' }).getByRole('progressbar')).toHaveCount(2);
  expect((await view.getByRole('region', { name: 'Consolidation queue' }).boundingBox()).y).toBe(queueTop);
  state.responses.space_info.consolidation_queue.latest_jobs = Array.from({ length: 4 }, (_, i) => ({ ...running, job_id: `fixture-${i}` }));
  await expect(view.getByText('+1 more in progress')).toBeVisible();
  await expect(view.getByRole('region', { name: 'In progress' }).getByRole('progressbar')).toHaveCount(0);
  expect((await view.getByRole('region', { name: 'Consolidation queue' }).boundingBox()).y).toBe(queueTop);
  expect(updatedCount(state, 'space_info')).toBeGreaterThan(before);
  expect(updatedCount(state, 'space_rules')).toBe(rulesBefore);
  expect(state.calls.filter(call => ['space_info','live_read','space_summary','graph_status','space_rules'].includes(call.tool))
    .every(call => call.arguments.space_id === SPACE)).toBe(true);
  expect(state.errors).toEqual([]);
});

test('TV retries a failed Long memory read without interrupting the live feed', async ({ page }) => {
  await page.clock.install();
  const state = await boot(page);
  const graph = state.responses.graph_status;
  state.responses.graph_status = { status: 'error' };
  const view = await open(page);
  const dashboard = view.getByRole('region', { name: 'Space dashboard' });
  await expect(dashboard.getByText('Unavailable', { exact: true })).toBeVisible();
  // #2810: a common space shows who created it, as a person, never as an owner.
  const spaceFacts = dashboard.locator('section').filter({ has: page.getByRole('heading', { name: 'Space', exact: true }) }).locator('.hm-live-facts');
  await expect(spaceFacts.locator('dt')).toHaveText(['ID', 'Created by', 'Created']);
  await expect(spaceFacts.locator('.hm-spaces-owner')).toHaveText('Ombeline');
  await expect(view.getByText('Incomplete', { exact: true })).toBeVisible();
  expect(updatedCount(state, 'graph_status')).toBe(1);

  state.responses.graph_status = { ...graph, reachable: false, push_count: 9 };
  state.notes.push({ filename: 'new.md', timestamp: '2026-11-09T11:00:00Z', content: 'Live while Graph is unavailable' });
  await page.clock.fastForward(5_000);
  await expect(view.getByText('Live while Graph is unavailable')).toBeVisible();
  expect(updatedCount(state, 'graph_status')).toBe(1);

  const release = state.hold('graph_status');
  await page.clock.fastForward(30_000);
  await expect.poll(() => updatedCount(state, 'graph_status')).toBe(2);
  state.notes.push({ filename: 'later.md', timestamp: '2026-11-09T11:01:00Z', content: 'Live while Graph is pending' });
  await page.clock.fastForward(5_000);
  await expect(view.getByText('Live while Graph is pending')).toBeVisible();
  expect(updatedCount(state, 'graph_status')).toBe(2);
  release();
  await expect(dashboard.getByText('Unreachable', { exact: true })).toBeVisible();
  await expect(dashboard.getByText('9', { exact: true })).toBeVisible();
  await expect(view.getByText('Live', { exact: true })).toBeVisible();
  expect(updatedCount(state, 'graph_status')).toBe(2);

  state.responses.graph_status = { ...graph, push_count: 10 };
  await page.clock.fastForward(30_000);
  await expect(dashboard.getByText('Reachable', { exact: true })).toBeVisible();
  await expect(dashboard.getByText('10', { exact: true })).toBeVisible();
  const calls = state.calls.filter(call => call.tool === 'graph_status');
  expect(calls.map(call => call.arguments)).toEqual(
    Array.from({ length: 3 }, () => ({ space_id: SPACE, include_graph: false })),
  );
  // #2810: a personal space shows its owner, from the authority store, as a person (Avatar and name).
  state.responses.space_info = { ...state.responses.space_info, kind: 'personal', owner: 'Camille Durand',
    created_by: { source: 'recorded', kind: 'system', id: null, name: 'System' } };
  await page.clock.fastForward(30_000);
  await expect(spaceFacts.locator('dt')).toHaveText(['ID', 'Owner', 'Created by', 'Created']);
  const owner = spaceFacts.locator('.hm-spaces-owner').filter({ hasText: 'Camille Durand' });
  await expect(owner.locator('[data-slot="avatar"]')).toBeVisible();
  await expect(spaceFacts.locator('[data-created-by="recorded"]')).toHaveText('System');
});

for (const viewport of [{ width: 1440, height: 900 }, { width: 390, height: 844 }]) {
  test(`MID reader ignores late file reads at ${viewport.width}px`, async ({ page }) => {
    await page.setViewportSize(viewport);
    const state = await boot(page);
    const reader = page.locator('.hm-archive-shelf-reader');
    let finish;
    const pending = new Promise(resolve => { finish = resolve; });
    state.handlers = { bank_read: ({ filename }) => filename === 'alpha.md' ? pending : { status: 'ok', filename, content: 'Current Beta' } };
    // Alpha, the first file, opens by itself and its read stays pending.
    await openMid(page);
    await expect.poll(() => updatedCount(state, 'bank_read')).toBe(1);
    await page.locator('[data-mid-file="beta.md"]').click();
    await expect(reader.getByRole('heading', { name: 'beta.md' })).toBeVisible();
    await expect(page.locator('[data-mid-file="beta.md"]')).toHaveAttribute('aria-current', 'true');
    finish({ status: 'ok', filename: 'alpha.md', content: 'STALE Alpha response' });
    await expect(reader).toContainText('Current Beta');
    await expect(reader).not.toContainText('STALE Alpha response');
    // ABA: choosing Alpha again never shows an older answer of either file.
    let finishAlpha, finishBeta;
    const olderAlpha = new Promise(resolve => { finishAlpha = resolve; });
    const olderBeta = new Promise(resolve => { finishBeta = resolve; });
    let alphaCount = 0;
    state.handlers.bank_read = ({ filename }) => filename === 'beta.md' ? olderBeta
      : ++alphaCount === 1 ? olderAlpha : { status: 'ok', filename, content: 'Fresh Alpha after ABA' };
    const choose = async filename => { await page.locator(`[data-mid-file="${filename}"]`).click(); };
    await choose('alpha.md');
    await expect.poll(() => alphaCount).toBe(1);
    await choose('beta.md');
    finishAlpha({ status: 'error', message: 'STALE Alpha failure' });
    await expect.poll(() => updatedCount(state, 'bank_read')).toBe(4);
    await choose('alpha.md');
    finishBeta({ status: 'ok', filename: 'beta.md', content: 'STALE Beta response' });
    await expect(reader).toContainText('Fresh Alpha after ABA');
    await expect(reader).not.toContainText(/STALE Alpha|STALE Beta/);
    expect(state.errors).toEqual([]);
  });
}

test('MID keeps Markdown formatting and removes active content', async ({ page }) => {
  const state = await boot(page);
  await page.addInitScript(() => {
    window.__sanitizerXss = 0;
    window.__liveCsp = [];
    // The open file re-renders with the page, so the sanitizer runs more than once: count its calls.
    window.__renderCalls = 0;
    const wrap = () => {
      const original = window.renderMarkdown;
      if (typeof original !== 'function' || original.counted) return false;
      const counted = (...args) => { window.__renderCalls += 1; return original(...args); };
      counted.counted = true; window.renderMarkdown = counted; return true;
    };
    const timer = setInterval(() => { if (wrap()) clearInterval(timer); }, 2);
    document.addEventListener('securitypolicyviolation', event => {
      window.__liveCsp.push([event.effectiveDirective, event.blockedURI, new URL(event.sourceFile || 'about:blank').pathname]);
    });
  });
  state.bank['alpha.md'] = '# Safe document\n\n[Guide](https://docs.example.invalid/guide "Guide title")\n\n'
    + '| Name | Value |\n| --- | --- |\n| Example | 42 |\n\n'
    + '```html\n<img src=x onerror="window.__sanitizerXss = 1">\n```\n\n'
    + '<script>window.__sanitizerXss = 1</script><img src=x onload="window.__sanitizerXss = 1">'
    + '<svg onload="window.__sanitizerXss = 1"></svg><iframe srcdoc="bad"></iframe>'
    + '<a href="javascript:window.__sanitizerXss=1" onclick="window.__sanitizerXss=1">Unsafe link</a>';
  // Alpha, the first file, opens by itself beside the list.
  await openMid(page);
  const document = page.locator('[data-document-content]');
  await expect(document.getByRole('heading', { name: 'Safe document' })).toBeVisible();
  await expect(document.locator('table tbody td')).toHaveText(['Example', '42']);
  await expect(document.locator('pre code')).toHaveText('<img src=x onerror="window.__sanitizerXss = 1">\n');
  await expect(document.getByRole('link', { name: 'Guide' })).toHaveAttribute('href', 'https://docs.example.invalid/guide');
  await expect(document.getByRole('link', { name: 'Guide' })).toHaveAttribute('title', 'Guide title');
  await expect(document.locator('script, svg, iframe, img, [onerror], [onload], [onclick]')).toHaveCount(0);
  await expect(document.getByText('Unsafe link', { exact: true })).not.toHaveAttribute('href');
  expect(await page.evaluate(() => window.__sanitizerXss)).toBe(0);
  const violations = await page.evaluate(() => window.__liveCsp);
  // #1634 concerns DOMPurify parsing an inline event before sanitizing.
  // Keep any other CSP report a failure.
  expect(violations.filter(([directive, uri, source]) =>
    directive !== 'script-src-attr' || uri !== 'inline' || source !== '/static/vendor/purify.min.js')).toEqual([]);
  // Each sanitizer call of this document reports its three inline events at most.
  const renderCalls = await page.evaluate(() => window.__renderCalls);
  expect(renderCalls).toBeGreaterThan(0);
  expect(violations.length).toBeLessThanOrEqual(3 * renderCalls);
  expect(state.errors).toEqual([]);
});

test('withdraws the TV display and the Overview with its open drawer when Space access is refused', async ({ page }) => {
  const state = await boot(page);
  await page.goto(`${ORIGIN}/${ROOT}`);
  const overview = page.getByRole('region', { name: 'Space overview', exact: true });
  await overview.getByRole('button', { name: /^Read note by codex,/ }).first().click();
  await expect(page.getByRole('dialog', { name: 'Live note' })).toContainText('Space update');
  const info = state.responses.space_info;
  state.responses.space_info = { status: 'access_denied' };
  await page.evaluate(() => document.querySelector('[data-space-base]') && window.dispatchEvent(new Event('focus')));
  await expect(page.getByRole('dialog')).toHaveCount(0, { timeout: playwrightTimeout(15_000) });
  await expect(overview).toHaveCount(0);
  state.responses.space_info = info;
  const view = await open(page);
  state.responses.space_info = { status: 'access_denied' };
  await expect(view.getByText('Space unavailable')).toBeVisible();
  await expect(view.getByText('Space update 4.', { exact: false })).toHaveCount(0);
  await expect(view.getByText('The last consolidation kept the billing decision.')).toHaveCount(0);
});
