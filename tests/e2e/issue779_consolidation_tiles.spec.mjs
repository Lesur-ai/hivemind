/** Issue #779: per-note consolidation tiles on the real Portal bundle with fixture responses. */

import { test, expect } from '@playwright/test';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { analyticsFor } from './fixtures/dashboard-698.mjs';
import { PORTAL_ENTRY, REACT_ENTRY, smallTouchTargets } from './fixtures/portal-entry.mjs';
import { compareDashboardDesignSystem } from './fixtures/dashboard-design-system.mjs';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../..');
const STATIC = path.join(ROOT, 'src/live_mem/static');
const ORIGIN = 'http://127.0.0.1:18779';
const PROOF = process.env.HIVEMIND_QA779_CAPTURE_DIR || path.join(ROOT, 'proof-artifacts/portal-qa-779');
const VIEWPORTS = [[1440, 900], [768, 1024], [390, 844]];
const READ_TOOLS = new Set(['system_whoami', 'system_health', 'space_list', 'space_info', 'live_read', 'graph_status', 'long_ingest_list', 'long_pending_list', 'bank_consolidation_queues', 'bank_consolidation_status', 'space_activity_summary', 'space_activity_operations']);

const base = (space, id, status) => ({
    job_id: id, space_id: space, status, agent: '', scope: 'all_agents', scope_label: 'All agents', requested_by: 'qa-779',
    guarantee: 'in_memory_best_effort', requested_at: '2026-10-11T08:00:00Z', queued_at: '2026-10-11T08:00:00Z', started_at: '2026-10-11T08:00:05Z',
});
// Demonstration data only (issue #779): billing advances whole batches of 16.
const billing = done => ({ ...base('billing', 'consol_779_billing', 'running'), last_activity_at: '2026-10-11T08:06:01Z', progress: {
    phase: 'batch_running', batch_size: 16, notes_total: 77, notes_done: done, batches_total: 5, batches_done: done / 16, current_batch: done / 16 + 1, current_batch_notes: 16 } });
const QUEUED = { ...base('billing', 'consol_779_queued', 'queued'), started_at: null, queue_position: 2,
    progress: { phase: 'queued', batch_size: 16, notes_total: null, notes_done: 0, batches_total: null, batches_done: 0, current_batch: 0 } };
const FAILED = { ...base('billing', 'consol_779_failed', 'failed'), finished_at: '2026-10-11T08:30:00Z', error: 'Consolidation failed; source notes remain in SHORT.',
    progress: { phase: 'failed', batch_size: 9, notes_total: 31, notes_done: 9, batches_total: 4, batches_done: 1, current_batch: 1 },
    result: { status: 'partial', failure_reason: 'batch_llm_failed', failed_batch: 2, notes_total: 31, notes_processed: 9, notes_deleted: 9, notes_delete_failed: 0, notes_remaining: 22, batches_total: 4, batches_completed: 1, batch_size: 9 } };

