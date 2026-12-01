// #598 read-only Portal session: real admin bundle, controlled API.
// Contract: DESIGN/hivemind/ADMIN_CONSOLE_DESIGN.md §7.1.4 and §17.8.
// The /api/tool mock enforces the same route gate as the server: a session
// without write/manage/admin may only call the generated portal_read_only
// names; anything else returns the historical write-floor 403 and is recorded.
import fs from 'node:fs';
import path from 'node:path';
import { test, expect } from '@playwright/test';
import { ROOT, realisticData, spaceListResponse } from './fixtures/portal-634.mjs';
import { PORTAL_ENTRY, REACT_ENTRY } from './fixtures/portal-entry.mjs';
import { SPACES_ACTIVITY } from './fixtures/space-hooks.mjs';

const STATIC = path.join(ROOT, 'src/live_mem/static');
const ORIGIN = 'http://portal-598.e2e';
const VIEWPORTS = [
    { name: 'desktop', width: 1440, height: 900 },
    { name: 'tablet', width: 768, height: 1024 },
    { name: 'mobile', width: 390, height: 844 },
];
const CAPABILITIES = JSON.parse(fs.readFileSync(path.join(STATIC, 'js/admin-tool-capabilities.generated.js'), 'utf8')
    .split('Object.freeze(')[1].split(');\n')[0]);
const ALLOWLIST = new Set(Object.entries(CAPABILITIES).filter(([, meta]) => meta.portal_read_only === true).map(([name]) => name));
const WRITE_FLOOR = { status: 'error', message: "The 'write' permission is required for this operation" };
const READER = ['read'];
const WRITER = ['read', 'write'];
const STAMP = '2026-10-08T09:00:00Z';
// Server-side truth: beta exists and is busy, but the reader is scoped to alpha.
const SPACES = {
    alpha: { space_id: 'alpha', description: 'Reader project memory', owner: 'team-alpha', last_consolidation: '2026-10-08T08:14:00Z', consolidation_count: 7, total_notes_processed: 412 },
    beta: { space_id: 'beta', description: 'SECRET-BETA operator memory', owner: 'team-beta', last_consolidation: '2026-10-08T08:30:00Z', consolidation_count: 3, total_notes_processed: 99 },
};

function lane(spaceId) {
    const busy = spaceId === 'beta';
    return {
        space_id: spaceId, lane_state: busy ? 'running' : 'idle', queued_count: busy ? 2 : 0, queued_jobs: [],
        running_job: busy ? { job_id: 'beta-job', space_id: 'beta', status: 'running', agent: 'beta-agent', requested_by: 'beta-agent', scope: 'agent', scope_label: 'Agent beta-agent', requested_at: STAMP, started_at: STAMP, progress: { phase: 'processing', notes_total: 10, notes_done: 4 } } : null,
        latest_jobs: [{ job_id: `${spaceId}-done`, space_id: spaceId, status: 'succeeded', agent: 'codex-billing', requested_by: 'codex-billing', scope: 'agent', scope_label: 'Agent codex-billing', requested_at: STAMP, started_at: STAMP, finished_at: '2026-10-08T08:14:00Z', progress: { phase: 'done', notes_total: 12, notes_done: 12 }, result: { status: 'ok', notes_processed: 12, notes_total: 12 } }],
        guarantee: 'in_memory_best_effort',
    };
}

