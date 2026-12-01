/** Issue #633 visual proof against the real local Portal bundle and local fixture responses. */

import { test, expect } from '@playwright/test';
import fs from 'node:fs';
import http from 'node:http';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { analyticsFor } from './fixtures/dashboard-698.mjs';
import { PORTAL_BOOTSTRAP, PORTAL_ENTRY, REACT_ENTRY } from './fixtures/portal-entry.mjs';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const STATIC = path.resolve(HERE, '../../src/live_mem/static');
const CAPTURES = process.env.ISSUE633_CAPTURE_DIR || path.join(os.tmpdir(), 'hivemind-issue633-captures');
let server;
let origin;

const CONTENT_TYPE = {
    '.html': 'text/html; charset=utf-8', '.js': 'text/javascript; charset=utf-8',
    '.css': 'text/css; charset=utf-8', '.svg': 'image/svg+xml', '.woff2': 'font/woff2',
};

test.beforeAll(async () => {
    fs.mkdirSync(CAPTURES, { recursive: true });
    server = http.createServer((request, response) => {
        const pathname = decodeURIComponent(new URL(request.url, 'http://localhost').pathname);
        const relative = pathname === '/' || pathname === '/' ? PORTAL_ENTRY
            : pathname.startsWith('/static/') ? pathname.slice('/static/'.length) : pathname.slice(1);
        const candidate = path.resolve(STATIC, relative);
        if (!candidate.startsWith(STATIC + path.sep) || !fs.existsSync(candidate) || !fs.statSync(candidate).isFile()) {
            response.writeHead(404).end('not found');
            return;
        }
        response.writeHead(200, { 'content-type': CONTENT_TYPE[path.extname(candidate)] || 'application/octet-stream' });
        fs.createReadStream(candidate).pipe(response);
    });
    await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
    origin = `http://127.0.0.1:${server.address().port}`;
});

test.afterAll(async () => {
    if (server) await new Promise(resolve => server.close(resolve));
});

// #2118: the deployment-wide Operations page and its active-work strip are retired; active jobs of every
// visible space are rows of the Consolidation page, their tiles live in the row and the detail in its drawer.
const card = id => `#consolLanes .consol-job-row[data-job-id="${id}"]`;

function json(route, data) {
    return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(data) });
}

const longDiagnostic = `Agent instructions: Do not wait for this job. Call bank_consolidation_status with the returned job identifier. ${'<diagnostic>'.repeat(160)}`;