async function setup(page, { hash, permissions = ['admin'], identity = false, local = false, authors, guarantee = 'durable' }) {
    const state = { calls: [], done: 48, liveNotes: 120, reportIdentity: identity, agentName: 'Analyst', authors };
    const running = () => {
        const job = billing(state.done);
        if (local) return { ...job, agent: 'local-analyst', scope: 'agent',
            scope_label: 'Local actor: local-analyst', requested_by: 'local-analyst',
            submission: { caller_kind: 'local_declared' } };
        if (state.authors !== undefined) return { ...job, kind: 'consolidation', guarantee,
            requested_by: 'requesting-operator', note_authors: state.authors };
        if (!identity) return job;
        const owner = state.reportIdentity === 'named-owner' ? { owner_display_name: 'Camille Durand' }
            : state.reportIdentity === 'name-only' ? {} : { owned_by_viewer: true };
        const author = state.reportIdentity === 'named-owner' ? { kind: 'user', name: owner.owner_display_name }
            // #2863: an owner the reader may not see no longer hides the agent.
            : state.reportIdentity === 'name-only' ? { kind: 'other_agent', name: state.agentName } : { kind: 'agent', name: state.agentName };
        return { ...job, kind: 'consolidation', guarantee: 'durable', agent: 'agent-analyst', scope: 'agent',
            scope_label: 'Agent: agent-analyst', requested_by: 'requesting-operator',
            ...(state.reportIdentity ? { selected_agent: { kind: 'owned', display_name: state.agentName, ...owner },
                note_authors: [author] } : {}) };
    };
    const queued = identity ? [QUEUED, { ...QUEUED, job_id: 'system-job', kind: 'consolidation', guarantee: 'durable',
        agent: 'agent-indexer', scope: 'agent', scope_label: 'Agent: agent-indexer',
        selected_agent: { kind: 'system', display_name: 'Indexer' } }] : [QUEUED];
    const lane = () => ({ space_id: 'billing', lane_state: 'running', queued_count: queued.length, running_job: running(), queued_jobs: queued,
        latest_jobs: [FAILED], guarantee: 'in_memory_best_effort', parallelism_model: 'one_worker_per_space', service_config: { batch_size: 16 } });
    await page.route('**/*', async route => {
        const pathname = new URL(route.request().url()).pathname;
        const json = data => route.fulfill({ contentType: 'application/json', body: JSON.stringify(data) });
        if (pathname === '/api/spaces') return json({ status: 'ok', spaces: [{ space_id: 'billing' }] });
        if (pathname === '/health') return json({ version: 'qa-779' });
        if (pathname === '/api/tool') {
            const call = route.request().postDataJSON(); state.calls.push(call);
            const args = call.arguments || {};
            switch (call.tool) {
            case 'system_whoami': return json({ status: 'ok', client_name: 'qa-779', permissions, token_hash: 'sha256:' + '7'.repeat(64) });
            case 'system_health': return json({ status: 'healthy', version: '1.7.0', spaces_count: 1, services: { s3: { status: 'ok' }, llmaas: { status: 'ok' } } });
            case 'space_list': return json({ status: 'ok', total: 1, spaces: [{ space_id: 'billing', last_consolidation: '2026-10-11T07:30:00Z', consolidation_count: 12, total_notes_processed: 400 }] });
            // SHORT keeps growing during the job; tiles must not follow it.
            case 'space_info': return json({ status: 'ok', space_id: 'billing', description: 'Billing QA', owner: 'qa', created_at: '2026-09-01T00:00:00Z', hive_status_label: 'local_only',
                live: { notes_count: state.liveNotes, total_size: 9000 }, bank: { files_count: 6, total_size: 51000, files: [] }, consolidation_count: 12, consolidation_queue: lane() });
            case 'live_read': return json({ status: 'ok', notes: [], total: state.liveNotes });
            // #698: the Dashboard learns which spaces have active work from the analytics reads.
            case 'space_activity_summary': case 'space_activity_operations': return json(analyticsFor(call, [lane()]));
            case 'bank_consolidation_queues': return json({ status: 'ok', lanes: [lane()], denied_spaces: [], parallelism_model: 'one_worker_per_space', service_config: { batch_size: 16 } });
            case 'bank_consolidation_status': return json([running(), ...queued, FAILED].find(job => job.job_id === args.job_id) || { status: 'not_found', job_id: args.job_id });
            default: return json({ status: 'error', message: `Unexpected fixture tool: ${call.tool}` });
            }
        }
        const relative = pathname === '/' || pathname === '/' ? PORTAL_ENTRY : pathname.startsWith('/static/') ? pathname.slice(8) : '';
        const file = path.join(STATIC, relative);
        if (relative && file.startsWith(STATIC) && fs.existsSync(file) && fs.statSync(file).isFile()) {
            const types = { '.js': 'text/javascript', '.css': 'text/css', '.html': 'text/html', '.svg': 'image/svg+xml', '.woff2': 'font/woff2' };
            return route.fulfill({ contentType: types[path.extname(file)] || 'application/octet-stream', body: fs.readFileSync(file) });
        }
        return route.fulfill({ status: 404, body: '' });
    });
    await page.goto(`${ORIGIN}/${hash}`);
    return state;
}