async function servePortal(page, options = {}) {
    const populated = realisticData();
    const empty = {
        documents: [], jobs: [],
        graph: {
            ...populated.graph,
            graph_stats: { document_count: 0, entity_count: 0, relation_count: 0, entity_types: {} },
            graph_view: { status: 'ok', nodes: [], edges: [], node_count: 0, edge_count: 0,
                total_node_count: 0, total_edge_count: 0, truncated: false },
        },
    };
    const state = {
        permissions: READER, scope: ['alpha'], authenticated: true, calls: [], refusals: [], unexpected: [], errors: [], health: 0, kinds: {},
        notes: [{ filename: 'n1.md', timestamp: '2026-10-08T12:07:00Z', agent: 'codex-billing', category: 'decision', tags: ['billing'], content: 'Invoices use Decimal end to end.' }],
        defer: null, revoked: false, ...options,
    };
    const admin = () => state.permissions.includes('admin');
    const writeTier = () => state.permissions.some(p => ['write', 'manage', 'admin'].includes(p));
    const visible = () => (admin() ? Object.keys(SPACES) : state.scope).filter(id => SPACES[id]);
    const denied = id => !visible().includes(id);
    page.on('pageerror', error => state.errors.push(error.message));
    const json = (route, body, status = 200) => route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });
    await page.route('**/*', async route => {
        const request = route.request();
        const url = new URL(request.url()), p = url.pathname;
        if (url.origin !== ORIGIN) { state.unexpected.push(url.href); return route.abort(); }
        // Current shared login probes, as in space-frame-781's agent fixture.
        if (request.method() === 'GET' && ['/api/auth17/browser/providers', '/api/auth17/browser/session'].includes(p)) {
            return json(route, { error: 'auth_runtime_state' }, 503);
        }
        if (p === '/health') {
            state.health += 1;
            return json(route, { status: 'healthy', service: 'hivemind', version: '1.7.0-e2e', freshness: 'fresh',
                checked_at: new Date().toISOString(), expires_at: new Date(Date.now() + 60_000).toISOString(),
                services: { s3: { status: 'ok' }, llmaas: { status: 'ok' } } });
        }
        // #3123: no /api/login route: the Portal never posts a token, and a request would be unexpected.
        if (p === '/api/logout') { state.authenticated = false; return json(route, { status: 'ok' }); }
        // Match portal-634's agent-only fixture: native identity is unavailable.
        // All other unknown endpoints remain failures in state.unexpected.
        if (request.method() === 'GET' && ['/api/auth17/browser/providers', '/api/auth17/browser/session'].includes(p)) {
            return json(route, { error: 'auth_runtime_state' }, 503);
        }
        if (p === '/api/spaces') return state.authenticated && !state.revoked ? json(route, { status: 'ok', spaces: visible().map(id => SPACES[id]) }) : json(route, { error: 'Authorization header required' }, 401);
        if (p.startsWith('/api/admin/mesh/')) {
            state.calls.push({ tool: `mesh:${p}` });
            return admin() ? route.fulfill({ status: 404, body: '' }) : json(route, { status: 'error', message: "The 'admin' permission is required for this operation" }, 403);
        }
        if (p === '/api/tool') {
            if (!state.authenticated || state.revoked) return json(route, { error: 'Authorization header required' }, 401);
            const req = request.postDataJSON(), a = req.arguments || {};
            const data = state.emptyDocumentCorpus ? empty : populated;
            req.permissions = state.permissions;
            state.calls.push(req);
            if (!writeTier() && (!ALLOWLIST.has(req.tool) || req.tool === 'space_summary' && a.synthesis_only !== true)) { state.refusals.push(req); return json(route, WRITE_FLOOR, 403); }
            if (state.defer && state.defer.tool === req.tool && state.defer.permissions === state.permissions) {
                const gate = state.defer; state.defer = null;
                await gate.promise;
                return json(route, gate.body);
            }
            if (a.space_id && denied(a.space_id)) return json(route, { status: 'error', message: `Access denied to space '${a.space_id}'` });
            switch (req.tool) {
            case 'system_whoami': return json(route, { status: 'ok', client_name: writeTier() ? 'writer' : 'codex-reader', auth_type: 'token', permissions: state.permissions, allowed_spaces: visible() });
            case 'space_list': return json(route, spaceListResponse(visible().map(id => ({ ...SPACES[id], live_notes_count: 5, bank_files_count: 1 })), a));
            case 'bank_consolidation_queues': {
                const requested = typeof a.space_ids === 'string' && a.space_ids ? a.space_ids.split(',') : visible();
                const lanes = requested.filter(id => !denied(id)).map(lane);
                return json(route, { status: 'ok', lanes, total_spaces: lanes.length, active_spaces: lanes.filter(l => l.lane_state !== 'idle').length, running_spaces: lanes.filter(l => l.running_job).length, queued_jobs: lanes.reduce((n, l) => n + l.queued_count, 0), failed_recent: 0, denied_spaces: requested.filter(denied).map(space_id => ({ space_id, message: `Access denied to space '${space_id}'` })) });
            }
            case 'space_info': return json(route, { status: 'ok', ...SPACES[a.space_id], ...(state.kinds[a.space_id] ? { kind: state.kinds[a.space_id] } : {}), created_at: STAMP, hive_status_label: 'local_only', live: { notes_count: state.notes.length, total_size: 120 }, bank: { files_count: 1, total_size: 140 }, consolidation_queue: lane(a.space_id), synthesis_exists: true });
            case 'live_read': return json(route, { status: 'ok', notes: state.notes, total: state.notes.length, has_more: false });
            case 'bank_list': return json(route, { status: 'ok', files: [{ filename: 'activeContext.md', size: 140, last_modified: '2026-10-08 08:14:00+00:00' }], file_count: 1 });
            case 'bank_read': return json(route, { status: 'ok', filename: a.filename, content: '# Current focus\n\nMulti-currency invoicing.', size: 140 });
            case 'space_rules': return json(route, { status: 'ok', space_id: a.space_id, rules: '# Rules\n\nKeep decisions dated.' });
            case 'graph_status': { const { graph_view, ...overview } = data.graph; return json(route, { ...overview, ...(a.include_graph ? { graph_view } : {}) }); }
            case 'ontology_list': return json(route, { status: 'ok', ontologies: [{ name: 'general', version: '1', description: 'General', entity_types_count: 4, relation_types_count: 3 }], count: 1 });
            case 'ontology_get':
                if (a.scope === 'document') return json(route, {
                    status: 'ok', space_id: a.space_id, scope: a.scope, kind: 'named', state: 'ready', frozen: true,
                    name: 'general', content: 'name: general\n',
                    usage: state.emptyDocumentCorpus ? 'empty' : 'used', can_change: !!state.emptyDocumentCorpus,
                    selection_etag: 'a'.repeat(64),
                });
                return json(route, { status: 'ok', name: 'general', version: '1', description: 'General', filename: 'general.yaml', entity_types_count: 4, relation_types_count: 3, content: 'name: general\n' });
            case 'long_document_list': { const documents = data.documents.slice(a.offset || 0, (a.offset || 0) + (a.limit || 20)); return json(route, { status: 'ok', documents, count: documents.length, total_count: data.documents.length, limit: a.limit, offset: a.offset }); }
            case 'long_document_get': return json(route, { status: 'ok', document: data.documents.find(d => d.document_id === a.document_id) || data.documents[0] });
            case 'long_ingest_list': { const jobs = data.jobs.slice(a.offset || 0, (a.offset || 0) + (a.limit || 20)); return json(route, { status: 'ok', jobs, count: jobs.length, total: data.jobs.length, limit: a.limit, offset: a.offset, guarantee: 'in_memory_best_effort' }); }
            case 'long_ingest_status': return json(route, data.jobs.find(j => j.job_id === a.job_id) || { status: 'not_found', job_id: a.job_id });
            // #804: system_health answers the shared heartbeat cache, like GET /health above.
            case 'system_health': return json(route, { status: 'healthy', version: '1.7.0-e2e', spaces_count: 2, freshness: 'fresh',
                checked_at: new Date().toISOString(), expires_at: new Date(Date.now() + 60_000).toISOString(),
                services: { s3: { status: 'ok' }, llmaas: { status: 'ok' } } });
            default: return json(route, { status: 'ok' });
            }
        }
        const rel = p === '/' || p === '/' ? PORTAL_ENTRY : p.startsWith('/static/') ? p.slice(8) : null;
        const file = rel && path.resolve(STATIC, rel);
        if (!file || !file.startsWith(STATIC + path.sep) || !fs.existsSync(file)) { state.unexpected.push(p); return route.fulfill({ status: 404, body: '' }); }
        const mime = { '.html': 'text/html', '.js': 'text/javascript', '.css': 'text/css', '.svg': 'image/svg+xml', '.woff2': 'font/woff2' };
        return route.fulfill({ status: 200, contentType: mime[path.extname(file)] || 'application/octet-stream', body: fs.readFileSync(file) });
    });
    state.tools = () => state.calls.map(call => call.tool);
    return state;
}