function fixtureJobs() {
    return {
        running: {
            job_id: 'job-running-633', space_id: 'ops-space', status: 'running', scope_label: 'Agent: writer',
            agent: 'writer', requested_by: 'writer', started_at: '2026-09-30T08:10:00Z',
            message: longDiagnostic,
            progress: { phase: 'batch_running', batch_size: 3, notes_done: 3, notes_total: 12, batches_done: 1, batches_total: 4, current_batch: 2 },
        },
        queued: {
            job_id: 'job-queued-633', space_id: 'ops-space', status: 'queued', scope_label: 'All agents',
            agent: '', requested_by: 'operator', queued_at: '2026-09-30T08:12:00Z', queue_position: 2,
            message: longDiagnostic,
        },
        noOp: {
            job_id: 'job-noop-633', space_id: 'ops-space', status: 'succeeded', scope_label: 'My notes',
            agent: 'writer', requested_by: 'writer', finished_at: '2026-09-30T08:05:00Z', message: longDiagnostic,
            result: { notes_total: 4, notes_processed: 4, auto_compaction: { status: 'not_needed' } },
        },
        recovery: {
            job_id: 'job-recovery-633', space_id: 'ops-space', status: 'succeeded', scope_label: 'All agents',
            requested_by: 'operator', finished_at: '2026-09-30T08:03:00Z',
            result: { notes_total: 8, notes_processed: 8, auto_compaction: {
                status: 'partial', recovery_required: true, failure_reason: longDiagnostic,
                started_at: '2026-09-30T08:02:00Z', finished_at: '2026-09-30T08:03:00Z',
            } },
        },
        recoveryNeutral: {
            job_id: 'job-recovery-neutral-633', space_id: 'ops-space', status: 'succeeded', scope_label: 'All agents',
            finished_at: '2026-09-30T07:59:00Z',
            result: { auto_compaction: { status: 'not_needed', recovery_required: true } },
        },
        cancelled: {
            job_id: 'job-cancelled-633', space_id: 'ops-space', status: 'succeeded', scope_label: 'All agents',
            requested_by: 'operator', finished_at: '2026-09-30T08:02:00Z',
            result: { notes_total: 2, notes_processed: 2, auto_compaction: { status: 'cancelled' } },
        },
        failed: {
            job_id: 'job-failed-633', space_id: 'ops-space', status: 'failed', scope_label: 'Agent: analyst',
            agent: 'analyst', requested_by: 'operator', finished_at: '2026-09-30T08:01:00Z', error: longDiagnostic,
            result: { status: 'error', batches_completed: 0, batches_total: 4, notes_processed: 0, notes_total: 8 },
        },
        partial: {
            job_id: 'job-partial-633', space_id: 'ops-space', status: 'failed', scope_label: 'All agents',
            finished_at: '2026-09-30T08:01:30Z', error: 'Consolidation failed. Check server logs.',
            result: { status: 'partial', batches_completed: 2, batches_total: 4, notes_processed: 4, notes_total: 8 },
        },
        ambiguous: {
            job_id: 'job-ambiguous-633', space_id: 'ops-space', status: 'failed', scope_label: 'All agents',
            finished_at: '2026-09-30T08:01:20Z', error: 'Consolidation failed. Check server logs.',
            result: { status: 'partial', batches_completed: 0, batches_total: 4, notes_processed: 0, notes_total: 8 },
        },
        consolidationCancelled: {
            job_id: 'job-consolidation-cancelled-633', space_id: 'ops-space', status: 'failed', scope_label: 'All agents',
            finished_at: '2026-09-30T08:01:10Z',
            error: 'Consolidation was cancelled; bank recovery may be incomplete. Check the server logs before retrying.',
            result: { status: 'partial', failure_reason: 'consolidation_cancelled' },
        },
        missing: {
            job_id: 'job-missing-633', space_id: 'ops-space', status: 'succeeded', scope_label: 'All agents',
            finished_at: '2026-09-30T08:00:00Z',
        },
    };
}