async function expectGrid(grid, counts) {
    const tiles = grid.locator('.consol-tile');
    await expect(tiles).toHaveCount(Object.values(counts).reduce((a, b) => a + b, 0));
    for (const [name, count] of Object.entries(counts)) await expect(grid.locator(`.consol-tile-${name}`)).toHaveCount(count);
    const box = await tiles.first().boundingBox();
    expect(Math.round(box.width)).toBe(14);
    expect(Math.round(box.height)).toBe(14);
    const second = await tiles.nth(1).boundingBox();
    if (Math.round(second.y) === Math.round(box.y)) expect(Math.round(second.x - box.x - box.width)).toBe(4);
    const expectedRadius=await grid.evaluate(el=>{
        if(!el.closest('.hm-dashboard,.hm-dashboard-detail,.hm-consolidation,.hm-consolidation-detail'))return '3px';
        const probe=document.createElement('span');probe.style.borderRadius='var(--hm-radius-small)';
        el.append(probe);const value=getComputedStyle(probe).borderTopLeftRadius;probe.remove();return value;
    });
    expect(await tiles.first().evaluate(el=>getComputedStyle(el).borderTopLeftRadius)).toBe(expectedRadius);
}

async function expectNoOverflow(page) {
    const overflow = await page.evaluate(() => [document.documentElement, document.getElementById('content') || document.body]
        .some(el => el.scrollWidth > el.clientWidth + 1));
    expect(overflow).toBe(false);
}

// #2118: the deployment-wide Operations page and its active-work strip are retired; the Consolidation page
// lists the jobs of every visible space, each row with its tiles and a Details action opening the job drawer.
const CONSOLIDATION = '#/consolidation';
const jobRow = (page, id) => page.locator(`#consolLanes .consol-job-row[data-job-id="${id}"]`);
const inspect = (row, id) => row.getByRole('button', { name: `Inspect job ${id}`, exact: true });

async function shot(page, locator, name) {
    fs.mkdirSync(PROOF, { recursive: true });
    await locator.scrollIntoViewIfNeeded();
    await locator.screenshot({ path: path.join(PROOF, `${name}.png`) });
}