async function expectReadOnlyChrome(page, inNavigation = async () => {}) {
    await expect(page.locator('#portalReadOnlyBadge')).toBeVisible();
    await expect(page.locator('#portalReadOnlyBadge')).toHaveText('Read only');
    await expect(page.locator('#portalReadOnlyBadge')).toHaveAttribute('title', 'Token permissions');
    // The React shell renders a narrow layout's navigation only in its open drawer.
    const menu = page.getByRole('button', { name: 'Menu', exact: true });
    const drawer = REACT_ENTRY && await menu.isVisible();
    if (drawer) {
        await menu.click();
        // #2984: at 768px Menu folds an inline sidebar and the header slides under
        // the pointer left on Menu; resting on the health indicator would open its
        // hover preview (#804) over Refresh. Rest the pointer off the header.
        await page.mouse.move(0, 0);
    }
    await expectReadOnlyNavigation(page);
    await inNavigation();
    if (drawer) {
        await page.keyboard.press('Escape');
        await expect(menu).toBeVisible();
    }
}

const noOperatorGroup = page => REACT_ENTRY
    ? expect(page.locator('#sidebarOperatorGroup'), 'no Operator tools group').toHaveCount(0)
    : expect(page.locator('#sidebarOperatorGroup')).toHaveJSProperty('hidden', true);

async function expectReadOnlyNavigation(page) {
    await expect.poll(() => page.locator('#sidebarNav a[data-nav]').evaluateAll(links => links.map(link => link.dataset.nav))).toEqual(['dashboard', 'spaces', 'analytics']);
    // #2118: a read-only session is not an operator: no Operator-tools group at all.
    // (not `toBeVisible`: the closed drawer of a narrow layout hides the whole rail.)
    await noOperatorGroup(page);
    await expect.poll(() => page.locator('#sidebarNavOperator a[data-nav]').evaluateAll(links => links.map(link => link.dataset.nav))).toEqual([]);
    // #699: no Live viewer entry in navigation; Check services is admin-only.
    await expect(page.locator('#sidebar a[href="/live"]')).toHaveCount(0);
    await expect(page.locator('#portalCheckServices')).toBeHidden();
}