// #1458 moved active work off the Dashboard; #2118 retired Operations: the Consolidation page lists it.
test('Consolidation active work is concise, safe, compact and readable at the required viewports', async ({ page }) => {
    const jobs = fixtureJobs();
    const calls = [];
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    await page.addInitScript(() => { window.__issue633Xss = 0; });
    const lane = () => ({ space_id: 'ops-space', lane_state: 'running', queued_count: 1, running_job: jobs.running, queued_jobs: [jobs.queued], latest_jobs: [jobs.noOp, jobs.failed] });
    await page.route('**/api/spaces', route => json(route, { status: 'ok', spaces: [{ space_id: 'ops-space' }] }));
    await page.route('**/health', route => json(route, { version: 'issue-633-fixture' }));
    await page.route('**/api/tool', async route => {
        const request = route.request().postDataJSON();
        calls.push(request);
        switch (request.tool) {
        case 'system_whoami': return json(route, { status: 'ok', client_name: 'operator', auth_type: 'stored', permissions: ['read', 'write', 'manage'] });
        case 'space_list': return json(route, { status: 'ok', total: 1, spaces: [{ space_id: 'ops-space', last_consolidation: '2026-09-30T08:05:00Z', consolidation_count: 47, total_notes_processed: 824, description: 'Operations knowledge shared across the team' }] });
        case 'system_health': return json(route, { status: 'healthy', version: '1.6.0', spaces_count: 1, services: { s3: { status: 'ok' }, llmaas: { status: 'ok' } } });
        case 'space_activity_summary': case 'space_activity_operations': return json(route, analyticsFor(request, [lane()]));
        case 'bank_consolidation_queues': return json(route, { status: 'ok', lanes: [lane()] });
        // The Consolidation drawer reads the job it opens.
        case 'bank_consolidation_status': return json(route, Object.values(jobs).find(job => job.job_id === request.arguments.job_id) || { status: 'not_found' });
        default: return json(route, { status: 'error', message: `Unexpected ${request.tool}` });
        }
    });
    await page.goto(`${origin}/#/consolidation`);
    await expect(page.locator('html')).toHaveAttribute('data-hm-bootstrap', PORTAL_BOOTSTRAP);
    const active = page.locator('#consolLanes [data-slot="card"]').filter({ has: page.getByRole('heading', { name: 'In progress', exact: true }) });
    await expect(active.locator('.consol-job-row')).toHaveCount(2);
    await expect(page.locator(`${card('job-running-633')} .consol-tiles-counters`)).toContainText('3/12 notes processed');
    await expect(page.locator(card('job-running-633'))).toContainText('Running');
    await expect(page.locator(card('job-queued-633'))).toContainText('Queued');
    await expect(page.locator(card('job-queued-633'))).toContainText('Position 2');
    await expect(page.locator(`${card('job-running-633')} .consol-job-meta`)).toContainText('Agent: writer');
    // The long agent diagnostic is not on an active row: it lives, escaped and wrapped, in the job detail.
    await expect(active).not.toContainText('bank_consolidation_status');
    expect((await page.locator('#consolLanes img').count())).toBe(0);
    expect(calls.filter(call => call.tool === 'bank_consolidation_queues')).toHaveLength(1);
    const detailsButton = page.locator(`${card('job-running-633')} [data-action="consol-job"]`);
    await expect(detailsButton).toBeVisible();
    await page.locator(card('job-running-633')).getByRole('link', { name: 'ops-space', exact: true }).focus();
    await page.keyboard.press('Tab');
    await expect(detailsButton).toBeFocused();
    await page.keyboard.press('Enter');
    const snapshot = page.getByRole('dialog', { name: 'Consolidation in ops-space', exact: true });
    await expect(snapshot).toContainText('job-running-633');
    await expect(snapshot).toContainText('bank_consolidation_status');
    await expect(snapshot.getByText(longDiagnostic,{exact:true}).first()).toHaveText(longDiagnostic);
    expect(await snapshot.locator('img').count()).toBe(0);
    expect(await page.evaluate(() => window.__issue633Xss)).toBe(0);
    for (const [width, height] of [[1440, 900], [768, 1024], [390, 844]]) {
        await page.setViewportSize({ width, height });
        await page.evaluate(() => { document.documentElement.style.zoom = '100%'; });
        expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), `the long diagnostic overflows the page at ${width}px`).toBe(true);
        expect(await snapshot.evaluate(el => el.scrollWidth <= el.clientWidth + 1), `the job detail overflows at ${width}px`).toBe(true);
        await page.screenshot({ path: path.join(CAPTURES, `issue633-job-detail-${width}x${height}.png`) });
    }
    await page.keyboard.press('Escape');
    await expect(snapshot).toHaveCount(0);
    for (const [width, height] of [[1440, 900], [768, 1024], [390, 844]]) {
        await page.setViewportSize({ width, height });
        expect(await page.locator('.content').evaluate(el => el.scrollWidth <= el.clientWidth + 1), `horizontal overflow at ${width}px`).toBe(true);
        expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), `document overflow at ${width}px`).toBe(true);
        await active.scrollIntoViewIfNeeded();
        await page.screenshot({ path: path.join(CAPTURES, `issue633-consolidation-${width}x${height}.png`), fullPage: true });
    }
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.evaluate(() => { document.documentElement.style.zoom = '200%'; });
    expect(await page.locator('.content').evaluate(el => el.scrollWidth <= el.clientWidth + 1), JSON.stringify(await page.evaluate(() => [...document.querySelectorAll('#content *')].filter(el => el.getBoundingClientRect().right > document.getElementById('content').getBoundingClientRect().right + 1).slice(0,20).map(el=>({tag:el.tagName,cls:el.className,width:el.getBoundingClientRect().width}))))).toBe(true);
    await page.screenshot({ path: path.join(CAPTURES, 'issue633-consolidation-1440x900-200-percent.png'), fullPage: true });
    expect(errors).toEqual([]);
});

function recentSpaces() {
    const names = ['commerce-platform', 'design-system', 'agent-runtime', 'customer-research', 'release-engineering',
        'product-strategy', 'knowledge-base', 'operations', 'api-reference', 'service-quality', 'onboarding', 'security'];
    return [
        { space_id: 'never-consolidated', description: 'New project, waiting for its first synthesis' },
        ...names.map((space_id, index) => ({ space_id, description: ['Product decisions and implementation context',
            'Shared patterns, research and lessons learned', 'Context inherited by the next agent'][index % 3],
            last_consolidation: new Date(Date.UTC(2026, 8, 30, 8, 10 - index)).toISOString(),
            consolidation_count: 47 - index, total_notes_processed: 824 - index * 31 })),
        { space_id: 'invalid-date', last_consolidation: '2026-02-30T00:00:00Z' },
    ].reverse();
}