for (const [width, height] of VIEWPORTS) {
    test(`779 Consolidation draws one tile per selected note at ${width}x${height}`, async ({ page }) => {
        const errors = []; page.on('pageerror', error => errors.push(error.message));
        await page.setViewportSize({ width, height });
        const state = await setup(page, { hash: CONSOLIDATION });
        // An active job's row carries its tiles.
        const row = jobRow(page, 'consol_779_billing');
        const grid = row.locator('.consol-tile-grid');
        await expectGrid(grid, { done: 48, active: 16, pending: 13 });
        // #1199: the page composes the shared React tiles directly; no legacy placeholder.
        await expect(row.locator('.consol-host[data-consol-view="tiles"]')).toHaveCount(0);
        await expect(grid).toHaveAttribute('role', 'img');
        await expect(grid).toHaveAttribute('aria-label', 'Per-note progress as of last refresh: 77 notes in 5 batches of up to 16, 48 consolidated, 16 processing in batch 4, 13 waiting.');
        await expect(row.locator('.consol-tiles-counters')).toContainText('48/77 notes processed');
        await expect(row.locator('.consol-tiles-counters')).toContainText('Batch 4 of 5');
        await expect(row.locator('.consol-tile-legend')).toContainText('Consolidated');
        await expect(row.locator('.consol-tile-legend')).toContainText('Processing');
        await expect(row.locator('.consol-tile-legend')).toContainText('Waiting');
        const queued = jobRow(page, 'consol_779_queued');
        await expect(queued.locator('.consol-tile')).toHaveCount(0);
        await expect(queued).toContainText('Notes are selected when the job starts.');
        await expectNoOverflow(page);
        await shot(page, row, `consolidation-${width}x${height}`);
        // The next refresh advances one whole batch; new SHORT notes change nothing.
        state.done = 64; state.liveNotes = 180;
        await page.evaluate(() => PortalRefresh.refresh());
        await expectGrid(grid, { done: 64, active: 13, pending: 0 });
        expect(state.calls.map(call => call.tool).filter(tool => !READ_TOOLS.has(tool))).toEqual([]);
        expect(errors).toEqual([]);
    });

    test(`779 Space consolidation shares the tiles and the job detail at ${width}x${height}`, async ({ page }) => {
        const errors = []; page.on('pageerror', error => errors.push(error.message));
        await page.setViewportSize({ width, height });
        const state = await setup(page, { hash: '#/spaces/billing/consolidation' });
        const row = REACT_ENTRY ? page.locator('[data-activity-key="consolidation:primary:consol_779_billing"]') : page.locator('#consolLanes .consol-job-row').filter({ has: page.locator('[data-job-id="consol_779_billing"]') });
        if (REACT_ENTRY) await row.getByRole('button', { name: /Details/ }).click();
        const currentJob = REACT_ENTRY ? page.getByRole('dialog', { name: 'Consolidation', exact: true }) : row;
        await expectGrid(currentJob.locator('.consol-tile-grid'), { done: 48, active: 16, pending: 13 });
        // #1198: the React document draws the whole screen from DS components, with no placeholder.
        if (REACT_ENTRY) {
            await expect(page.getByRole('tab', { name: 'Activity', exact: true, includeHidden: true })).toHaveAttribute('aria-selected', 'true');
            await expect(page.locator('#consolLanes .consol-host')).toHaveCount(0);
        }
        await expectNoOverflow(page);
        await shot(page, currentJob, `space-${width}x${height}`);
        if (REACT_ENTRY) await page.keyboard.press('Escape');
        // Keyboard: the job's Details action is reachable; no tile is a tab stop.
        const details = REACT_ENTRY ? row.getByRole('button', { name: /Details/ }) : row.locator('[data-action="consol-job"]');
        await details.focus();
        for (let i = 0; i < 6; i += 1) {
            await page.keyboard.press('Tab');
            expect(await page.evaluate(() => document.activeElement?.classList.contains('consol-tile'))).toBe(false);
        }
        await expect(page.locator('.consol-tile[tabindex]')).toHaveCount(0);
        // A failed job keeps its sources and shows the failing batch in its detail.
        await (REACT_ENTRY ? page.locator('[data-activity-key="consolidation:primary:consol_779_failed"]').getByRole('button', { name: /Details/ }) : page.locator('[data-action="consol-job"][data-job-id="consol_779_failed"]')).focus();
        await page.keyboard.press('Enter');
        const modal = REACT_ENTRY ? page.getByRole('dialog', { name: 'Consolidation', exact: true }) : page.locator('#consolJobSnapshot');
        if (REACT_ENTRY) {
            // #1198: the job detail is the DS Drawer shared with the Dashboard; measure it at rest.
            const drawer = page.getByRole('dialog', { name: 'Consolidation', exact: true });
            await expect(drawer).toBeVisible();
            await drawer.evaluate(el => Promise.all(el.getAnimations({ subtree: true }).map(a => a.finished)));
            await expect(page.locator('#adminModal')).toHaveCount(0);
        }
        await expectGrid(modal.locator('.consol-tile-grid'), { done: 9, error: 9, pending: 13 });
        await expect(modal).toContainText('1 of 4 batches completed');
        await expect(modal).toContainText('Source notes removed from SHORT after confirmation: 9 of 31 · 22 kept in SHORT.');
        await expect(modal.locator('.consol-tile-legend')).toContainText('Error');
        await expect(modal.locator('.consol-tile-legend')).toContainText('Not processed');
        await expect(modal.locator('.consol-tile-legend')).not.toContainText('Processing');
        await expectNoOverflow(page);
        await shot(page, page.locator(REACT_ENTRY ? '[role="dialog"]' : '#adminModal .modal, #adminModal').first(), `space-failed-detail-${width}x${height}`);
        expect(state.calls.map(call => call.tool).filter(tool => !READ_TOOLS.has(tool))).toEqual([]);
        expect(errors).toEqual([]);
    });
}

test('779 reduced motion stops the processing pulse', async ({ page }) => {
    await page.emulateMedia({ reducedMotion: 'reduce' });
    await setup(page, { hash: '#/spaces/billing/consolidation' });
    if (REACT_ENTRY) await page.locator('[data-activity-key="consolidation:primary:consol_779_billing"]').getByRole('button', { name: /Details/ }).click();
    const active = page.locator(REACT_ENTRY ? '[role="dialog"] .consol-tile-active' : '#consolLanes .consol-tile-active').first();
    await expect(active).toBeVisible();
    expect(await active.evaluate(el => getComputedStyle(el).animationName)).toBe('none');
});