async function expectNoForbiddenTraffic(state) {
    expect(state.refusals, 'no request outside the read-only allowlist').toEqual([]);
    for (const tool of state.tools()) expect(ALLOWLIST.has(tool), tool).toBe(true);
    for (const call of state.calls.filter(c => c.tool === 'space_summary')) expect(call.arguments.synthesis_only).toBe(true);
    expect(state.tools()).not.toContain('system_health');
    expect(state.unexpected).toEqual([]);
    expect(state.errors).toEqual([]);
}

async function capture(page, info, name) {
    const file = info.outputPath(`${name}.png`);
    await page.screenshot({ path: file });
    await info.attach(name, { path: file, contentType: 'image/png' });
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth > innerWidth + 1);
    expect(overflow, `${name}: no horizontal page overflow`).toBe(false);
}

test('allowlist hint is generated from the server contract', () => {
    // journal_query (#1363) and long_pending_list (#1371): read-token exposure
    // acknowledged by human decision on 2026-10-28 (#1389). space_summary
    // (#1514): only its synthesis_only projection (portal_access.py). long_query
    // (#1937, merged into #1946): scoped questions for read sessions; the handler
    // rechecks read authority. Exposure accepted by the Product Designer on 2026-11-09 (#2140).
    expect([...ALLOWLIST].sort()).toEqual(['bank_consolidation_queues', 'bank_list', 'bank_read', 'graph_status',
        'journal_query', 'live_read', 'long_document_get', 'long_document_list', 'long_ingest_list', 'long_ingest_status',
        'long_pending_list', 'long_query', 'ontology_get', 'ontology_list', 'space_activity_operations', 'space_activity_summary', 'space_hourly_sources', 'space_hourly_summaries', 'space_info',
        'space_list', 'space_rules', 'space_summary', 'system_whoami']);
});

