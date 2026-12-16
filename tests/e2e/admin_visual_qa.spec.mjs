/**
 * Post-RC1 visual-QA proof against the real admin bundle and real shell.
 * Every network response is controlled, while HTML/CSS/JS/vendor assets are
 * served unmodified from src/live_mem/static.
 */

import { test, expect } from '@playwright/test';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { analyticsFor } from './fixtures/dashboard-698.mjs';
import { spaceListResponse } from './fixtures/portal-634.mjs';
import { PORTAL_ENTRY, REACT_ENTRY, TOKEN_SIGN_IN_TEXT, autoRefreshControl, refreshIntervalControl, selectRefreshInterval, signInFocus, smallTouchTargets } from './fixtures/portal-entry.mjs';
import { spaceContrast } from './fixtures/space-frame-781.mjs';
import { ACCESS_DIALOG, accessDialog, accessRefresh, configError, dialogCard, dialogCloseButton, dialogFooter, dismissToast, expectPermissionProfile, grantBox, grantBoxes, rowAction, snippetText, toastRegion } from './fixtures/access-ui.mjs';
import { FILTERS_TOGGLE, KV, MEMORY_BAR, META_ROW, METRICS, METRIC_VALUE, MID_ACTIONS, MID_TIER_LABEL, NOTE_CONTENT, PAGE_TITLE, SPACES_STATUS, SPACE_DETAILS, TIMESTAMP, expectSpaceDetailsClosed, openSpaceDetails, selectShortCategory, tierToggle, toggleSpaceDetails, MARKDOWN, inputHitBox, launcher, notifications } from './fixtures/space-hooks.mjs';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const STATIC = path.resolve(HERE, '../../src/live_mem/static');
const ORIGIN = 'http://admin-visual-qa.e2e';
// Hosted modals keep #adminModal; React content closes it with a DS icon button.
const MODAL_CLOSE = REACT_ENTRY ? '#adminModal :is(.modal-close, button[aria-label="Close"][data-action="close-modal"])' : '#adminModal .modal-close';
// The shared host modal (#adminModal) and the control that opened it. Space V2
// (#1584) edits React rules inline, so React opens the host modal from the
// hosted Maintenance compaction confirmation, which still uses it.
async function openHostedModal(page) {
    if (!REACT_ENTRY) {
        await page.goto(`${ORIGIN}/#/spaces/demo/rules`);
        const opener = page.getByRole('button', { name: 'Edit rules' });
        await opener.click();
        return opener;
    }
    // #1874 retired the legacy Maintenance page and #1876 moved Create space to a DS
    // dialog: no React-entry journey opens the shared host modal any more. It still
    // ships (legacy entry), so it is opened through its own global from a real,
    // focused control, exactly as a legacy action handler does.
    await page.goto(`${ORIGIN}/#/spaces`);
    const opener = page.locator('#portalRefresh');
    // This oracle starts from an available opener. Cookie boot/Space loading
    // can still disable Refresh after navigation; focusing a disabled button
    // silently leaves focus elsewhere and cannot establish a return target.
    await expect(opener).toBeEnabled();
    await opener.focus();
    await expect(opener).toBeFocused();
    await page.evaluate(() => showModal('Visual QA modal', '<p>Shared host modal.</p><label>Note <input id="qaModalNote"></label>', 'Confirm', () => true));
    await expect(page.locator('#adminModal .modal-card')).toBeVisible();
    return opener;
}

function compactReport(dryRun, overrides = {}) {
    return {
        status: 'ok', space_id: 'demo', dry_run: dryRun,
        files_total: 2, files_over_limit: 1,
        total_size_before: 80000, total_size_after: dryRun ? 80000 : 40000,
        ...(dryRun ? {} : { preimage_id: 'demo/visual-qa-preimage' }),
        files: [{
            filename: 'activeContext.md', size: 70000, max_size: 35000,
            source_sha256: 'a'.repeat(64), over_limit: true, ratio: 2,
            ...(dryRun ? {} : { result_sha256: 'b'.repeat(64), compacted_size: 30000, reduction_pct: 57.14 }),
        }, {
            filename: 'progress.md', size: 10000, max_size: 35000,
            source_sha256: 'c'.repeat(64), over_limit: false, ratio: 0.29,
        }],
        ...overrides,
    };
}

const CONTENT_TYPE = {
    '.html': 'text/html; charset=utf-8',
    '.js': 'text/javascript; charset=utf-8',
    '.css': 'text/css; charset=utf-8',
    '.svg': 'image/svg+xml',
    '.woff2': 'font/woff2',
};

function json(route, obj, status = 200) {
    return route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(obj) });
}

function serveStatic(route, relPath) {
    const file = path.join(STATIC, relPath);
    if (!file.startsWith(STATIC) || !fs.existsSync(file) || !fs.statSync(file).isFile()) {
        return route.fulfill({ status: 404, body: 'not found' });
    }
    return route.fulfill({
        status: 200,
        contentType: CONTENT_TYPE[path.extname(file)] || 'application/octet-stream',
        body: fs.readFileSync(file),
    });
}

function spaceInfo() {
    return {
        status: 'ok', space_id: 'demo', description: 'Visual QA space', owner: 'qa',
        created_at: '2026-07-17T10:00:00Z', hive_status_label: 'local_only',
        live: { notes_count: 0, total_size: 0 },
        bank: { files_count: 2, total_size: 160 },
        consolidation_count: 0, synthesis_exists: false,
        consolidation_queue: { space_id: 'demo', lane_state: 'idle', latest_jobs: [], queued_job_ids: [] },
    };
}

function graphStatus(includeGraph) {
    const base = {
        status: 'ok', connected: true, reachable: true, binding: 'embedded',
        graph_stats: { document_count: 1, entity_count: 2, relation_count: 2 },
        watermark: null, push_count: 1, files_pushed: 1,
    };
    if (!includeGraph) return base;
    return {
        ...base,
        graph_view: {
            status: 'ok', node_count: 3, edge_count: 2,
            total_node_count: 3, total_edge_count: 2, truncated: false,
            nodes: [
                { id: 'n1', label: 'Hivemind', type: 'Product', description: 'Unified agent memory', mentions: 9, node_type: 'entity' },
                { id: 'n2', label: 'Project Mesh', type: 'Protocol', description: 'Full-mesh coordination', mentions: 5, node_type: 'entity' },
                { id: 'n3', label: 'Architecture.md', filename: 'Architecture.md', type: 'Document', description: '', mentions: 0, node_type: 'document' },
            ],
            edges: [
                { id: 'e1', from: 'n1', to: 'n2', type: 'USES', description: '', weight: 1 },
                { id: 'e2', from: 'n3', to: 'n1', type: 'MENTIONS', description: '', weight: 1 },
            ],
        },
    };
}

const heartbeatWindow = () => ({ freshness: 'fresh', checked_at: new Date().toISOString(), expires_at: new Date(Date.now() + 3600000).toISOString() });
// #804: the shell reads the shared, cached service heartbeat (system_health) when a session starts, on
// Refresh and every 30 s while the page is visible, whatever the view auto-refresh preference. A view's
// read budget counts that view's own reads, so it leaves this shell-owned cache read out.
const viewCalls = state => state.calls.filter(call => call.tool !== 'system_health');

async function routeConsole(page, { createToken = false, meshSource = null, compactResponse = null, graphResponse = null, permissions = ['read', 'write', 'manage', 'admin'], spaceData = null, accessTokens = null, rules = null, midContent = null } = {}) {
    const state = { calls: [], meshCalls: [], healthReads: 0 };
    await page.addInitScript(() => { window.__visualQaXss = 0; });
    await page.route('**/*', async route => {
        const url = new URL(route.request().url());
        const p = url.pathname;
        // #804: both health reads answer the shared heartbeat cache (fresh for an hour of page clock).
        if (p === '/health') { state.healthReads += 1; return json(route, { status: 'healthy', version: 'visual-qa', ...heartbeatWindow(), services: { s3: { status: 'ok' }, llmaas: { status: 'ok' } } }); }
        if (p === '/api/spaces') return json(route, { status: 'ok', spaces: [{ space_id: 'demo' }] });
        if (p === '/api/admin/mesh/availability') {
            state.meshCalls.push({ method: route.request().method(), path: p });
            if (!meshSource) return route.fulfill({ status: 404, body: '' });
            return json(route, { status: 'ok' });
        }
        if (p === '/api/admin/mesh/status') {
            state.meshCalls.push({ method: route.request().method(), path: p });
            if (!meshSource) return route.fulfill({ status: 404, body: '' });
            return json(route, {
                status: 'ok', instance_id: 'visual-qa', display_name: 'Visual QA',
                public_url: 'https://mesh.invalid', fingerprint: 'visual-qa-fingerprint',
                pairings: [], source_readiness: [meshSource], eligible_spaces: [],
            });
        }
        if (p === '/api/admin/mesh/source-readiness/demo') {
            state.meshCalls.push({ method: route.request().method(), path: p });
            if (!meshSource) return route.fulfill({ status: 404, body: '' });
            return json(route, { status: 'ok', source: meshSource });
        }
        if (p === '/api/tool') {
            const body = JSON.parse(route.request().postData() || '{}');
            state.calls.push(body);
            switch (body.tool) {
            case 'system_health': return json(route, {
                status: 'healthy', version: 'visual-qa', spaces_count: 1, uptime_seconds: 3600, ...heartbeatWindow(),
                services: { s3: { status: 'ok' }, llmaas: { status: 'ok' } },
            });
            // #698: the statistics of the Dashboard; this console has no active work.
            case 'space_activity_summary': case 'space_activity_operations': return json(route, analyticsFor(body, []));
            case 'bank_consolidation_queues': return json(route, {
                status: 'ok', total_spaces: 1, active_spaces: 0, running_spaces: 0, queued_jobs: 0, failed_recent: 0,
                parallelism_model: 'one_worker_per_space', service_config: { batch_size: 3 },
                lanes: [{ space_id: 'demo', lane_state: 'idle', queued_count: 0, latest_jobs: Array.from({ length: 12 }, (_, index) => ({
                    job_id: `job-${index}`, space_id: 'demo', status: 'succeeded',
                    finished_at: `2026-09-09T12:${String(index).padStart(2, '0')}:00Z`,
                })) }],
            });
            case 'system_whoami': return json(route, {
                status: 'ok', client_name: 'visual-qa-admin', auth_type: 'stored', token_hash: 'current-hash',
                permissions,
            });
            case 'space_info': return json(route, spaceData || spaceInfo());
            case 'live_read': return json(route, { status: 'ok', notes: [], total: 0 });
            case 'bank_list': return json(route, {
                status: 'ok', file_count: 2,
                files: [
                    { filename: 'activeContext.md', size: 80, last_modified: '2026-07-17T10:00:00Z' },
                    { filename: 'progress.md', size: 80, last_modified: '2026-07-17T11:00:00Z' },
                ],
            });
            case 'bank_read': return json(route, {
                status: 'ok', filename: body.arguments.filename, size: 80,
                content: midContent ?? (body.arguments.filename === 'activeContext.md'
                    ? '# Current focus\n\n**Ready for visual QA.**'
                    : '# Progress\n\nSecond file selected.'),
            });
            case 'bank_compact': {
                const dryRun = body.arguments.dry_run === true;
                if (compactResponse) return json(route, await compactResponse(body.arguments));
                return json(route, dryRun ? {
                    status: 'ok', space_id: 'demo', dry_run: true,
                    files_total: 2, files_over_limit: 1,
                    total_size_before: 160, total_size_after: 160,
                    files: [{
                        filename: 'activeContext.md', size: 80, max_size: 64,
                        source_sha256: 'a'.repeat(64), over_limit: true, ratio: 1.25,
                    }],
                } : {
                    status: 'ok', space_id: 'demo', dry_run: false,
                    files_total: 2, files_over_limit: 1,
                    total_size_before: 160, total_size_after: 96,
                    preimage_id: 'demo/visual-qa-preimage',
                    files: [{
                        filename: 'activeContext.md', size: 80, max_size: 64,
                        source_sha256: 'a'.repeat(64), result_sha256: 'b'.repeat(64),
                        over_limit: true, ratio: 1.25, compacted_size: 16, reduction_pct: 80,
                    }],
                });
            }
            case 'graph_status': return json(route, graphResponse || graphStatus(body.arguments.include_graph === true));
            case 'space_rules': return json(route, {
                status: 'ok',
                rules: rules ?? '## Consolidation rules\n\n- Keep the bank concise.\n\n<img src="x" onerror="window.__visualQaXss = 1">',
            });
            case 'backup_list': return json(route, { status: 'ok', backups: [] });
            case 'space_list': return json(route, { status: 'ok', total: 1, spaces: [{ space_id: 'demo', live_notes_count: 12, bank_files_count: 6, last_consolidation: '2026-09-30T08:00:00Z', consolidation_count: 5, total_notes_processed: 60 }] });
            case 'admin_list_tokens': return json(route, {
                status: 'ok', total: accessTokens === null ? 4 : accessTokens.length, tokens: accessTokens || [
                    { name: 'internal-long', hash: 'sha256:' + '1'.repeat(64), permissions: ['read', 'write'], space_ids: ['demo'], revoked: false },
                    { name: 'wide-agent', hash: 'sha256:' + '2'.repeat(64), permissions: ['write', 'read'], space_ids: ['demo', 'bravo', 'charlie', 'delta', 'echo', 'foxtrot'], email: 'wide-agent-with-a-deliberately-long-owner-address@example.invalid', revoked: false },
                    { name: 'admin-agent', hash: 'sha256:' + '3'.repeat(64), permissions: ['read', 'write', 'manage', 'admin'], space_ids: [], revoked: false },
                    { name: 'revoked-agent', hash: 'sha256:' + '4'.repeat(64), permissions: ['read'], space_ids: ['demo'], revoked: true },
                ],
            });
            case 'admin_create_token':
                if (!createToken) return json(route, { status: 'error', message: 'unexpected create' });
                return json(route, {
                    status: 'created', name: body.arguments.name, token: 'ONE-TIME-PLAINTEXT',
                    token_hash: 'sha256:' + 'a'.repeat(64), permissions: ['read', 'write'],
                    space_ids: ['demo', 'bravo'], snapshot_taken: true,
                    warning: 'Avertissement serveur à ne pas afficher',
                    info: 'Instantané de deux espaces',
                });
            case 'admin_delete_token': return json(route, { status: 'deleted', message: 'Token deleted' });
            default: return json(route, { status: 'error', message: 'unexpected tool ' + body.tool });
            }
        }
        if (p === '/' || p === '/') return serveStatic(route, PORTAL_ENTRY);
        if (p.startsWith('/static/')) return serveStatic(route, p.slice('/static/'.length));
        return route.fulfill({ status: 404, body: '' });
    });
    return state;
}