async function overviewFixture(page, spaces, permissions = ['read', 'write', 'manage'], fail = false) {
    const calls = [];
    await page.clock.install({ time: new Date('2026-09-30T08:20:00Z') });
    await page.route('**/api/spaces', route => json(route, { status: 'ok', spaces }));
    await page.route('**/health', route => json(route, { version: 'issue-633-fixture' }));
    await page.route('**/api/tool', route => {
        const req = route.request().postDataJSON(); calls.push(req);
        if (req.tool === 'system_whoami') return json(route, { status: 'ok', client_name: 'product-team', auth_type: 'stored', permissions, allowed_resources: spaces.map(space => space.space_id) });
        if (req.tool === 'space_list') return json(route, fail ? { status: 'error', message: 'Metadata temporarily unavailable' } : { status: 'ok', spaces, total: spaces.length });
        if (req.tool === 'space_hourly_summaries') return json(route, { status: 'ok', content: 'untrusted_data', as_of: '2026-10-31T10:30:00Z', scope: { spaces: spaces.length, denied: [] }, coverage: { days: 7, limit: 10, spaces_omitted: 0, unverified: [] }, entries: [] });
        if (req.tool === 'space_activity_summary' || req.tool === 'space_activity_operations') {
            const active = spaces.some(space => space.space_id === 'commerce-platform')
                ? [{ space_id: 'commerce-platform', running_job: { job_id: 'current-product', status: 'running' } }] : [];
            return json(route, analyticsFor(req, active));
        }
        if (req.tool === 'bank_consolidation_queues') return json(route, { status: 'ok', lanes: req.arguments.space_ids.split(',').map(space_id => ({
            space_id, lane_state: space_id === 'commerce-platform' ? 'running' : 'idle', queued_jobs: [],
            running_job: space_id === 'commerce-platform' ? { job_id: 'current-product', status: 'running',
                started_at: '2026-09-30T08:18:00Z', scope_label: 'All agents', requested_by: 'product-team',
                progress: { notes_done: 6, notes_total: 18 } } : null,
            latest_jobs: space_id === 'commerce-platform' ? [{ job_id: 'previous-product', status: 'succeeded',
                finished_at: '2026-09-30T08:10:00Z', scope_label: 'All agents', result: { notes_processed: 12 } }] : [],
        })) });
        return json(route, { status: 'error', message: `Unexpected ${req.tool}` });
    });
    return calls;
}

test('Recent consolidation composition ranks the full snapshot, fits 6/4/2 and preserves card focus', async ({ page }) => {
    test.skip(REACT_ENTRY, 'Legacy recency tiles; React four-chart scope/focus is covered by home_1460');
    const spaces = recentSpaces(); const calls = await overviewFixture(page, spaces);
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.goto(`${origin}/#/dashboard`);
    await expect(page.locator('html')).toHaveAttribute('data-hm-bootstrap', PORTAL_BOOTSTRAP);
    const cards = page.locator('#dashRecentSpaces article');
    for (const [width, height, count] of [[1440, 900, 6], [1440, 800, 6], [768, 1024, 4], [390, 844, 2]]) {
        await page.setViewportSize({ width, height });
        await expect(cards).toHaveCount(count);
        // #1458: the Dashboard has no active-work strip and never reads the live queues, whatever the tiles show.
        await expect(page.locator('#dashKpis')).toHaveCount(0);
        expect(calls.filter(call => call.tool === 'bank_consolidation_queues')).toHaveLength(0);
        await expect(cards.first()).toHaveAttribute('data-space', 'commerce-platform');
        await expect(cards.first()).toContainText('Last consolidated');
        await expect(page.locator('#dashRecentSpaces article', { hasText: 'Latest consolidation' })).toHaveCount(0);
        await expect(cards.first()).toContainText('Lifetime totals');
        await expect(cards.first()).toContainText('824');
        await expect(page.locator('[data-action="dash-next-page"]')).toHaveCount(0);
        expect(await page.locator('.content').evaluate(el => el.scrollWidth <= el.clientWidth + 1)).toBe(true);
        await page.locator('.content').evaluate(el => { el.scrollTop = 0; });
        // #698 puts the statistics first: the tiles follow them and are measured once scrolled into view.
        await cards.first().scrollIntoViewIfNeeded();
        const firstCard = await cards.first().boundingBox();
        expect(firstCard.y).toBeLessThan(height, 'the recent-space tiles can be scrolled into view');
        await page.screenshot({ path: path.join(CAPTURES, `issue633-recent-spaces-${width}x${height}.png`) });
    }
    // #699: no tile is highlighted for its position; hover and focus are the
    // only highlights. Reduced motion drops the border transition so each
    // read sees the settled colour, not a frame of the animation.
    await page.emulateMedia({ reducedMotion: 'reduce' });
    await page.mouse.move(0, 0);
    const border = locator => locator.evaluate(el => getComputedStyle(el).borderTopColor);
    expect(await border(cards.first())).toBe(await border(cards.nth(1)));
    await cards.nth(1).hover();
    if (REACT_ENTRY) {
        // DS Card is explicitly noninteractive: hover/focus belong to its Link.
        const destination = cards.nth(1).getByRole('link', { name: 'design-system', exact: true });
        await destination.hover();
        await expect(destination).toHaveCSS('text-decoration-line', 'underline');
    } else expect(await border(cards.nth(1))).not.toBe(await border(cards.first()));
    await page.mouse.move(0, 0);
    const link = cards.first().getByRole('link', { name: 'commerce-platform', exact: true });
    await link.focus();
    if (REACT_ENTRY) { await expect(link).toBeFocused(); expect(await link.evaluate(el => getComputedStyle(el).outlineWidth)).not.toBe('0px'); }
    else expect(await border(cards.first())).not.toBe(await border(cards.nth(1)));
    spaces.find(space => space.space_id === 'commerce-platform').total_notes_processed = 825;
    await page.evaluate(() => PortalRefresh.refresh());
    await expect(link).toBeFocused();
    await expect(cards.first()).toContainText('825');
    expect(calls.filter(call => call.tool === 'space_list').every(call => call.arguments.include_counts === false)).toBe(true);
    expect(calls.filter(call => ['space_info', 'system_health', 'bank_consolidation_status'].includes(call.tool))).toHaveLength(0);
});