for (const viewport of VIEWPORTS) {
    test(`read token gets a read-only Portal session at ${viewport.width}x${viewport.height}`, async ({ page }, info) => {
        await page.setViewportSize({ width: viewport.width, height: viewport.height });
        const state = await servePortal(page);
        await page.goto(`${ORIGIN}/#/dashboard`);
        await expect(page.locator('#content h1')).toHaveText('Home');
        await expectReadOnlyChrome(page);
        if (REACT_ENTRY) {
            // #1560 Home: the reader's scope offers exactly its authorized space.
            // #2136: the reader fixture has no activity summary, so Home shows one neutral panel.
            await expect(page.locator('[data-home-chart]')).toHaveCount(1);
            await page.getByRole('combobox', { name: 'Home space', exact: true }).click();
            await expect(page.getByRole('option')).toHaveText(['All authorized spaces', 'alpha']);
            await page.keyboard.press('Escape');
            await expect(page.getByRole('option')).toHaveCount(0);
        } else {
            await expect(page.locator('#dashRecentSpaces article')).toHaveCount(1);
            await expect(page.locator('#dashRecentSpaces a[href="#/spaces/alpha/memory/mid"]')).toHaveText('View memory →');
        }
        await expect(page.locator('#dashStartConsolidationBtn')).toHaveCount(0);
        await expect(page.locator('#dashHealthCard')).toHaveCount(0);
        await expect(page.locator('#content')).not.toContainText('Create a space');
        await expect(page.locator('body')).not.toContainText('SECRET-BETA');
        await capture(page, info, `598-dashboard-${viewport.name}`);

        // #2118: an old Operations bookmark opens the space it names, never a deployment-wide list.
        await page.goto(`${ORIGIN}/#/operator/operations?space=alpha`);
        await expect(page).toHaveURL(/#\/spaces\/alpha\/activity$/);
        await expect(page.locator('#dashOperations')).toHaveCount(0);
        await expect(page.locator('body')).not.toContainText('SECRET-BETA');

        await page.goto(`${ORIGIN}/#/spaces`);
        await expect(page.locator(SPACES_ACTIVITY)).toHaveCount(1);
        expect(await page.locator(SPACES_ACTIVITY).evaluate(node => node.tagName)).toBe('SPAN');
        await expect(page.locator('[data-action="spaces-open-create"], [data-action="spaces-start-consolidation"]')).toHaveCount(0);
        await expect(page.locator('body')).not.toContainText('SECRET-BETA');
        await capture(page, info, `598-spaces-${viewport.name}`);

        await page.goto(`${ORIGIN}/#/spaces/alpha`);
        if (REACT_ENTRY) {
            await expect(page.getByRole('tab', { name: 'Overview', exact: true })).toHaveAttribute('aria-selected', 'true');
            await page.getByRole('tab', { name: 'Short', exact: true }).click();
        }
        await expect(page).toHaveURL(/#\/spaces\/alpha\/memory\/short$/);
        await expect(page.locator(REACT_ENTRY ? '.hm-space-base-tabs [role="tab"]' : '.sd-space-tab')).toHaveText(REACT_ENTRY ? ['Overview', 'Short', 'Mid', 'Long', 'Documents', 'Activity', 'Access', 'Settings'] : ['Memory', 'Long memory', 'Documents', 'Rules']);
        await expect(page.locator(REACT_ENTRY ? '.hm-space-short' : '#sdShortBody')).toContainText('Invoices use Decimal end to end.');
        await expect(page.locator('[data-action="sd-confirm-consolidate"]')).toHaveCount(0);
        // #781: narrow layouts keep SHORT filters behind the Filters disclosure.
        if (REACT_ENTRY) await expect(page.getByRole('button', { name: 'Filter', exact: true })).toBeVisible();
        else {
            const filtersToggle = page.getByRole('button', { name: /^Filters/ });
            if (await filtersToggle.isVisible()) await filtersToggle.click();
            await expect(page.locator('[data-action="sd-apply-short-filters"]')).toBeVisible();
        }
        await capture(page, info, `598-space-memory-${viewport.name}`);

        await page.goto(`${ORIGIN}/#/spaces/alpha/memory/mid`);
        if (REACT_ENTRY) await page.getByRole('row', { name: 'Read activeContext.md', exact: true }).click();
        await expect(page.locator(REACT_ENTRY ? '.hm-space-mid-markdown' : '#sdBankMarkdown')).toContainText('Multi-currency invoicing.');
        if (REACT_ENTRY) await page.keyboard.press('Escape');
        await expect(page.locator('[data-action="sd-compact-dry"], [data-action="sd-confirm-graph-push"]')).toHaveCount(0);

        // #1871: the old status addresses open the Memory Vault and the Documents tab, which carry their own status.
        await page.goto(`${ORIGIN}/#/spaces/alpha/long/overview`);
        await expect(page).toHaveURL(/#\/spaces\/alpha\/memory\/long$/);
        await expect(page.locator('[data-lmem-state]')).toBeVisible();
        await expect(page.locator('[data-action="sd-confirm-graph-push"]')).toHaveCount(0);
        state.emptyDocumentCorpus = true;
        await page.goto(`${ORIGIN}/#/spaces/alpha/documents/overview`);
        await expect(page).toHaveURL(/#\/spaces\/alpha\/documents$/);
        await expect(page.locator('[data-documents-tab]')).toBeVisible();
        await expect(page.locator('[data-action="sd-confirm-graph-push"]')).toHaveCount(0);
        state.emptyDocumentCorpus = true;
        await page.goto(`${ORIGIN}/#/spaces/alpha/documents/ontology`);
        await page.goto(`${ORIGIN}/#/spaces/alpha/documents/ontology`);
        // #2121: the historical route opens Documents and its contextual definition.
        const ontology = page.locator('[data-ontology-context="document"]');
        await expect(page.getByRole('tab', { name: 'Documents', exact: true })).toHaveAttribute('aria-selected', 'true');
        await expect(ontology).toContainText('Not applied · corpus empty');
        await expect(ontology.getByRole('button', { name: 'Change ontology' })).toHaveCount(0);
        // The page is already loaded (a hash route change does not rerun init scripts): install the clipboard probe now.
        await page.evaluate(() => { window.__copied = ''; Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText: async value => { window.__copied = value; } } }); });
        await ontology.getByRole('button', { name: 'View definition', exact: true }).click();
        const definition = page.getByRole('dialog', { name: 'Document ontology', exact: true });
        // SU-ONTOLOGY (#2698): the property header names the definition; "Copy YAML" gives the exact text.
        await expect(definition.locator('.hm-ontology-id')).toHaveText('general');
        await expect(definition.getByText('View definition (YAML)', { exact: true })).toHaveCount(0);
        await definition.getByRole('button', { name: 'Copy YAML', exact: true }).click();
        await expect.poll(() => page.evaluate(() => window.__copied)).toContain('name: general');
        await page.keyboard.press('Escape');
        await expect(definition).toHaveCount(0);
        await expect(page.locator('[data-action="sd-ontology-validate"]')).toHaveCount(0);
        await expect(page.locator('[data-settings-section="maintenance"]')).toHaveCount(0);
        await expect(page.getByRole('button', { name: 'Review old notes', exact: true })).toHaveCount(0);
        // Restore the populated scenario for the existing active indexing permission check.
        state.emptyDocumentCorpus = false;
        await page.goto(`${ORIGIN}/#/spaces/alpha/documents/jobs`);
        const activity = page.getByRole('region', { name: 'Space activity', exact: true });
        await expect(page.getByRole('tab', { name: 'Activity', exact: true })).toHaveAttribute('aria-selected', 'true');
        await expect(activity.getByRole('table', { name: 'Activity', exact: true })).toBeVisible();
        await expect(page.getByRole('button', { name: 'Cancel indexing…', exact: true })).toHaveCount(0);
        await activity.getByRole('button', { name: /^Details / }).first().click();
        await expect(page.getByRole('dialog', { name: 'Indexing', exact: true })).toBeVisible();
        await expect(page.getByRole('button', { name: 'Cancel indexing…', exact: true })).toHaveCount(0);

        await page.goto(`${ORIGIN}/#/spaces/alpha/rules`);
        await expect(page.locator(REACT_ENTRY ? '[data-space-settings]' : '#sdRulesPanel')).toContainText('Keep decisions dated.');
        await expect(page.locator('[data-action="sd-edit-rules"]')).toHaveCount(0);
        if (REACT_ENTRY) await expect(page.getByRole('button', { name: 'Edit', exact: true })).toHaveCount(0);
        await capture(page, info, `598-space-rules-${viewport.name}`);

        // #699 / §18.3: the header reads the anonymous GET /health at session
        // start and on explicit Refresh; instance and version share the footer.
        await expect(page.locator('#portalHealth')).toContainText('Storage · Inference healthy');
        await expect(page.locator('#portalHealth')).toContainText(/checked \d/i);
        // The sidebar footer, like the navigation, is in a narrow layout's open drawer.
        await expectReadOnlyChrome(page, async () => {
            await expect(page.locator('#portalOrigin')).toHaveText(ORIGIN);
            await expect(page.locator('#headerVersion')).toHaveText('v1.7.0-e2e');
        });
        const healthBefore = state.health;
        await page.locator('#portalRefresh').click();
        await expect.poll(() => state.health).toBe(healthBefore + 1);
        await expectReadOnlyChrome(page);
        await expectNoForbiddenTraffic(state);
        for (const call of state.calls.filter(c => c.tool === 'bank_consolidation_queues' && c.arguments.space_ids)) {
            expect(call.arguments.space_ids.split(',')).toEqual(['alpha']);
        }
    });
}

test('operator routes and Space tabs normalize instead of opening for a read token', async ({ page }) => {
    const state = await servePortal(page);
    await page.goto(`${ORIGIN}/#/dashboard`);
    await expectReadOnlyChrome(page);
    for (const hash of ['#/consolidation', '#/audit', '#/access', '#/operator/configuration', '#/operator/maintenance', '#/mesh', '#/mesh/alpha']) {
        await page.evaluate(target => { location.hash = target; }, hash);
        await expect(page, hash).toHaveURL(/#\/dashboard$/);
        await expect(page.locator('#content h1')).toHaveText('Home');
    }
    // #2118: the retired Backups page opens the Spaces list for every session.
    await page.evaluate(() => { location.hash = '#/operator/backups'; });
    await expect(page).toHaveURL(/#\/spaces$/);
    // #2118: a read token is not an operator: the bare Operator route lands Home too.
    await page.evaluate(() => { location.hash = '#/operator'; });
    await expect(page).toHaveURL(/#\/dashboard$/);
    await expect(page.locator('#content h1')).toHaveText('Home');
    if (REACT_ENTRY) {
        // #1872: all scoped work addresses open the same readable monitor.
        for (const hash of ['#/spaces/alpha/activity', '#/spaces/alpha/consolidation', '#/consolidation/alpha']) {
            await page.evaluate(target => { location.hash = target; }, hash);
            await expect(page).toHaveURL(ORIGIN + '/' + hash);
            await expect(page.getByRole('tab', { name: 'Activity', exact: true })).toHaveAttribute('aria-selected', 'true');
            await expect(page.getByRole('button', { name: /Start a consolidation|Retry consolidation|Cancel indexing/ })).toHaveCount(0);
        }
    }
    for (const tab of REACT_ENTRY ? [] : ['activity', 'consolidation', 'access', 'backups', 'maintenance']) {
        await page.evaluate(target => { location.hash = target; }, `#/spaces/alpha/${tab}`);
        await expect(page, tab).toHaveURL(/#\/spaces\/alpha\/memory\/short$/);
    }
    // #1874: the administration aliases open Settings; a read token sees no operator control there.
    // #2122: `access` opens the informative Access section instead, with no control either.
    if (REACT_ENTRY) {
        state.kinds.alpha = 'common';
        await page.evaluate(() => { location.hash = '#/spaces/alpha/access'; });
        await expect(page).toHaveURL(/#\/spaces\/alpha\/access$/);
        await expect(page.getByRole('tab', { name: 'Access', exact: true })).toHaveAttribute('aria-selected', 'true');
        await expect(page.locator('[data-space-access="common"]')).toBeVisible();
        await expect(page.getByRole('tabpanel').getByRole('button')).toHaveCount(0);
        // A token session reads the stored type too: an agent token on its owner's personal space
        // gets the private-space explanation, never the ordinary-space announcement.
        state.kinds.alpha = 'personal';
        await page.locator('#portalRefresh').click();
        await expect(page.locator('[data-space-access="personal"]').getByRole('heading', { level: 2 })).toHaveText('This personal space is private');
        await expect(page.getByRole('tabpanel').getByRole('button')).toHaveCount(0);
    }
    if (REACT_ENTRY) for (const tab of ['backups', 'maintenance']) {
        await page.evaluate(target => { location.hash = target; }, `#/spaces/alpha/${tab}`);
        await expect(page, tab).toHaveURL(new RegExp(`#/spaces/alpha/${tab}$`));
        await expect(page.getByRole('tab', { name: 'Settings', exact: true })).toHaveAttribute('aria-selected', 'true');
        await expect(page.locator('[data-settings-section="maintenance"]')).toHaveCount(0);
        await expect(page.getByRole('button', { name: /Delete space|Create backup|Review old notes|Check size/ })).toHaveCount(0);
        if (tab === 'maintenance') await expect(page.locator('.hm-space-settings-notice')).toContainText('Maintenance needs manage rights on this space.');
    }
    if (REACT_ENTRY) await page.evaluate(() => { location.hash = '#/spaces/alpha/memory/short'; });
    await expect(page.locator(REACT_ENTRY ? '.hm-space-base-tabs [role="tab"]' : '.sd-space-tab')).toHaveText(REACT_ENTRY ? ['Overview', 'Short', 'Mid', 'Long', 'Documents', 'Activity', 'Access', 'Settings'] : ['Memory', 'Long memory', 'Documents', 'Rules']);
    await page.goto(`${ORIGIN}/#/spaces`);
    const spaces = page.getByRole('table', { name: 'Spaces', exact: true });
    await expect(spaces).toBeVisible();
    await expect(spaces.getByRole('columnheader', { name: 'Privilege', exact: true })).toHaveCount(0);
    await expectReadOnlyChrome(page);
    await expectNoForbiddenTraffic(state);
});

test('a forged deep link to an unauthorized space shows the server refusal and no data', async ({ page }) => {
    const state = await servePortal(page);
    await page.goto(`${ORIGIN}/#/spaces/beta/memory/short`);
    await expect(page.locator('#content')).toContainText(/Couldn't load this space|Access denied|Space access unavailable|not found/i);
    await expect(page.locator('body')).not.toContainText('SECRET-BETA');
    await expect(page.locator('body')).not.toContainText('beta-agent');
    await expectNoForbiddenTraffic(state);
});

test('write tokens keep the write Portal without Operator tools (#2118)', async ({ page }) => {
    const state = await servePortal(page, { permissions: WRITER, scope: ['alpha'] });
    await page.goto(`${ORIGIN}/#/dashboard`);
    await expect(page.locator('#content h1')).toHaveText('Home');
    await expect.poll(() => page.locator('#sidebarNav a[data-nav]').evaluateAll(links => links.map(link => link.dataset.nav))).toEqual(REACT_ENTRY ? ['dashboard', 'spaces', 'consolidation', 'audit', 'analytics'] : ['dashboard', 'spaces', 'consolidation', 'audit', 'access', 'analytics']);
    await noOperatorGroup(page); // #2118: write is not an operator capability
    await expect(page.locator('#sidebar a[href="/live"]')).toHaveCount(0);
    await expect(page.locator('#portalReadOnlyBadge')).toBeHidden();
    await expect(page.locator('#dashStartConsolidationBtn')).toHaveCount(REACT_ENTRY ? 0 : 1);
    await expect(page.locator('#dashHealthCard')).toHaveCount(0);
    if (REACT_ENTRY) {
        await expect(page.getByRole('heading', { name: 'Note activity', exact: true })).toBeVisible();
        await expect(page.getByRole('link', { name: 'Open Consolidation' })).toHaveAttribute('href', '#/consolidation');
    } else await expect(page.locator('#dashRecentSpaces a[href="#/spaces/alpha/consolidation"]')).toBeVisible();
    await page.goto(`${ORIGIN}/#/spaces/alpha/consolidation`);
    // #1874: Backups is a Settings section; the old frame no longer carries it.
    await expect(page.locator('.hm-space-base-tabs [role="tab"]')).toHaveText(['Overview', 'Short', 'Mid', 'Long', 'Documents', 'Activity', 'Access', 'Settings']);
    await expect(page.getByRole('tab', { name: 'Activity', exact: true })).toHaveAttribute('aria-selected', 'true');
    await expect(page.getByRole('button', { name: 'Start a consolidation', exact: true })).toBeVisible();
    // #804: a writer's header shows the shared heartbeat, read once through
    // system_health (a cache read); no manual check exists for any tier.
    await expect(page.locator('#portalHealth')).toContainText('Storage · Inference healthy');
    await expect(page.locator('#portalCheckServices')).toHaveCount(0);
    expect(state.tools().filter(tool => tool === 'system_health')).toHaveLength(1);
    expect(state.refusals).toEqual([]);
});

// #804 retired the explicit admin service check (dialog, Check again, late
// results). An admin reads the same shared heartbeat as any write tier.
test('admins read the shared heartbeat in the header and have no manual service check', async ({ page }) => {
    const state = await servePortal(page, { permissions: ['read', 'write', 'manage', 'admin'] });
    await page.goto(`${ORIGIN}/#/dashboard`);
    await expect(page.locator('#content h1')).toHaveText('Home');
    await expect(page.locator('#portalHealth')).toContainText('Storage · Inference healthy');
    await expect(page.locator('#portalCheckServices')).toHaveCount(0);
    await expect(page.getByRole('dialog', { name: 'System health' })).toHaveCount(0);
    expect(state.tools().filter(tool => tool === 'system_health')).toHaveLength(1);
    expect(state.refusals).toEqual([]);
});

test('revocation ends the read-only session and wipes its content', async ({ page }) => {
    const state = await servePortal(page);
    await page.goto(`${ORIGIN}/#/spaces/alpha/memory/short`);
    await expect(page.locator(REACT_ENTRY ? '.hm-space-short' : '#sdShortBody')).toContainText('Invoices use Decimal end to end.');
    await expect(page.locator('#portalRefresh')).toBeEnabled();
    // Revoke only once the page is idle: a read still in flight would be refused
    // first and its login overlay would cover Refresh (CI dispatch 41308172518).
    await page.waitForLoadState('networkidle');
    await expect.poll(() => page.evaluate(() => PortalRefresh.state().busy)).toBe(false);
    await expect(page.locator('#loginOverlay')).toBeHidden();
    state.revoked = true;
    await page.locator('#portalRefresh').click();
    await expect(page.locator('#loginOverlay')).toBeVisible();
    await expect(page.locator('#loginError')).toHaveText('Session expired.');
    await expect(page.locator('#content')).not.toContainText('Invoices use Decimal');
    await expect(page.locator('#identityBlock')).toBeEmpty();
    await expect(page.locator('#portalReadOnlyBadge')).toBeHidden();
    await expect(page.locator('#sidebarNavOperator a')).toHaveCount(0);
    expect(state.refusals).toEqual([]);
});

// #3123: an agent token no longer opens a second session in the same document; a
// person switch does, and admin_single_login_portal_1593 (R1-F1, R2-F1, R3-F1) and
// admin_react_shell_1196 ('an old heartbeat reply ...') cover late replies there.
test('a late read-session response never paints after sign-out', async ({ page }) => {
    let release;
    const gate = new Promise(resolve => { release = resolve; });
    const state = await servePortal(page, {
        defer: { tool: 'live_read', permissions: READER, promise: gate,
            body: { status: 'ok', has_more: false, total: 1, notes: [{ filename: 'late.md', timestamp: STAMP, agent: 'reader', category: 'issue', tags: [], content: 'READER-LATE-NOTE' }] } },
    });
    await page.goto(`${ORIGIN}/#/spaces/alpha/memory/short`);
    await expect.poll(() => state.tools().filter(tool => tool === 'live_read').length).toBe(1);
    await page.locator('#logoutBtn').click();
    await expect(page.locator('#loginOverlay')).toBeVisible();
    await expect.poll(() => page.evaluate(() => HivemindLegacyHost.session.cookieMutationPending())).toBe(false);
    release();
    await page.waitForTimeout(300);
    await expect(page.locator('body')).not.toContainText('READER-LATE-NOTE');
    await expect(page.locator('#loginOverlay')).toBeVisible();
    await expect(page.locator('.hm-space-short')).toHaveCount(0);
});

test('operator caches and controls never carry into a following read-only session', async ({ page }) => {
    const state = await servePortal(page, { permissions: ['read', 'write', 'manage', 'admin'] });
    await page.goto(`${ORIGIN}/#/spaces`);
    await expect(page.locator('body')).toContainText('SECRET-BETA');
    await expect(page.locator('[data-action="spaces-open-create"]').first()).toBeVisible();
    await page.locator('#logoutBtn').click();
    await expect(page.locator('#loginOverlay')).toBeVisible();
    await expect(page.locator('body')).not.toContainText('SECRET-BETA');
    // The reader's session starts on reload (#3123: no token sign-in in this document).
    state.permissions = READER; state.authenticated = true; state.revoked = false;
    await page.reload();
    await expect(page.locator(SPACES_ACTIVITY)).toHaveCount(1);
    await expectReadOnlyChrome(page);
    await expect(page.locator('body')).not.toContainText('SECRET-BETA');
    await expect(page.locator('[data-action="spaces-open-create"], [data-action="spaces-start-consolidation"]')).toHaveCount(0);
    const readerCalls = state.calls.filter(call => call.permissions === READER);
    expect(readerCalls.length).toBeGreaterThan(0);
    for (const call of readerCalls) expect(ALLOWLIST.has(call.tool), call.tool).toBe(true);
    expect(state.refusals).toEqual([]);
});