for (const width of [1934, 1440, 1024, 768, 390]) {
test(`space sections keep their panels inside the content frame at ${width}px`, async ({ page }, testInfo) => {
        test.skip(REACT_ENTRY, "Historical Space presentation; assertions retained on legacy, React behavior qualified by accepted SV child suites and admin_space_switch_1520");
    await page.setViewportSize({ width, height: 900 });
    const state = await routeConsole(page, {
        rules: '## Consolidation rules\n\nKeep file hierarchy visible.\n\n```text\nprojectbrief.md ' + 'long-code-line-'.repeat(32) + '\n```',
        accessTokens: Array.from({ length: 7 }, (_, index) => ({
            name: `qa-agent-${index}-${'x'.repeat(256)}`,
            permissions: index === 2 ? ['read', 'write'] : ['read', 'write', 'manage'],
            space_ids: ['demo'], revoked: index === 2,
        })),
    });
    await page.goto(`${ORIGIN}/#/spaces/demo/mid`);
    await expect(page).toHaveURL(/#\/spaces\/demo\/memory\/mid$/);
    await expect(page.locator(REACT_ENTRY ? '[data-space-base] h1' : '#sdBankPreview h1')).toHaveText(REACT_ENTRY ? 'demo' : 'Current focus');
    // #781: Memory reads its joint SHORT/MID composition once on entry.
    expect(state.calls.filter(call => !['system_whoami'].includes(call.tool)).map(call => call.tool).sort()).toEqual(['bank_list', 'bank_read', 'live_read', 'space_info']);
    // 44px pointer region: the link box, or a DS link's transparent region.
    await expect(page.getByRole('link', { name: 'Global audit', exact: true })).toBeVisible();
    expect(await smallTouchTargets(page, 'a[href="#/audit"]:not([data-nav])')).toEqual([]);
    for (const [section, selector, expectedTools] of [
        ['Rules', '#sdRulesPanel pre', ['space_info', 'space_rules']],
        ['Access', '#sdAccessPanel .table-scroll', ['space_info', 'admin_list_tokens']],
        // React Backups also reads the Space catalogue for its filter (BackupsView.jsx:33).
        ['Backups', REACT_ENTRY ? '#backupsPage' : '#opBackupsList', REACT_ENTRY ? ['space_info', 'backup_list', 'space_list'] : ['space_info', 'backup_list']],
        ['Maintenance', '#sdMaintenanceTools', ['space_info']],
    ]) {
        const beforeSection = state.calls.length;
        await page.getByRole('tab', { name: section, exact: true }).click();
        await expect(page.locator(selector)).toBeVisible();
        await expect.poll(() => state.calls.slice(beforeSection).map(call => call.tool)).toEqual(expectedTools);
        if (section === 'Rules') await expect(page.locator(selector)).toContainText('projectbrief.md');
        if (section === 'Access') await expect(page.locator('#sdAccessPanel tbody tr')).toHaveCount(7);
        if (section === 'Maintenance') {
            await expect(page.locator('#opMaintSpace')).toHaveValue('demo');
            await expect(page.locator('#opMaintSpace')).toBeDisabled();
            await expect(page.locator('#opMaintSpace option')).toHaveText(['— select a space —', 'demo']);
            // Maintenance itself never lists spaces (React Backups, opened before, does).
            expect(state.calls.slice(beforeSection).filter(call => call.tool === 'space_list')).toHaveLength(0);
        }
        await page.evaluate(() => document.fonts.ready);
        const layout = await page.evaluate(() => {
            const content = document.querySelector('.content');
            const frame = document.querySelector('#sdSpacePanel').getBoundingClientRect();
            return {
                viewport: innerWidth, document: document.documentElement.scrollWidth,
                content: content.clientWidth, contentScroll: content.scrollWidth,
                left: frame.left, right: frame.right,
                // React hosts Rules and Backups as DS cards, the others as legacy panels.
                panels: [...document.querySelectorAll('#sdAuxiliary :is(.panel, [data-slot="card"])')].map(panel => {
                    const rect = panel.getBoundingClientRect(); return { left: rect.left, right: rect.right };
                }),
            };
        });
        expect(layout.document).toBeLessThanOrEqual(layout.viewport);
        expect(layout.contentScroll).toBeLessThanOrEqual(layout.content);
        expect(layout.panels.length).toBeGreaterThan(0);
        for (const panel of layout.panels) {
            expect(panel.left).toBeGreaterThanOrEqual(layout.left - 1);
            expect(panel.right).toBeLessThanOrEqual(layout.right + 1);
        }
        if (section === 'Rules' || section === 'Access') {
            const scroll = await page.locator(selector).evaluate(el => { el.scrollLeft = el.scrollWidth; const end = el.scrollLeft; el.scrollLeft = 0; return end; });
            expect(scroll).toBeGreaterThan(0);
        }
        await page.screenshot({ path: testInfo.outputPath(`space-${section.toLowerCase()}-${width}.png`) });
    }
});
}

test('space detail is a clean Markdown reader with lazy graph exploration and simplified deletion', async ({ page }) => {
        test.skip(REACT_ENTRY, "Historical Space presentation; assertions retained on legacy, React behavior qualified by accepted SV child suites and admin_space_switch_1520");
    const state = await routeConsole(page);
    await page.goto(`${ORIGIN}/#/spaces/demo/mid`);

    await expect(page.getByRole('heading', { name: 'Memory Bank' })).toBeVisible();
    await expect(page.locator(REACT_ENTRY ? '[data-space-base] h1' : '#sdBankPreview h1')).toHaveText(REACT_ENTRY ? 'demo' : 'Current focus');
    await page.getByRole('button', { name: 'Check files for compaction' }).click();
    await expect(page.getByRole('heading', { name: 'Files eligible for compaction' })).toBeVisible();
    await expect(page.getByRole('button', { name: 'Compact files…' })).toBeVisible();
    await page.getByRole('button', { name: 'Compact files…' }).click();
    await expect(page.getByRole('heading', { name: 'Compact files' })).toBeVisible();
    await expect(page.locator('#adminModal')).toContainText('demo');
    expect(state.calls.some(call => call.tool === 'bank_compact' && call.arguments.dry_run === false)).toBe(false);
    await page.locator('#modalConfirmBtn').click();
    await expect(page.getByRole('heading', { name: 'Compaction applied', exact: true })).toBeVisible();
    await expect(page.locator('#sdCompactionResults')).toContainText('Preimage reference');
    expect(state.calls.some(call => call.tool === 'bank_compact' && call.arguments.dry_run === true)).toBe(true);
    expect(state.calls.some(call => call.tool === 'bank_compact' && call.arguments.dry_run === false)).toBe(true);
    expect(state.calls.filter(call => call.tool === 'bank_list').length).toBeGreaterThanOrEqual(2);
    expect(state.calls.filter(call => call.tool === 'bank_read')[0].arguments.filename).toBe('activeContext.md');
    await expect(page.locator('[data-action="sd-confirm-bank-delete"]')).toHaveCount(0);

    await page.getByRole('tablist', { name: 'Memory Bank files', exact: true }).getByRole('tab', { name: 'progress.md', exact: true }).click();
    await expect(page.locator('#sdBankPreview h1')).toHaveText('Progress');
    await page.getByRole('tab', { name: 'Rules', exact: true }).click();
    await expect(page.locator('#sdRulesPanel .markdown-body h2')).toHaveText('Consolidation rules');
    await expect(page.locator('#sdRulesPanel img')).toHaveCount(0);
    expect(await page.evaluate(() => window.__visualQaXss)).toBe(0);
    await page.getByRole('button', { name: 'Edit rules' }).click();
    await expect(page.locator('#sdRulesInput')).toBeVisible();
    await page.getByRole('button', { name: 'Cancel' }).click();

    await page.getByRole('tab', { name: 'Long memory', exact: true }).click();
    await expect(page.getByRole('tab', { name: 'Overview', exact: true })).toHaveAttribute('aria-selected', 'true');
    expect(state.calls.filter(call => call.tool === 'graph_status' && call.arguments.include_graph === true)).toHaveLength(0);
    await page.getByRole('tab', { name: 'Graph', exact: true }).click();
    await expect(page.getByRole('heading', { name: 'Graph explorer' })).toBeVisible();
    await expect(page.locator('.sd-graph-node')).toHaveCount(3);
    await page.getByRole('button', { name: 'Inspect Architecture.md' }).click();
    await expect(page.locator('#sdGraphDetails')).toContainText('Architecture.md');
    await expect(page.getByText('Top entities')).toHaveCount(0);
    await expect(page.getByRole('button', { name: 'Disconnect binding' })).toHaveCount(0);
    expect(state.calls.some(call => call.tool === 'graph_status' && call.arguments.include_graph === true)).toBe(true);

    await page.getByRole('tab', { name: 'Access', exact: true }).click();
    await expect(page.locator('#sdAccessPanel')).not.toContainText('internal-long');
    await page.getByRole('tab', { name: 'Maintenance', exact: true }).click();
    await page.locator('.sd-danger-zone').getByRole('button', { name: 'Delete space' }).click();
    await expect(page.locator('.destructive-summary')).not.toContainText('Quiescence');
    await expect(page.locator('.typed-challenge')).toHaveText('"demo"');
    expect(await page.locator('.typed-challenge').evaluate(el => getComputedStyle(el).textTransform)).toBe('none');
    await page.locator('#destructiveConfirmInput').fill('Demo');
    await expect(page.locator('#modalConfirmBtn')).toBeDisabled();
    await page.locator('#destructiveConfirmInput').fill('demo');
    await expect(page.locator('#modalConfirmBtn')).toBeEnabled();
});

test('timestamps follow the browser timezone with a visible offset', async ({ browser }, testInfo) => {
        test.skip(REACT_ENTRY, "Historical Space presentation; assertions retained on legacy, React behavior qualified by accepted SV child suites and admin_space_switch_1520");
    const context = await browser.newContext({ timezoneId: 'Europe/Paris' });
    const page = await context.newPage();
    try {
        await routeConsole(page);
        await page.goto(`${ORIGIN}/#/spaces/demo/mid`);
        await openSpaceDetails(page);
        const created = page.locator(KV).filter({ hasText: 'Created' });
        await expect(created).toContainText('2026-07-17 12:00 UTC+02:00');
        await expect(created.locator(TIMESTAMP)).toHaveAttribute(
            'title',
            '2026-07-17T10:00:00Z · Europe/Paris (UTC+02:00)',
        );
        await page.screenshot({ path: testInfo.outputPath('timestamps-browser-timezone.png') });
    } finally {
        await context.close();
    }
});

// HM-AUD-07: use the real Markdown renderer, sanitizer, shell dispatcher and
// callTool transport. Only the API is controlled; no privileged operation runs.
const DOCUMENT_COMMAND = `<a href="#/spaces/demo/memory/mid" title="Document link" DATA-ACTION="run" data-tool="admin_update_token" data-args="{&quot;token_hash&quot;:&quot;attacker-fixture&quot;,&quot;permissions&quot;:&quot;admin&quot;}"><strong>Read document</strong></a>\n\n[Documentation](https://docs.example.invalid/guide)`;

for (const [surface, panel] of [['Rules', '#sdRulesPanel'], ['MID', '#sdBankPreview']]) {
    test(`Markdown ${surface} strips console commands and preserves ordinary links`, async ({ page }) => {
        test.skip(REACT_ENTRY, "Historical Space presentation; assertions retained on legacy, React behavior qualified by accepted SV child suites and admin_space_switch_1520");
        const route = surface === 'Rules' ? 'rules' : 'memory/mid';
        const content = DOCUMENT_COMMAND.replace('memory/mid', route);
        const state = await routeConsole(page, { rules: content, midContent: content });
        await page.goto(`${ORIGIN}/#/spaces/demo/${route}`);
        const document = page.locator(`${panel} ${MARKDOWN}`);
        const link = document.getByRole('link', { name: 'Read document' });
        await expect(link).toBeVisible();
        await expect(document.locator('[data-action], [data-tool], [data-args]')).toHaveCount(0);
        await expect(link).toHaveAttribute('href', '#/spaces/demo/' + route);
        await expect(link).toHaveAttribute('title', 'Document link');
        await page.waitForLoadState('networkidle');
        const before = state.calls.length;
        await link.locator('strong').click();
        await page.waitForLoadState('networkidle');
        expect(state.calls).toHaveLength(before);
        await link.press('Enter');
        await page.waitForLoadState('networkidle');
        expect(state.calls).toHaveLength(before);
        await expect(page.locator('#adminModal')).not.toBeVisible();
        await document.getByRole('link', { name: 'Documentation' }).click();
        await expect(page).toHaveURL('https://docs.example.invalid/guide');
    });

    test(`Markdown ${surface} cannot dispatch console commands even with restored data attributes`, async ({ page }) => {
        test.skip(REACT_ENTRY, "Historical Space presentation; assertions retained on legacy, React behavior qualified by accepted SV child suites and admin_space_switch_1520");
        const route = surface === 'Rules' ? 'rules' : 'memory/mid';
        const content = DOCUMENT_COMMAND.replace('memory/mid', route);
        const state = await routeConsole(page, { rules: content, midContent: content });
        await page.goto(`${ORIGIN}/#/spaces/demo/${route}`);
        const link = page.locator(`${panel} ${MARKDOWN}`).getByRole('link', { name: 'Read document' });
        await expect(link).toBeVisible();
        // Bypass only the sanitizer to test the independent event boundary.
        await link.evaluate(el => {
            el.dataset.action = 'run';
            el.dataset.tool = 'admin_update_token';
            el.dataset.args = JSON.stringify({ token_hash: 'attacker-fixture', permissions: 'admin' });
        });
        await page.waitForLoadState('networkidle');
        const before = state.calls.length;
        await link.locator('strong').click();
        await page.waitForLoadState('networkidle');
        expect(state.calls).toHaveLength(before);
        await link.press('Enter');
        await page.waitForLoadState('networkidle');
        expect(state.calls).toHaveLength(before);
        await expect(page.locator('#adminModal')).not.toBeVisible();

        // Another registered handler must not be reachable through a document.
        await link.evaluate(el => { el.dataset.action = 'sd-edit-rules'; });
        await link.click();
        await expect(page.locator('#sdRulesInput')).not.toBeVisible();
        // The actual console-created control remains usable with a confirmation
        // surface; document-origin rejection is not a blanket action shutdown.
        if (surface === 'MID') await page.getByRole('tab', { name: 'Rules', exact: true }).click();
        await expect(page.getByRole('button', { name: REACT_ENTRY ? 'Edit' : 'Edit rules', exact: true })).toBeVisible();
        await page.waitForLoadState('networkidle');
        const beforeControl = state.calls.length;
        await page.getByRole('button', { name: 'Edit rules' }).click();
        await expect(page.locator('#sdRulesInput')).toBeVisible();
        await page.getByRole('button', { name: 'Cancel' }).click();
        await expect(page.locator('#adminModal')).not.toBeVisible();
        expect(state.calls).toHaveLength(beforeControl);
    });
}

test('vendored sanitizer preserves admin Markdown formatting and rejects active content', async ({ page }) => {
        test.skip(REACT_ENTRY, "Historical Space presentation; assertions retained on legacy, React behavior qualified by accepted SV child suites and admin_space_switch_1520");
    const content = '# Safe document\n\n[Guide](https://docs.example.invalid/guide "Guide title")\n\n'
        + '| Name | Value |\n| --- | --- |\n| Example | 42 |\n\n'
        + '```html\n<img src=x onerror="window.__visualQaXss = 1">\n```\n\n'
        + '<script>window.__visualQaXss = 1</script>'
        + '<img src=x onerror="window.__visualQaXss = 1">'
        + '<svg onload="window.__visualQaXss = 1"></svg>'
        + '<iframe srcdoc="<script>parent.__visualQaXss = 1</script>"></iframe>'
        + '<a href="javascript:window.__visualQaXss=1" onclick="window.__visualQaXss=1">Unsafe link</a>';
    await routeConsole(page, { rules: content, midContent: content });
    await page.goto(`${ORIGIN}/#/spaces/demo/mid`);
    for (const panel of ['#sdBankPreview', '#sdRulesPanel']) {
        if (panel === '#sdRulesPanel') await page.getByRole('tab', { name: 'Rules', exact: true }).click();
        const document = page.locator(`${panel} ${MARKDOWN}`);
        await expect(document.getByRole('heading', { name: 'Safe document' })).toBeVisible();
        await expect(document.locator('table tbody td')).toHaveText(['Example', '42']);
        await expect(document.locator('pre code')).toHaveText('<img src=x onerror="window.__visualQaXss = 1">\n');
        await expect(document.getByRole('link', { name: 'Guide' })).toHaveAttribute('href', 'https://docs.example.invalid/guide');
        await expect(document.getByRole('link', { name: 'Guide' })).toHaveAttribute('title', 'Guide title');
        await expect(document.locator('script, img, svg, iframe, [onerror], [onload], [onclick]')).toHaveCount(0);
        await expect(document.getByText('Unsafe link', { exact: true })).not.toHaveAttribute('href');
    }
    expect(await page.evaluate(() => window.__visualQaXss)).toBe(0);
});

test('space detail hides manual compaction from a write-only session', async ({ page }) => {
        test.skip(REACT_ENTRY, "Historical Space presentation; assertions retained on legacy, React behavior qualified by accepted SV child suites and admin_space_switch_1520");
    await routeConsole(page, { permissions: ['read', 'write'] });
    await page.goto(`${ORIGIN}/#/spaces/demo/mid`);

    await expect(page.getByRole('heading', { name: 'Memory Bank' })).toBeVisible();
    await expect(page.getByRole('button', { name: 'Check files for compaction' })).toHaveCount(0);
    await expect(page.locator('[data-action="sd-compact-dry"]')).toHaveCount(0);
});

test('Space Access is informational for write tokens and direct Maintenance remains read-only', async ({ page }) => {
    const state = await routeConsole(page, { permissions: ['read', 'write'], spaceData: { ...spaceInfo(), kind: 'common' } });
    const accessRequests = [];
    page.on('request', request => {
        const pathname = new URL(request.url()).pathname;
        if (pathname.startsWith('/api/auth17/browser/access/')) accessRequests.push(pathname);
    });
    await page.goto(`${ORIGIN}/#/spaces/demo/memory/mid`);
    if (REACT_ENTRY) {
        // #2122 exposes Access to readable spaces. A write token sees sign-in
        // guidance there and cannot read or change browser-session grants.
        await expect(page.locator('[data-space-base] h1')).toHaveText('demo');
        await expect(page.getByRole('tab', { name: 'Maintenance', exact: true })).toHaveCount(0);
        await page.getByRole('tab', { name: 'Access', exact: true }).click();
        await expect(page.getByRole('heading', { name: 'Sign in to view space access', exact: true })).toBeVisible();
        const access = page.getByRole('tabpanel');
        await expect(access.locator('button, a[href], input, select, textarea, [role="button"], [role="link"], [role="switch"]')).toHaveCount(0);
        expect(accessRequests).toEqual([]);
        expect(state.calls.filter(call => call.tool === 'admin_list_tokens' || call.tool.startsWith('space_grant_'))).toHaveLength(0);
        await page.getByRole('tab', { name: 'Settings', exact: true }).click();
        const settings = page.locator('[data-space-base]');
        await expect(settings.getByRole('heading', { name: 'Backups', exact: true })).toBeVisible();
        await expect(settings).toContainText('Token metadata requires an admin session.');
        for (const name of ['Edit', 'Check size', 'Delete space']) await expect(settings.getByRole('button', { name, exact: true })).toHaveCount(0);
        expect(state.calls.filter(call => call.tool === 'admin_list_tokens')).toHaveLength(0);
    } else {
        await expect(page.getByRole('heading', { name: 'Memory Bank' })).toBeVisible();
        for (const name of ['Access', 'Maintenance']) await expect(page.getByRole('tab', { name, exact: true })).toHaveCount(0);
        await expect(page.getByRole('tab', { name: 'Backups', exact: true })).toBeVisible();
    }
    await page.goto(`${ORIGIN}/#/spaces/demo/maintenance`);
    if (REACT_ENTRY) {
        // #1874: the route opens Settings, which explains what this session cannot run.
        await expect(page.locator('.hm-space-settings-notice')).toContainText('Maintenance needs manage rights on this space.');
        await expect(page.locator('[data-settings-section="maintenance"]')).toHaveCount(0);
        expect(state.calls.filter(call => ['admin_gc_notes', 'bank_repair', 'bank_compact'].includes(call.tool))).toHaveLength(0);
        return;
    }
    await expect(page.locator('#sdSpacePanel')).toContainText('This section requires additional permission.');
    await expect(page.locator('#opMaintSpace')).toHaveCount(0);
    const reachable = page.getByRole('tablist', { name: 'Space sections' }).locator('[role="tab"][tabindex="0"]');
    await expect(reachable).toHaveCount(1);
    await reachable.focus(); await expect(reachable).toBeFocused();
    await page.keyboard.press('Enter');
    await expect(page.getByRole('tab', { name: 'Memory', exact: true })).toHaveAttribute('aria-selected', 'true');
    expect(state.calls.filter(call => ['admin_gc_notes', 'bank_repair', 'bank_compact'].includes(call.tool))).toHaveLength(0);
});

test('space detail offers preparation only from targeted Mesh readiness and delegates without mutating', async ({ page }) => {
        test.skip(REACT_ENTRY, "Historical Space presentation; assertions retained on legacy, React behavior qualified by accepted SV child suites and admin_space_switch_1520");
    const meshSource = {
        space_id: 'demo', state: 'local_only_can_prepare', source_ready: false,
        source_initializable: true, can_create_invitation: false, resumable: false,
        reason_code: 'local_only_can_prepare',
        message: 'This local space can be prepared for Project Mesh.',
        state_token: 'a'.repeat(64),
    };
    const state = await routeConsole(page, { meshSource });
    await page.goto(`${ORIGIN}/#/spaces/demo`);

    const entry = page.locator('[data-mesh-source-action="prepare"]');
    await expect(entry).toHaveText('Prepare for Project Mesh');
    // #781: non-urgent Project Mesh readiness lives in the Space details disclosure.
    await openSpaceDetails(page);
    await expect(page.locator('#sdMeshReadiness')).toContainText(meshSource.message);
    await expect.poll(() => state.meshCalls.filter(
        call => call.path === '/api/admin/mesh/source-readiness/demo',
    ).length).toBe(1);
    expect(state.meshCalls.some(call => call.method === 'POST')).toBe(false);

    await entry.click();
    await expect(page).toHaveURL(/#\/mesh$/);
    await expect(page.getByRole('heading', { name: 'Project Mesh' })).toBeVisible();
    expect(state.meshCalls.some(call => call.method === 'POST')).toBe(false);
});

for (const viewport of [{ width: 1440, height: 900 }, { width: 768, height: 1024 }, { width: 390, height: 844 }]) {
    test(`memory-first hierarchy remains readable at ${viewport.width}px`, async ({ page }, testInfo) => {
        test.skip(REACT_ENTRY, "Historical Space presentation; assertions retained on legacy, React behavior qualified by accepted SV child suites and admin_space_switch_1520");
        await page.setViewportSize(viewport);
        const state = await routeConsole(page);
        await page.goto(`${ORIGIN}/#/spaces/demo/mid`);
        await expect(page.locator('#loginOverlay')).toHaveCSS('opacity', '0');
        await expect(page.locator(REACT_ENTRY ? '[data-space-base] h1' : '#sdBankPreview h1')).toHaveText(REACT_ENTRY ? 'demo' : 'Current focus');
        await page.evaluate(() => document.fonts.ready);
        const tier = await page.locator('#sdTierPanel').boundingBox();
        await expect(page.getByRole('heading', { name: 'Consolidation', exact: true })).toHaveCount(0);
        const sections = await page.getByRole('tablist', { name: 'Space sections' }).boundingBox();
        expect(tier.y).toBeGreaterThan(sections.y);
        if (viewport.width === 1440) expect(tier.y).toBeLessThan(viewport.height); // reader starts within the first screen
        if (viewport.width === 390) {
            const title = await page.getByRole('heading', { name: REACT_ENTRY ? 'MID Memory Bank' : 'Memory Bank', exact: true }).boundingBox();
            const actions = await page.locator(MID_ACTIONS).boundingBox();
            expect(title.y + title.height).toBeLessThanOrEqual(actions.y);
        }
        expect(state.calls.some(call => call.tool === 'graph_status' && call.arguments.include_graph)).toBe(false);
        await expectSpaceDetailsClosed(page);
        await openSpaceDetails(page);
        await expect(page.locator(SPACE_DETAILS)).toContainText('qa');
        await expect(page.locator(SPACE_DETAILS)).toContainText('local_only');
        await toggleSpaceDetails(page);

        expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
        await page.screenshot({ path: testInfo.outputPath(`space-mid-${viewport.width}.png`), fullPage: true });

        await page.goto(`${ORIGIN}/#/dashboard`);
        await expect(page.locator('#loginOverlay')).toHaveCSS('opacity', '0');
        // #699: GET /health feeds the header; system_health is the admin's explicit check.
        await expect(page.locator('#portalHealth')).toContainText('Storage · Inference healthy');
        await expect(page.locator('#dashHealthCard')).toHaveCount(0);
        expect(state.calls.filter(call => call.tool === 'system_health')).toHaveLength(0);
        await page.locator('#portalCheckServices').click();
        await expect(page.getByRole('dialog', { name: 'System health' })).toContainText('Healthy');
        await page.keyboard.press('Escape');
        await expect(page.locator('#dashIdentityCard')).toHaveCount(0);
        // The React shell renders the identity inside the mobile drawer.
        const drawer = REACT_ENTRY && viewport.width === 390;
        if (drawer) await page.getByRole('button', { name: 'Menu', exact: true }).click();
        await expect(page.locator('#identityBlock')).toContainText('visual-qa-admin');
        if (drawer) await page.keyboard.press('Escape');
        await page.screenshot({ path: testInfo.outputPath(`dashboard-${viewport.width}.png`), fullPage: true });

        await page.goto(`${ORIGIN}/#/consolidation`);
        await expect(page.locator('#loginOverlay')).toHaveCSS('opacity', '0');
        await expect(page.getByRole('heading', { name: 'In progress', exact: true })).toBeVisible();
        await expect(page.getByRole('heading', { name: 'Recent history', exact: true })).toBeVisible();
        await expect(page.locator('.consol-metrics')).toHaveCount(0);
        expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
        await page.screenshot({ path: testInfo.outputPath(`consolidation-${viewport.width}.png`), fullPage: true });
    });
}

test('compact space overview keeps unknowns and safety warnings visible with long names and zoom', async ({ page }, testInfo) => {
        test.skip(REACT_ENTRY, "Historical Space presentation; assertions retained on legacy, React behavior qualified by accepted SV child suites and admin_space_switch_1520");
    const spaceData = { ...spaceInfo(), owner: 'operator-with-a-long-name'.repeat(4), description: 'A-long-unbroken-space-description'.repeat(12), hive_status_label: 'resync_required', live: null, bank: null, consolidation_count: undefined, synthesis_exists: undefined, consolidation_queue: {} };
    await routeConsole(page, { spaceData });
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.goto(`${ORIGIN}/#/spaces/demo/mid`);
    await expect(page.locator('#loginOverlay')).toHaveCSS('opacity', '0');
    await expect(page.locator(REACT_ENTRY ? '[data-space-base] h1' : '#sdBankPreview h1')).toHaveText(REACT_ENTRY ? 'demo' : 'Current focus');
    await expect(page.getByRole('alert').filter({ hasText: 'RESYNC REQUIRED' })).toBeVisible();
    await openSpaceDetails(page);
    await expect(page.locator(METRICS)).toContainText('not recorded');
    await expect(page.locator(METRIC_VALUE)).toHaveText(['—', '—', '—']);
    await expect(page.locator('.sd-lane--idle')).toHaveCount(0);
    await expect(page.locator(META_ROW)).toContainText(spaceData.owner);
    await page.evaluate(() => { document.documentElement.style.zoom = '2'; });
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    await page.screenshot({ path: testInfo.outputPath('space-unknown-zoom-200.png'), fullPage: true });
});

// #3123: people sign in with their own account; agent tokens are for MCP clients and
// the CLI. The card an authenticated deployment serves offers local sign-in and its
// providers, no token form, and keeps the reference composition, contrast and keyboard flow.
test('login: reference composition, contrast, keyboard flow, and failure states', async ({ page }, testInfo) => {
    const viewports = [
        { name: 'desktop', width: 1440, height: 900 },
        { name: 'tablet', width: 768, height: 1024 },
        { name: 'mobile', width: 390, height: 844 },
        // At 200% browser zoom a 1440×900 display has a 720×450 CSS viewport.
        { name: 'zoom-200', width: 720, height: 450 },
        // Include the tighter 390×844 mobile layout at the same zoom factor.
        { name: 'zoom-200-mobile', width: 195, height: 422 },
    ];
    await routeConsole(page);
    let providersStatus = 200;
    await page.route('**/api/spaces', route => json(route, { status: 'error' }, 401));
    await page.route('**/api/auth17/browser/providers', route => providersStatus === 200
        ? json(route, { providers: [{ connection_id: '00000000-0000-4000-8000-000000000006', issuer: 'https://accounts.google.com' }] })
        : json(route, { error: 'auth_runtime_state' }, providersStatus));
    await page.route('**/api/auth17/browser/session', route => json(route, { error: 'browser_auth_refused' }, 403));
    const observedRequests = [];
    page.on('request', request => observedRequests.push(new URL(request.url()).pathname));
    const email = page.locator('#loginOverlay').getByRole('textbox', { name: 'Email', exact: true });
    const focusedInputBorderContrast = () => email.evaluate(input => {
        const components = color => color.match(/[\d.]+/g).map(Number);
        // The DS Input draws its keyboard indicator as its wrapper's outline,
        // offset over the surface behind it, instead of the input's border.
        const ring = input.parentElement;
        if (getComputedStyle(ring).outlineStyle === 'none') return 0;
        let surface = ring.parentElement;
        while (surface.parentElement && components(getComputedStyle(surface).backgroundColor)[3] === 0) surface = surface.parentElement;
        const foreground = components(getComputedStyle(ring).outlineColor);
        const background = components(getComputedStyle(surface).backgroundColor).slice(0, 3);
        const alpha = foreground[3] ?? 1;
        const blended = foreground.slice(0, 3).map((channel, index) =>
            Math.round(channel * alpha + background[index] * (1 - alpha)));
        const luminance = channels => channels.map(channel => channel / 255)
            .map(channel => channel <= 0.04045 ? channel / 12.92 : ((channel + 0.055) / 1.055) ** 2.4)
            .reduce((sum, channel, index) => sum + channel * [0.2126, 0.7152, 0.0722][index], 0);
        const first = luminance(blended), second = luminance(background);
        return (Math.max(first, second) + 0.05) / (Math.min(first, second) + 0.05);
    });
    const LOGIN = { card: '.hm-shell-login-panel', intro: '.hm-shell-login-panel > p.hm-shell-muted', footer: '.hm-shell-login-footer' };

    for (const viewport of viewports) {
        await page.setViewportSize({ width: viewport.width, height: viewport.height });
        // A new document each time: a same-hash goto keeps the page, and the focus a
        // person left on a control of the card is rightly kept (#3076).
        await page.goto('about:blank');
        await page.goto(`${ORIGIN}/#/dashboard`);
        await expect(page.locator('#loginOverlay')).toBeVisible();
        await expect(email).toBeVisible();
        await expect(page.getByRole('button', { name: 'Continue with Google', exact: true })).toBeVisible();
        await expect.poll(() => signInFocus(page)).toBe('deliberate');
        await page.keyboard.press('Tab');
        await expect(email).toBeFocused();
        expect(await focusedInputBorderContrast(), 'keyboard input focus indicator contrast').toBeGreaterThanOrEqual(3);
        await page.keyboard.press('Shift+Tab');
        expect(await page.evaluate(() => !!document.activeElement.closest('#loginOverlay'))).toBe(true);
        await expect(page.locator('#loginVersion')).toHaveText('vvisual-qa');
        await expect(page.locator('#loginOverlay')).toContainText('Your shared memory, in one place.');
        await expect(page.locator('#loginOverlay')).not.toContainText(TOKEN_SIGN_IN_TEXT);
        await expect(page.locator('#loginToken, #loginBtn')).toHaveCount(0);
        await expect(page.locator('#loginOverlay a[href="/live"]')).toHaveCount(0);
        // The painted controls take their 44px regions from transparent bands.
        expect(await smallTouchTargets(page, '#loginOverlay :is(button, a, [data-slot="input-control"])')).toEqual([]);
        const layout = await page.evaluate(LOGIN => {
            const box = selector => {
                const rect = document.querySelector(selector).getBoundingClientRect();
                return { x: rect.x, y: rect.y, width: rect.width, height: rect.height, centerX: rect.x + rect.width / 2 };
            };
            const card = document.querySelector(LOGIN.card);
            const email = document.querySelector('#loginOverlay input[name="email"]');
            const label = document.getElementById(email.getAttribute('aria-labelledby'));
            const submit = [...card.querySelectorAll('button')].find(button => button.textContent.trim() === 'Sign in with email');
            const provider = [...card.querySelectorAll('button')].find(button => button.textContent.trim() === 'Continue with Google');
            const error = document.querySelector('#loginError');
            const rgb = color => color.match(/[\d.]+/g).map(Number).slice(0, 3);
            const luminance = color => rgb(color).map(value => value / 255)
                .map(value => value <= 0.04045 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4)
                .reduce((sum, value, index) => sum + value * [0.2126, 0.7152, 0.0722][index], 0);
            const ratio = (foreground, background) => {
                const first = luminance(foreground), second = luminance(background);
                return (Math.max(first, second) + 0.05) / (Math.min(first, second) + 0.05);
            };
            const cardBackground = getComputedStyle(card).backgroundColor;
            const colorPairs = {
                intro: [getComputedStyle(document.querySelector(LOGIN.intro)).color, cardBackground],
                label: [getComputedStyle(label).color, cardBackground],
                error: [getComputedStyle(error).color, cardBackground],
                version: [getComputedStyle(document.querySelector('#loginVersion')).color, cardBackground],
                button: [getComputedStyle(submit).color, getComputedStyle(submit).backgroundColor],
            };
            const top = element => element.getBoundingClientRect().top;
            return {
                card: box(LOGIN.card), footer: box(LOGIN.footer),
                versionFontSize: getComputedStyle(document.querySelector('#loginVersion')).fontSize,
                // The DS code size token, resolved the way the version label resolves it.
                codeFontSize: (() => {
                    const probe = document.createElement('span');
                    probe.style.fontSize = 'var(--hm-font-code-size)';
                    card.append(probe);
                    const size = getComputedStyle(probe).fontSize;
                    probe.remove();
                    return size;
                })(),
                scrollWidth: document.documentElement.scrollWidth,
                viewportWidth: innerWidth,
                overlayScrollHeight: document.querySelector('#loginOverlay').scrollHeight,
                overlayClientHeight: document.querySelector('#loginOverlay').clientHeight,
                textOrder: [document.querySelector(LOGIN.intro), email, submit, provider, error, document.querySelector(LOGIN.footer)].map(top),
                contrast: Object.fromEntries(Object.entries(colorPairs).map(([name, pair]) => [name, ratio(...pair)])),
            };
        }, LOGIN);
        // #1627: the React panel is min(28rem, 100%) inside the 16px login padding at every viewport.
        expect(layout.card.width).toBeCloseTo(Math.min(448, viewport.width - 32), 0);
        expect(layout.card.x).toBeGreaterThanOrEqual(0);
        expect(layout.card.x + layout.card.width).toBeLessThanOrEqual(viewport.width + 0.5);
        expect(layout.scrollWidth).toBeLessThanOrEqual(layout.viewportWidth);
        expect(layout.versionFontSize).toBe(layout.codeFontSize);
        expect(layout.textOrder).toEqual([...layout.textOrder].sort((a, b) => a - b));
        for (const [text, contrast] of Object.entries(layout.contrast)) {
            expect(contrast, `${text} contrast`).toBeGreaterThanOrEqual(4.5);
        }
        if (viewport.name.startsWith('zoom-200')) {
            expect(layout.overlayScrollHeight).toBeGreaterThan(layout.overlayClientHeight);
        }
        await page.screenshot({ path: testInfo.outputPath(`login-${viewport.name}.png`), animations: 'disabled' });
    }

    await page.locator('#loginVersion').scrollIntoViewIfNeeded();
    await expect(page.locator('#loginVersion')).toBeInViewport();
    await page.screenshot({ path: testInfo.outputPath('login-zoom-200-mobile-footer.png'), animations: 'disabled' });

    // The identity service cannot list its providers: the card says so and offers no token instead.
    await page.setViewportSize({ width: 390, height: 844 });
    providersStatus = 503;
    await page.goto('about:blank');
    await page.goto(`${ORIGIN}/#/dashboard`);
    await expect(page.locator('#loginOverlay')).toContainText('Hivemind could not load the sign-in options. Retry in a moment.');
    await expect(page.locator('#loginOverlay')).not.toContainText(TOKEN_SIGN_IN_TEXT);
    await page.screenshot({ path: testInfo.outputPath('login-providers-unavailable.png'), animations: 'disabled' });

    // A session that ends shows the card again with its reason and holds focus there.
    providersStatus = 200;
    await page.unroute('**/api/spaces');
    await page.route('**/api/spaces', route => json(route, { status: 'ok', spaces: [{ space_id: 'demo' }] }));
    await page.goto('about:blank');
    await page.goto(`${ORIGIN}/#/dashboard`);
    await expect(page.locator('#loginOverlay')).toBeHidden();
    await page.route('**/api/tool', route => {
        const body = route.request().postDataJSON();
        return body.tool === 'space_list' ? json(route, { error: 'Session expired.' }, 401) : route.fallback();
    });
    await page.evaluate(() => callTool('space_list').catch(() => {}));
    await expect(page.locator('#loginError')).toHaveText('Session expired.');
    await expect(page.locator('#loginError')).toHaveAttribute('role', 'alert');
    await expect.poll(() => signInFocus(page)).toBe('deliberate');
    await page.screenshot({ path: testInfo.outputPath('login-session-expired.png'), animations: 'disabled' });
    expect(observedRequests.filter(pathname => pathname === '/api/login')).toEqual([]);
});

// #523: failure-proving checks against the real browser and shell.
test('accessibility: modal contains both Tab directions and isolates hidden login', async ({ page }) => {
    await routeConsole(page);
    const edit = await openHostedModal(page);
    const close = page.locator(MODAL_CLOSE);
    const confirm = page.locator('#modalConfirmBtn');
    await confirm.focus();
    await page.keyboard.press('Tab');
    await expect(close).toBeFocused();
    await page.keyboard.press('Shift+Tab');
    await expect(confirm).toBeFocused();
    // The hidden sign-in card (no token input since #3123) cannot take focus either.
    await page.locator('#loginOverlay .hm-shell-login-panel').evaluate(el => el.focus());
    await expect(confirm).toBeFocused();
    await edit.evaluate(el => el.focus());
    await expect(confirm).toBeFocused();
    await page.keyboard.press('Escape');
    await expect(edit).toBeFocused();
    await edit.click();
    await edit.evaluate(el => el.remove());
    await page.keyboard.press('Escape');
    await expect(page.locator('#content')).toBeFocused();
    await expect(page.locator('.app')).not.toHaveAttribute('inert', '');
});

test('accessibility: both Space tablists activate manually and normalize deep links without speculative Long reads', async ({ page }) => {
        test.skip(REACT_ENTRY, "Historical Space presentation; assertions retained on legacy, React behavior qualified by accepted SV child suites and admin_space_switch_1520");
    const state = await routeConsole(page);
    await page.goto(`${ORIGIN}/#/spaces/demo/mid`);
    await expect(page).toHaveURL(/#\/spaces\/demo\/memory\/mid$/);
    const memory = page.getByRole('tab', { name: 'Memory', exact: true });
    const long = page.getByRole('tab', { name: 'Long memory', exact: true });
    // #781: the wide Memory composition shows both panels as labelled regions;
    // the narrow SHORT/MID switch is a button group, not a tablist.
    await expect(page.getByRole('tablist', { name: 'Memory tier' })).toHaveCount(0);
    await expect(page.getByRole('region', { name: 'Live notes' })).toBeVisible();
    await expect(page.getByRole('region', { name: 'Memory Bank' })).toBeVisible();
    await expect(page.locator(MEMORY_BAR)).toBeHidden();
    await page.setViewportSize({ width: 390, height: 844 });
    const short = page.getByRole('button', { name: 'SHORT Live notes', exact: true });
    await expect(page.getByRole('button', { name: 'MID Memory Bank', exact: true })).toHaveAttribute('aria-pressed', 'true');
    await short.focus(); await page.keyboard.press('Enter');
    await expect(short).toBeFocused(); await expect(short).toHaveAttribute('aria-pressed', 'true');
    await expect(page).toHaveURL(/#\/spaces\/demo\/memory\/short$/);
    await page.setViewportSize({ width: 1280, height: 720 });

    await memory.focus(); await page.keyboard.press('End');
    await expect(page.getByRole('tab', { name: 'Maintenance', exact: true })).toBeFocused();
    await expect(memory).toHaveAttribute('aria-selected', 'true');
    await page.keyboard.press('Home'); await expect(memory).toBeFocused();
    await page.keyboard.press('ArrowRight');
    await expect(page.getByRole('tab', { name: 'Active work', exact: true })).toBeFocused();
    await page.keyboard.press('ArrowRight');
    await expect(page.getByRole('tab', { name: 'Consolidation', exact: true })).toBeFocused();
    await page.keyboard.press('ArrowRight'); await expect(long).toBeFocused();
    expect(state.calls.filter(call => call.tool === 'graph_status' && call.arguments.include_graph === true)).toHaveLength(0);
    await page.keyboard.press(' ');
    await expect(long).toBeFocused(); await expect(long).toHaveAttribute('aria-selected', 'true');
    // The panel is named by the selected tab (React regenerates tab ids on activation).
    await expect(page.locator('#sdSpacePanel')).toHaveAccessibleName('Long memory');
    await expect(page).toHaveURL(/#\/spaces\/demo\/long\/overview$/);
    await expect(page.getByRole('tablist', { name: 'Long memory panels' })).toBeVisible();
    await expect(page.locator('.sd-graph-node')).toHaveCount(0);
    expect(state.calls.filter(call => call.tool === 'graph_status' && call.arguments.include_graph === true)).toHaveLength(0);
    await expect(page.getByRole('tablist', { name: 'Memory tier' })).toHaveCount(0);
    await expect(page.getByRole('tablist', { name: 'Space sections', exact: true }).locator('[role="tab"][tabindex="0"]')).toHaveCount(1);
    await page.keyboard.press('Home'); await expect(memory).toBeFocused();
    await page.keyboard.press('Enter'); await expect(memory).toBeFocused();
    await expect(page).toHaveURL(/#\/spaces\/demo\/memory\/short$/);
});

test('accessibility: drawer navigation, breakpoint and session changes preserve the active focus surface', async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await routeConsole(page);
    await page.goto(`${ORIGIN}/#/spaces/demo/mid`);
    if (REACT_ENTRY) {
        // The DS drawer is a modal dialog outside the Menu button; it contains
        // focus itself, and its Sign out button follows the last destination.
        const toggle = page.locator('#sidebarMenuToggle button');
        const drawer = page.getByRole('dialog', { name: 'Primary' });
        const inDrawer = () => page.evaluate(() => !!document.activeElement.closest('[data-slot="drawer-popup"]'));
        await toggle.click();
        const last = drawer.locator('a[data-nav="maintenance"]');
        await last.focus();
        await page.keyboard.press('Tab');
        expect(await inDrawer()).toBe(true);
        await page.keyboard.press('Shift+Tab');
        await expect(last).toBeFocused();
        await page.keyboard.press('Escape');
        await expect(toggle).toBeFocused();
        await toggle.click();
        await drawer.locator('a[data-nav="spaces"]').click();
        await expect(toggle).toHaveAttribute('aria-expanded', 'false');
        await expect(page.locator('#content')).toBeFocused();
        await toggle.click();
        await expect(drawer).toBeVisible();
        await page.setViewportSize({ width: 1440, height: 900 });
        await expect(drawer).toHaveCount(0);
        // #1629: the drawer's open state does not survive the breakpoint. In the
        // wide layout Menu is the DS sidebar toggle, so it reports the expanded
        // sidebar, and focus lands on the current destination that replaced the drawer.
        await expect(toggle).toHaveAttribute('aria-expanded', 'true');
        await expect(page.locator('[data-slot="sidebar"] a[aria-current="page"]')).toBeFocused();
        await page.setViewportSize({ width: 390, height: 844 });
        await expect(drawer).toHaveCount(0);
        await expect(toggle).toHaveAttribute('aria-expanded', 'false');
        await expect(toggle).toHaveAttribute('aria-expanded', 'false');
        await toggle.click();
        await expect(drawer).toBeVisible();
        await page.evaluate(() => showLogin('Session expired.'));
        // #3123: no token input; the card itself takes focus.
        const card = page.locator('#loginOverlay .hm-shell-login-panel');
        await expect(page.locator('#loginOverlay a[href="/live"]')).toHaveCount(0);
        await expect.poll(() => signInFocus(page)).toBe('deliberate');
        await expect(drawer).toHaveCount(0);
        await expect(toggle).toHaveAttribute('aria-expanded', 'false');
        // The login surface contains focus in both directions, across its wrap.
        const inLogin = () => page.evaluate(() => !!document.activeElement.closest('#loginOverlay'));
        await page.keyboard.press('Shift+Tab');
        expect(await inLogin()).toBe(true);
        await page.keyboard.press('Tab');
        expect(await inLogin()).toBe(true);
        for (let step = 0; step < 5; step += 1) {
            await page.keyboard.press('Tab');
            expect(await inLogin()).toBe(true);
        }
        await card.focus();
        await toggle.evaluate(el => el.focus());
        await expect(card).toBeFocused();
        return;
    }
    const toggle = page.locator('#sidebarMenuToggle');
    await toggle.click();
    // #699: Maintenance is the drawer's last stop since the Live viewer entry left navigation.
    const last = page.locator('#sidebarNavOperator a[data-nav="maintenance"]');
    await last.focus();
    await page.keyboard.press('Tab');
    await expect(toggle).toBeFocused();
    await page.keyboard.press('Shift+Tab');
    await expect(last).toBeFocused();
    await page.keyboard.press('Escape');
    await expect(toggle).toBeFocused();
    await toggle.click();
    await page.locator('#sidebar a[data-nav="spaces"]').click();
    await expect(toggle).toHaveAttribute('aria-expanded', 'false');
    await expect(page.locator('#content')).toBeFocused();
    await toggle.click();
    await page.setViewportSize({ width: 1440, height: 900 });
    await expect(toggle).toHaveAttribute('aria-expanded', 'false');
    await expect(page.locator('#sidebar a[aria-current="page"]')).toBeFocused();
    await page.setViewportSize({ width: 390, height: 844 });
    await expect(page.locator('#sidebar')).not.toHaveClass(/sidebar--drawer-open/);
    await toggle.click();
    await page.evaluate(() => showLogin('Session expired.'));
    const token = page.locator('#loginToken');
    await expect(page.locator('#loginOverlay a[href="/live"]')).toHaveCount(0);
    await expect(token).toBeFocused();
    await expect(toggle).toHaveAttribute('aria-expanded', 'false');
    await page.keyboard.press('Shift+Tab');
    expect(await page.evaluate(() => !!document.activeElement.closest('#loginOverlay'))).toBe(true);
    await page.keyboard.press('Tab');
    await expect(token).toBeFocused();
    await toggle.evaluate(el => el.focus());
    await expect(token).toBeFocused();
});

// #1740: the token row menus left with legacy token administration; the mobile filter keeps its 44px target.
test('accessibility: mobile filters expose 44px targets', async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await routeConsole(page);
    await page.goto(`${ORIGIN}/#/spaces`);
    const search = page.getByRole('searchbox', { name: 'Search spaces' });
    await expect(search).toBeVisible();
    const box = await inputHitBox(page, search);
    expect(box.height).toBeGreaterThanOrEqual(44);
    expect(box.x + box.width).toBeLessThanOrEqual(390.5);
});

// #1740: hosted in the Audit table since the Access token table is removed; same pill and composition.
test('accessibility: attention text has at least 4.5 rendered contrast', async ({ page }) => {
    await routeConsole(page);
    await routeLabelProof(page);
    await page.goto(`${ORIGIN}/#/audit`);
    await expect(page.locator('#content table td').first()).toBeVisible();
    const contrast = await page.evaluate(() => {
        const cell = document.querySelector('#content table td');
        cell.insertAdjacentHTML('beforeend', pill('warn', 'Expired'));
        const element = cell.querySelector('.pill-warn');
        const rgba = text => text.match(/[\d.]+/g).map(Number);
        const compose = (front, back) => front.slice(0, 3).map((value, i) => value * (front[3] ?? 1) + back[i] * (1 - (front[3] ?? 1)));
        let background = [255, 255, 255];
        const ancestors = [];
        for (let node = element; node; node = node.parentElement) ancestors.unshift(node);
        for (const node of ancestors) background = compose(rgba(getComputedStyle(node).backgroundColor), background);
        const text = compose(rgba(getComputedStyle(element).color), background);
        const luminance = rgb => rgb.map(value => value / 255).map(value => value <= .04045 ? value / 12.92 : ((value + .055) / 1.055) ** 2.4).reduce((sum, value, index) => sum + value * [.2126, .7152, .0722][index], 0);
        const l1 = luminance(text), l2 = luminance(background);
        return (Math.max(l1, l2) + .05) / (Math.min(l1, l2) + .05);
    });
    expect(contrast).toBeGreaterThanOrEqual(4.5);
});


test('accessibility: a dialog with every control disabled keeps a focusable fallback', async ({ page }) => {
    await routeConsole(page);
    await openHostedModal(page);
    await page.evaluate(() => {
        document.querySelectorAll('#adminModal button, #adminModal textarea, #adminModal input, #adminModal select').forEach(el => { el.disabled = true; });
        // The Create space dialog also carries links and focusable regions; take them out of the tab order too.
        document.querySelectorAll('#adminModal a[href], #adminModal summary, #adminModal [tabindex]:not(.modal-card)').forEach(el => { el.removeAttribute('href'); el.tabIndex = -1; });
        // A DS Checkbox is a span; disabled, it renders aria-disabled outside the tab order.
        document.querySelectorAll('#adminModal [role="checkbox"]').forEach(el => { el.setAttribute('aria-disabled', 'true'); el.tabIndex = -1; });
    });
    for (const key of ['Tab', 'Shift+Tab']) {
        await page.keyboard.press(key);
        await expect(page.locator('#adminModal .modal-card')).toBeFocused();
    }
    await page.keyboard.press('Escape');
    await expect(page.locator('#adminModal')).toBeVisible();
});

test('accessibility: dialog output stays usable at desktop tablet and mobile widths', async ({ page }, testInfo) => {
    await routeConsole(page);
    for (const viewport of [{ width: 1440, height: 900 }, { width: 768, height: 1024 }, { width: 390, height: 844 }]) {
        await page.setViewportSize(viewport);
        await openHostedModal(page);
        await page.locator('#modalConfirmBtn').focus();
        await page.keyboard.press('Tab');
        await expect(page.locator(MODAL_CLOSE)).toBeFocused();
        const box = await page.locator('#adminModal .modal-card').boundingBox();
        expect(box.x).toBeGreaterThanOrEqual(0);
        expect(box.x + box.width).toBeLessThanOrEqual(viewport.width);
        await page.screenshot({ path: testInfo.outputPath(`focus-dialog-${viewport.width}.png`), animations: 'disabled' });
        await page.keyboard.press('Escape');
    }
});

// #3123: agent tokens no longer open a Portal session, so these journeys end at the
// sign-in card instead of a keyboard token sign-in. Restoring the requested view after
// a person signs in is covered by admin_single_login_portal_1593 ('the requested
// destination is restored once after sign-in').
test('accessibility: session expiry clears the modal and contains focus in the sign-in card', async ({ page }) => {
    await routeConsole(page);
    await openHostedModal(page);
    await page.route('**/api/tool', route => {
        const body = route.request().postDataJSON();
        return body.tool === 'space_list' ? json(route, {}, 401) : route.fallback();
    });
    await page.evaluate(() => callTool('space_list').catch(() => {}));
    await expect(page.locator('#adminModal')).toHaveCount(0);
    await expect.poll(() => signInFocus(page)).toBe('deliberate');
    await page.evaluate(() => {
        // #1572: the React login's unavailable identity API shows a Retry; it is a control too.
        document.querySelectorAll('#loginOverlay :is(button, input)').forEach(control => { control.disabled = true; });
    });
    await page.keyboard.press('Tab');
    await expect(page.locator('#loginOverlay')).toBeFocused();
    await page.keyboard.press('Shift+Tab');
    await expect(page.locator('#loginOverlay')).toBeFocused();
    await page.evaluate(() => {
        document.querySelectorAll('#loginOverlay :is(button, input)').forEach(control => { control.disabled = false; });
    });
    await page.keyboard.press('Tab');
    expect(await page.evaluate(() => !!document.activeElement.closest('#loginOverlay button'))).toBe(true);
    await expect(page.locator('.app')).toHaveAttribute('inert', '');
});

test('accessibility: a session found at startup focuses the requested view', async ({ page }) => {
    await routeConsole(page);
    await page.goto(`${ORIGIN}/#/spaces/demo/mid`);
    await expect(page.locator('[data-space-base] h1')).toHaveText('demo');
    await expect(page.locator('#content')).toBeFocused();
    await expect(page.locator('#loginOverlay')).toBeHidden();
    await expect(page.locator('#loginOverlay')).toHaveAttribute('inert', '');
    await page.keyboard.press('Tab');
    await expect(page.getByRole('button', { name: 'Back', exact: true })).toBeFocused();
});

test('accessibility: authenticated blocked boot focuses its explanation (restored cookie)', async ({ page }) => {
    await routeConsole(page);
    await page.route('**/api/tool', route => {
        const body = route.request().postDataJSON();
        return body.tool === 'system_whoami'
            ? json(route, { status: 'read_only', message: 'This token is read-only.' })
            : route.fallback();
    });
    await page.goto(`${ORIGIN}/#/spaces/demo/mid`);
    const explanation = page.locator('#content').getByRole('alert');
    await expect(explanation).toBeVisible();
    await expect(explanation).toContainText('Access blocked');
    await expect.poll(() => page.evaluate(() => document.activeElement.id || document.activeElement.tagName)).toBe('content');
    await expect(page.locator('#loginOverlay')).toBeHidden();
    await expect(page.locator('.app')).not.toHaveAttribute('inert', '');
    await expect(page.locator('#content')).toContainText('This token is read-only.');
});

// Also the oracle of the former 'stale cookie initialization cannot steal focus from a
// newer keyboard login': the stale start-up identity never boots nor moves focus.
test('accessibility: a current 401 during startup initialization keeps the sign-in card focused', async ({ page }) => {
    await routeConsole(page);
    let releaseWhoami;
    const firstWhoami = new Promise(resolve => { releaseWhoami = resolve; });
    let whoamiCalls = 0;
    await page.route('**/api/tool', async route => {
        const body = route.request().postDataJSON();
        if (body.tool === 'space_list') return json(route, {}, 401);
        if (body.tool === 'system_whoami' && ++whoamiCalls === 1) {
            await firstWhoami;
            return json(route, { status: 'ok', client_name: 'stale-cookie-session', permissions: ['admin'] });
        }
        return route.fallback();
    });
    await page.goto(`${ORIGIN}/#/spaces/demo/mid`);
    await expect.poll(() => whoamiCalls).toBe(1);
    await page.evaluate(() => callTool('space_list').catch(() => {}));
    await expect.poll(() => signInFocus(page)).toBe('deliberate');
    await expect(page.locator('.app')).toHaveAttribute('inert', '');
    const oldResponse = page.waitForResponse(response => response.url().endsWith('/api/tool')
        && response.request().postDataJSON().tool === 'system_whoami');
    releaseWhoami();
    await (await oldResponse).finished();
    // Let the response body's promise and its UI continuation finish.
    await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
    await expect.poll(() => signInFocus(page)).toBe('deliberate');
    await expect(page.locator('#identityBlock')).toBeEmpty();
    await expect(page.locator('#loginOverlay')).toBeVisible();
    await expect(page.locator('.app')).toHaveAttribute('inert', '');
});

test('accessibility: keyboard logout keeps focus in the sign-in card through cookie cleanup', async ({ page }) => {
    const state = await routeConsole(page);
    let releaseLogout;
    const logout = new Promise(resolve => { releaseLogout = resolve; });
    await page.route('**/api/logout', async route => {
        await logout;
        return json(route, { status: 'ok' });
    });
    const logins = [];
    page.on('request', request => { if (new URL(request.url()).pathname === '/api/login') logins.push(request.url()); });
    await page.goto(`${ORIGIN}/#/spaces/demo/mid`);
    await expect(page.locator('[data-space-base] h1')).toHaveText('demo');
    // #804 retired the manual service check this journey used to open first.
    await expect(page.locator('#portalCheckServices')).toHaveCount(0);
    // One heartbeat read per session start.
    await expect.poll(() => state.calls.filter(call => call.tool === 'system_health').length).toBe(1);
    await page.getByRole('button', { name: 'Sign out' }).focus();
    await page.keyboard.press('Enter');
    const locked = () => page.evaluate(() => HivemindLegacyHost.session.cookieMutationPending());
    await expect.poll(() => signInFocus(page)).toBe('deliberate');
    expect(await locked()).toBe(true);
    await expect(page.locator('#loginStatus')).toHaveText(/Signing out/);
    await expect(page.locator('#identityBlock')).toBeEmpty();
    await expect(page.locator('#sdTierPanel')).toHaveCount(0);
    await expect(page.locator('.app')).toHaveAttribute('inert', '');
    await expect(page).toHaveURL(/#\/spaces\/demo\/memory\/mid$/);
    await page.keyboard.type('E2E-TYPED-WHILE-SIGNING-OUT');
    await page.keyboard.press('Enter');
    releaseLogout();
    await expect.poll(locked).toBe(false);
    await expect(page.locator('#loginStatus')).toBeEmpty();
    await expect.poll(() => signInFocus(page)).toBe('deliberate');
    expect(logins).toEqual([]);
    expect(state.calls.filter(call => call.tool === 'system_health')).toHaveLength(1);
});

test('accessibility: completing authentication retains focus in an open mobile drawer', async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await routeConsole(page);
    let releaseWhoami;
    const whoami = new Promise(resolve => { releaseWhoami = resolve; });
    let whoamiPending = false;
    await page.route('**/api/tool', async route => {
        if (route.request().postDataJSON().tool !== 'system_whoami') return route.fallback();
        whoamiPending = true;
        await whoami;
        return json(route, { status: 'read_only', message: 'This token is read-only.' });
    });
    await page.goto(`${ORIGIN}/#/spaces/demo/mid`);
    await expect.poll(() => whoamiPending).toBe(true);
    if (REACT_ENTRY) {
        // The DS drawer takes initial focus on its popup and hides the page
        // behind it (aria-hidden) instead of making #content inert.
        const toggle = page.locator('#sidebarMenuToggle button');
        const inDrawer = () => page.evaluate(() => !!document.activeElement.closest('[data-slot="drawer-popup"]'));
        const contentHidden = () => page.evaluate(() => document.querySelector('#content').closest('[aria-hidden="true"], [inert]') !== null);
        await toggle.focus();
        await page.keyboard.press('Enter');
        await expect.poll(inDrawer).toBe(true);
        releaseWhoami();
        await expect(page.locator('#content').getByRole('alert', { includeHidden: true })).toContainText('Access blocked');
        // #1630: the settled route leaves focus in the open drawer, behind which the page stays hidden.
        expect(await inDrawer(), 'focus stays in the open drawer').toBe(true);
        expect(await contentHidden()).toBe(true);
        await page.keyboard.press('Escape');
        await expect(toggle).toBeFocused();
        expect(await contentHidden()).toBe(false);
        return;
    }
    const toggle = page.locator('#sidebarMenuToggle');
    await toggle.focus();
    await page.keyboard.press('Enter');
    const firstLink = page.locator('#sidebar a.nav-item').first();
    await expect(firstLink).toBeFocused();
    releaseWhoami();
    await expect(page.locator('#content h1')).toHaveText('Access blocked');
    await expect(firstLink).toBeFocused();
    await expect(page.locator('#content')).toHaveAttribute('inert', '');
    await page.keyboard.press('Escape');
    await expect(toggle).toBeFocused();
    await expect(page.locator('#content')).not.toHaveAttribute('inert', '');
});

for (const viewport of [{ width: 1440, height: 900 }, { width: 768, height: 1024 }, { width: 390, height: 844 }]) {
    test(`compaction separates checking from rewriting and keeps exact evidence at ${viewport.width}px`, async ({ page }) => {
        test.skip(REACT_ENTRY, "Historical Space presentation; assertions retained on legacy, React behavior qualified by accepted SV child suites and admin_space_switch_1520");
        await page.setViewportSize(viewport);
        await page.addInitScript(() => {
            Object.defineProperty(navigator, 'clipboard', { value: { writeText: async text => { window.__copiedValue = text; } } });
        });
        let finishScan;
        const scan = new Promise(resolve => { finishScan = resolve; });
        const state = await routeConsole(page, { compactResponse: args => args.dry_run ? scan : compactReport(false) });
        await page.goto(`${ORIGIN}/#/spaces/demo/mid`);
        await page.getByRole('button', { name: 'Check files for compaction' }).click();
        await expect(page.locator('#sdCompactionResults')).toContainText('Checking bank files…');
        expect(state.calls.filter(call => call.tool === 'bank_compact').map(call => call.arguments.dry_run)).toEqual([true]);
        finishScan(compactReport(true));
        const results = page.locator('#sdCompactionResults');
        await expect(results.getByRole('heading', { name: 'Files eligible for compaction' })).toBeVisible();
        await expect(results).toContainText('No changes made');
        await expect(results).toContainText('does not generate rewritten content');
        const details = results.locator('.compaction-details');
        await expect(details).toHaveJSProperty('open', false);
        await expect(results.locator('table:visible thead th')).toHaveCount(4);
        await details.locator('summary').click();
        await expect(details.getByText('Source SHA-256', { exact: true }).first()).toBeVisible();
        await details.getByRole('button', { name: /^Copy a{12}/ }).click();
        expect(await page.evaluate(() => window.__copiedValue)).toBe('a'.repeat(64));
        await expect(details).toContainText('70000 UTF-8 bytes');
        await details.locator('summary').click();
        await results.getByRole('button', { name: 'Compact files…' }).click();
        await expect(page.locator('#adminModal')).toContainText('secondary detail may be lost');
        expect(state.calls.filter(call => call.tool === 'bank_compact').length).toBe(1);
        await page.locator('#modalConfirmBtn').click();
        await expect(results.getByRole('heading', { name: 'Compaction applied' })).toBeVisible();
        expect(state.calls.filter(call => call.tool === 'bank_compact').map(call => call.arguments)).toEqual([
            { space_id: 'demo', dry_run: true }, { space_id: 'demo', dry_run: false },
        ]);
        await expect(details).toHaveJSProperty('open', false);
        await expect(results.locator('table:visible thead th')).toHaveCount(5);
        await expect(results.getByRole('button', { name: 'Compact files…' })).toHaveCount(0);
        expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1)).toBe(true);
        await page.screenshot({ path: `test-results/compaction-applied-${viewport.width}.png`, fullPage: true });
        await results.screenshot({ path: `test-results/compaction-applied-panel-${viewport.width}.png` });
    });
}

for (const outcome of ['conflict', 'unknown', 'recovery']) {
    test(`compaction ${outcome} stays honest without opening technical details`, async ({ page }) => {
        test.skip(REACT_ENTRY, "Historical Space presentation; assertions retained on legacy, React behavior qualified by accepted SV child suites and admin_space_switch_1520");
        await page.setViewportSize({ width: 390, height: 844 });
        const response = outcome === 'conflict'
            ? { status: 'conflict', message: 'A consolidation is already running.' }
            : outcome === 'unknown'
                ? compactReport(false, { total_size_after: null })
                : compactReport(false, {
                    status: 'partial', recovery_required: true, apply_may_have_mutated: true,
                    total_size_after: null, files_applied_before_failure: 1,
                    failed_phase: 'apply', rollback_outcome: 'unverified',
                    failure_reason: 'compaction_apply_recovery_unverified',
                    remediation: 'Inspect the retained preimage before manual recovery.',
                    files: [{ filename: 'activeContext.md', error: 'compaction_apply_failed', source_sha256: 'a'.repeat(64) }],
                });
        const state = await routeConsole(page, { compactResponse: args => args.dry_run ? compactReport(true) : response });
        await page.goto(`${ORIGIN}/#/spaces/demo/mid`);
        await page.getByRole('button', { name: 'Check files for compaction' }).click();
        await page.getByRole('button', { name: 'Compact files…' }).click();
        await page.locator('#modalConfirmBtn').click();
        const results = page.locator('#sdCompactionResults');
        if (outcome === 'conflict') {
            await expect(results.getByRole('heading', { name: 'Consolidation in progress' })).toBeVisible();
        } else {
            await expect(results.getByText('Final size could not be verified.', { exact: true })).toBeVisible();
            await expect(results.locator('.compaction-details')).toHaveJSProperty('open', false);
            if (outcome === 'recovery') {
                await expect(results.getByRole('heading', { name: 'Compaction recovery required' })).toBeVisible();
                await expect(results.getByText('Bank content may have changed.')).toBeVisible();
                await expect(results.getByText('Rollback result: unverified')).toBeVisible();
                await expect(results.getByText('Files changed before failure: 1')).toBeVisible();
                await expect(results.getByText('Next step: Inspect the retained preimage before manual recovery.')).toBeVisible();
                await expect(results.locator('.compaction-failures')).toContainText('compaction_apply_failed');
                await expect(results).not.toContainText('No changes made');
            }
        }
        expect(state.calls.filter(call => call.tool === 'bank_compact').length).toBe(2);
        await page.screenshot({ path: `test-results/compaction-${outcome}-390.png`, fullPage: true });
        await results.screenshot({ path: `test-results/compaction-${outcome}-panel-390.png` });
    });
}

test('dashboard labels the actual statistics and keeps service probes separate from overview refreshes', async ({ page }) => {
    const state = await routeConsole(page);
    await page.goto(`${ORIGIN}/#/dashboard`);
    // The #1560 Home renders four charts where the legacy Home listed recent spaces.
    if (REACT_ENTRY) await expect(page.locator('[data-home-chart]')).toHaveCount(4);
    else await expect(page.locator('#dashCardScope')).toContainText('Latest 1 of 1');
    // #1458/#2118: the operation list is not a Home panel (each space's Activity lists its operations).
    await expect(page.locator('#dashOperations')).toHaveCount(0);
    await expect(page.getByRole('heading', { name: 'Operations', exact: true })).toHaveCount(0);
    const count = tool => state.calls.filter(call => call.tool === tool).length;
    // #1459: the statistics moved from Home to Analytics; the #1560 React Home
    // reads one window summary for its charts (home_1460 owns that contract).
    const home = REACT_ENTRY ? 1 : 0;
    await expect.poll(() => count('space_activity_summary')).toBe(home);
    const homeOperations = count('space_activity_operations');
    await page.evaluate(() => { location.hash = '#/analytics'; });
    await expect(page.getByRole('heading', { name: 'Activity and reliability', exact: true })).toBeVisible();
    await expect(page.getByRole('heading', { name: 'Executed operations per day', exact: true })).toBeVisible();
    await expect(page.locator('#dashOperations')).toHaveCount(0);
    await expect(page.locator('#dashScope')).toContainText('Last 7 days');
    await expect(page.locator('#dashTokensTile')).toHaveCount(0);
    await expect.poll(() => count('space_activity_summary')).toBe(home + 1);
    // #804: the session start read the shared heartbeat once; navigation never re-reads it.
    expect(count('system_health')).toBe(1);
    await page.locator('#portalRefresh').click();
    await expect.poll(() => count('space_activity_summary')).toBe(home + 2);
    // Refresh re-reads the cached heartbeat (never a dependency probe) beside the statistics.
    await expect.poll(() => count('system_health')).toBe(2);
    expect(count('space_activity_summary')).toBe(home + 2);
    await expect(page.locator('#portalCheckServices')).toHaveCount(0);
    await expect(page.getByRole('dialog', { name: 'System health' })).toHaveCount(0);
    await expect(page.locator('.dash-diagnostics, #dashHealthCard')).toHaveCount(0);
    expect(count('space_activity_operations')).toBe(homeOperations);
    // #2118: the Operations page that listed every operation is retired; each space's Activity lists its own.
});


test('polish: mobile compaction result title precedes its action', async ({ page }, testInfo) => {
        test.skip(REACT_ENTRY, "Historical Space presentation; assertions retained on legacy, React behavior qualified by accepted SV child suites and admin_space_switch_1520");
    await page.setViewportSize({ width: 390, height: 844 });
    await routeConsole(page);
    await page.goto(`${ORIGIN}/#/spaces/demo/mid`);
    await page.getByRole('button', { name: 'Check files for compaction', exact: true }).click();
    const title = page.getByRole('heading', { name: 'Files eligible for compaction', exact: true });
    await expect(title).toBeVisible();
    const action = page.getByRole('button', { name: 'Compact files…', exact: true });
    const titleBox = await title.boundingBox();
    const actionBox = await action.boundingBox();
    expect(titleBox.y + titleBox.height).toBeLessThanOrEqual(actionBox.y);
    expect(actionBox.height).toBeGreaterThanOrEqual(44);
    await page.locator('#sdCompactionResults').scrollIntoViewIfNeeded();
    await page.screenshot({ path: testInfo.outputPath('mobile-compaction-result.png'), fullPage: true });
});

test('1995 the Consolidation page keeps work visible without global worker configuration', async ({ page }, testInfo) => {
    await routeConsole(page);
    await page.goto(`${ORIGIN}/#/consolidation`);
    const consolidation = page.locator('#consolPage');
    await expect(page.locator('#consolLanes a[href="#/spaces/demo"]').first()).toBeVisible();
    await expect(consolidation.getByText('Technical details', { exact: true })).toHaveCount(0);
    await expect(consolidation).not.toContainText(/one_worker_per_space|Worker configuration code|batch size: 3 notes/);
    await page.screenshot({ path: testInfo.outputPath('consolidation-without-worker-details.png'), fullPage: true });

    await page.route('**/api/tool', route => {
        const request = route.request().postDataJSON();
        if (request.tool !== 'bank_consolidation_queues') return route.fallback();
        return json(route, { status: 'ok', parallelism_model: 'future_model<untrusted>', lanes: [], total_spaces: 0 });
    });
    await page.reload();
    await expect(consolidation.getByRole('heading', { name: 'Consolidation', exact: true })).toBeVisible();
    await expect(consolidation.getByText('Technical details', { exact: true })).toHaveCount(0);
    await expect(consolidation).not.toContainText('future_model');
});

for (const [width, height] of [[1440, 900], [768, 1024], [390, 844]]) {
    for (const theme of ['light', 'dark']) {
        test(`2015 durable consolidation history at ${width}×${height} in ${theme}`, async ({ page }, info) => {
            test.skip(!REACT_ENTRY, 'Production Portal uses the React entry');
            await page.setViewportSize({ width, height });
            await page.addInitScript(value => localStorage.setItem('hivemind.portal.theme', value), theme);
            await routeConsole(page);
            await page.route('**/api/tool', route => {
                const request = route.request().postDataJSON();
                if (request.tool !== 'bank_consolidation_queues') return route.fallback();
                return json(route, { status: 'ok', parallelism_model: 'one_lane_per_space',
                    worker_process_model: 'one_worker_per_deployment', service_config: { batch_size: 3 },
                    lanes: [{ space_id: 'demo', lane_state: 'idle', queued_count: 0, guarantee: 'durable', latest_jobs: [{
                        job_id: 'durable-2015', space_id: 'demo', status: 'succeeded', guarantee: 'durable', finished_at: '2026-11-07T11:00:00Z',
                    }] }],
                    total_spaces: 1, active_spaces: 0, running_spaces: 0, queued_jobs: 0 });
            });
            await page.goto(`${ORIGIN}/#/consolidation`);
            await expect(page.locator('html')).toHaveAttribute('data-hm-theme', theme);
            const consolidation = page.locator('#consolPage');
            await expect(consolidation.getByRole('button', { name: 'Technical details', exact: true })).toHaveCount(0);
            await expect(consolidation).not.toContainText(/one_lane_per_space|Worker configuration code|batch size: 3 notes/);
            await expect(page.getByText('Showing recent jobs stored in the authority database.', { exact: true })).toBeVisible();
            await expect(page.getByText('one worker per space', { exact: false })).toHaveCount(0);
            expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width + 1);
            await page.screenshot({ path: info.outputPath('consolidation-durable-worker.png'), fullPage: true, animations: 'disabled' });
        });
    }
}

// #1874: Space Settings is the one maintenance surface. The legacy operator
// page's visible oracles are kept on its dialog: a fresh check on every open,
// apply only from that check, exact evidence and recovery facts at every width.
async function openSpaceMaintenance(page) {
    await page.goto(`${ORIGIN}/#/operator/maintenance`);
    const entry = page.locator('[data-maintenance-entry]');
    await entry.getByRole('combobox', { name: 'Space', exact: true }).click();
    await page.getByRole('option', { name: 'demo', exact: true }).click();
    await entry.getByRole('button', { name: 'Open maintenance', exact: true }).click();
    await expect(page.locator('[data-settings-section="maintenance"]')).toBeFocused();
}

test('Maintenance requires a fresh visible check after entering the same Space from global tools', async ({ page }) => {
    test.skip(!REACT_ENTRY, 'the legacy entry has no Space Settings');
    const state = await routeConsole(page);
    await openSpaceMaintenance(page);
    expect(state.calls.filter(call => call.tool === 'bank_compact')).toHaveLength(0);
    const dialog = page.getByRole('dialog', { name: 'Memory Bank size' });
    await page.getByRole('button', { name: 'Check size', exact: true }).click();
    await expect(dialog).toContainText('1 files over the limit');
    await page.keyboard.press('Escape');
    await page.getByRole('button', { name: 'Check size', exact: true }).click();
    await expect(dialog).toContainText('1 files over the limit');
    await expect(dialog.getByRole('button', { name: 'Compact bank', exact: true })).toBeVisible();
    expect(state.calls.filter(call => call.tool === 'bank_compact').map(call => call.arguments.dry_run)).toEqual([true, true]);
});

for (const viewport of [{ width: 1440, height: 900 }, { width: 768, height: 1024 }, { width: 390, height: 844 }]) {
    test(`Maintenance check-confirm-apply and exact evidence at ${viewport.width}`, async ({ page }, testInfo) => {
      test.skip(!REACT_ENTRY, 'the legacy entry has no Space Settings');
      const capture = name => testInfo.outputPath(name + '.png');
      await page.setViewportSize(viewport);
      let finishScan;
      const pending = new Promise(resolve => { finishScan = resolve; });
      const state = await routeConsole(page, { compactResponse: args => args.dry_run ? pending : compactReport(false) });
      await openSpaceMaintenance(page);
      const dialog = page.getByRole('dialog', { name: 'Memory Bank size' });
      await page.getByRole('button', { name: 'Check size', exact: true }).click();
      await expect(dialog.getByRole('status')).toHaveText('Working…');
      await expect(dialog.getByRole('button', { name: 'Compact bank', exact: true })).toHaveCount(0);
      finishScan(compactReport(true));
      await expect(dialog).toContainText('2 files checked · 1 files over the limit · 80000 B in total.');
      await expect(dialog.getByRole('table', { name: 'Memory Bank files' }).locator('thead th')).toHaveText(['File', 'Size', 'Limit', 'Result']);
      const details = dialog.locator('details');
      await expect(details).toHaveJSProperty('open', false);
      await dialog.screenshot({ path: capture(`maintenance-scan-${viewport.width}`) });
      await details.locator('summary').click();
      await expect(details).toContainText('a'.repeat(64));
      await details.locator('summary').click();
      await dialog.getByRole('button', { name: 'Compact bank', exact: true }).click();
      await expect(dialog).toContainText('Bank size: 80000 B → 40000 B.');
      await expect(dialog.getByRole('table', { name: 'Memory Bank files' }).locator('thead th')).toHaveText(['File', 'Size', 'Limit', 'After', 'Result']);
      await expect(dialog).toContainText('Reduced 57.14%');
      await expect(dialog).toContainText('Retained preimage: demo/visual-qa-preimage');
      await dialog.locator('details summary').click();
      await expect(dialog.locator('details')).toContainText('b'.repeat(64));
      // Apply is reached only from this dialog's own check; nothing is resent or rescanned by itself.
      expect(state.calls.filter(call => call.tool === 'bank_compact').map(call => call.arguments)).toEqual([
        { space_id: 'demo', dry_run: true }, { space_id: 'demo', dry_run: false },
      ]);
      await dialog.screenshot({ path: capture(`maintenance-applied-${viewport.width}`) });
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
      fs.writeFileSync(testInfo.outputPath(`maintenance-requests-${viewport.width}.json`), JSON.stringify(state.calls, null, 2));
    });
}
for (const flags of [{ recovery_required: true, apply_may_have_mutated: true }, { recovery_required: false, apply_may_have_mutated: true }]) {
    const scenario = flags.recovery_required ? 'recovery' : 'mutation-flag';
    test(`Maintenance ${scenario} stays visible at 390px`, async ({ page }, testInfo) => {
      test.skip(!REACT_ENTRY, 'the legacy entry has no Space Settings');
      await page.setViewportSize({ width: 390, height: 844 });
      const state = await routeConsole(page, { compactResponse: args => args.dry_run ? compactReport(true) : compactReport(false, {
        status: 'partial', ...flags, total_size_after: null, files_applied_before_failure: 1,
        failed_phase: 'apply', rollback_outcome: 'unverified',
        failure_reason: 'compaction_apply_recovery_unverified',
        remediation: 'Inspect the retained preimage before manual recovery.',
        files: [{ filename: 'activeContext.md', error: 'compaction_apply_failed', source_sha256: 'a'.repeat(64) }],
      })});
      await openSpaceMaintenance(page);
      const dialog = page.getByRole('dialog', { name: 'Memory Bank size' });
      await page.getByRole('button', { name: 'Check size', exact: true }).click();
      await dialog.getByRole('button', { name: 'Compact bank', exact: true }).click();
      await expect(dialog).toContainText('Operation incomplete');
      await expect(dialog.getByText('Compaction recovery required', { exact: true })).toBeVisible();
      await expect(dialog.locator('details')).toHaveJSProperty('open', false);
      for (const label of ['Final size could not be verified.', 'Bank content may have changed.', 'Next step: Inspect the retained preimage before manual recovery.',
        'Recovery is required. No automatic retry was attempted.', 'Recovery: unverified', 'Failed during: apply', 'Files changed before failure: 1']) {
        await expect(dialog.getByText(label, { exact: true })).toBeVisible();
      }
      await expect(dialog).not.toContainText('Maintenance complete');
      expect(state.calls.filter(call => call.tool === 'bank_compact').map(call => call.arguments.dry_run)).toEqual([true, false]);
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
      await dialog.screenshot({ path: testInfo.outputPath(`maintenance-${scenario}-390.png`) });
    });
}

test('space heading navigation identifies the route space with its full visible name', async ({ page }) => {
        test.skip(REACT_ENTRY, "Historical Space presentation; assertions retained on legacy, React behavior qualified by accepted SV child suites and admin_space_switch_1520");
    await routeConsole(page);
    for (const spaceId of ['demo', 'other-space']) {
        await page.goto(`${ORIGIN}/#/spaces/${spaceId}/mid`);
        const heading = page.getByRole('heading', { level: 1, name: `Space ${spaceId}`, exact: true });
        await expect(heading).toBeVisible();
        // #781 compact frame: the visible title is the space name itself.
        await expect(heading).toHaveText(spaceId);
    }
});

test('malformed Maintenance diagnostics retain visible recovery and escape server values', async ({ page }, testInfo) => {
    test.skip(!REACT_ENTRY, 'the legacy entry has no Space Settings');
    await page.setViewportSize({ width: 390, height: 844 });
    await routeConsole(page, { compactResponse: args => args.dry_run ? compactReport(true) : compactReport(false, {
        status: 7, failure_reason: 42, failed_phase: ['<apply>'], rollback_outcome: true,
        remediation: ['Inspect <preimage>'], recovery_required: true, apply_may_have_mutated: true,
        files_applied_before_failure: 1, total_size_after: null,
        files: [{ filename: 23, error: ['<file-error>'], ratio: 2 }],
    }) });
    await openSpaceMaintenance(page);
    const dialog = page.getByRole('dialog', { name: 'Memory Bank size' });
    await page.getByRole('button', { name: 'Check size', exact: true }).click();
    await dialog.getByRole('button', { name: 'Compact bank', exact: true }).click();
    await expect(dialog.getByText('Compaction recovery required', { exact: true })).toBeVisible();
    await expect(dialog.locator('details')).toHaveJSProperty('open', false);
    for (const label of ['Failure reason: 42', 'Failed during: <apply>', 'Recovery: true', 'Next step: Inspect <preimage>', 'Bank content may have changed.', 'Final size could not be verified.']) {
        await expect(dialog.getByText(label, { exact: true })).toBeVisible();
    }
    await expect(dialog.locator('apply, preimage, file-error')).toHaveCount(0);
    await dialog.locator('details summary').click();
    await expect(dialog.locator('details')).toContainText('File failure: <file-error>');
    expect(await page.evaluate(() => window.__visualQaXss)).toBe(0);
    await dialog.screenshot({ path: testInfo.outputPath('maintenance-malformed-recovery.png') });
});

// PR #524 F1: ordinary labels follow the shared body typography; API values do not.
const LABEL_MESH_PAIRING = {
    pair_id: 'pair_raw_CASE_17', space_id: 'demo', role: 'source', state: 'active',
    base_epoch: 17, updated_at_ms: 1788948000000,
    source_fingerprint: 'hm1:' + 'a'.repeat(64), source_endpoint: 'https://source.example.invalid',
    target_fingerprint: 'hm1:' + 'b'.repeat(64), target_endpoint: 'https://target.example.invalid',
    granted_scopes: ['bank_read', 'graph_query'], invitation_digest: 'sha256:' + 'c'.repeat(64),
    activation_event_id: 'BANK_COMMIT_raw_17', last_error: 'RAW_DIAGNOSTIC_code',
};

async function routeLabelProof(page) {
    const source = {
        space_id: 'demo', state: 'ready', source_ready: true, source_initializable: false,
        can_create_invitation: true, resumable: false, reason_code: 'ready',
        message: 'Ready to create an invitation.', state_token: 'd'.repeat(64),
    };
    const calls = await routeConsole(page, { meshSource: source });
    await page.route('**/api/admin/mesh/status', route => json(route, {
        status: 'ok', enabled: true, healthy: true, display_name: 'QA_instance_RAW',
        fingerprint: LABEL_MESH_PAIRING.source_fingerprint, public_url: LABEL_MESH_PAIRING.source_endpoint,
        pairings: [LABEL_MESH_PAIRING], source_readiness: [source], eligible_spaces: ['demo'],
    }));
    await page.route('**/api/admin/mesh/members/demo', route => json(route, {
        status: 'ok', space_id: 'demo', membership_epoch: 17, members: [],
    }));
    await page.route('**/api/tool', route => {
        const body = route.request().postDataJSON();
        if (body.tool !== 'admin_audit_recent') return route.fallback();
        calls.calls.push(body);
        return json(route, {
            status: 'ok', total: 1, capacity: 500, scope_note: 'RAW_scope_note',
            entries: [{ ts: '2026-09-09T10:00:00Z', event: 'admin_tool_call', tool: 'bank_read',
                arguments_keys: ['space_id', 'filename'], client: 'QA_client_RAW', auth_type: 'stored' }],
        });
    });
    return calls;
}

test('Space consolidation summary uses readable labels and preserves exact scope and guarantee', async ({ page }) => {

    const spaceData = spaceInfo();
    spaceData.consolidation_queue = {
        space_id: 'demo', lane_state: 'running', running_job: { space_id: 'demo', job_id: 'job_RAW_17', status: 'running', scope_label: 'agent_RAW_17', progress: { phase: 'batch_running', batch_size: 3, notes_done: 3, notes_total: 8, batches_done: 1, batches_total: 3, current_batch: 2 } }, queued_count: 2,
        parallelism_model: 'one_worker_per_space', service_config: { batch_size: 3 },
        guarantee: 'in_memory_best_effort', latest_jobs: [],
    };
    const state = await routeConsole(page, { spaceData });
    await page.goto(`${ORIGIN}/#/spaces/demo/mid`);
    if (REACT_ENTRY) {
        // Space V2 (#1584): MID is a DS badge on the Space properties, and the
        // consolidation section keeps its own route (no Consolidation tab).
        const mid = page.locator('[data-space-base] .hm-space-base-properties [data-slot="badge"]').filter({ hasText: /^MID$/ });
        await expect(mid).toHaveText('MID');
        await expect(mid).toHaveCSS('font-family', /Instrument Sans/);
        await page.goto(`${ORIGIN}/#/spaces/demo/consolidation`);
    } else {
        await expect(page.locator(MID_TIER_LABEL)).toHaveText('MID');
        // The legacy micro-label uses JetBrains Mono.
        await expect(page.locator(MID_TIER_LABEL)).toHaveCSS('font-family', /JetBrains Mono/);
        await page.getByRole('tab', { name: 'Consolidation', exact: true }).click();
    }
    if (REACT_ENTRY) {
        const activity = page.locator('.hm-activity');
        await expect(activity).toContainText('3 of 8 notes processed');
        const queue = page.getByRole('region', { name: 'Space consolidation queue', exact: true });
        await expect(queue).toContainText('2 queued');
        await expect(queue).toContainText('One job per Space runs at a time');
        await expect(queue.getByText(
            'Queue guarantee: In-memory, best effort. Queued work is held in server memory and does not survive a restart.',
            { exact: true },
        )).toBeVisible();
        await queue.getByText('Queue facts and configuration', { exact: true }).click();
        await expect(queue).toContainText('in_memory_best_effort');
        await expect(queue).toContainText('batch_size');
        await activity.getByRole('button', { name: 'Details agent_RAW_17', exact: true }).click();
        await expect(page.getByRole('dialog').getByRole('img', { name: 'Per-note progress as of last refresh: 8 notes in 3 batches of up to 3, 3 consolidated, 3 processing in batch 2, 2 waiting.' })).toBeVisible();
        const label = page.getByRole('dialog').locator('.consol-tiles-counters');
        await expect(label).toHaveCSS('font-family', /Instrument Sans/); await expect(label).toHaveCSS('text-transform', 'none');
        expect(state.calls.filter(c => c.tool === 'bank_consolidation_queues')).toHaveLength(0);
        return;
    }
    await expect(page.locator('.consol-job-meta')).toContainText('agent_RAW_17');
    await expect(page.getByRole('img', { name: 'Per-note progress as of last refresh: 8 notes in 3 batches of up to 3, 3 consolidated, 3 processing in batch 2, 2 waiting.' })).toBeVisible();
    await expect(page.locator('#consolLanes')).toContainText('2 queued; job details unavailable');
    await expect(page.locator('#consolSubtitle')).toContainText('Jobs are in progress');
    await expect(page.locator('#consolSubtitle').getByText('Technical details', { exact: true })).toHaveCount(0);
    expect(state.calls.filter(call => call.tool === 'bank_consolidation_queues')).toHaveLength(0);
    const label = page.locator('.consol-job-meta').first();
    // #1198: the React screen uses the DS body family (the accepted Dashboard's).
    await expect(label).toHaveCSS('font-family', REACT_ENTRY ? /Instrument Sans/ : /Hanken Grotesk/);
    await expect(label).toHaveCSS('text-transform', 'none');
});

test('F1 labels: shell distinguishes unavailable and server messages without altering server text', async ({ page }) => {
    await routeConsole(page);
    await page.goto(`${ORIGIN}/#/consolidation`);
    await expect(page.getByRole('heading', { name: 'In progress', exact: true })).toBeVisible();
    const labels = await page.evaluate(() => {
        const host = document.createElement('div');
        host.innerHTML = stateUnavailable('RAW_missing_STATE') + serverMessage('RAW_<server>&_Message');
        return { labels: [...host.querySelectorAll('.micro-label, .server-msg-label')].map(el => el.textContent), text: host.textContent };
    });
    expect(labels.labels).toEqual(['Not available', 'Server message']);
    expect(labels.text).toContain('RAW_missing_STATE');
    expect(labels.text).toContain('RAW_<server>&_Message');
});

for (const viewport of [{ width: 1440, height: 900 }, { width: 768, height: 1024 }, { width: 390, height: 844 }]) {
    test(`F1 labels: Mesh and Audit preserve raw diagnostics at ${viewport.width}px`, async ({ page }, testInfo) => {
        await page.setViewportSize(viewport);
        const calls = await routeLabelProof(page);
        await page.goto(`${ORIGIN}/#/mesh`);
        // #1875: the Mesh workspace (DS) keeps the same raw diagnostic labels.
        const instance = page.locator('.hm-mesh-instance');
        await expect(instance.locator('dt')).toHaveText(['Display name', 'Fingerprint', 'Public URL']);
        await expect(instance).toContainText('QA_instance_RAW');
        await page.evaluate(async () => { await document.fonts.ready; });
        await page.screenshot({ path: testInfo.outputPath(`mesh-${viewport.width}.png`), fullPage: true });

        await page.goto(`${ORIGIN}/#/mesh/demo`);
        const drawer = page.getByRole('dialog', { name: 'demo' });
        await expect(drawer.locator('.hm-mesh-facts > div > dt')).toHaveText(['Source readiness', 'Membership epoch', 'Active members', 'Pairing sessions']);
        const diagnostics = drawer.locator('.hm-mesh-diagnostics').first();
        await diagnostics.getByRole('button', { name: 'Diagnostics' }).click();
        await expect(diagnostics.locator('dt')).toHaveText([
            'Pair ID', 'Base epoch', 'Source fingerprint', 'Source endpoint', 'Target fingerprint', 'Target endpoint',
            'Granted scopes', 'Invitation digest', 'Claim digest', 'Approval digest', 'Bootstrap manifest digest', 'Activation event ID', 'Last error',
        ]);
        await expect(diagnostics).toContainText(LABEL_MESH_PAIRING.pair_id);
        await expect(diagnostics).toContainText(LABEL_MESH_PAIRING.activation_event_id);
        await expect(diagnostics).toContainText(LABEL_MESH_PAIRING.last_error);
        await expect(diagnostics).toContainText(LABEL_MESH_PAIRING.invitation_digest);
        await page.screenshot({ path: testInfo.outputPath(`mesh-diagnostics-${viewport.width}.png`), fullPage: true });
        expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(viewport.width);

        await page.goto(`${ORIGIN}/#/audit`);
        // #1482: the design-system Audit draws the same labels and raw values.
        const audit = page.locator('#auditPage [data-audit-presentation="design-system"]');
        await expect(audit.getByText('In-memory audit scope', { exact: true })).toBeVisible();
        await expect(audit.locator('.hm-audit-field .hm-audit-label')).toHaveText(['Event type', 'Requested tool', 'Client']);
        await expect(audit.locator('tbody')).toContainText('admin_tool_call');
        await expect(audit.locator('tbody td:nth-child(3) .hm-audit-code')).toHaveText('bank_read');
        await expect(audit.locator('.hm-audit-keys [data-slot="badge"]')).toHaveText(['space_id', 'filename']);
        await expect(audit.locator('.hm-audit-note .hm-audit-label')).toHaveText('Server scope note');
        expect(await audit.locator('.hm-audit-note').evaluate(note => note.lastChild.textContent)).toBe('RAW_scope_note');
        await page.screenshot({ path: testInfo.outputPath(`audit-${viewport.width}.png`), fullPage: true });
        expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(viewport.width);
        expect(calls.calls.filter(call => call.tool === 'admin_audit_recent')).toHaveLength(1);
        expect(calls.meshCalls.every(call => call.method === 'GET')).toBe(true);
    });
}

test('F1 labels: Consolidation job status headings preserve empty and failure messages', async ({ page }) => {
    await routeConsole(page);
    let job = { status: 'succeeded', job_id: 'job-0', space_id: 'demo', result: { notes_total: 0, message: 'RAW_empty_message' } };
    await page.route('**/api/tool', route => {
        if (route.request().postDataJSON().tool === 'bank_consolidation_status') return json(route, job);
        return route.fallback();
    });
    await page.goto(`${ORIGIN}/#/consolidation`);
    const inspect = page.locator('[data-action="consol-job"]').first();
    await inspect.click();
    await expect(page.locator('.consol-nothing .micro-label')).toHaveText('Nothing to do');
    // #1198: the React document draws server text in DS Banners inside the job Drawer.
    if (REACT_ENTRY) await expect(page.locator('.consol-nothing [data-slot="banner"]').getByText('RAW_empty_message', { exact: true })).toBeVisible();
    else await expect(page.locator('.consol-nothing .server-msg-text')).toHaveText('RAW_empty_message');
    await page.keyboard.press('Escape');
    job = { status: 'failed', job_id: 'job-0', space_id: 'demo', error: 'RAW_failure_code: <retry>&' };
    await inspect.click();
    if (REACT_ENTRY) {
        const failed = page.locator('#consolJobSnapshot [data-slot="banner"]').filter({ has: page.locator('[data-slot="banner-title"]', { hasText: 'Failed' }) });
        await expect(failed.getByText('RAW_failure_code: <retry>&', { exact: true })).toBeVisible();
    } else {
        await expect(page.locator('#adminModal .state-error .micro-label')).toHaveText('Failed');
        await expect(page.locator('#adminModal .server-msg-text')).toHaveText('RAW_failure_code: <retry>&');
    }
});


const readableSpaceId = 'project-memory-' + 'x'.repeat(49);
async function readableSpacesFixture(page) {
    const state = await routeConsole(page);
    const running = { job_id: 'running-now', space_id: readableSpaceId, status: 'running', scope_label: "All agents' notes", started_at: '2026-09-09T12:00:00Z', progress: { phase: 'batch_running', batch_size: 3, notes_done: 12, notes_total: 22, batches_done: 4, batches_total: 8, current_batch: 5 } };
    const older = { job_id: 'older-finished', space_id: readableSpaceId, status: 'succeeded', scope_label: 'My notes', finished_at: '2026-09-08T12:00:00Z' };
    const latest = { job_id: 'latest-partial', space_id: readableSpaceId, status: 'failed', scope_label: "All agents' notes", finished_at: '2026-09-09T11:00:00Z', result: { status: 'partial', notes_processed: 4, notes_total: 9 }, error: 'Some notes remain.' };
    const lanes = [
        { space_id: readableSpaceId, lane_state: 'running', running_job: running, queued_count: 0, queued_jobs: [], latest_jobs: [running, older, latest, latest], guarantee: 'in_memory_best_effort' },
        { space_id: 'quiet-space', lane_state: 'idle', queued_count: 0, queued_jobs: [], latest_jobs: [] },
    ];
    await page.route('**/api/tool', async route => {
        const req = route.request().postDataJSON();
        if (req.tool === 'space_info') {
            state.calls.push(req); return json(route, { ...spaceInfo(), space_id: req.arguments.space_id, consolidation_queue: lanes[0] });
        }
        if (req.tool === 'space_list') {
            state.calls.push(req);
            // #1429: the React entry reads server pages (search included); the
            // legacy entry still reads the whole inventory once.
            return json(route, spaceListResponse([
                { space_id: 'quiet-space', description: 'No recent jobs', owner: 'reader', consolidation: lanes[1] },
                { space_id: readableSpaceId, description: 'A clear description <img src=x onerror="window.__visualQaXss=1">', owner: 'maintainer', live_notes_count: 22, bank_files_count: 6, consolidation: lanes[0] },
            ], req.arguments));
        }
        if (req.tool === 'bank_consolidation_queues') {
            state.calls.push(req);
            const ids = req.arguments.space_ids;
            return json(route, { status: 'ok', lanes: ids ? lanes.filter(l => ids.split(',').includes(l.space_id)) : lanes, parallelism_model: 'one_worker_per_space' });
        }
        return route.fallback();
    });
    return state;
}

for (const width of [1440, 768, 720, 390, 320]) {
    test(`spaces amendment: readable names and scoped job navigation at ${width}px`, async ({ page }, testInfo) => {
        await page.setViewportSize({ width, height: 900 });
        // 1440 physical pixels at 200% browser zoom has a 720 CSS-pixel layout.
        if (width === 720) {
            const cdp = await page.context().newCDPSession(page);
            await cdp.send('Emulation.setDeviceMetricsOverride', { width: 720, height: 450, deviceScaleFactor: 2, mobile: false });
        }
        const state = await readableSpacesFixture(page);
        await page.goto(`${ORIGIN}/#/spaces`);
        const search = page.getByRole('searchbox', { name: /Search spaces/ });
        await expect(search).toBeVisible();
        // #1429: one fact per column in the React entry (Created is optional and hidden by default).
        // #1446: writers' leading selection column has no visible title.
        await expect(page.locator('#spacesTableWrap th:not([data-row-select])')).toHaveText(REACT_ENTRY
            ? ['Space', 'Description', 'Created by', 'Short-term memory', 'Mid-term memory', 'Memory Vault', 'Documents', 'Consolidation', 'Last consolidated', 'Action']  // #2810: no Owner
            : ['Space', 'Memory', 'Consolidation']);
        const rows = page.locator(REACT_ENTRY ? '#spacesTableWrap tbody tr:not([data-spaces-end])' : '#spacesTableWrap tbody tr');
        // React: the whole row opens the Space (SpacesView.jsx:180); the name is its first fact.
        const space = REACT_ENTRY
            ? page.getByRole('row', { name: `Open ${readableSpaceId}`, exact: true }).locator('.hm-spaces-name')
            : page.getByRole('link', { name: readableSpaceId, exact: true });
        await expect(space).toHaveText(readableSpaceId);
        await expect(space).toHaveCSS('font-weight', '600');
        // #1429: 12 of 22 notes reads as the compact bar and its percentage.
        if (REACT_ENTRY) await expect(page.locator('#spacesTableWrap [role="progressbar"]')).toHaveAttribute('aria-valuenow', '55');
        else await expect(page.locator('#spacesTableWrap')).toContainText('12 / 22');
        const status = page.locator(`#spacesTableWrap ${SPACES_STATUS}`).filter({ hasText: /^Running$/ }).first();
        await expect(status).toBeVisible();
        if (REACT_ENTRY) {
            // #1197 recovery: DS typography (Instrument Sans); the catalogue
            // comparison in admin_space_ds_1197 checks the exact component paint.
            await expect(space).toHaveCSS('font-family', /Instrument Sans/);
            await expect(page.locator(PAGE_TITLE)).toHaveCSS('font-family', /Instrument Sans/);
            await expect(status).toHaveCSS('font-family', /Instrument Sans/);
        } else {
            await expect(space).toHaveCSS('font-size', '16px');
            await expect(space).toHaveCSS('font-family', /Hanken Grotesk/);
            await expect(page.locator(PAGE_TITLE)).toHaveCSS('font-weight', '600');
            await expect(status).toHaveCSS('font-family', /Hanken Grotesk/);
            await expect(status).toHaveCSS('font-size', '13px');
            await expect(status).toHaveCSS('line-height', '18px');
            await expect(status).toHaveCSS('font-weight', '500');
        }
        expect(state.calls.filter(c => c.tool === 'space_info' || c.tool === 'graph_status' || c.tool === 'bank_stale_spaces')).toHaveLength(0);
        expect(state.calls.filter(c => c.tool === 'space_list')).toHaveLength(1);
        // The list returns consolidation metadata, so the table makes no separate queue call.
        expect(state.calls.filter(c => c.tool === 'bank_consolidation_queues')).toHaveLength(0);
        const before = state.calls.length;
        await search.fill('clear description');
        await expect(rows).toHaveCount(1);
        await expect(search).toBeFocused();
        // #1429: the React entry searches on the server, once after the typing pause.
        if (REACT_ENTRY) {
            expect(state.calls.filter(c => c.tool === 'space_list')).toHaveLength(2);
            expect(state.calls.at(-1).arguments).toMatchObject({ query: 'clear description', limit: 50, include_long: true });
        } else expect(state.calls.length).toBe(before);
        await search.fill('missing');
        await expect(page.locator('#spacesTableWrap')).toContainText('No spaces match');
        await search.fill('');
        await expect(rows).toHaveCount(2);
        expect(await page.evaluate(() => window.__visualQaXss)).toBe(0);
        expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
        await page.evaluate(() => document.fonts.ready);
        await page.screenshot({ path: testInfo.outputPath(`spaces-amendment-${width}.png`), fullPage: true, animations: 'disabled' });
        await page.locator(`a[href="#/consolidation/${readableSpaceId}"]`).first().focus();
        await page.keyboard.press('Enter');
        if (REACT_ENTRY) {
            const activity = page.locator('.hm-activity');
            await expect(activity.locator('[data-activity-key^="consolidation:"]')).toHaveCount(3);
            await expect(page).toHaveURL(new RegExp('/consolidation/' + readableSpaceId + '$'));
            if (width < 768) await page.getByRole('button', { name: 'Menu', exact: true }).click();
            await expect(page.locator('[data-nav="spaces"]')).toHaveAttribute('aria-current', 'page');
            if (width < 768) await page.keyboard.press('Escape');
            await expect(activity).not.toContainText('quiet-space');
            await expect(activity).toContainText('Failed');
            const jobIds = await activity.locator('[data-activity-key^="consolidation:"]').evaluateAll(nodes => nodes.map(n => n.dataset.activityKey));
            expect(jobIds.indexOf('consolidation:primary:latest-partial')).toBeLessThan(jobIds.indexOf('consolidation:primary:older-finished'));
            expect(jobIds.filter(id => id === 'consolidation:primary:running-now')).toHaveLength(1);
            expect(state.calls.filter(c => c.tool === 'bank_consolidation_queues')).toHaveLength(0);
            expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
            await page.screenshot({ path: testInfo.outputPath(`activity-amendment-${width}.png`), fullPage: true, animations: 'disabled' });
            return;
        }
        await expect(page.getByRole('heading', { name: 'In progress', exact: true })).toBeVisible();
        // Below the tablet rail, the React shell renders its destinations in the drawer.
        const drawer = REACT_ENTRY && width < 768;
        if (drawer) await page.getByRole('button', { name: 'Menu', exact: true }).click();
        await expect(page.locator('[data-nav="consolidation"]')).toHaveAttribute('aria-current', 'page');
        await expect(page.locator('[data-nav="spaces"]')).not.toHaveAttribute('aria-current', 'page');
        if (drawer) {
            await page.keyboard.press('Escape');
            await expect(page.getByRole('dialog', { name: 'Primary' })).toHaveCount(0);
        }
        await expect(page.getByRole('heading', { name: 'Recent history', exact: true })).toBeVisible();
        await expect(page.locator('#consolLanes')).not.toContainText('quiet-space');
        await expect(page.locator('[data-action="consol-job"][data-job-id="latest-partial"]')).toHaveCount(1);
        await expect(page.locator('#consolLanes')).toContainText('Partial');
        const jobIds = await page.locator('[data-action="consol-job"]').evaluateAll(nodes => nodes.map(n => n.dataset.jobId));
        expect(jobIds.indexOf('latest-partial')).toBeLessThan(jobIds.indexOf('older-finished'));
        expect(jobIds.filter(id => id === 'running-now')).toHaveLength(1);
        expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
        await page.screenshot({ path: testInfo.outputPath(`consolidation-amendment-${width}.png`), fullPage: true, animations: 'disabled' });
    });
}

test('spaces amendment: invalid scoped route makes no queue request', async ({ page }) => {
    const state = await routeConsole(page);
    await page.goto(`${ORIGIN}/#/consolidation/invalid%2Fspace`);
    await expect(page.locator('#content')).toContainText('Invalid space id');
    expect(state.calls.some(c => c.tool === 'bank_consolidation_queues')).toBe(false);
});

// #526 / F3: ordinary status badges follow the same reading face as labels.
test('typography: ordinary status pills use Hanken sentence case', async ({ page }) => {
    await routeConsole(page);
    // #1740: hosted on the DS Spaces list since the Access token table is removed.
    await page.goto(`${ORIGIN}/#/spaces`);
    if (REACT_ENTRY) {
        // React statuses are DS lozenges in the DS reading face; their exact paint is the catalogue's.
        const active = page.locator('#content [data-slot="lozenge"]').first();
        await expect(active).toBeVisible();
        await expect(active).toHaveCSS('font-family', /Instrument Sans/);
        await expect(active).toHaveCSS('text-transform', 'none');
        await expect(active).toHaveCSS('letter-spacing', 'normal');
        const header = page.locator('#content [data-slot="table-head"]').first();
        await expect(header).toHaveCSS('font-family', /Instrument Sans/);
        await expect(header).toHaveCSS('font-weight', '500');
        await expect(header).toHaveCSS('text-transform', 'none');
    } else {
        const active = page.locator('#content .pill').filter({ hasText: /^Active$/ }).first();
        await expect(active).toBeVisible();
        await expect(active).toHaveCSS('font-family', /Hanken Grotesk/);
        await expect(active).toHaveCSS('font-size', '11px');
        await expect(active).toHaveCSS('line-height', '14px');
        await expect(active).toHaveCSS('font-weight', '500');
        await expect(active).toHaveCSS('text-transform', 'none');
        await expect(active).toHaveCSS('letter-spacing', 'normal');
        const header = page.locator('#content .data-table th').first();
        await expect(header).toHaveCSS('font-family', /Hanken Grotesk/);
        await expect(header).toHaveCSS('font-weight', '500');
        await expect(header).toHaveCSS('text-transform', 'none');
        await expect(header).toHaveCSS('line-height', '18px');
    }
    await page.goto(`${ORIGIN}/#/spaces`);
    if (REACT_ENTRY) {
        // #1484 design review: the React search is named by aria-label, without a visible label.
        const search = page.getByRole('searchbox', { name: 'Search spaces', exact: true });
        await expect(search).toHaveCSS('text-transform', 'none');
        await expect(search).toHaveCSS('font-family', /Instrument Sans/);
    } else {
        const label = page.locator('label[for="spacesSearch"]');
        await expect(label).toHaveCSS('text-transform', 'none');
        await expect(label).toHaveCSS('font-family', /Hanken Grotesk/);
        await expect(label).toHaveCSS('font-size', '13px');
        await expect(label).toHaveCSS('line-height', '18px');
        await expect(label).toHaveCSS('font-weight', '500');
    }
});

// F5/F6: absence of lane visibility and the explicit scan remain distinct.
test('Consolidation shows no visible spaces and lets the notes scan collapse', async ({ page }) => {
    const state = await routeConsole(page);
    let scans = 0;
    await page.route('**/api/tool', route => {
        const req = route.request().postDataJSON();
        if (req.tool === 'bank_consolidation_queues') {
            state.calls.push(req);
            return json(route, { status: 'ok', lanes: [], denied_spaces: [] });
        }
        if (req.tool === 'bank_stale_spaces') {
            scans += 1;
            return json(route, { status: 'ok', spaces: [], total_spaces: 0, total_stale: 0, min_notes: 5, min_age_days: 5 });
        }
        return route.fallback();
    });
    await page.goto(`${ORIGIN}/#/consolidation`);
    await expect(page.getByText('No spaces visible', { exact: true })).toBeVisible();
    await expect(page.getByRole('heading', { name: 'In progress', exact: true })).toHaveCount(0);
    const open = page.getByRole('button', { name: 'Find notes', exact: true });
    await open.focus();
    await page.keyboard.press('Enter');
    const close = page.getByRole('button', { name: 'Hide notes', exact: true });
    await expect(close).toHaveAttribute('aria-expanded', 'true');
    await expect.poll(() => scans).toBe(1);
    await close.focus();
    await page.keyboard.press('Enter');
    await expect(open).toHaveAttribute('aria-expanded', 'false');
    await expect(page.locator('#consolStaleMinNotes')).toHaveCount(0);
    expect(scans).toBe(1);
    expect(state.calls.filter(c => c.tool === 'bank_consolidation_queues')).toHaveLength(1);
});

test('RC2 automation: both job inspectors distinguish completed consolidation from failed maintenance', async ({ page }, testInfo) => {
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    const job = { status: 'succeeded', job_id: 'job-0', space_id: 'demo', result: {
        status: 'ok', notes_processed: 3, notes_total: 3, auto_compaction: {
            status: 'partial', started_at: '2026-09-24T08:00:00Z', finished_at: '2026-09-24T08:01:00Z',
            recovery_required: true, failure_reason: 'compaction_apply_recovery_unverified',
            files: [{ filename: '<img src=x onerror="window.__visualQaXss=1">.md', over_limit: true }],
        },
    }};
    const space = spaceInfo();
    space.consolidation_queue.latest_jobs = [job];
    await routeConsole(page, { spaceData: space });
    await page.route('**/api/tool', route => {
        if (route.request().postDataJSON().tool === 'bank_consolidation_status') return json(route, job);
        return route.fallback();
    });
    await page.goto(`${ORIGIN}/#/consolidation`);
    await page.locator('[data-action="consol-job"]').first().click();
    // #1198: the React document shows the job in the DS Drawer shared with the Dashboard.
    const modal = REACT_ENTRY ? page.getByRole('dialog', { name: 'Consolidation in demo', exact: true }) : page.locator('#adminModal');
    await expect(modal).toContainText('Compaction incomplete');
    if (REACT_ENTRY) await expect(page.locator('.consol-host')).toHaveCount(0);
    await expect(modal).toContainText('Recovery must be checked before retrying.');
    await expect(modal).not.toContainText('LONG indexing has its own status.');
    await expect(modal.locator('img')).toHaveCount(0);
    await page.screenshot({ path: testInfo.outputPath('rc2-job-consolidation.png'), fullPage: true });
    await page.keyboard.press('Escape');
    await page.goto(`${ORIGIN}/#/spaces/demo/consolidation`);
    if (REACT_ENTRY) {
        await page.locator('.hm-activity [data-activity-key="consolidation:primary:job-0"]').getByRole('button', { name: /^Details / }).click();
        const inspector = page.getByRole('dialog', { name: 'Consolidation', exact: true });
        await expect(inspector).toContainText('Compaction incomplete');
        await expect(inspector).toContainText('Recovery must be checked before retrying.');
        await expect(inspector).not.toContainText('LONG indexing has its own status.');
        await expect(inspector.locator('img')).toHaveCount(0); expect(errors).toEqual([]);
        await page.screenshot({ path: testInfo.outputPath('rc2-job-activity.png'), fullPage: true }); return;
    }
    await page.locator('[data-action="consol-job"][data-job-id="job-0"]').first().click();
    if (REACT_ENTRY) await expect(page.locator('#consolJobSnapshot [data-slot="banner-title"]').getByText('Automatic MID compaction — Compaction incomplete', { exact: true })).toBeVisible();
    else await expect(page.getByRole('heading', { name: 'Automatic MID compaction — Compaction incomplete' })).toBeVisible();
    await expect(page.locator('#consolJobSnapshot').getByText('Recovery must be checked before retrying.')).toBeVisible();
    await expect(page.locator('#consolJobSnapshot')).not.toContainText('LONG indexing has its own status.');
    expect(await page.evaluate(() => window.__visualQaXss)).toBe(0);
    expect(errors).toEqual([]);
    await page.screenshot({ path: testInfo.outputPath('rc2-job-space.png'), fullPage: true });
});

// #1871: the Long tab's Manual transfer and the Memory Vault capture summary replace the legacy LONG page.
// admin_space_switch_1520 covers the manual transfer and its partial outcomes.
// #597: prove the shell/controller contract with an explicitly synthetic consumer.
// Memory now registers its own reads; this case then substitutes a synthetic consumer
// to isolate the shared shell/controller contract from its business requests.
for (const viewport of [{ width: 1440, height: 900 }, { width: 390, height: 844 }, { width: 720, height: 450 }]) {
    test(`Portal topbar and refresh controller remain usable at ${viewport.width}px`, async ({ page }, testInfo) => {
        await page.setViewportSize(viewport);
        await page.clock.install();
        const state = await routeConsole(page);
        await page.route('**/api/logout', route => json(route, { status: 'ok' }));
        await page.goto(`${ORIGIN}/#/spaces/demo/memory/mid`);
        await expect(page.locator(REACT_ENTRY ? '[data-space-base] h1' : '#sdBankPreview h1')).toHaveText(REACT_ENTRY ? 'demo' : 'Current focus');
        // #699: instance and version share the navigation footer. #804: an admin's
        // header shows the shared heartbeat, read through system_health at session
        // start, on Refresh and on the 30 s heartbeat tick; GET /health is the page-load version read.
        // Below the wide sidebar, the React shell renders that footer in its drawer.
        const drawer = REACT_ENTRY && viewport.width < 1024;
        if (drawer) await page.getByRole('button', { name: 'Menu', exact: true }).click();
        await expect(page.locator('#portalOrigin')).toHaveText(ORIGIN);
        await expect(page.locator('#headerVersion')).toHaveText('vvisual-qa');
        if (drawer) {
            await page.keyboard.press('Escape');
            await expect(page.getByRole('dialog', { name: 'Primary' })).toHaveCount(0);
        }
        await expect(page.locator('#portalHealth')).toContainText('Storage · Inference healthy');
        const sessionHealthReads = state.healthReads;
        const heartbeat = () => state.calls.filter(call => call.tool === 'system_health').length;
        await expect(page.locator('#portalAutoControl')).toBeVisible();
        await expect(autoRefreshControl(page)).not.toBeChecked();
        expect(heartbeat()).toBe(1);
        await page.evaluate(() => {
            window.__portalControllerProof = [];
            PortalRefresh.register({ refresh: async ({ automatic, isCurrent }) => {
                if (isCurrent()) window.__portalControllerProof.push(automatic);
                return { polling: { recommended: false }, jobs: [{ polling: { recommended: false } }] };
            } }, { epoch: AdminRouter.epoch, sessionGeneration: currentSessionGeneration() });
        });
        await expect(page.locator('#portalAutoControl')).toBeVisible();
        await page.locator('#portalRefresh').click();
        await expect(page.locator('#portalFreshness')).toContainText('Updated');
        expect(await page.evaluate(() => window.__portalControllerProof)).toEqual([false]);
        await expect.poll(heartbeat).toBe(2);
        expect(state.healthReads, 'Refresh reads the heartbeat, not GET /health').toBe(sessionHealthReads);
        await autoRefreshControl(page).check();
        await selectRefreshInterval(page, '30');
        await refreshIntervalControl(page).focus();
        await page.clock.runFor(30001);
        await expect.poll(() => page.evaluate(() => window.__portalControllerProof)).toEqual([false, true]);
        await expect(refreshIntervalControl(page)).toBeFocused();
        expect(await page.evaluate(() => JSON.parse(localStorage.getItem('hivemind.portal.autoRefresh')))).toEqual({ enabled: true, intervalSeconds: 30 });
        expect(state.healthReads, 'an automatic cycle never reads GET /health').toBe(sessionHealthReads);
        // The 30 s heartbeat tick is the shell's one automatic health read; no manual check remains.
        await expect.poll(heartbeat).toBe(3);
        await expect(page.locator('#portalCheckServices')).toHaveCount(0);
        await expect(page.locator('#portalHealth')).toContainText('Storage · Inference healthy');
        const layout = await page.locator('#portalTopbar').evaluate(el => ({
            left: el.getBoundingClientRect().left, right: el.getBoundingClientRect().right,
            documentWidth: document.documentElement.scrollWidth, viewportWidth: innerWidth,
        }));
        expect(layout.left).toBeGreaterThanOrEqual(0);
        expect(layout.right).toBeLessThanOrEqual(viewport.width + 1);
        expect(layout.documentWidth).toBeLessThanOrEqual(layout.viewportWidth + 1);
        await page.screenshot({ path: testInfo.outputPath(`portal-topbar-controller-${viewport.width}.png`), fullPage: true });
        if (viewport.width === 1440) {
            // Model 200% browser zoom through viewport reflow and device scale.
            // CSS zoom leaves media-query breakpoints at the unzoomed width.
            const cdp = await page.context().newCDPSession(page);
            await cdp.send('Emulation.setDeviceMetricsOverride', { width: 720, height: 450, deviceScaleFactor: 2, mobile: false });
            try {
                if (REACT_ENTRY) await expect(page.locator('[data-slot="sidebar"]')).toBeHidden();
                const zoom = await page.locator('#portalTopbar').evaluate(el => ({
                    width: innerWidth, height: innerHeight, scale: devicePixelRatio,
                    left: el.getBoundingClientRect().left, right: el.getBoundingClientRect().right,
                    documentWidth: document.documentElement.scrollWidth,
                }));
                expect(zoom).toMatchObject({ width: 720, height: 450, scale: 2 });
                expect(zoom.left).toBeGreaterThanOrEqual(0);
                expect(zoom.right).toBeLessThanOrEqual(zoom.width + 1);
                expect(zoom.documentWidth).toBeLessThanOrEqual(zoom.width + 1);
                // Use CDP so Playwright does not restore the configured viewport for the capture.
                const { data } = await cdp.send('Page.captureScreenshot', { format: 'png', captureBeyondViewport: false,
                    clip: { x: 0, y: 0, width: 720, height: 450, scale: 1 } });
                fs.writeFileSync(testInfo.outputPath('portal-topbar-zoom-200.png'), Buffer.from(data, 'base64'));
            } finally {
                await cdp.send('Emulation.clearDeviceMetricsOverride');
            }
        }
        // #781: below 768px identity and Sign out live in the menu band's drawer.
        if (viewport.width < 768) await page.locator('#sidebarMenuToggle').click();
        const signedOutHeartbeat = heartbeat();
        await page.getByRole('button', { name: 'Sign out' }).click();
        await expect.poll(() => signInFocus(page)).toBe('deliberate');
        await expect(page.locator('#portalAutoControl')).toBeHidden();
        expect(await page.evaluate(() => JSON.parse(localStorage.getItem('hivemind.portal.autoRefresh')))).toEqual({ enabled: false, intervalSeconds: 30 });
        await page.clock.runFor(60001);
        expect(await page.evaluate(() => window.__portalControllerProof)).toEqual([false, true]);
        expect(heartbeat(), 'a signed-out page reads no heartbeat').toBe(signedOutHeartbeat);
    });
}

// #601: shared launcher and real opt-in job following on existing RC2 APIs.
async function portalJobsFixture(page, options = {}) {
    const state = await routeConsole(page, options);
    const common = { space_id: 'demo', requested_by: 'visual-qa-admin', scope_label: 'Agent: visual-qa-admin',
        guarantee: 'in_memory_best_effort', requested_at: '2026-09-29T08:00:00Z', polling: { recommended: false } };
    const running = { ...common, job_id: 'portal-running', status: 'running', started_at: '2026-09-29T08:01:00Z',
        progress: { phase: 'batch_running', batch_size: 3, notes_done: 3, notes_total: 12, batches_done: 1, batches_total: 4, current_batch: 2 } };
    const queued = { ...common, job_id: 'portal-queued', status: 'queued', queue_position: 2, queued_at: '2026-09-29T08:02:00Z' };
    const failed = { ...common, job_id: 'portal-failed', status: 'failed', finished_at: '2026-09-29T07:59:00Z',
        error: 'Retained failure: <img src=x onerror="window.__visualQaXss=1">' };
    state.lane = { space_id: 'demo', lane_state: 'running', running_job: running, queued_count: 1,
        queued_jobs: [queued], latest_jobs: [failed], guarantee: 'in_memory_best_effort' };
    state.accepted = [];
    await page.route('**/api/tool', async route => {
        const req = route.request().postDataJSON();
        if (req.tool === 'space_info') {
            state.calls.push(req);
            return json(route, { ...spaceInfo(), consolidation_queue: state.lane });
        }
        // #698: the Dashboard learns of active work from its statistics, so they follow the simulated lane.
        if (req.tool === 'space_activity_summary' || req.tool === 'space_activity_operations') {
            state.calls.push(req);
            return json(route, analyticsFor(req, [state.lane]));
        }
        if (req.tool === 'bank_consolidation_queues') {
            state.calls.push(req);
            return json(route, { status: 'ok', lanes: [state.lane], parallelism_model: 'one_worker_per_space', polling: { recommended: false } });
        }
        if (req.tool === 'bank_consolidation_status') {
            state.calls.push(req);
            const job = [state.lane.running_job, ...state.lane.queued_jobs, ...state.lane.latest_jobs]
                .find(item => item && item.job_id === req.arguments.job_id);
            return json(route, job || { status: 'not_found' });
        }
        if (req.tool === 'bank_consolidate') {
            state.calls.push(req);
            state.accepted.push(req.arguments);
            return json(route, { ...queued, status: 'queued', coalesced: true });
        }
        return route.fallback();
    });
    return state;
}

for (const width of [1440, 768, 390]) {
    test(`Portal jobs: progress, history and preserved reading through terminal state at ${width}px`, async ({ page }, testInfo) => {
        await page.setViewportSize({ width, height: 1000 });
        await page.clock.install();
        const state = await portalJobsFixture(page);
        await page.goto(`${ORIGIN}/#/spaces/demo/consolidation`);
        if (REACT_ENTRY) {
            const activity = page.locator('.hm-activity');
            const rows = activity.locator('[data-activity-key^="consolidation:"]');
            await expect(rows).toHaveCount(3); await expect(activity).toContainText('Queue (position 2)');
            await expect(activity).toContainText('3 of 12 notes processed');
            await expect(autoRefreshControl(page)).not.toBeChecked();
            const idle = viewCalls(state).length; await page.clock.fastForward(15001); expect(viewCalls(state)).toHaveLength(idle);
            await activity.locator('[data-activity-key="consolidation:primary:portal-failed"]').getByRole('button', { name: /^Details / }).click();
            await expect(page.getByRole('dialog')).toContainText('Retained failure: <img');
            await expect(page.getByRole('dialog').locator('img')).toHaveCount(0); await page.keyboard.press('Escape');
            await autoRefreshControl(page).check(); await selectRefreshInterval(page, '15');
            await activity.locator('[data-activity-key="consolidation:primary:portal-running"]').getByRole('button', { name: /^Details / }).click();
            const inspector = page.getByRole('dialog', { name: 'Consolidation', exact: true });
            await expect(inspector).toContainText('3/12 notes'); await expect(inspector).toContainText('visual-qa-admin');
            await inspector.evaluate(el => { window.__jobReader = el; });
            const refreshJob = inspector.getByRole('button', { name: 'Refresh operation', exact: true }); await refreshJob.focus();
            await refreshJob.focus();
            state.lane.running_job = { ...state.lane.running_job, progress: { ...state.lane.running_job.progress, notes_done: 6, batches_done: 2, current_batch: 3 } };
            await page.clock.fastForward(15001); await expect(inspector).toContainText('6/12 notes'); await expect(refreshJob).toBeFocused();
            expect(await inspector.evaluate(el => window.__jobReader === el)).toBe(true);
            const finished = { ...state.lane.running_job, status: 'succeeded', finished_at: '2026-09-29T08:05:00Z',
                progress: { phase: 'done', batch_size: 3, notes_done: 12, notes_total: 12, batches_done: 4, batches_total: 4, current_batch: 4 }, result: { notes_total: 12, notes_processed: 12, batches_completed: 4 } };
            state.lane = { ...state.lane, lane_state: 'idle', running_job: null, queued_count: 0, queued_jobs: [], latest_jobs: [finished, state.lane.latest_jobs[0]] };
            await page.clock.fastForward(15001); await expect(inspector).toContainText('Notes processed'); await expect(refreshJob).toBeFocused();
            expect(await inspector.evaluate(el => window.__jobReader === el)).toBe(true);
            // The shared Space refresh is an explicit opt-in, independent of
            // any one selected job. Turning it off must stop all reads.
            await page.keyboard.press('Escape'); await autoRefreshControl(page).uncheck(); const terminal = viewCalls(state).length; await page.clock.fastForward(60001); expect(viewCalls(state)).toHaveLength(terminal);
            expect(state.calls.filter(c => c.tool === 'bank_compact')).toHaveLength(0);
            expect(state.accepted).toHaveLength(0); expect(await page.evaluate(() => window.__visualQaXss)).toBe(0);
            expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
            await page.screenshot({ path: testInfo.outputPath(`portal-jobs-terminal-${width}.png`), fullPage: true }); return;
        }
        await expect(page.locator('#consolLanes .consol-job-row')).toHaveCount(3);
        await expect(page.locator('#consolLanes')).toContainText('Running');
        await expect(page.locator('#consolLanes')).toContainText('Queued');
        await expect(page.locator('#consolLanes')).toContainText('Position 2');
        await expect(page.locator('#consolLanes')).toContainText('Requested by visual-qa-admin');
        await expect(page.locator('#consolLanes')).toContainText('Retained failure: <img');
        await expect(page.locator('#consolLanes img')).toHaveCount(0);
        await expect(page.locator('#consolLanes [title^="2026-09-29T08:01:00Z"]')).toBeVisible();
        await expect(autoRefreshControl(page)).not.toBeChecked();
        await page.clock.runFor(15001);
        expect(state.calls.filter(call => call.tool === 'bank_consolidation_queues')).toHaveLength(0);
        await page.getByRole('button', { name: 'Check files for compaction', exact: true }).click();
        await expect(page.locator('#sdConsolidationCompaction')).toContainText('Files eligible for compaction');
        await page.locator('#sdConsolidationCompaction').evaluate(el => { window.__reportNode = el; });
        await autoRefreshControl(page).check();
        await selectRefreshInterval(page, '15');
        expect(await page.locator('#consolLanes').evaluate(el => el.scrollWidth <= el.clientWidth + 1)).toBe(true);
        expect(await page.locator('.content').evaluate(el => el.scrollWidth <= el.clientWidth + 1)).toBe(true);
        await page.locator('#consolLanes').screenshot({ path: testInfo.outputPath(`portal-jobs-active-${width}.png`) });
        await page.getByRole('button', { name: 'Inspect job portal-running', exact: true }).click();
        await expect(page.locator('#consolJobSnapshot')).toContainText('3/12 notes');
        await page.locator('#consolJobSnapshot').evaluate(el => { window.__jobReader = el; });
        const refreshJob = page.locator('[data-action="consol-job-refresh"]');
        await refreshJob.focus();
        state.lane.running_job = { ...state.lane.running_job, progress: { ...state.lane.running_job.progress, notes_done: 6, batches_done: 2, current_batch: 3 } };
        await page.clock.runFor(15001);
        await expect(page.locator('#consolJobSnapshot')).toContainText('6/12 notes');
        await expect(refreshJob).toBeFocused();
        expect(await page.evaluate(() => window.__jobReader === document.getElementById('consolJobSnapshot'))).toBe(true);
        expect(await page.evaluate(() => window.__reportNode === document.getElementById('sdConsolidationCompaction'))).toBe(true);
        await expect(page.locator('#sdConsolidationCompaction')).toContainText('Files eligible for compaction');
        expect(state.calls.filter(call => call.tool === 'bank_consolidation_status')).toHaveLength(1);
        expect(state.calls.filter(call => call.tool === 'bank_consolidation_queues').every(call => call.arguments.space_ids === 'demo')).toBe(true);
        const finished = { ...state.lane.running_job, status: 'succeeded', finished_at: '2026-09-29T08:05:00Z',
            progress: { phase: 'done', batch_size: 3, notes_done: 12, notes_total: 12, batches_done: 4, batches_total: 4, current_batch: 4 }, result: { notes_total: 12, notes_processed: 12, batches_completed: 4 } };
        state.lane = { ...state.lane, lane_state: 'idle', running_job: null, queued_count: 0, queued_jobs: [], latest_jobs: [finished, state.lane.latest_jobs[0]] };
        await page.clock.runFor(15001);
        await expect(page.locator('#consolLanes')).toContainText('No jobs in progress');
        await expect(page.locator('#consolJobSnapshot')).toContainText('Notes processed');
        await expect(refreshJob).toBeFocused();
        const reads = state.calls.filter(call => ['bank_consolidation_queues', 'bank_consolidation_status'].includes(call.tool)).length;
        await page.clock.runFor(60001);
        expect(state.calls.filter(call => ['bank_consolidation_queues', 'bank_consolidation_status'].includes(call.tool))).toHaveLength(reads);
        expect(state.calls.filter(call => call.tool === 'bank_compact')).toHaveLength(1);
        expect(state.accepted).toHaveLength(0);
        expect(await page.evaluate(() => window.__visualQaXss)).toBe(0);
        expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
        await page.screenshot({ path: testInfo.outputPath(`portal-jobs-terminal-${width}.png`), fullPage: true });
    });
}

test('Portal jobs: Home, Spaces and Space entries share explicit My notes and All agents confirmation', async ({ page }) => {
        test.skip(REACT_ENTRY, "Historical Space presentation; assertions retained on legacy, React behavior qualified by accepted SV child suites and admin_space_switch_1520");
    const state = await portalJobsFixture(page);
    for (const [route, selector, scope] of [
        ['dashboard', '#dashStartConsolidationBtn', 'mine'],
        ['spaces', '[data-action="spaces-start-consolidation"]', 'all'],
        ['spaces/demo/memory/short', '[data-action="sd-confirm-consolidate"]', 'mine'],
        ['spaces/demo/consolidation', '[data-action="consol-picker"]', 'all'],
    ]) {
        await page.goto(`${ORIGIN}/#/${route}`);
        await expect(page.locator(selector)).toBeEnabled();
        const inventoryReads = state.calls.filter(call => call.tool === 'space_list').length;
        const accepted = state.accepted.length;
        await page.locator(selector).click();
        // The DS screens present the DS launcher: Dashboard (#1199), Consolidation
        // (#1198), and the Spaces list and Space Detail (#1197 recovery).
        const ds = REACT_ENTRY;
        await expect(page.locator(ds ? 'input[name="consolidation-space"]' : '#portalConsolidationSpace')).toHaveValue('demo');
        await expect(page.locator(ds ? 'input[name="consolidation-scope"]' : '#portalConsolidationScope')).toHaveValue('mine');
        if(ds){
            await page.getByRole('dialog').getByRole('combobox',{name:'Notes to consolidate',exact:true}).click();
            await page.getByRole('option',{name:scope==='all'?'All agents':'My notes',exact:true}).click();
        }else await page.locator('#portalConsolidationScope').selectOption(scope);
        // A previous entry's hidden native dialog keeps its own confirm button.
        const confirm = ds ? page.getByRole('dialog').locator('#modalConfirmBtn') : page.locator('#modalConfirmBtn');
        // #1458: the Dashboard no longer reads the live queues, so its launcher cannot know about the running job.
        await expect(confirm).toHaveText(route === 'dashboard' ? 'Start a consolidation' : 'Queue after current job');
        expect(state.calls.filter(call => call.tool === 'space_list')).toHaveLength(inventoryReads);
        expect(state.accepted).toHaveLength(accepted);
        await confirm.click();
        await expect.poll(() => state.accepted.length).toBe(accepted + 1);
        expect(state.accepted.at(-1)).toEqual({ space_id: 'demo', agent: scope === 'all' ? '' : 'visual-qa-admin' });
        if(ds)await expect(page.locator('[data-slot="dialog-popup"]')).toHaveCount(0);
        else await expect(page.locator('#adminModal')).toBeHidden();
        await expect(page).toHaveURL(/#\/spaces\/demo\/consolidation$/);
        expect(page.url()).not.toContain('portal-queued');
    }
});

test('Portal jobs: write permission keeps All agents and privileged tools unavailable', async ({ page }) => {
    const state = await portalJobsFixture(page, { permissions: ['read', 'write'] });
    await page.goto(`${ORIGIN}/#/spaces/demo/consolidation`);
    if (REACT_ENTRY) {
        await expect(page.getByRole('button', { name: 'Garbage-collect notes', exact: true })).toHaveCount(0);
        await expect(page.getByRole('button', { name: 'Repair bank', exact: true })).toHaveCount(0);
        await page.getByRole('button', { name: 'Start a consolidation', exact: true }).click();
    } else {
    await expect(page.getByRole('button', { name: 'Garbage-collect notes', exact: true })).toBeDisabled();
    await expect(page.getByRole('button', { name: 'Repair bank', exact: true })).toBeDisabled();
    await page.locator('[data-action="consol-picker"]').click();
    }
    if (REACT_ENTRY) {
        // #1198: the DS launcher's scope Select offers All agents disabled.
        await page.getByRole('dialog').getByRole('combobox', { name: 'Notes to consolidate', exact: true }).click();
        await expect(page.getByRole('option', { name: 'All agents', exact: true })).toBeDisabled();
        await page.getByRole('option', { name: 'My notes', exact: true }).click();
    } else await expect(page.locator('#portalConsolidationScope option[value="all"]')).toBeDisabled();
    await expect(page.locator('#portalConsolidationForm')).toContainText('All agents requires manage or admin permission.');
    await page.locator('#modalConfirmBtn').click();
    await expect.poll(() => state.accepted.length).toBe(1);
    expect(state.accepted[0]).toEqual({ space_id: 'demo', agent: 'visual-qa-admin' });
});

test('Portal jobs: Restore a backup stays within its Space and requires the exact backup confirmation', async ({ page }) => {

    await page.setViewportSize({ width: 390, height: 1000 });
    const state = await portalJobsFixture(page);
    const restores = [];
    await page.route('**/api/tool', route => {
        const req = route.request().postDataJSON();
        if (req.tool === 'backup_list') {
            state.calls.push(req);
            return json(route, { status: 'ok', total: 2, backups: [
                { backup_id: 'demo/backup-601', space_id: 'demo', timestamp: '2026-09-29T08:00:00Z', files_count: 2, total_size: 160 },
                { backup_id: 'unrelated/backup-601', space_id: 'unrelated', timestamp: '2026-09-29T08:00:00Z' },
            ] });
        }
        if (req.tool === 'backup_restore') {
            restores.push(req.arguments);
            return json(route, { status: 'ok', space_id: 'demo', files_restored: 2 });
        }
        return route.fallback();
    });
    await page.goto(`${ORIGIN}/#/spaces/demo/consolidation`);
    if (REACT_ENTRY) await page.evaluate(() => { location.hash = '#/spaces/demo/backups'; });
    else await page.getByRole('link', { name: 'Restore a backup', exact: true }).click();
    if (REACT_ENTRY) {
        // #1874: the Space's backups have one home, its Settings card. It lists this
        // Space's rows only and guards the historical restore with the Space name.
        // #2118: the list opens in a drawer. R1 (PD decision): a backup is restored only into a
        // deleted space, from Create space; the danger zone explains that path and sends nothing.
        const card = page.locator('[data-settings-section="backups"]');
        await expect(card).toBeFocused();
        await card.getByRole('button', { name: 'View backups', exact: true }).click();
        const drawer = page.getByRole('dialog', { name: 'Backups of demo', exact: true });
        const table = drawer.getByRole('table', { name: 'Backups of demo', exact: true });
        await expect(table.locator('tbody tr')).toHaveCount(1);
        await expect(drawer).not.toContainText('unrelated');
        await page.keyboard.press('Escape');
        await expect(drawer).toHaveCount(0);
        await expect(page.getByRole('button', { name: 'Back up all spaces', exact: true })).toHaveCount(0);
        expect(state.calls.filter(call => call.tool === 'backup_list').every(call => call.arguments.space_id === 'demo')).toBe(true);
        await expect(page.locator('[data-danger-action="restore"]').getByRole('button')).toHaveCount(0);
        await page.evaluate(() => { location.hash = '#/spaces'; });
        await page.locator('[data-action="spaces-open-create"]').first().click();
        const dialog = page.getByRole('dialog', { name: 'Create space' });
        await dialog.getByRole('radio', { name: /A backup of a deleted space/ }).click();
        await dialog.getByRole('textbox', { name: 'Deleted space ID', exact: true }).fill('demo');
        await dialog.getByRole('button', { name: 'Find backups', exact: true }).click();
        await dialog.getByRole('combobox', { name: 'Backup to restore' }).click();
        await expect(page.getByRole('option')).toHaveCount(2);
        await page.getByRole('option').nth(1).click();
        const confirm = dialog.getByRole('button', { name: 'Restore space', exact: true });
        await expect(confirm).toBeDisabled();
        await dialog.getByLabel('Type demo to confirm').fill('dem');
        await expect(confirm).toBeDisabled();
        expect(restores).toHaveLength(0);
        await dialog.getByLabel('Type demo to confirm').fill('demo');
        await confirm.click();
        await expect.poll(() => restores).toEqual([{ backup_id: 'demo/backup-601', confirm: true }]);
        // #1631: the restore keeps the operator's access-recovery guidance.
        await expect(dialog).toContainText('Access was not restored.');
        await expect(dialog).toContainText('Never delete and recreate this space to repair access.');
        return;
    }
    await expect(page.locator('#opBackupsList tbody tr')).toHaveCount(1);
    await expect(page.locator('#opBackupsList')).not.toContainText('unrelated');
    await expect(page.getByRole('button', { name: 'Back up all spaces', exact: true })).toHaveCount(0);
    expect(state.calls.filter(call => call.tool === 'space_list')).toHaveLength(0);
    expect(state.calls.filter(call => call.tool === 'backup_list').every(call => call.arguments.space_id === 'demo')).toBe(true);
    await page.getByRole('button', { name: 'Restore backup demo/backup-601', exact: true }).click();
    await expect(page.locator('#modalConfirmBtn')).toBeDisabled();
    await page.locator('#destructiveConfirmInput').fill('demo');
    await expect(page.locator('#modalConfirmBtn')).toBeDisabled();
    expect(restores).toHaveLength(0);
    await page.locator('#destructiveConfirmInput').fill('demo/backup-601');
    await page.locator('#modalConfirmBtn').click();
    await expect(page.getByRole('heading', { name: 'Restore complete', exact: true })).toBeVisible();
    expect(restores).toEqual([{ backup_id: 'demo/backup-601', confirm: true }]);
    await expect(page.locator('#adminModal')).toContainText('Access was not restored.');
});


// PR #610 R1: ambiguous submission, dismissed launchers and refresh-session recovery.
test('Portal jobs F4: failed submission replaces confirmation with a working View jobs link', async ({ page }, testInfo) => {
    const state = await portalJobsFixture(page);
    await page.route('**/api/tool', route => {
        const req = route.request().postDataJSON();
        if (req.tool !== 'bank_consolidate') return route.fallback();
        state.calls.push(req);
        return json(route, { status: 'error', message: 'Request interrupted; its outcome is unknown.' });
    });
    await page.goto(`${ORIGIN}/#/spaces`);
    await page.locator('[data-action="spaces-start-consolidation"]').click();
    await page.locator('#modalConfirmBtn').click();
    await expect(page.getByRole('heading', { name: 'Consolidation not confirmed', exact: true })).toBeVisible();
    await expect(launcher(page)).toContainText('Request interrupted; its outcome is unknown.');
    await expect(page.locator('#portalConsolidationForm')).toHaveCount(0);
    await expect(page.locator('#modalConfirmBtn')).toHaveCount(0);
    expect(state.calls.filter(call => call.tool === 'bank_consolidate')).toHaveLength(1);
    await launcher(page).screenshot({ path: testInfo.outputPath('consolidation-unconfirmed.png') });
    await page.getByRole('link', { name: 'View jobs', exact: true }).click();
    await expect(page).toHaveURL(/#\/spaces\/demo\/consolidation$/);
    await expect(launcher(page)).toBeHidden();
    await expect(REACT_ENTRY ? page.locator('.hm-activity [data-activity-key="consolidation:primary:portal-running"]') : page.getByRole('button', { name: 'Inspect job portal-running', exact: true })).toBeVisible();
    expect(state.calls.filter(call => call.tool === 'bank_consolidate')).toHaveLength(1);
});

test('Portal jobs F4: accepted submission stays visible after its launcher was dismissed', async ({ page }) => {
    const state = await portalJobsFixture(page);
    let finish;
    const pending = new Promise(resolve => { finish = resolve; });
    await page.route('**/api/tool', async route => {
        const req = route.request().postDataJSON();
        if (req.tool !== 'bank_consolidate') return route.fallback();
        state.calls.push(req);
        await pending;
        return json(route, { status: 'queued', space_id: 'demo', job_id: 'accepted-after-close' });
    });
    await page.goto(`${ORIGIN}/#/spaces`);
    await page.locator('[data-action="spaces-start-consolidation"]').click();
    await page.locator('#modalConfirmBtn').click();
    await expect.poll(() => state.calls.filter(call => call.tool === 'bank_consolidate').length).toBe(1);
    await expect(page.locator('#modalConfirmBtn')).toBeDisabled();
    await launcher(page).getByRole('button', { name: REACT_ENTRY ? 'Cancel' : 'Close', exact: true }).click();
    await expect(launcher(page)).toBeHidden();
    finish();
    await expect(notifications(page)).toContainText('Consolidation queued');
    await expect(launcher(page)).toBeHidden();
    await expect(page).toHaveURL(/#\/spaces$/);
    expect(state.calls.filter(call => call.tool === 'bank_consolidate')).toHaveLength(1);
});

test('Portal jobs F2: missing refresh session offers sign-in recovery instead of an endless loader', async ({ page }, testInfo) => {
    const state = await portalJobsFixture(page);
    await page.goto(`${ORIGIN}/#/spaces`);
    await expect(page.locator('[data-action="spaces-start-consolidation"]')).toBeVisible();
    await page.evaluate(() => {
        PortalRefresh.endSession();
        location.hash = '#/consolidation';
    });
    await expect(page.locator('#consolLanes')).toContainText('Sign out and sign in again.');
    await expect(page.locator('#consolLanes')).not.toContainText('Loading consolidation jobs');
    await page.locator('#consolLanes').screenshot({ path: testInfo.outputPath('consolidation-refresh-unavailable.png') });
    const queueReads = state.calls.filter(call => call.tool === 'bank_consolidation_queues').length;
    await page.evaluate(() => { location.hash = '#/spaces/demo/consolidation'; });
    if (REACT_ENTRY) {
        await expect(page.locator('[data-space-base]')).toContainText('Sign out and sign in again.');
        await expect(page.locator('.hm-activity')).toHaveCount(0);
        // Refresh still re-reads the shell's cached heartbeat; no view read follows.
        const stopped = viewCalls(state).length; await page.locator('#portalRefresh').click();
        expect(viewCalls(state)).toHaveLength(stopped);
        expect(state.calls.filter(c => c.tool === 'bank_consolidation_queues')).toHaveLength(queueReads); return;
    }
    await expect(page.locator('#consolFreshness')).toContainText('Sign out and sign in again.');
    await expect(page.getByRole('button', { name: 'Inspect job portal-running', exact: true })).toBeVisible();
    await expect(page.locator('#consolLanes')).not.toContainText('Loading consolidation jobs');
    expect(state.calls.filter(call => call.tool === 'bank_consolidation_queues')).toHaveLength(queueReads);
});

// #599: Home uses one bounded read cycle even while its visible lanes are idle.
async function portalHomeFixture(page) {
    const state = await routeConsole(page);
    const spaces = Array.from({ length: 21 }, (_, i) => ({ space_id: `space-${String(i + 1).padStart(2, '0')}`,
        description: `Research space ${i + 1}`, last_consolidation: new Date(Date.UTC(2026, 8, 30, 8, 0, 21 - i)).toISOString(), consolidation_count: 4, total_notes_processed: 48, live_notes_count: 25, bank_files_count: 3 }));
    state.jobs = [];
    state.queueError = false;
    state.analyticsError = false;
    const laneOf = space => {
        const jobs = state.jobs.filter(job => job.space_id === space.space_id);
        return { space_id: space.space_id, lane_state: jobs.some(job => job.status === 'running') ? 'running' : 'idle',
            running_job: jobs.find(job => job.status === 'running') || null,
            queued_count: jobs.filter(job => job.status === 'queued').length,
            queued_jobs: jobs.filter(job => job.status === 'queued'),
            latest_jobs: jobs.filter(job => ['succeeded', 'failed'].includes(job.status)), guarantee: 'in_memory_best_effort' };
    };
    await page.route('**/api/tool', route => {
        const req = route.request().postDataJSON();
        if (req.tool === 'space_list') {
            state.calls.push(req);
            return json(route, { status: 'ok', total: spaces.length, spaces });
        }
        // #698: the statistics follow the same jobs; active work is what the live queue read then fetches.
        if (req.tool === 'space_activity_summary' || req.tool === 'space_activity_operations') {
            state.calls.push(req);
            if (state.analyticsError) return json(route, { status: 'error', code: 'internal', message: 'Activity temporarily unavailable' });
            return json(route, analyticsFor(req, spaces.map(laneOf)));
        }
        if (req.tool === 'bank_consolidation_queues') {
            state.calls.push(req);
            if (state.queueError) return json(route, { status: 'error', message: 'Activity temporarily unavailable' });
            // An empty scope is every visible space (the Consolidation page asks so).
            const ids = req.arguments.space_ids ? String(req.arguments.space_ids).split(',') : spaces.map(space => space.space_id);
            return json(route, { status: 'ok', polling: { recommended: false }, lanes: spaces.filter(space => ids.includes(space.space_id)).map(laneOf) });
        }
        return route.fallback();
    });
    // #698/#1458/#1459: an automatic Home cycle reads nothing (its statistics moved to Analytics); it never
    // reads notes, re-reads the inventory or reads GET /health on a timer. (#2118 retired the Operations cycle.)
    state.advance = async (milliseconds = 15001) => {
        const start = state.calls.length, health = state.healthReads;
        const expected = [];
        await page.clock.runFor(milliseconds);
        await expect.poll(() => state.calls.slice(start).length).toBe(expected.length);
        await expect.poll(() => page.evaluate(() => PortalRefresh.state().busy)).toBe(false);
        const calls = state.calls.slice(start);
        expect(calls.map(call => call.tool).sort()).toEqual(expected);
        expect(state.healthReads).toBe(health);
        return calls;
    };
    return state;
}

// #2118: the Operations live strip is retired; the Consolidation page lists the active jobs of every visible space.
test('Portal Consolidation: keyboard focus survives job reorder', async ({ page }) => {
    await page.clock.install();
    const state = await portalHomeFixture(page);
    const job = { job_id: 'focus-job', space_id: 'space-01', status: 'queued', scope_label: 'My notes' };
    state.jobs = [{ ...job, job_id: 'running-first', space_id: 'space-02', status: 'running' }, job];
    await page.goto(`${ORIGIN}/#/consolidation`);
    const details = page.locator('[data-action="consol-job"][data-job-id="focus-job"]');
    await expect(details).toBeVisible();
    await autoRefreshControl(page).check();
    await details.focus();
    state.jobs = [{ ...job, status: 'running' }, { ...job, job_id: 'running-first', space_id: 'space-02', status: 'queued' }];
    await page.clock.runFor(15001);
    await expect(page.locator('#consolLanes .consol-job-row').first()).toHaveAttribute('data-job-id', 'focus-job');
    await expect(details).toBeFocused();
    // The job ends: it leaves In progress for the history.
    state.jobs = [{ ...job, status: 'succeeded', finished_at: '2026-09-29T08:05:00Z' }];
    await page.clock.runFor(15001);
    await expect(page.locator('#consolLanes .consol-job-row[data-job-id="focus-job"]')).toContainText('Completed');
});

// #1459: the statistics Home used to read are read and refused on Analytics.
test('Portal Home: failed statistics reads are not presented as empty activity', async ({ page }) => {
    const state = await portalHomeFixture(page);
    state.analyticsError = true;
    await page.goto(`${ORIGIN}/#/analytics`);
    await expect(page.locator('#dashNotice')).toContainText('Activity temporarily unavailable');
    await expect(page.locator('#dashKpis')).toBeEmpty();
    state.analyticsError = false;
    await page.locator('#portalRefresh').click();
    await expect(page.locator('#dashKpis .dash-kpi')).toHaveCount(6);
    await expect(page.locator('#dashNotice')).toBeEmpty();
    const figures = await page.locator('#dashKpis').innerHTML();
    state.analyticsError = true;
    await page.setViewportSize({ width: 390, height: 844 });
    await page.locator('#portalRefresh').click();
    await expect(page.locator('#dashScope')).toContainText('Refresh failed: showing the last data');
    expect(await page.locator('#dashKpis').innerHTML()).toBe(figures);
});

for (const width of [1440, 768, 390]) {
    test(`Portal Home: bounded idle discovery and stable reading at ${width}px`, async ({ page }, testInfo) => {
        await page.setViewportSize({ width, height: 1000 });
        await page.emulateMedia({ reducedMotion: 'reduce' });
        await page.clock.install();
        const state = await portalHomeFixture(page);
        await page.goto(`${ORIGIN}/#/dashboard`);
        if (REACT_ENTRY) {
            // The #1560 Home shows four charts and the hourly feed instead of the
            // recent-space tiles. Each automatic cycle reads the three
            // aggregates and revalidates the visible space inventory (#2136).
            await expect(page.locator('[data-home-chart]')).toHaveCount(4);
            await expect(page.locator('#dashActive')).toHaveCount(0);
            await expect(autoRefreshControl(page)).not.toBeChecked();
            await expect(page.locator('#dashTokensTile')).toHaveCount(0);
            const initialReads = viewCalls(state).length;
            expect(state.calls.filter(call => call.tool === 'space_list')).toHaveLength(1);
            expect(state.calls.filter(call => call.tool === 'bank_consolidation_queues'), 'no live read while nothing is active').toHaveLength(0);
            await page.clock.runFor(30001);
            expect(viewCalls(state)).toHaveLength(initialReads);
            await autoRefreshControl(page).check();
            const job = { job_id: 'home-live', space_id: 'space-01', status: 'running', scope_label: 'Agent: research-agent',
                requested_by: 'research-agent', started_at: '2026-09-29T08:01:00Z', polling: { recommended: false },
                progress: { phase: 'batch_running', batch_size: 3, notes_done: 3, notes_total: 12, batches_done: 1, batches_total: 4, current_batch: 2 } };
            const cycle = async (milliseconds = 15001) => {
                const start = viewCalls(state).length, health = state.healthReads;
                await page.clock.runFor(milliseconds);
                await expect.poll(() => viewCalls(state).slice(start).length).toBe(4);
                await expect.poll(() => page.evaluate(() => PortalRefresh.state().busy)).toBe(false);
                expect(viewCalls(state).slice(start).map(call => call.tool).sort()).toEqual(['space_activity_operations', 'space_activity_summary', 'space_hourly_summaries', 'space_list']);
                expect(state.healthReads).toBe(health);
            };
            state.jobs = [job];
            await cycle();
            await expect(page.locator('#dashActive')).toHaveCount(0);
            await expect(page.locator('[data-home-chart]')).toHaveCount(4);
            await page.locator('.content').evaluate(el => { el.scrollTop = 0; });
            expect(await page.locator('.content').evaluate(el => el.scrollWidth <= el.clientWidth + 1)).toBe(true);
            const link = page.getByRole('link', { name: 'Open Analytics', exact: true });
            await link.focus();
            const scrollTop = await page.locator('.content').evaluate(el => { el.scrollTop = Math.min(450, el.scrollHeight - el.clientHeight); return el.scrollTop; });
            await page.evaluate(() => { window.__homeCard = document.querySelector('[data-home-chart]'); });
            state.jobs = [{ ...job, progress: { ...job.progress, notes_done: 6, batches_done: 2, current_batch: 3 } }];
            await cycle();
            await expect(link).toBeFocused();
            expect(await page.locator('.content').evaluate(el => el.scrollTop)).toBe(scrollTop);
            expect(await page.evaluate(() => !!window.__homeCard && window.__homeCard === document.querySelector('[data-home-chart]'))).toBe(true);
            state.jobs = [{ ...job, status: 'succeeded', finished_at: '2026-09-29T08:05:00Z', result: { notes_total: 12, notes_processed: 12 } }];
            await cycle();
            await page.locator('.content').evaluate(el => { el.scrollTop = 0; });
            expect(await page.locator('.content').evaluate(el => el.scrollWidth <= el.clientWidth + 1)).toBe(true);
            await page.screenshot({ path: testInfo.outputPath(`portal-home-${width}.png`), fullPage: true });
            expect(state.calls.filter(call => call.tool === 'bank_consolidation_queues'), 'Home never reads the live queues').toHaveLength(0);
            expect(state.calls.filter(call => call.tool === 'space_list').every(call => call.arguments.include_counts === false)).toBe(true);
            expect(state.calls.filter(call => call.tool === 'space_list'), 'one initial read and one inventory read per cycle').toHaveLength(4);
            // system_health is the shell's cached heartbeat here (#804), not a Home read.
            expect(state.calls.filter(call => ['admin_list_tokens', 'bank_consolidate'].includes(call.tool))).toHaveLength(0);
            expect(await page.evaluate(() => window.__visualQaXss)).toBe(0);
            return;
        }
        const cardCount = width === 1440 ? 6 : width === 768 ? 4 : 2;
        await expect(page.locator('#dashRecentSpaces article')).toHaveCount(cardCount);
        await expect(page.locator('#dashActive')).toHaveCount(0);
        await expect(autoRefreshControl(page)).not.toBeChecked();
        await expect(page.locator('#dashTokensTile')).toHaveCount(0);
        const initialReads = state.calls.length;
        expect(state.calls.filter(call => call.tool === 'space_list')).toHaveLength(1);
        expect(state.calls.filter(call => call.tool === 'bank_consolidation_queues'), 'no live read while nothing is active').toHaveLength(0);
        await page.clock.runFor(30001);
        expect(state.calls).toHaveLength(initialReads);
        await expect(page.locator('.dash-notes, #dashNoteSpace, #dashNotesPanel')).toHaveCount(0);
        await autoRefreshControl(page).check();
        const job = { job_id: 'home-live', space_id: 'space-01', status: 'running', scope_label: 'Agent: research-agent',
            requested_by: 'research-agent', started_at: '2026-09-29T08:01:00Z', polling: { recommended: false },
            progress: { phase: 'batch_running', batch_size: 3, notes_done: 3, notes_total: 12, batches_done: 1, batches_total: 4, current_batch: 2 } };
        state.jobs = [job];
        // #1458/#1459: even with active work the Home cycle reads nothing; no live lookup, no strip, no statistics.
        await state.advance(15001);
        await expect(page.locator('#dashActive')).toHaveCount(0);
        await expect(page.locator('#dashKpis')).toHaveCount(0);
        await expect(page.locator('#dashRecentSpaces article')).toHaveCount(cardCount);
        await page.locator('.content').evaluate(el => { el.scrollTop = 0; });
        expect(await page.locator('.content').evaluate(el => el.scrollWidth <= el.clientWidth + 1)).toBe(true);
        const tileLink = page.locator('#dashRecentSpaces article').first().getByRole('link', { name: 'space-01', exact: true });
        await tileLink.focus();
        const scrollTop = await page.locator('.content').evaluate(el => { el.scrollTop = Math.min(450, el.scrollHeight - el.clientHeight); return el.scrollTop; });
        await page.evaluate(() => { window.__homeCard = document.querySelector('#dashRecentSpaces article'); });
        state.jobs = [{ ...job, progress: { ...job.progress, notes_done: 6, batches_done: 2, current_batch: 3 } }];
        await state.advance(15001);
        await expect(tileLink).toBeFocused();
        expect(await page.locator('.content').evaluate(el => el.scrollTop)).toBe(scrollTop);
        expect(await page.evaluate(() => !!window.__homeCard && window.__homeCard === document.querySelector('#dashRecentSpaces article'))).toBe(true);
        state.jobs = [{ ...job, status: 'succeeded', finished_at: '2026-09-29T08:05:00Z', result: { notes_total: 12, notes_processed: 12 } }];
        await state.advance(60001);
        await expect(page.locator('#dashRecentSpaces article')).toHaveCount(cardCount);
        await page.locator('.content').evaluate(el => { el.scrollTop = 0; });
        expect(await page.locator('.content').evaluate(el => el.scrollWidth <= el.clientWidth + 1)).toBe(true);
        await page.screenshot({ path: testInfo.outputPath(`portal-home-${width}.png`), fullPage: true });
        expect(state.calls.filter(call => call.tool === 'bank_consolidation_queues'), 'Home never reads the live queues').toHaveLength(0);
        expect(state.calls.filter(call => call.tool === 'space_activity_operations'), 'Home never reads the operation page').toHaveLength(0);
        expect(state.calls.filter(call => call.tool === 'space_activity_summary'), 'Home never reads the summary (#1459)').toHaveLength(0);
        expect(state.calls.filter(call => call.tool === 'space_list').every(call => call.arguments.include_counts === false)).toBe(true);
        expect(state.calls.filter(call => call.tool === 'space_list'), 'timers never re-read the inventory').toHaveLength(1);
        await expect(page.locator('[data-action="dash-next-page"]')).toHaveCount(0);
        expect(state.calls.filter(call => ['admin_list_tokens', 'system_health', 'bank_consolidate'].includes(call.tool))).toHaveLength(0);
        expect(await page.evaluate(() => window.__visualQaXss)).toBe(0);
    });
}

// #600: the real shared controller owns only the Memory tier being read.
for (const [path, tool, selector] of [
    // Space V2 (#1584) reads React Memory through its own space-base controller,
    // never the shared PortalRefresh controller these two rows prove (#600); it
    // reads once on entry, even in a hidden tab (reported on #1600).
    ...(REACT_ENTRY ? [] : [
        ['spaces/demo/memory/short', 'live_read', '#sdShortCount'],
        ['spaces/demo/memory/mid', 'bank_read', '#sdBankMarkdown h1'],
    ]),
    // The #1560 React Home paints its charts where the legacy Home had its recent-space card.
    ['dashboard', 'space_list', REACT_ENTRY ? '.hm-home-charts' : '#dashCardScope'],
    ['analytics', 'space_activity_summary', '#dashKpis'],
    ['consolidation', 'bank_consolidation_queues', '#consolLanes'],
]) {
    test(`Portal initial read survives hidden-to-visible with Auto-refresh off: ${path}`, async ({ page }) => {
        // Headless tabs do not reliably change OS visibility. Exercise the real
        // bundle's visibility event with a controlled document.hidden value.
        await page.addInitScript(() => {
            window.__hidden612 = true;
            Object.defineProperty(document, 'hidden', { get: () => window.__hidden612 });
        });
        const state = await routeConsole(page);
        await page.goto(`${ORIGIN}/#/${path}`);
        await expect.poll(() => page.evaluate(() => PortalRefresh.state().available)).toBe(true);
        await expect(autoRefreshControl(page)).not.toBeChecked();
        expect(state.calls.filter(req => req.tool === tool)).toHaveLength(0);
        await page.evaluate(() => { window.__hidden612 = false; document.dispatchEvent(new Event('visibilitychange')); });
        await expect.poll(() => state.calls.filter(req => req.tool === tool).length).toBe(1);
        await expect(page.locator(selector)).not.toBeEmpty();
        await expect.poll(() => page.evaluate(() => PortalRefresh.state().busy)).toBe(false);
        await page.evaluate(() => { window.__hidden612 = true; document.dispatchEvent(new Event('visibilitychange')); window.__hidden612 = false; document.dispatchEvent(new Event('visibilitychange')); });
        expect(state.calls.filter(req => req.tool === tool)).toHaveLength(1);
    });
}

test('Portal Memory: current MID index button reflects its pending mutation', async ({ page }) => {
        test.skip(REACT_ENTRY, "Historical Space presentation; assertions retained on legacy, React behavior qualified by accepted SV child suites and admin_space_switch_1520");
    await routeConsole(page);
    let finish;
    await page.route('**/api/tool', route => {
        if (route.request().postDataJSON().tool !== 'graph_push') return route.fallback();
        return new Promise(resolve => { finish = async () => { await json(route, { status: 'ok', pushed: 1, errors: 0 }); resolve(); }; });
    });
    await page.goto(`${ORIGIN}/#/spaces/demo/memory/mid`);
    await expect(page.locator('#sdBankMarkdown h1')).toBeVisible();
    const button = page.locator('#sdTierPanel [data-action="sd-confirm-graph-push"]');
    await button.click();
    await page.locator('#modalConfirmBtn').click();
    await expect.poll(() => typeof finish).toBe('function');
    await expect(button).toBeDisabled();
    await finish();
    await expect(button).toBeEnabled();
});

async function screenshotMemoryRegion(page, selector, outputPath) {
    await page.locator(selector).evaluate(el => {
        const content = document.querySelector('.content');
        content.scrollTop += el.getBoundingClientRect().top - content.getBoundingClientRect().top - 16;
    });
    await page.screenshot({ path: outputPath });
}

// #781 joint Memory: narrow layouts show one panel behind the SHORT/MID switch
// and keep SHORT filters behind a disclosure; wide layouts show everything.
async function showMemoryPanel(page, tier) {
    const button = tierToggle(page, tier);
    if (await button.isVisible()) await button.click();
    await expect(page.locator(tier === 'short' ? '#sdShortPanel' : '#sdMidPanel')).toBeVisible();
}

async function showMemoryFilters(page) {
    const toggle = page.locator(FILTERS_TOGGLE);
    if (await toggle.isVisible() && await toggle.getAttribute('aria-expanded') !== 'true') await toggle.click();
    await expect(page.locator('#sdShortAgent')).toBeVisible();
}

async function portalMemoryFixture(page) {
    const state = await routeConsole(page);
    const filenames = ['activeContext.md', 'progress.md', ...Array.from({ length: 10 }, (_, i) => `chapter-${i + 1}.md`)];
    state.files = filenames.map(filename => ({ filename, size: 2400, last_modified: '2026-09-28T12:00:00Z' }));
    state.lastConsolidation = '2026-09-27T10:00:00Z';
    state.notes = [
        { filename: 'recent.md', timestamp: '2026-09-29T12:00:00Z', agent: 'research-agent', category: 'observation', tags: ['source'],
            content: 'Keep `it\'s "literal" <code>` and <img src=x onerror="window.__visualQaXss=1"> as text.\nSecond source line.' },
        ...Array.from({ length: 8 }, (_, i) => ({ filename: `older-${i}.md`, timestamp: '2026-09-28T12:00:00Z', agent: 'other-agent', category: 'decision', content: `Retained note ${i}\n` + 'Reading context.\n'.repeat(8) })),
        { filename: 'undated.md', agent: 'research-agent', category: 'observation', content: 'Undated source stays undated.' },
    ];
    state.contents = new Map(filenames.map(filename => [filename, `# ${filename}\n\n` + Array.from({ length: 50 }, (_, i) => `Paragraph ${i}: stable reading context for this selected document.`).join('\n\n')]));
    state.readError = false;
    await page.route('**/api/tool', route => {
        const req = route.request().postDataJSON();
        if (!['space_info', 'live_read', 'bank_list', 'bank_read'].includes(req.tool)) return route.fallback();
        state.calls.push(req);
        if (req.tool === 'space_info') return json(route, { ...spaceInfo(), last_consolidation: state.lastConsolidation });
        if (req.tool === 'live_read') {
            const { agent, category, since, limit } = req.arguments;
            const matched = state.notes.filter(note => (!agent || note.agent === agent) && (!category || note.category === category)
                && (!since || (Number.isFinite(Date.parse(note.timestamp)) && Date.parse(note.timestamp) >= Date.parse(since))));
            const notes = matched.slice(0, limit);
            return json(route, { status: 'ok', notes, total: notes.length, has_more: matched.length > limit });
        }
        if (req.tool === 'bank_list') return json(route, { status: 'ok', files: state.files, file_count: state.files.length });
        if (state.readError) return json(route, { status: 'error', message: 'Selected file temporarily unavailable' });
        return json(route, { status: 'ok', filename: req.arguments.filename, content: state.contents.get(req.arguments.filename), size: 2400 });
    });
    state.tick = async (expectedTools, duration = 15001) => {
        const start = state.calls.length;
        await page.clock.runFor(duration);
        await expect.poll(() => state.calls.slice(start).map(req => req.tool).sort()).toEqual([...expectedTools].sort());
        await expect.poll(() => page.evaluate(() => PortalRefresh.state().busy)).toBe(false);
        return state.calls.slice(start);
    };
    return state;
}

for (const viewport of [{ width: 1440, height: 900 }, { width: 768, height: 1024 }, { width: 390, height: 844 }]) {
    test(`Portal Memory: SHORT feed and selected MID remain readable through refresh at ${viewport.width}px`, async ({ page }, testInfo) => {
        test.skip(REACT_ENTRY, "Historical Space presentation; assertions retained on legacy, React behavior qualified by accepted SV child suites and admin_space_switch_1520");
        await page.setViewportSize(viewport);
        await page.emulateMedia({ reducedMotion: 'reduce' });
        await page.clock.install();
        const state = await portalMemoryFixture(page);
        await page.goto(`${ORIGIN}/#/spaces/demo/memory/short`);
        await expect(page.locator('#sdShortBody article[data-note-id]')).toHaveCount(10);
        await expect(page.locator('#sdShortBody section[data-day]')).toHaveCount(3);
        await expect(page.locator('#sdShortSince')).toHaveValue('');
        await expect(page.locator('#sdShortAgent')).toHaveValue('');
        await expect(page.locator('#sdShortCount')).toContainText('10');
        await expect(page.locator('#sdShortBound')).toContainText('10 returned notes');
        await expect(page.locator('#sdShortBound')).not.toContainText('more notes');
        await expect(page.locator(`#sdShortBody ${NOTE_CONTENT} code`)).toHaveText('it\'s "literal" <code>');
        await expect(page.locator('#sdShortBody')).toContainText('<img src=x onerror="window.__visualQaXss=1">');
        await expect(page.locator('#sdShortBody img, #sdShortBody [data-action]')).toHaveCount(0);
        await expect(autoRefreshControl(page)).not.toBeChecked();
        const initialReads = state.calls.length;
        await page.clock.runFor(30001);
        expect(state.calls).toHaveLength(initialReads);
        const retainedNote = page.locator('#sdShortBody article[data-note-id="recent.md"]');
        await retainedNote.evaluate(el => { window.__memoryNote = el; window.__memoryCode = el.querySelector('code'); });
        await showMemoryFilters(page);
        await page.locator('#sdShortAgent').fill('unapplied-agent');
        await autoRefreshControl(page).check();
        await page.locator('#sdShortAgent').focus();
        const shortScroll = await page.locator('#sdShortBody').evaluate(el => { el.scrollTop = 400; return el.scrollTop; });
        expect(shortScroll).toBeGreaterThan(0);
        // The note being read keeps its place when later notes arrive above it (#1197 R1 F1).
        const reading = await page.locator('#sdShortBody').evaluate(body => {
            const top = body.getBoundingClientRect().top;
            const note = [...body.querySelectorAll('[data-note-id]')].find(item => item.getBoundingClientRect().bottom > top);
            return { id: note.dataset.noteId, offset: note.getBoundingClientRect().top - top };
        });
        state.notes.unshift({ filename: 'new.md', timestamp: '2026-09-29T13:00:00Z', agent: 'research-agent', category: 'progress', content: 'A genuinely later returned note.' });
        const shortTick = await state.tick(['live_read', 'bank_list', 'bank_read', 'space_info']);
        expect(shortTick.find(req => req.tool === 'live_read').arguments).toMatchObject({ space_id: 'demo', limit: 50, agent: '', category: '', since: '' });
        await expect(page.locator('#sdShortAgent')).toHaveValue('unapplied-agent');
        await expect(page.locator('#sdShortAgent')).toBeFocused();
        expect(await page.evaluate(() => window.__memoryNote === document.querySelector('#sdShortBody article[data-note-id="recent.md"]'))).toBe(true);
        expect(await page.locator('#sdShortBody').evaluate(el => el.scrollTop)).toBeGreaterThanOrEqual(shortScroll);
        const readingAfter = await page.locator('#sdShortBody').evaluate((body, id) => body.querySelector(`[data-note-id="${CSS.escape(id)}"]`).getBoundingClientRect().top - body.getBoundingClientRect().top, reading.id);
        expect(Math.abs(readingAfter - reading.offset), 'the visible note keeps its offset').toBeLessThanOrEqual(1);
        await expect(page.locator('#sdShortBody article[data-note-id="new.md"]')).toContainText('New');
        expect(await page.evaluate(() => window.__memoryCode === document.querySelector('#sdShortBody article[data-note-id="recent.md"] code'))).toBe(true);
        const selection = await retainedNote.locator('code').evaluate(el => {
            const range = document.createRange(); range.selectNodeContents(el);
            const selected = window.getSelection(); selected.removeAllRanges(); selected.addRange(range);
            return selected.toString();
        });
        await state.tick(['live_read', 'bank_list', 'bank_read', 'space_info']);
        expect(await page.evaluate(() => window.getSelection().toString())).toBe(selection);
        expect(await page.evaluate(() => window.__memoryCode === document.querySelector('#sdShortBody article[data-note-id="recent.md"] code'))).toBe(true);
        await page.locator('#sdShortAgent').fill('');
        await page.locator('.content').evaluate(el => { el.scrollTop = 0; });
        expect(await page.locator('.content').evaluate(el => el.scrollWidth <= el.clientWidth + 1)).toBe(true);
        await page.locator('#sdShortBody').evaluate(el => { el.scrollTop = 0; });
        await screenshotMemoryRegion(page, '#sdShortFreshness', testInfo.outputPath(`portal-short-${viewport.width}.png`));
        await page.locator('#sdShortAgent').fill('research-agent');
        await selectShortCategory(page, 'observation');
        await page.locator('#sdShortSince').fill('2026-09-28T10:00');
        await page.locator('[data-action="sd-apply-short-filters"]').click();
        const since = await page.evaluate(() => new Date('2026-09-28T10:00').toISOString());
        await expect.poll(() => state.calls.filter(req => req.tool === 'live_read').at(-1).arguments).toMatchObject({ agent: 'research-agent', category: 'observation', since });
        await expect(page.locator('#sdShortBody article[data-note-id]')).toHaveCount(1);
        await expect(page.locator('#sdShortBody article[data-note-id="recent.md"]')).toBeVisible();
        await expect.poll(() => page.evaluate(() => PortalRefresh.state().busy)).toBe(false);

        await showMemoryPanel(page, 'mid');
        const tabs = page.getByRole('tablist', { name: 'Memory Bank files', exact: true });
        await expect(tabs.getByRole('tab')).toHaveCount(12);
        await tabs.getByRole('tab', { name: 'chapter-10.md', exact: true }).click();
        await expect(page.locator('#sdBankMarkdown h1')).toHaveText('chapter-10.md');
        await tabs.getByRole('tab', { name: 'progress.md', exact: true }).click();
        await expect(page.locator('#sdBankMarkdown h1')).toHaveText('progress.md');
        await expect(page.locator('#sdLastConsolidation [title^="2026-09-27T10:00:00Z"]')).toBeVisible();
        await expect(page.locator('#sdBankFileMeta [title^="2026-09-28T12:00:00Z"]')).toBeVisible();
        const reader = page.locator('#sdBankPreview');
        await reader.focus();
        const midScroll = await reader.evaluate(el => { window.__memoryReader = el; window.__memoryMarkdown = document.getElementById('sdBankMarkdown').firstElementChild; el.scrollTop = 310; return el.scrollTop; });
        expect(midScroll).toBeGreaterThan(0);
        await state.tick(['live_read', 'bank_list', 'bank_read', 'space_info']);
        await expect(reader).toBeFocused();
        expect(await reader.evaluate(el => el.scrollTop)).toBe(midScroll);
        expect(await page.evaluate(() => window.__memoryMarkdown === document.getElementById('sdBankMarkdown').firstElementChild)).toBe(true);
        const selectedTab = tabs.getByRole('tab', { name: 'progress.md', exact: true });
        await selectedTab.focus();
        state.files = [...state.files].reverse();
        await state.tick(['live_read', 'bank_list', 'bank_read', 'space_info']);
        await expect(selectedTab).toBeFocused();
        await expect(selectedTab).toHaveAttribute('aria-selected', 'true');
        expect(await page.evaluate(() => window.__memoryMarkdown === document.getElementById('sdBankMarkdown').firstElementChild)).toBe(true);
        await reader.focus();
        expect(await reader.evaluate(el => el.scrollTop)).toBe(midScroll);
        state.files = state.files.map(file => file.filename === 'progress.md' ? { ...file, last_modified: '2026-09-29T14:00:00Z' } : file);
        state.contents.set('progress.md', state.contents.get('progress.md').replace('# progress.md', '# Same filename, updated content'));
        state.lastConsolidation = '2026-09-29T13:30:00Z';
        const midTick = await state.tick(['live_read', 'bank_list', 'bank_read', 'space_info']);
        expect(midTick.find(req => req.tool === 'bank_read').arguments.filename).toBe('progress.md');
        await expect(page.locator('#sdBankMarkdown h1')).toHaveText('Same filename, updated content');
        await expect(tabs.getByRole('tab', { name: 'progress.md', exact: true })).toHaveAttribute('aria-selected', 'true');
        await expect(reader).toBeFocused();
        expect(await reader.evaluate(el => el.scrollTop)).toBe(midScroll);
        expect(await page.evaluate(() => window.__memoryReader === document.getElementById('sdBankPreview'))).toBe(true);
        await expect(page.locator('#sdLastConsolidation [title^="2026-09-29T13:30:00Z"]')).toBeVisible();
        await expect(page.locator('#sdBankFileMeta [title^="2026-09-29T14:00:00Z"]')).toBeVisible();
        const fileFreshness = await page.locator('#sdMidFileFreshness').textContent();
        state.readError = true;
        await state.tick(['live_read', 'bank_list', 'bank_read', 'space_info']);
        await expect(page.locator('#sdMidFileFreshness')).toContainText('Selected file temporarily unavailable');
        await expect(page.locator('#sdMidFileFreshness')).toContainText(fileFreshness.trim());
        await expect(page.locator('#sdBankMarkdown h1')).toHaveText('Same filename, updated content');
        await expect(reader).toBeFocused();
        expect(await reader.evaluate(el => el.scrollTop)).toBe(midScroll);
        await autoRefreshControl(page).uncheck();
        await reader.evaluate(el => { el.scrollTop = 0; });
        await page.locator('.content').evaluate(el => { el.scrollTop = 0; });
        expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
        expect(await page.locator('.content').evaluate(el => el.scrollWidth <= el.clientWidth + 1)).toBe(true);
        await screenshotMemoryRegion(page, '#sdMidBody', testInfo.outputPath(`portal-mid-${viewport.width}.png`));

        state.notes = []; state.files = []; state.readError = false;
        await page.locator('#portalRefresh').click();
        await showMemoryPanel(page, 'short');
        await expect(page.locator('#sdShortBody article')).toHaveCount(0);
        await expect(page.locator('#sdShortBody')).toContainText('No notes');
        await showMemoryPanel(page, 'mid');
        await expect(page.locator('#sdFileTabs [role="tab"]')).toHaveCount(0);
        await expect(page.locator('#sdMidBody')).toContainText('No bank files');
        await screenshotMemoryRegion(page, '#sdTierPanel', testInfo.outputPath(`portal-memory-empty-${viewport.width}.png`));
        expect(state.calls.filter(req => ['system_health', 'graph_status', 'bank_consolidation_queues', 'space_list', 'admin_list_tokens', 'bank_consolidate'].includes(req.tool))).toHaveLength(0);
        expect(await page.evaluate(() => window.__visualQaXss)).toBe(0);
    });
}

async function portalLongFixture(page) {
    const state = await routeConsole(page, { permissions: ['read', 'write'] });
    state.yaml = 'name: example\nversion: "1.0"\ndescription: \'<img src=x onerror="window.__visualQaXss=1">\'\n' + Array.from({ length: 25 }, (_, i) => `# Definition line ${i + 1}`).join('\n');
    state.content = 'Source text <img src=x onerror="window.__visualQaXss=1"> & literal `code`\n' + Array.from({ length: 60 }, (_, i) => `Evidence paragraph ${i + 1}: the text stays bound to its source.`).join('\n');
    state.documents = Array.from({ length: 51 }, (_, i) => ({
        document_id: `doc-${i + 1}`, filename: `source-${i + 1}.txt`, source_path: `research/source-${i + 1}.txt`,
        ingestion_status: 'succeeded', size_bytes: 4096, text_length: 2048, chunk_count: 3, content_type: 'text/plain',
        sha256: 'a'.repeat(64), source_modified_at: '2026-09-28T10:00:00Z', ingested_at: '2026-09-29T12:00:00Z',
    }));
    state.jobs = Array.from({ length: 51 }, (_, i) => ({
        job_id: `ingest-${i + 1}`, status: i === 0 ? 'running' : 'succeeded', filename: `source-${i + 1}.txt`,
        source_path: `research/source-${i + 1}.txt`, batch_id: 'batch-demo', current_step: i === 0 ? 'extracting' : 'complete',
        progress_percent: i === 0 ? 40 : 100, created_entities: i === 0 ? 2 : 8, created_relations: 3,
        created_at: '2026-09-29T12:00:00Z', updated_at: '2026-09-29T12:00:10Z', polling: { recommended: false },
        ...(i ? { finished_at: '2026-09-29T12:01:00Z' } : {}),
    }));
    state.hiddenActive = false;
    state.cancelled = false;
    state.cancels = [];
    await page.route('**/api/tool', route => {
        const req = route.request().postDataJSON(), args = req.arguments;
        if (!['graph_status', 'ontology_list', 'ontology_get', 'ontology_validate', 'long_document_list', 'long_document_get', 'long_ingest_list', 'long_ingest_status', 'long_ingest_cancel'].includes(req.tool)) return route.fallback();
        state.calls.push(req);
        if (req.tool === 'graph_status') return json(route, { ...graphStatus(args.include_graph === true), config: { ontology: 'configured-not-in-catalogue' } });
        if (req.tool === 'ontology_list') return json(route, { status: 'ok', count: 1, ontologies: [{ name: 'example', version: '1.0', description: '<img src=x onerror="window.__visualQaXss=1">', entity_types_count: 2, relation_types_count: 1 }] });
        if (req.tool === 'ontology_get') return json(route, { status: 'ok', name: 'example', version: '1.0', entity_types_count: 2, relation_types_count: 1, content: state.yaml });
        if (req.tool === 'ontology_validate') return json(route, { status: 'ok', valid: true, errors: [], entity_types_count: 2, relation_types_count: 1 });
        if (req.tool === 'long_document_list') {
            if (state.documentsError) return json(route, { status: 'error', message: 'Document catalogue temporarily unavailable' });
            const docs = state.documents.filter(d => (!args.status || d.ingestion_status === args.status) && (!args.query || (d.filename + d.source_path).includes(args.query)));
            return json(route, { status: 'ok', space_id: 'demo', documents: docs.slice(args.offset || 0, (args.offset || 0) + args.limit), count: Math.min(args.limit, Math.max(0, docs.length - (args.offset || 0))), total_count: docs.length, limit: args.limit, offset: args.offset || 0, partial: true, warnings: ['Synthetic retained catalogue warning'] });
        }
        if (req.tool === 'long_document_get') {
            const document = state.documents.find(d => d.document_id === args.document_id || d.source_path === args.source_path);
            return json(route, { status: 'ok', document, ...(args.include_content ? { content: state.content, content_format: 'text', content_note: 'Original text' } : {}) });
        }
        if (req.tool === 'long_ingest_list') {
            let jobs = state.hiddenActive ? state.jobs.slice(1) : state.jobs;
            jobs = jobs.filter(j => (!args.status || j.status === args.status) && (!args.batch_id || j.batch_id === args.batch_id));
            return json(route, { status: 'ok', jobs: jobs.slice(args.offset || 0, (args.offset || 0) + args.limit), total: jobs.length, count: Math.min(args.limit, Math.max(0, jobs.length - (args.offset || 0))), limit: args.limit, offset: args.offset || 0, guarantee: 'best_effort_in_process', polling: { recommended: false } });
        }
        if (req.tool === 'long_ingest_status') return json(route, { ...state.jobs[0], ...(state.cancelled ? { status: 'cancelled', current_step: 'cancelled', finished_at: '2026-09-29T12:02:00Z' } : {}) });
        state.cancels.push(args);
        return json(route, { status: 'cancelling', job_id: args.job_id, message: 'Cancellation requested at the next phase boundary.' });
    });
    return state;
}

// #614 R1: Graph pagination is external data, including numeric-looking fields.
for (const [panel, tool, selector, rowsKey, totalKey] of [
    ['documents', 'long_document_list', '#sdDocumentsPage', 'documents', 'total_count'],
    ['jobs', 'long_ingest_list', '#sdIngestPage', 'jobs', 'total'],
]) {
    test(`Portal LONG: pagination rejects hostile and missing values in ${panel}`, async ({ page }) => {
        test.skip(REACT_ENTRY, "Historical Space presentation; assertions retained on legacy, React behavior qualified by accepted SV child suites and admin_space_switch_1520");
        const state = await portalLongFixture(page);
        const hostile = '<b data-pagination-injection>spoof</b>';
        let payload = { offset: hostile, count: 1, [totalKey]: 1 }, reads = 0;
        await page.route('**/api/tool', route => {
            if (route.request().postDataJSON().tool !== tool) return route.fallback();
            reads++;
            return json(route, { status: 'ok', [rowsKey]: [{ ...state[rowsKey][0], filename: `pagination-probe-${reads}` }], ...payload });
        });
        await page.goto(`${ORIGIN}/#/spaces/demo/long/${panel}`);
        await expect(page.locator(selector)).not.toBeEmpty();
        await expect(page.locator('[data-pagination-injection]')).toHaveCount(0);
        await expect(page.locator(selector)).toContainText('Pagination unavailable');
        for (const invalid of [
            { offset: 0, count: hostile, [totalKey]: 1 },
            { [totalKey]: 1 },
            { offset: -1, count: 1, [totalKey]: 1 },
            { offset: Number.MAX_SAFE_INTEGER, count: 2, [totalKey]: 1 },
        ]) {
            payload = invalid;
            const before = reads;
            await page.locator('[data-action="sd-long-refresh"]').click();
            await expect.poll(() => reads).toBe(before + 1);
            await expect(page.locator(panel === 'documents' ? '#sdDocumentsList' : '#sdIngestList')).toContainText(`pagination-probe-${before + 1}`);
            await expect.poll(() => page.evaluate(() => PortalRefresh.state().busy)).toBe(false);
            await expect(page.locator(selector)).toContainText('Pagination unavailable');
            await expect(page.locator('[data-pagination-injection]')).toHaveCount(0);
            await expect(page.locator(selector)).not.toContainText('NaN');
        }
        payload = { offset: 0, count: 1, [totalKey]: hostile };
        await page.locator('[data-action="sd-long-refresh"]').click();
        await expect(page.locator(selector)).toHaveText('1–1 / —');
        await expect(page.locator('[data-pagination-injection]')).toHaveCount(0);
        payload = { offset: 0, count: 1, [totalKey]: 1 };
        await page.locator('[data-action="sd-long-refresh"]').click();
        await expect(page.locator(selector)).toHaveText('1–1 / 1');
    });
}

// #458: LONG panels must keep their reads and displayed evidence separate.
for (const width of [1440, 768, 390]) {
    test(`Portal LONG: distinct readers, explicit content and bounded job follow at ${width}px`, async ({ page }, testInfo) => {
        test.skip(REACT_ENTRY, "Historical Space presentation; assertions retained on legacy, React behavior qualified by accepted SV child suites and admin_space_switch_1520");
        await page.setViewportSize({ width, height: width === 768 ? 1024 : 900 });
        await page.clock.install();
        const state = await portalLongFixture(page);
        const calls = tool => state.calls.filter(call => call.tool === tool);
        // #1693: LONG keeps overview, ontology, graph and pending files; Documents owns the catalogue, jobs, graph and status.
        const tabs = page.getByRole('tablist', { name: 'Long memory panels' });
        const docTabs = page.getByRole('tablist', { name: 'Documents panels' });
        const action = name => page.locator(`[data-action="${name}"]`);
        const capture = async (name, selector = '#sdLongTabs', inner = null) => {
            await page.locator(selector).evaluate((el, inner) => {
                const content = document.querySelector('.content');
                content.scrollTop += el.getBoundingClientRect().top - content.getBoundingClientRect().top - 12;
                if (inner) el.scrollTop += el.querySelector(inner).getBoundingClientRect().top - el.getBoundingClientRect().top - 20;
            }, inner);
            expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1 && document.querySelector('.content').scrollWidth <= document.querySelector('.content').clientWidth + 1)).toBe(true);
            await page.screenshot({ path: testInfo.outputPath(`portal-long-${name}-${width}.png`) });
        };
        await page.goto(`${ORIGIN}/#/spaces/demo/long/overview`);
        await expect(tabs).toBeVisible();
        await expect(tabs.getByRole('tab')).toHaveText(['Overview', 'Ontology', 'Graph', 'Pending files']);
        await expect(page.locator('#sdLongSnapshot')).not.toBeEmpty();
        expect(calls('graph_status').map(call => call.arguments.include_graph)).toEqual([false]);
        expect(calls('graph_status')[0].arguments.archive, 'LONG reads the Memory Vault').toBe(true);
        for (const tab of await tabs.getByRole('tab').all()) {
            expect(await tab.evaluate(el => el.scrollWidth <= el.clientWidth + 1), 'Each LONG tab must fit its own label without overlapping another tab').toBe(true);
        }
        await expect(page.locator('#portalAutoControl')).toBeHidden();
        await capture('overview');

        await tabs.getByRole('tab', { name: 'Overview', exact: true }).focus();
        await page.keyboard.press('ArrowRight');
        await expect(tabs.getByRole('tab', { name: 'Ontology', exact: true })).toBeFocused();
        expect(calls('ontology_list')).toHaveLength(0);
        await page.keyboard.press('Enter');
        await expect(page).toHaveURL(/\/long\/ontology$/);
        await expect(page.locator('#sdOntologyDefinition')).toContainText('example');
        expect(calls('ontology_list')).toHaveLength(0);
        expect(calls('ontology_get').map(call => call.arguments)).toEqual([{ space_id: 'demo', scope: 'document' }]);
        await page.getByText('Complete YAML', { exact: true }).click();
        await expect(page.locator('#sdOntologyDefinition pre')).toHaveText(state.yaml);
        await expect(page.locator('#sdOntologyDefinition img')).toHaveCount(0);
        await expect(action('sd-ontology-validate')).toHaveCount(0);
        expect(calls('ontology_validate')).toHaveLength(0);
        await capture('ontology', '#sdOntologyDefinition');

        await page.evaluate(() => { location.hash = '#/spaces/demo/documents'; });
        await expect(docTabs.getByRole('tab')).toHaveText(['Catalogue', 'Ingestion jobs', 'Graph', 'Status']);
        await expect(page.locator('#sdDocumentsPage')).toHaveText('1–50 / 51');
        expect(calls('long_document_get')).toHaveLength(0);
        await page.locator('[data-action="sd-documents-page"][data-step="1"]').click();
        await expect(page.locator('#sdDocumentsPage')).toHaveText('51–51 / 51');
        await expect(page.locator('#sdDocumentsList')).toContainText('source-51.txt');
        expect(calls('long_document_list').at(-1).arguments.offset).toBe(50);
        await page.locator('[data-action="sd-documents-page"][data-step="-1"]').click();
        await expect(page.locator('#sdDocumentsPage')).toHaveText('1–50 / 51');
        await page.locator('#sdDocumentQuery').fill('source-51');
        await action('sd-long-refresh').click();
        await expect(page.locator('#sdDocumentsPage')).toHaveText('1–50 / 51');
        expect(calls('long_document_list').at(-1).arguments.query || '').toBe('');
        await action('sd-documents-apply').click();
        await expect(page.locator('#sdDocumentsPage')).toHaveText('1–1 / 1');
        expect(calls('long_document_list').at(-1).arguments).toMatchObject({ space_id: 'demo', limit: 50, offset: 0, query: 'source-51' });
        await expect(page.locator('#sdDocumentsList')).toContainText('Synthetic retained catalogue warning');
        await action('sd-document-inspect').click();
        await expect(page.locator('#sdDocumentDetail')).toContainText('doc-51');
        await expect(page.locator('#sdDocumentDetail')).toContainText('Source modified');
        await expect(page.locator('#sdDocumentDetail')).toContainText('Ingested');
        expect(calls('long_document_get').map(call => call.arguments)).toEqual([{ space_id: 'demo', document_id: 'doc-51', include_content: false }]);
        await action('sd-document-content').click();
        await expect(page.locator('#sdDocumentDetail pre')).toHaveText(state.content);
        await expect(page.locator('#sdDocumentDetail img')).toHaveCount(0);
        expect(calls('long_document_get').at(-1).arguments).toEqual({ space_id: 'demo', document_id: 'doc-51', include_content: true });
        // The React drawer scrolls the retained text itself rather than the detail.
        const scroller = REACT_ENTRY ? '#sdDocumentDetail pre' : '#sdDocumentDetail';
        await page.locator('#sdDocumentDetail').evaluate((el, scroller) => {
            el.focus(); document.querySelector(scroller).scrollTop = 90; window.__longReader = el; window.__longText = el.querySelector('pre');
            const range = document.createRange(); range.setStart(window.__longText.firstChild, 0); range.setEnd(window.__longText.firstChild, 11);
            const selection = getSelection(); selection.removeAllRanges(); selection.addRange(range);
        }, scroller);
        expect(await page.locator(scroller).evaluate(el => el.scrollTop)).toBe(90);
        const docReads = calls('long_document_get').length;
        await page.clock.runFor(60001);
        expect(calls('long_document_get')).toHaveLength(docReads);
        state.documentsError = true;
        await action('sd-long-refresh').evaluate(el => el.click());
        await expect(page.locator('#sdDocumentsFreshness')).toContainText('temporarily unavailable');
        await expect(page.locator('#sdDocumentDetail')).toBeFocused();
        expect(await page.evaluate(() => window.__longReader === document.querySelector('#sdDocumentDetail') && window.__longText === document.querySelector('#sdDocumentDetail pre') && getSelection().toString() === 'Source text')).toBe(true);
        expect(await page.locator(scroller).evaluate(el => el.scrollTop)).toBe(90);
        state.documentsError = false;
        await capture('documents', '#sdDocumentDetail', '.sd-long-content');

        // #629's narrow inspector is now a focused shared dialog (in React a
        // drawer at every width). Close it before activating another LONG tab
        // and prove row focus restoration.
        if (REACT_ENTRY || width < 1200) {
            await page.keyboard.press('Escape');
            await expect(action('sd-document-inspect')).toBeFocused();
        }

        await docTabs.getByRole('tab', { name: 'Ingestion jobs', exact: true }).click();
        await expect(page.locator('#sdIngestPage')).toHaveText('1–50 / 51');
        await expect(autoRefreshControl(page)).not.toBeChecked();
        const offReads = calls('long_ingest_list').length;
        await page.clock.runFor(60001);
        expect(calls('long_ingest_list')).toHaveLength(offReads);
        await page.locator('[data-action="sd-ingest-page"][data-step="1"]').click();
        await expect(page.locator('#sdIngestPage')).toHaveText('51–51 / 51');
        await expect(page.locator('#sdIngestList')).toContainText('source-51.txt');
        // React: the status filter is a DS Select (admin_ingestions_632 selectStatus).
        if (REACT_ENTRY) {
            await page.locator('#sdIngestStatus').click();
            await page.getByRole('listbox').getByRole('option', { name: 'Running', exact: true }).click();
        } else await page.locator('#sdIngestStatus').selectOption('running');
        await page.locator('#sdIngestBatch').fill('batch-demo');
        await action('sd-ingest-apply').click();
        await expect(page.locator('#sdIngestPage')).toHaveText('1–1 / 1');
        await action('sd-ingest-inspect').click();
        await expect(page.locator('#sdIngestDetail')).toContainText('40%');
        expect(calls('long_ingest_status')).toHaveLength(0);
        await capture('jobs', '#sdIngestDetail');
        await page.locator('#sdIngestBatch').fill('unapplied-draft');
        await autoRefreshControl(page).check();
        await page.locator('#sdIngestDetail').evaluate(el => { el.focus(); window.__ingestReader = el; window.__ingestProgress = el.querySelector('progress'); });
        const beforeTick = state.calls.length;
        await page.clock.runFor(15001);
        await expect.poll(() => state.calls.length).toBe(beforeTick + 1);
        expect(state.calls.at(-1)).toMatchObject({ tool: 'long_ingest_list', arguments: { status: 'running', batch_id: 'batch-demo', offset: 0 } });
        await expect(page.locator('#sdIngestDetail')).toBeFocused();
        expect(await page.evaluate(() => window.__ingestReader === document.querySelector('#sdIngestDetail') && window.__ingestProgress === document.querySelector('#sdIngestDetail progress'))).toBe(true);
        // A selected job missing from a nonempty page may receive one status read.
        Object.assign(state.jobs[1], { status: 'running', current_step: 'extracting', progress_percent: 25, finished_at: undefined });
        state.hiddenActive = true;
        const beforeMissing = state.calls.length;
        await page.clock.runFor(15001);
        await expect.poll(() => state.calls.length).toBe(beforeMissing + 2);
        expect(state.calls.slice(beforeMissing).map(call => call.tool)).toEqual(['long_ingest_list', 'long_ingest_status']);
        expect(calls('long_ingest_status').at(-1).arguments).toEqual({ space_id: 'demo', job_id: 'ingest-1' });
        // React: the confirmation is the DS "Cancel ingestion" dialog (admin_ingestions_632).
        const cancelDialog = REACT_ENTRY ? page.getByRole('dialog', { name: 'Cancel ingestion' }) : page.locator('#adminModal');
        await page.locator('#sdIngestDetail [data-action="sd-ingest-cancel"]').click();
        await expect(cancelDialog).toContainText('ingest-1');
        await expect(cancelDialog).toContainText('demo');
        expect(state.cancels).toHaveLength(0);
        await page.keyboard.press('Escape');
        expect(state.cancels).toHaveLength(0);
        await page.locator('#sdIngestDetail [data-action="sd-ingest-cancel"]').click();
        if (REACT_ENTRY) await cancelDialog.getByRole('button', { name: 'Request cancellation', exact: true }).click();
        else await page.locator('#modalConfirmBtn').click();
        await expect(cancelDialog).toBeHidden();
        await expect(page.locator('#sdIngestCancelResult')).toContainText('Job status: Running');
        await expect(page.locator('#sdIngestCancelResult')).toContainText('Updated');
        await expect(page.locator('#sdIngestDetail')).toContainText('Running');
        expect(state.cancels).toEqual([{ space_id: 'demo', job_id: 'ingest-1' }]);
        await expect.poll(() => calls('long_ingest_status').length).toBe(2);
        state.cancelled = true;
        state.jobs[1].status = 'succeeded';
        await page.clock.runFor(15001);
        await expect(page.locator('#sdIngestList')).toContainText('No ingestion jobs match these filters');
        await expect(page.locator('#sdIngestDetail')).toBeHidden();
        await expect(action('sd-ingest-cancel')).toHaveCount(0);
        await expect(page.locator('#sdIngestCancelResult')).toContainText('Job status: Cancelled');
        const terminalReads = state.calls.length;
        await page.clock.runFor(60001);
        expect(state.calls).toHaveLength(terminalReads);
        expect(state.cancels).toHaveLength(1);

        expect(calls('graph_status').filter(call => call.arguments.include_graph === true)).toHaveLength(0);
        await docTabs.getByRole('tab', { name: 'Graph', exact: true }).click();
        await expect(page.locator('.sd-graph-node')).toHaveCount(3);
        expect(calls('graph_status').map(call => call.arguments.include_graph)).toEqual([false, false, true]);
        const graphReads = state.calls.length;
        await page.locator('#sdGraphSearch').fill('Hivemind');
        await page.getByRole('button', { name: 'Inspect Hivemind', exact: true }).click();
        await expect(page.locator('#sdGraphDetails')).toContainText('Unified agent memory');
        await page.locator('#sdGraphFit').click();
        expect(state.calls).toHaveLength(graphReads);
        await expect(page.locator('#portalAutoControl')).toBeHidden();
        await capture('graph');
        await page.goBack();
        await expect(page).toHaveURL(/\/documents\/jobs$/);
        await expect(docTabs.getByRole('tab', { name: 'Ingestion jobs', exact: true })).toHaveAttribute('aria-selected', 'true');
        expect(calls('graph_status').filter(call => call.arguments.include_graph === true)).toHaveLength(1);
        // The documentary status (operational details and actions) is the Documents tab's Status panel.
        await docTabs.getByRole('tab', { name: 'Status', exact: true }).click();
        await expect(page.locator('#sdLongSnapshot')).toContainText('Index current MID files');
        expect(calls('graph_status').at(-1).arguments, 'the documentary status keeps the default arguments').toEqual({ space_id: 'demo', include_graph: false });
        await capture('status');
        expect(await page.evaluate(() => window.__visualQaXss)).toBe(0);
        expect(calls('bank_list')).toHaveLength(0);
        expect(calls('live_read')).toHaveLength(0);
        expect(calls('long_query')).toHaveLength(0);
    });
}