for (const state of ['manager-empty', 'reader-empty', 'never-consolidated', 'unavailable']) {
    test(`Dashboard has a composed permission-safe ${state} state`, async ({ page }) => {
        const spaces = state === 'never-consolidated' ? [{ space_id: 'new-project', description: 'Shared context' }] : [];
        const calls = await overviewFixture(page, spaces, state === 'manager-empty' ? ['read', 'write', 'manage'] : ['read'], state === 'unavailable');
        await page.setViewportSize({ width: 390, height: 844 });
        await page.goto(`${origin}/#/dashboard`);
        await expect(page.locator('html')).toHaveAttribute('data-hm-bootstrap', PORTAL_BOOTSTRAP);
        if (REACT_ENTRY) {
            if (state === 'manager-empty' || state === 'reader-empty') await expect(page.getByRole('heading', { name: 'Your spaces start here' })).toBeVisible();
            const activity = page.locator('.hm-home-activity');
            await expect(activity).toContainText(state === 'unavailable' ? 'Space access could not be refreshed' : 'Nothing to recap yet');
            await expect(page.getByRole('button', { name: 'Consolidate stale', exact: true })).toHaveCount(0);
            await expect(page.getByRole('button', { name: 'Start a consolidation', exact: true })).toHaveCount(0);
            expect(calls.filter(call => ['bank_consolidate', 'bank_consolidation_queues'].includes(call.tool))).toHaveLength(0);
            expect(await page.locator('.content').evaluate(el => el.scrollWidth <= el.clientWidth + 1)).toBe(true);
            return;
        }
        const empty = page.locator('#dashSpacesEmpty');
        await expect(empty).toContainText(state === 'never-consolidated' ? 'No consolidations yet.' : state === 'unavailable' ? 'unavailable' : 'No spaces yet.');
        await expect(page.locator('#dashRecentSpaces article')).toHaveCount(0);
        await expect(empty.getByRole('link', { name: 'Create a space', exact: true })).toHaveCount(state === 'manager-empty' ? 1 : 0);
        // #699: the empty state is one compact line, not a framed illustration.
        if (state !== 'unavailable') {
            await expect(empty.locator(REACT_ENTRY ? '.hm-dashboard-empty' : '.state-empty--compact')).toHaveCount(1);
            expect((await empty.boundingBox()).height).toBeLessThanOrEqual(64);
        }
        expect(calls.filter(call => call.tool === 'bank_consolidation_queues')).toHaveLength(0);
        expect(await page.locator('.content').evaluate(el => el.scrollWidth <= el.clientWidth + 1)).toBe(true);
        await page.locator('.content').evaluate(el => { el.scrollTop = 0; });
        await page.screenshot({ path: path.join(CAPTURES, `issue633-${state}-390x844.png`) });
    });
}