test('1972 an unavailable receipt preserves the status and message without guessing the cause', async ({ page }, info) => {
    const state = await setup(page, { hash: '#/consolidation', identity: true });
    const details = page.locator('#consolLanes [data-job-id="consol_779_billing"][data-action="consol-job"]');
    const message = 'Consolidation job \'consol_779_billing\' not found';
    await page.route('**/api/tool', route => route.request().postDataJSON().tool === 'bank_consolidation_status'
        ? route.fulfill({ json: { status: 'not_found', message } }) : route.fallback());
    await details.click();
    const receipt = page.getByRole('dialog', { name: 'Consolidation', exact: true });
    await expect(receipt).toContainText('The job status could not be confirmed.');
    await expect(receipt.locator('code')).toHaveText('not_found');
    await expect(receipt).toContainText(message);
    await expect(receipt).not.toContainText(/restart|100-job cap/);
    await expect(receipt.getByRole('button', { name: /retry|rerun|restart/i })).toHaveCount(0);
    expect(state.calls.filter(call => !READ_TOOLS.has(call.tool))).toEqual([]);
    await receipt.screenshot({ path: info.outputPath('consolidation-not-found.png') });
});


test('1995 a local job keeps its reported actor without an owner', async ({ page }) => {
    test.skip(!REACT_ENTRY, 'The current Portal serves the React entry');
    await setup(page, { hash: CONSOLIDATION, local: true });
    const active = jobRow(page, 'consol_779_billing');
    const actor = 'Local actor: local-analyst';
    await expect(active.getByText(actor, { exact: true })).toBeVisible();
    await inspect(active, 'consol_779_billing').click();
    const receipt = page.getByRole('dialog', { name: 'Consolidation in billing' });
    await expect(receipt.getByText(actor, { exact: true })).toBeVisible();
    await expect(receipt.getByText('Current owner', { exact: true })).toHaveCount(0);
    await expect(receipt).toContainText('In-memory, best effort');
    await expect(receipt).toContainText('Job state is held in server memory and does not survive a restart.');
    await expect(receipt.getByTitle('in_memory_best_effort', { exact: true })).toBeVisible();

    await page.goto(`${ORIGIN}/#/spaces/billing/consolidation`);
    await page.locator('[data-activity-key="consolidation:primary:consol_779_billing"]').getByRole('button', { name: /Details/ }).click();
    const activity = page.getByRole('dialog', { name: 'Consolidation', exact: true });
    await expect(activity.getByText(actor, { exact: true })).toBeVisible();
    await expect(activity.getByText('Current owner', { exact: true })).toHaveCount(0);
    await expect(activity).toContainText('Job state is held in server memory and does not survive a restart.');
});

test('1972 a receipt exposes an unrecognized guarantee as text on a touch screen', async ({ browser }) => {
    const context = await browser.newContext({ hasTouch: true, viewport: { width: 390, height: 844 } });
    try {
        const page = await context.newPage();
        const guarantee = 'future<guarantee>';
        await setup(page, { hash: CONSOLIDATION, authors: [], guarantee });
        await inspect(jobRow(page, 'consol_779_billing'), 'consol_779_billing').tap();
        const receipt = page.getByRole('dialog', { name: 'Consolidation in billing', exact: true });
        await expect(receipt).toContainText('Job persistence is unknown.');
        await expect(receipt.getByText(guarantee, { exact: true })).toBeVisible();
        await expect(receipt.locator('guarantee')).toHaveCount(0);
        await expect(receipt).not.toContainText(/persisted in the authority store|does not survive a restart/);
    } finally { await context.close(); }
});

test('1995 the compiled receipt lists the actual note authors', async ({ page }) => {
    test.skip(!REACT_ENTRY, 'The current Portal serves the React entry');
    await page.setViewportSize({ width: 390, height: 844 });
    await page.addInitScript(() => localStorage.setItem('hivemind.portal.theme', 'dark'));
    await setup(page, { hash: CONSOLIDATION, authors: [
        { kind: 'agent', name: 'Analyst' },
        { kind: 'agent', name: 'Researcher' },
        { kind: 'user', name: 'Camille Durand' },
        { kind: 'other_agent', name: 'Builder' },
        { kind: 'system' },
        { kind: 'unavailable' },
    ] });
    await inspect(jobRow(page, 'consol_779_billing'), 'consol_779_billing').click();
    const receipt = page.getByRole('dialog', { name: 'Consolidation in billing', exact: true });
    const contributors = receipt.getByRole('list', { name: 'Consolidating notes from', exact: true });
    await expect(contributors.getByRole('listitem')).toHaveText([
        'Analyst', 'Researcher', 'Camille Durand', 'Agent Builder', 'System agent', 'Author unavailable',
    ]);
    await expect(receipt.getByText('requesting-operator', { exact: true })).toBeVisible();
    await expect(receipt.getByText('All agents', { exact: true })).toHaveCount(0);
    await expectNoOverflow(page);
    await shot(page, receipt, '1995-390x844-dark-mixed-authors');
    await compareDashboardDesignSystem(page, '1995-390x844-dark-mixed-authors', null, {
        scope: '.hm-consolidation-detail .hm-coss', minimum: 2, outputDir: PROOF,
    });
});

