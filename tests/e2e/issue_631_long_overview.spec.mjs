/** Issue #631 visual and behavior proof against the real local admin bundle. */
import { test, expect } from '@playwright/test';
import http from 'node:http';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { PORTAL_BOOTSTRAP, PORTAL_ENTRY, REACT_ENTRY, smallTouchTargets } from './fixtures/portal-entry.mjs';

test.use({ viewport: { width: 1440, height: 900 } });

const ROOT = path.resolve(process.env.PORTAL_QA_631_STATIC_ROOT || path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../../src/live_mem/static'));
const CAPTURES = process.env.PORTAL_QA_631_CAPTURE_DIR || '/tmp/portal-qa-631-captures';
const TYPES = {
    'Data Store': 12,
    ['Long entity type '.repeat(9)]: 3,
    '<img src=x onerror="window.__qaXss=1">': 1,
};
let server, origin;

test.beforeAll(async () => {
    server = http.createServer((req, res) => {
        const pathname = new URL(req.url, 'http://127.0.0.1').pathname;
        const relative = pathname === '/' || pathname === '/' ? PORTAL_ENTRY : pathname.replace(/^\/(?:static\/)?/, '');
        const target = path.resolve(ROOT, relative);
        if (!target.startsWith(ROOT + path.sep) || !fs.existsSync(target) || !fs.statSync(target).isFile()) {
            res.writeHead(404); res.end('not found'); return;
        }
        const contentTypes = { '.html': 'text/html; charset=utf-8', '.js': 'text/javascript; charset=utf-8', '.css': 'text/css; charset=utf-8', '.svg': 'image/svg+xml', '.woff2': 'font/woff2' };
        res.writeHead(200, { 'content-type': contentTypes[path.extname(target)] || 'application/octet-stream' });
        fs.createReadStream(target).pipe(res);
    });
    await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
    origin = `http://127.0.0.1:${server.address().port}`;
    fs.mkdirSync(CAPTURES, { recursive: true });
});

test.afterAll(async () => {
    if (server) await new Promise(resolve => server.close(resolve));
});

const spaceInfo = {
    status: 'ok', space_id: 'demo', description: 'Issue 631 visual proof', owner: 'qa',
    hive_status_label: 'local_only', live: { notes_count: 0, total_size: 0 },
    bank: { files_count: 2, total_size: 128 }, consolidation_queue: { lane_state: 'idle', latest_jobs: [] },
};

function healthyStatus() {
    return {
        status: 'ok', connected: true, reachable: true, binding: 'embedded',
        config: { ontology: 'general' },
        graph_stats: { document_count: 4, entity_count: 16, relation_count: 9, entity_types: TYPES },
        mid_automation: { compaction_enabled: true, archive_enabled: false },
        mid_archive_projection: { pending: 2, oldest_at: '2026-09-29T07:45:00Z' },
        watermark: { bank_version: 8, commit_id: 'commit-8', term: 3, provenance: 'bank_push', recorded_at: '2026-09-29T08:00:00Z', flagged: false },
        push_count: 3, files_pushed: 6,
    };
}

async function openOverview(page, state, permissions = ['read', 'write', 'manage', 'admin'], panel = 'overview', tab = 'long') {
    state.calls.length = 0;
    // #1202 evidence runs re-capture every state in the other shell theme.
    if (process.env.PORTAL_QA_1202_THEME) await page.addInitScript(value => { try { localStorage.setItem('hivemind.portal.theme', value); } catch (_) { /* per-viewer */ } }, process.env.PORTAL_QA_1202_THEME);
    await page.route('**/api/**', async route => {
        const url = new URL(route.request().url());
        if (url.pathname === '/api/spaces') return route.fulfill({ json: { status: 'ok', spaces: [{ space_id: 'demo' }] } });
        if (url.pathname !== '/api/tool') return route.fulfill({ status: 404, body: '' });
        const req = route.request().postDataJSON();
        state.calls.push(req);
        if (req.tool === 'system_whoami') return route.fulfill({ json: { status: 'ok', client_name: 'issue-631', permissions } });
        if (req.tool === 'space_info') return route.fulfill({ json: { ...spaceInfo, space_id: req.arguments.space_id || 'demo' } });
        if (req.tool === 'graph_status') return route.fulfill({ json: state.graphStatus ? await state.graphStatus(req.arguments) : state.status });
        if (req.tool === 'long_ingest_list') return route.fulfill({ json: state.docJobs || { status: 'ok', jobs: [], total: 0, count: 0, guarantee: 'in_memory_best_effort' } });
        if (req.tool === 'long_pending_list') {
            if (req.arguments.space_id === 'other' && state.otherPending) return route.fulfill({ json: state.otherPending });
            if (state.pendingHold) await state.pendingHold;
            state.pendingSettled = (state.pendingSettled || 0) + 1;
            return route.fulfill({ json: state.pendingPages?.[req.arguments.offset] || state.pending });
        }
        if (req.tool === 'mid_archive_retry') {
            if (state.retryHold) await state.retryHold;
            state.retrySettled = (state.retrySettled || 0) + 1;
            if (state.retryFault) return route.abort('failed');
            return route.fulfill({ json: state.retryResult });
        }
        if (req.tool === 'space_activity_operations') return route.fulfill({ json: { status: 'ok', rows: [], next_cursor: 'more' } });
        if (req.tool === 'ontology_get') return route.fulfill({ json: state.status.status === 'ok' ? { status: 'ok', scope: 'document', name: 'general', kind: 'named', content: 'name: general\n' } : state.status });
        return route.fulfill({ json: { status: 'error', message: `Unexpected call: ${req.tool}` } });
    });
    await page.route('**/health', route => route.fulfill({ json: { version: 'local' } }));
    await page.goto(`${origin}/#/spaces/demo/${tab === 'documents' ? (panel === 'documents' ? 'documents' : `documents/${panel}`) : `long/${panel}`}`);
    await expect(page.locator('html')).toHaveAttribute('data-hm-bootstrap', PORTAL_BOOTSTRAP);
    // #1871: the status page is gone (the Memory Vault and Documents carry their own status); these journeys enter the
    // pages that remain by their direct route.
    if (REACT_ENTRY && panel === 'pending') {
        await expect(page.locator('.hm-activity')).toBeVisible();
        await expect(page.locator('.hm-activity')).not.toContainText('Reading activity');
        return;
    }
    await expect(page.locator(panel === 'ontology' ? '#sdOntologyDefinition' : panel === 'pending' ? '#sdPendingFiles' : '#sdLongSnapshot')).not.toContainText('Loading long');
    if (panel !== 'pending') await expect.poll(() => state.calls.filter(call => call.tool === 'graph_status').length).toBe(1);
}

function pendingFixture() {
    const preimage = 'demo/2026-10-27T06-41-43-' + 'a'.repeat(32);
    return { status: 'ok', partial: false, read_at: '2026-10-27T07:00:00Z', offset: 0, limit: 25,
        capture_count: 1, file_count: 2, count: 2, has_more: false, inventory_limit: 100, job_window: 100,
        automation: { compaction_enabled: true, archive_enabled: true },
        captures: [{ preimage_id: preimage, archive: true, pending_file_count: 2, created_at: '2026-10-27T06:41:43Z', blocked: 1,
            failures: 13, error: 'projection_unavailable', next_attempt_at: null,
            diagnostic: { phase: 'extraction', category: 'invalid_response', reason: 'reasoning_only', correlation_id: 'pending-corr', preimage_id: preimage },
            files: ['activeContext.md', 'progress.md'].map((bank_path, i) => ({ bank_path, sha256: String(i + 1).repeat(64),
                origin: 'mid_archive', size_bytes: 120, state: 'paused', job_history: 'not_in_window', progress_percent: null })) }],
    };
}

// The #1872 public alias retains the URL, but owns the observations in Activity.
// The old table's filename/state columns are now inspected in the capture dialog.
const activity = page => page.locator('.hm-activity');
const captureDialog = page => page.getByRole('dialog', { name: 'Retained capture', exact: true });
const retryButton = page => activity(page).getByRole('button', { name: 'Retry capture…', exact: true });
const retryDialog = page => page.getByRole('dialog', { name: 'Retry retained capture', exact: true });
async function refreshActivity(page) { await page.locator('#portalRefresh').click(); await expect(activity(page)).not.toContainText('Reading activity'); }
async function shot(page, name) { await page.screenshot({ path: path.join(CAPTURES, name + '.png'), animations: 'disabled' }); }
for (const [width, height] of [[1440, 900], [768, 1024], [390, 844]]) {
    test(`#1373 capture retry confirmation and outcomes at ${width}x${height}`, async ({ page }) => {
        await page.setViewportSize({ width, height });
        const state = { status: healthyStatus(), calls: [], pending: pendingFixture(),
            docJobs: { status: 'ok', jobs: [], count: 0, total: 0, offset: 0, limit: 50 },
            retryResult: { status: 'ok', outcome: 'accepted', resumed: true } };
        await openOverview(page, state, ['manage'], 'pending');
        const retry = retryButton(page), dialog = retryDialog(page);
        await retry.focus(); await page.keyboard.press('Enter');
        await expect(dialog).toContainText('activeContext.md'); await expect(dialog).toContainText('progress.md');
        await expect(dialog).toContainText('2 pending files');
        await expect(dialog).toContainText('acknowledgement does not mean indexing succeeded');
        const box = await dialog.boundingBox();
        expect(box.x).toBeGreaterThanOrEqual(0); expect(box.y).toBeGreaterThanOrEqual(0);
        expect(box.x + box.width).toBeLessThanOrEqual(width); expect(box.y + box.height).toBeLessThanOrEqual(height);
        expect(await smallTouchTargets(page, '[data-slot="dialog-popup"] button', { horizontal: true })).toEqual([]);
        await shot(page, `1373-dialog-${width}x${height}`);
        await page.keyboard.press('Escape'); await expect(dialog).toHaveCount(0); await expect(retry).toBeFocused();
        expect(state.calls.filter(c => c.tool === 'mid_archive_retry')).toHaveLength(0);
        await retry.click(); let release; state.retryHold = new Promise(resolve => { release = resolve; });
        const confirm = dialog.getByRole('button', { name: 'Confirm request', exact: true });
        await confirm.dblclick(); await expect(dialog.getByRole('button', { name: 'Requesting…', exact: true })).toBeDisabled();
        await expect.poll(() => state.calls.filter(c => c.tool === 'mid_archive_retry').length).toBe(1);
        release(); await expect(dialog).toHaveCount(0);
        await expect(activity(page)).toContainText('Request acknowledged');
        await expect(activity(page)).not.toContainText('Ingestion succeeded');
        expect(state.calls.filter(c => c.tool === 'mid_archive_retry')[0].arguments).toEqual({ space_id: 'demo', preimage_id: state.pending.captures[0].preimage_id });
        state.retryHold = null;
        // New observed failure evidence permits a new explicit request; accepted
        // or uncertain attempts on unchanged evidence can never be replayed.
        for (const [reason, copy] of [
            ['archive_disabled', 'MID archive transfer is disabled.'],
            ['destination_unpinned', 'The worker has not pinned a LONG destination'],
            ['capture_not_pending', 'This capture is no longer pending.'],
        ]) {
            state.pending.captures[0].failures++;
            state.retryResult = { status: 'error', outcome: 'refused', resumed: false, failure_reason: reason, message: 'PRIVATE PROVIDER TEXT' };
            await refreshActivity(page); await retry.click(); await dialog.getByRole('button', { name: 'Confirm request', exact: true }).click();
            await expect(activity(page)).toContainText(copy); await expect(activity(page)).not.toContainText('PRIVATE PROVIDER TEXT');
        }
        state.retryFault = true;
        await retry.click(); await dialog.getByRole('button', { name: 'Confirm request', exact: true }).click();
        await expect(dialog).toHaveCount(0);
        await expect(activity(page).locator('.hm-activity-notice')).toContainText('unknown');
        expect(state.calls.filter(c => c.tool === 'mid_archive_retry')).toHaveLength(5);
        await refreshActivity(page); await retry.click(); await dialog.getByRole('button', { name: 'Confirm request', exact: true }).click();
        await expect(activity(page)).toContainText('blocked');
        expect(state.calls.filter(c => c.tool === 'mid_archive_retry')).toHaveLength(5);
        await shot(page, `1373-unknown-${width}x${height}`);
    });
}
test('#1373 retry confirmation covers files outside the current page and is space-bound', async ({ page }) => {
    const pending = pendingFixture(); pending.captures[0].pending_file_count = 26;
    pending.captures[0].files = Array.from({ length: 25 }, (_, i) => ({ ...pending.captures[0].files[0], bank_path: `file-${i}.md` }));
    Object.assign(pending, { count: 25, file_count: 26, has_more: true });
    const state = { status: healthyStatus(), calls: [], pending,
        otherPending: { ...pending, count: 0, capture_count: 0, file_count: 0, has_more: false, captures: [] },
        docJobs: { status: 'ok', jobs: [], count: 0, total: 0, offset: 0, limit: 50 }, retryResult: { status: 'ok', outcome: 'accepted', resumed: true } };
    await openOverview(page, state, ['manage'], 'pending');
    await retryButton(page).click(); const dialog = retryDialog(page);
    await expect(dialog).toContainText('26 pending files'); await expect(dialog).toContainText('1 outside this page');
    const box = await dialog.boundingBox(); expect(box.y).toBeGreaterThanOrEqual(0); expect(box.y + box.height).toBeLessThanOrEqual(900);
    await shot(page, '1373-off-page-dialog');
    await page.evaluate(() => { location.hash = '#/spaces/other/long/pending'; });
    await expect(dialog).toHaveCount(0); expect(state.calls.filter(c => c.tool === 'mid_archive_retry')).toHaveLength(0);
    await page.evaluate(() => { location.hash = '#/spaces/demo/long/pending'; });
    await retryButton(page).click(); let release; state.retryHold = new Promise(resolve => { release = resolve; });
    const completed = state.retrySettled || 0;
    await dialog.getByRole('button', { name: 'Confirm request', exact: true }).click();
    await expect.poll(() => state.calls.filter(c => c.tool === 'mid_archive_retry').length).toBe(1);
    await page.evaluate(() => { location.hash = '#/spaces/other/long/pending'; });
    await expect(dialog).toHaveCount(0); release(); await expect.poll(() => state.retrySettled).toBe(completed + 1);
    await expect(activity(page)).toContainText('No retained MID files'); await expect(activity(page)).not.toContainText('Request acknowledged');
});
test('#1371 file paging and late responses preserve the selected space', async ({ page }) => {
    const pending = pendingFixture();
    const files = Array.from({ length: 25 }, (_, i) => ({ bank_path: `file-${i}.md`, sha256: i.toString(16).padStart(64, '0'), state: 'pending', job_history: 'not_recorded' }));
    Object.assign(pending, { count: 25, has_more: true, file_count: 26, capture_count: 2 });
    pending.captures = [{ ...pending.captures[0], pending_file_count: 25, error: null, diagnostic: null, files }];
    const second = { ...pending, offset: 25, count: 1, has_more: false,
        captures: [{ ...pending.captures[0], pending_file_count: 1, preimage_id: 'demo/2026-10-27T07-00-00-' + 'b'.repeat(32), files: [{ ...files[0], bank_path: 'last.md' }] }] };
    const state = { status: healthyStatus(), calls: [], pending, pendingPages: { 25: second },
        docJobs: { status: 'ok', jobs: [], count: 0, total: 0, offset: 0, limit: 50 } };
    await openOverview(page, state, ['read'], 'pending');
    const inspect = () => activity(page).getByRole('button', { name: /^Details / }).click();
    await inspect(); await expect(captureDialog(page).getByRole('listitem')).toHaveCount(25); await page.keyboard.press('Escape');
    const pager = page.getByRole('navigation', { name: 'Retained capture pages', exact: true });
    const nextFiles = pager.getByRole('button', { name: 'Next files', exact: true });
    const previousFiles = pager.getByRole('button', { name: 'Previous files', exact: true });
    await nextFiles.focus(); await page.keyboard.press('Enter');
    await expect(activity(page).getByText('Reading activity…', { exact: true })).toHaveCount(0);
    await expect(nextFiles).toBeFocused(); await inspect();
    await expect(captureDialog(page)).toContainText('last.md'); await page.keyboard.press('Escape');
    await expect(pager.getByRole('button', { name: 'Next files', exact: true })).toBeDisabled();
    await previousFiles.focus(); await page.keyboard.press('Enter');
    await expect(activity(page).getByText('Reading activity…', { exact: true })).toHaveCount(0);
    await expect(previousFiles).toBeFocused(); await inspect();
    await expect(captureDialog(page).getByRole('listitem')).toHaveCount(25); await page.keyboard.press('Escape');
    expect(state.calls.filter(c => c.tool === 'long_pending_list').map(c => c.arguments.offset)).toEqual([0, 25, 0]);
    let release; state.pendingHold = new Promise(resolve => { release = resolve; });
    const completed = state.pendingSettled || 0;
    await page.locator('#portalRefresh').click(); await expect(activity(page)).toContainText('Reading activity');
    const pendingReads = state.calls.filter(c => c.tool === 'long_pending_list').length;
    await nextFiles.focus(); await page.keyboard.press('Enter');
    expect(state.calls.filter(c => c.tool === 'long_pending_list')).toHaveLength(pendingReads);
    state.otherPending = { ...pending, count: 0, capture_count: 0, file_count: 0, has_more: false, captures: [] };
    await page.evaluate(() => { location.hash = '#/spaces/other/long/pending'; });
    await expect(activity(page)).toContainText('No retained MID files'); release(); await expect.poll(() => state.pendingSettled).toBe(completed + 1);
    await expect(activity(page)).not.toContainText('file-0.md'); await expect(page).toHaveURL(/\/spaces\/other\/long\/pending$/);
    expect(state.calls.filter(c => c.tool === 'long_pending_list' && c.arguments.space_id === 'other')).toHaveLength(1);
});
for (const [width, height] of [[1440, 900], [768, 1024], [390, 844]]) for (const theme of ['light', 'dark']) {
    test(`#1371 pending files distinguish durable versions from attempts at ${width}x${height} ${theme}`, async ({ page }) => {
        await page.setViewportSize({ width, height });
        await page.addInitScript(value => localStorage.setItem('hivemind.portal.theme', value), theme);
        const state = { status: healthyStatus(), calls: [], pending: pendingFixture(), docJobs: { status: 'ok', count: 4, total: 4, limit: 50, offset: 0, jobs: [
            { job_id: 'doc_unknown', source_path: 'docs/unknown.pdf', sha256: 'e'.repeat(64), status: 'future_private_status', created_at: '2026-10-27T06:35:00Z' },
            { job_id: 'doc_latest', source_path: 'docs/roadmap.pdf', filename: 'roadmap.pdf', sha256: 'c'.repeat(64), status: 'failed', created_at: '2026-10-27T06:30:00Z', error: 'PRIVATE PROVIDER TEXT' },
            { job_id: 'doc_older', source_path: 'docs/roadmap.pdf', filename: 'roadmap.pdf', sha256: 'c'.repeat(64), status: 'failed', created_at: '2026-10-27T06:20:00Z' },
            { job_id: 'doc_done', source_path: 'docs/done.pdf', filename: 'done.pdf', sha256: 'd'.repeat(64), status: 'succeeded', created_at: '2026-10-27T06:10:00Z' },
        ] } };
        await openOverview(page, state, ['read'], 'pending'); await expect(page).toHaveURL(/\/long\/pending$/);
        const region = activity(page);
        // #3156/#3436 read budget of this page, pinned exactly per read: the initial load adds system_whoami; every
        // explicit refresh is one space_info, three graph_status, one retained-files page, two document pages and
        // exactly one requester ledger page (first page only). Any duplicate or extra read changes the multiset.
        const key = (tool, args) => JSON.stringify([tool, Object.fromEntries(Object.entries(args || {}).sort())]);
        const READ = [['space_info', {}], ['graph_status', { include_graph: false }], ['graph_status', { include_graph: true, archive: true }],
            ['graph_status', { include_graph: true }], ['long_pending_list', { limit: 25, offset: 0 }],
            ['space_activity_operations', { window: '30d', families: 'long_document', limit: 100, space_ids: 'demo' }],
            ['long_ingest_list', { limit: 50, offset: 0 }], ['long_ingest_list', { status: 'failed', limit: 25, offset: 0 }],
        ].map(([tool, args]) => key(tool, tool === 'space_activity_operations' ? args : { ...args, space_id: 'demo' })).sort();
        const readsSince = from => () => state.calls.slice(from).map(c => key(c.tool, c.arguments)).sort();
        await expect.poll(readsSince(0)).toEqual([key('system_whoami', {}), ...READ].sort());
        let reads = 1;
        const refresh = async () => { const from = state.calls.length; reads += 1; await refreshActivity(page); await expect.poll(readsSince(from)).toEqual(READ); };
        await expect(region.locator('[data-activity-key^="indexing:"]')).toHaveCount(2);
        await expect(region).toContainText('docs/unknown.pdf'); await expect(region).toContainText('Unknown');
        await expect(region).not.toContainText('future_private_status'); await expect(retryButton(page)).toHaveCount(0);
        await expect(region).toContainText('1 captures · 2 retained files');
        await expect(region).toContainText('roadmap.pdf'); await expect(region).not.toContainText('docs/done.pdf');
        await expect(region).not.toContainText('PRIVATE PROVIDER TEXT');
        await region.getByRole('button', { name: 'Details 2 retained files awaiting indexing', exact: true }).click();
        const dialog = captureDialog(page);
        await expect(dialog.getByRole('listitem')).toHaveCount(2); await expect(dialog).toContainText('activeContext.md'); await expect(dialog).toContainText('progress.md');
        await expect(dialog).toContainText('Job history outside the available window; outcome unknown');
        await expect(dialog).toContainText('The model returned no usable answer'); await expect(dialog).not.toContainText('0%');
        expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
        await shot(page, `1371-${width}x${height}-${theme}`); await page.keyboard.press('Escape');
        state.status.mid_automation.archive_enabled = true;
        state.pending.captures[0].error = 'invalid_output';
        state.pending.captures[0].diagnostic = { phase: 'extraction', reason: 'unresolved_relation_endpoints',
            preimage_id: state.pending.captures[0].preimage_id };
        await refresh(); await region.getByRole('button', { name: 'Details 2 retained files awaiting indexing', exact: true }).click();
        const explanation = 'Hivemind couldn’t finish indexing these files because some of the items it tried to link were missing. Your saved files are unchanged.';
        const captureDetails = dialog.getByRole('region', { name: 'Retained capture files' });
        const banner = captureDetails.locator('[data-slot="banner"]');
        const message = banner.getByText(explanation, { exact: true });
        await expect(message).toBeVisible();
        expect(await message.evaluate(root => root.scrollWidth <= root.clientWidth + 1)).toBe(true);
        await expect(dialog).not.toContainText('Relation endpoints');
        await expect(banner).toContainText('Automatic processing is paused. Ask a space manager to check the details and request another try.');
        const diagnostic = captureDetails.getByRole('button', { name: 'Indexing diagnostic' });
        await expect(diagnostic).toHaveAttribute('aria-expanded', 'false');
        await diagnostic.click();
        await expect(captureDetails.getByLabel('Indexing diagnostic').getByText(explanation, { exact: true })).toBeVisible();
        await diagnostic.click();
        expect(await dialog.evaluate(root => root.scrollWidth <= root.clientWidth + 1)).toBe(true);
        expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
        await shot(page, `2029-refusal-${width}x${height}-${theme}`); await page.keyboard.press('Escape');
        state.pending.captures[0].files[0].bank_path = '<img src=x onerror="window.__pendingXss=1">';
        await refresh(); await region.getByRole('button', { name: 'Details 2 retained files awaiting indexing', exact: true }).click();
        await expect(dialog.getByText('<img src=x onerror="window.__pendingXss=1">', { exact: true })).toBeVisible(); await expect(dialog.locator('img')).toHaveCount(0); await page.keyboard.press('Escape');
        state.pending = { status: 'error', message: 'PRIVATE STORAGE TEXT' }; state.docJobs = { status: 'error', message: 'PRIVATE PROVIDER TEXT' };
        await refresh(); await expect(region).toContainText('Activity is stale');
        await expect(region.locator('[data-activity-key^="capture:"]')).toHaveCount(1);
        await expect(region).not.toContainText('PRIVATE STORAGE TEXT'); await expect(region).not.toContainText('PRIVATE PROVIDER TEXT');
        await expect(retryButton(page)).toHaveCount(0); await shot(page, `1371-stale-${width}x${height}-${theme}`);
        state.pending = { ...pendingFixture(), partial: true, capture_count: null, file_count: null, count: 0, captures: [] };
        state.docJobs = { status: 'ok', jobs: [], count: 0, total: 0, offset: 0, limit: 50 };
        await refresh(); await expect(region).toContainText('Current totals unknown'); await expect(region).not.toContainText('No retained MID files');
        await shot(page, `1371-partial-${width}x${height}-${theme}`);
        expect(reads).toBe(5);
        await expect.poll(readsSince(0)).toEqual([key('system_whoami', {}), ...Array(reads).fill(READ).flat()].sort());
    });
}