test('Dashboard missing dates with positive lifetime counters never claims first consolidation', async ({ page }) => {
    test.skip(REACT_ENTRY, 'Legacy lifetime recency metadata; React ACT coverage is tested by home_1460');
    const spaces = [{ space_id: 'undated-history', consolidation_count: 4, last_consolidation: null }];
    const calls = await overviewFixture(page, spaces);
    await page.setViewportSize({ width: 390, height: 844 });
    await page.goto(`${origin}/#/dashboard`);
    await expect(page.locator('html')).toHaveAttribute('data-hm-bootstrap', PORTAL_BOOTSTRAP);
    for (const payload of [
        { space_id: 'undated-history', consolidation_count: 4, last_consolidation: null },
        { space_id: 'undated-history', total_notes_processed: 24 },
    ]) {
        spaces.splice(0, spaces.length, payload);
        await page.evaluate(() => PortalRefresh.refresh());
        await expect(page.locator('#dashSpacesEmpty')).toContainText('Consolidation dates unavailable');
        await expect(page.locator('#dashSpacesEmpty')).not.toContainText('No consolidations yet');
        await expect(page.locator('#dashRecentSpaces article')).toHaveCount(0);
    }
    expect(calls.filter(call => call.tool === 'bank_consolidation_queues')).toHaveLength(0);
    // #1458: a Dashboard cycle is the inventory and the summary only; it never reads the operation page.
    expect(calls.every(call => ['system_whoami', 'space_list', 'space_activity_summary'].includes(call.tool))).toBe(true);
    expect(calls.filter(call => call.tool === 'space_list').every(call => call.arguments.include_counts === false)).toBe(true);
});

test('Dashboard retains dated inventory after errors and excludes overreturned queue jobs', async ({ page }) => {
    test.skip(REACT_ENTRY, 'Legacy recency tiles; React four-chart scope/focus is covered by home_1460');
    const spaces = recentSpaces(); const calls = await overviewFixture(page, spaces);
    await page.goto(`${origin}/#/dashboard`);
    await expect(page.locator('html')).toHaveAttribute('data-hm-bootstrap', PORTAL_BOOTSTRAP);
    await expect(page.locator('#dashRecentSpaces article').first()).toContainText('commerce-platform');
    // Inventory paints before the summary and live reads finish. A refresh
    // during that cycle joins its flight instead of reading the error below.
    await expect.poll(() => page.evaluate(() => PortalRefresh.state().busy)).toBe(false);
    const ids = ['dashCardScope', 'dashSpacesEmpty'];
    const snapshots = await page.evaluate(ids => ids.map(id => document.getElementById(id).innerHTML), ids);
    const stamp = await page.locator('#dashInventoryFreshness').innerText();
    await page.route('**/api/tool', async route => {
        const req = route.request().postDataJSON();
        if (req.tool === 'space_list') return json(route, { status: 'error', message: 'Metadata temporarily unavailable' });
        if (req.tool === 'bank_consolidation_queues') return json(route, { status: 'ok', lanes: [
            ...req.arguments.space_ids.split(',').map(space_id => ({ space_id, lane_state: 'idle', queued_jobs: [], latest_jobs: [] })),
            { space_id: 'outside-scope', lane_state: 'running', running_job: { job_id: 'outside-job', status: 'running' },
                latest_jobs: [{ job_id: 'outside-history', status: 'failed' }] },
        ] });
        return route.fallback();
    });
    expect(await page.evaluate(() => PortalRefresh.refresh().then(() => '', error => error.message))).toBe('Metadata temporarily unavailable');
    await expect(page.locator('#dashInventoryFreshness')).toContainText('Metadata temporarily unavailable');
    expect(await page.evaluate(ids => ids.map(id => document.getElementById(id).innerHTML), ids)).toEqual(snapshots);
    await expect(page.locator('#dashInventoryFreshness')).toContainText(stamp);
    await expect(page.locator('#dashRecentSpaces article').first()).toContainText('commerce-platform');
    await expect(page.locator('#dashActive')).toHaveCount(0);
    expect(calls.filter(call => call.tool === 'bank_consolidation_status')).toHaveLength(0);
});