for (const [width, height] of VIEWPORTS) for (const theme of ['light', 'dark']) {
    test(`1995 note authors in compiled receipts at ${width}x${height} ${theme}`, async ({ page }) => {
        test.skip(!REACT_ENTRY, 'The current Portal serves the React entry');
        await page.setViewportSize({ width, height });
        await page.addInitScript(theme => localStorage.setItem('hivemind.portal.theme', theme), theme);
        const state = await setup(page, { hash: CONSOLIDATION, identity: true });
        await expect(page.locator('html')).toHaveAttribute('data-hm-theme', theme);
        const active = jobRow(page, 'consol_779_billing');
        const open = inspect(active, 'consol_779_billing');
        const scope = 'Analyst';
        await expect(active.getByText(scope, { exact: true })).toBeVisible();
        await expect(active).toContainText('Requested by requesting-operator');
        await expect(active).not.toContainText('Agent agent-analyst');
        await open.focus();
        await page.keyboard.press('Enter');
        const receipt = page.getByRole('dialog', { name: 'Consolidation in billing', exact: true });
        const authors = dialog => dialog.getByRole('list', { name: 'Consolidating notes from', exact: true });
        const attribution = (dialog, label) => dialog.locator('dt').getByText(label, { exact: true }).locator('xpath=following-sibling::dd[1]');
        await expect(receipt.getByRole('heading', { name: 'Consolidating notes from', exact: true })).toBeVisible();
        await expect(authors(receipt)).toHaveText('Analyst');
        const avatars = dialog => authors(dialog).locator('[class*="hm-avatar"]');
        await expect(avatars(receipt)).not.toHaveCount(0);
        await expect(attribution(receipt, 'Requested by')).toHaveText('requesting-operator');
        await expect(receipt.getByText('Scope', { exact: true })).toHaveCount(0);
        await expectNoOverflow(page);
        const waitingTile = dialog => dialog.locator('.consol-tile-pending').first();
        const tileFill = await waitingTile(receipt).evaluate(el => getComputedStyle(el).backgroundColor);
        const label = `1995-${width}x${height}-${theme}`;
        await shot(page, receipt, `${label}-receipt`);
        await expect.soft(attribution(receipt, 'Guarantee')).toContainText('Job state is persisted in the authority store.');
        await expect.soft(receipt).not.toContainText('does not survive a restart');
        await expect(attribution(receipt, 'Guarantee').getByTitle('durable', { exact: true })).toBeVisible();
        expect(await smallTouchTargets(page, '.hm-consolidation-detail button')).toEqual([]);
        await expect(receipt.getByRole('button', { name: 'Job details', exact: true })).toHaveCount(0);
        await expect(receipt.getByRole('button', { name: 'Copy consol_779_billing', exact: true })).toBeVisible();
        await expect(receipt.getByRole('button', { name: 'Copy billing', exact: true })).toBeVisible();
        await expect(attribution(receipt, 'Started at').locator('time')).toHaveAttribute('datetime', '2026-10-11T08:00:05Z');
        await expect(attribution(receipt, 'Last activity').locator('time')).toHaveAttribute('datetime', '2026-10-11T08:06:01Z');
        await expect(attribution(receipt, 'Last activity')).toContainText('11 Oct 2026');
        await compareDashboardDesignSystem(page, `${label}-receipt`, null, {
            scope: '.hm-consolidation-detail .hm-coss', minimum: 2, outputDir: PROOF,
        });
        await page.keyboard.press('Escape');
        await expect(receipt).toHaveCount(0);
        await expect(open).toBeFocused();

        state.reportIdentity = 'named-owner';
        await page.evaluate(() => PortalRefresh.refresh());
        const otherOwner = 'Camille Durand';
        await expect(active.getByText(otherOwner, { exact: true })).toBeVisible();
        await open.click();
        await expect(authors(receipt)).toHaveText('Camille Durand');
        await expect(receipt.getByText('Analyst', { exact: true })).toHaveCount(0);
        await expect(receipt).not.toContainText('@');
        await shot(page, receipt, `${label}-named-owner`);
        await page.keyboard.press('Escape');

        state.reportIdentity = 'name-only';
        await page.evaluate(() => PortalRefresh.refresh());
        const unnamedOwner = 'Agent Analyst';
        await expect(active.getByText(unnamedOwner, { exact: true })).toBeVisible();
        await expect(active).not.toContainText('Author unavailable');
        await expect(active).not.toContainText('Owned by you');
        const system = jobRow(page, 'system-job');
        await expect(system.locator('.consol-job-meta')).toContainText('System agent Indexer');
        await open.click();
        await expect(authors(receipt)).toHaveText(unnamedOwner);
        await expect(receipt.getByText('Analyst', { exact: true })).toHaveCount(0);
        // The design system shows an agent with its Avatar (#2863).
        await expect(avatars(receipt)).toHaveCount(1);
        await shot(page, receipt, `${label}-unnamed-owner`);
        await page.keyboard.press('Escape');
        if (width === 390 && theme === 'dark') {
            await inspect(system, 'system-job').click();
            await expect(receipt.getByText('Waiting for consolidation to start', { exact: true })).toBeVisible();
            await shot(page, receipt, `${label}-system-agent`);
            await page.keyboard.press('Escape');
        }

        state.reportIdentity = false;
        await page.evaluate(() => PortalRefresh.refresh());
        await expect(active.getByText('Agent name unavailable', { exact: true })).toBeVisible();
        await expect(active).not.toContainText('Owned by you');
        await expect(jobRow(page, 'consol_779_queued')).toContainText('All agents');
        await open.focus();
        await page.keyboard.press('Enter');
        await expect(receipt.getByText('Authors unavailable', { exact: true })).toBeVisible();
        await expect(receipt).not.toContainText('Owned by you');
        await shot(page, receipt, `${label}-unavailable`);
        await page.keyboard.press('Escape');

        state.reportIdentity = true;
        await page.goto(`${ORIGIN}/#/spaces/billing/consolidation`);
        const row = page.locator('[data-activity-key="consolidation:primary:consol_779_billing"]');
        const details = row.getByRole('button', { name: /Details/ });
        await expect(details).toBeVisible();
        await details.focus();
        await page.keyboard.press('Enter');
        const activity = page.getByRole('dialog', { name: 'Consolidation', exact: true });
        await expect(authors(activity)).toHaveText('Analyst');
        await expect(attribution(activity, 'Requested by')).toHaveText('requesting-operator');
        await expect(attribution(activity, 'Last activity').locator('time')).toHaveAttribute('datetime', '2026-10-11T08:06:01Z');
        await expect(attribution(activity, 'Guarantee')).toContainText('Job state is persisted in the authority store.');
        await expect(activity).not.toContainText(/process-local|does not survive a restart/);
        await expectNoOverflow(page);
        expect(await waitingTile(activity).evaluate(el => getComputedStyle(el).backgroundColor)).toBe(tileFill);
        await shot(page, activity, `${label}-activity`);
        await compareDashboardDesignSystem(page, `${label}-activity`, null, {
            scope: '[role="dialog"] .hm-coss', minimum: 2, outputDir: PROOF,
        });
        await page.keyboard.press('Escape');
        await expect(activity).toHaveCount(0);
        await expect(details).toBeFocused();

        if (width === 390 && theme === 'dark') {
            state.agentName = 'Analyst'.repeat(36);
            await page.goto(`${ORIGIN}/${CONSOLIDATION}`);
            await expect(active).toContainText(state.agentName);
            await open.click();
            await expect(receipt).toContainText(state.agentName);
            for (const label of [active.locator('.consol-job-meta span').first(), authors(receipt).getByRole('listitem')]) {
                expect(await label.evaluate(el => el.scrollWidth <= el.clientWidth + 1)).toBe(true);
            }
            await expectNoOverflow(page);
        }
        expect(state.calls.map(call => call.tool).filter(tool => !READ_TOOLS.has(tool))).toEqual([]);
    });
}
