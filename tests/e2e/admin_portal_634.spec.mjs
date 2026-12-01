import { autoRefreshControl, REACT_ENTRY } from './fixtures/portal-entry.mjs';
import { expect } from '@playwright/test';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { test, sourceProvenance, tabTo, realisticData, routePortal, configureViewport, enterLong, closeDocumentInspector, evidence, VIEWPORTS, ORIGIN, HOSTILE } from './fixtures/portal-634.mjs';

test('634 fixture contract: bounded density, unique identity, portable provenance and dispatch scope', async ({ page }) => {
    const { graph, documents, jobs, lanes } = realisticData();
    expect(graph.graph_view.nodes).toHaveLength(160);
    expect(graph.graph_view.edges).toHaveLength(320);
    const ids = new Set(graph.graph_view.nodes.map(node => node.id));
    expect(ids.size).toBe(160);
    expect(graph.graph_view.nodes.filter(node => node.node_type === 'document')).toHaveLength(50);
    for (const edge of graph.graph_view.edges) {
        expect(ids.has(edge.from) && ids.has(edge.to)).toBe(true);
    }
    for (const id of ids) {
        expect(graph.graph_view.edges.some(edge => edge.from === id)).toBe(true);
        expect(graph.graph_view.edges.some(edge => edge.to === id)).toBe(true);
    }
    expect(documents).toHaveLength(50);
    expect(new Set(documents.map(doc => doc.filename)).size).toBe(1);
    for (const field of ['document_id', 'source_path', 'sha256']) expect(new Set(documents.map(doc => doc[field])).size).toBe(50);
    expect(documents.every(doc => !('origin' in doc) && !('captured_at' in doc))).toBe(true);
    expect(jobs).toHaveLength(50);
    expect([...new Set(jobs.map(job => job.status))]).toEqual(['running', 'queued', 'succeeded', 'failed', 'cancelled', 'skipped', 'changed_skipped']);
    expect(jobs.find(job => job.status === 'failed').ontology_diagnostics.message).toContain(HOSTILE);
    expect(jobs[48]).not.toHaveProperty('progress_percent');
    expect(lanes[0].queued_jobs[0].requested_by).not.toBe(lanes[0].queued_jobs[0].agent);
    const gitless = fs.mkdtempSync(path.join(os.tmpdir(), 'portal-634-provenance-'));
    try {
        expect(sourceProvenance({ root: gitless })).toMatchObject({ sourceHead: null, dirty: null, provenance: { mode: 'portable', status: 'unavailable' } });
        expect(() => sourceProvenance({ root: gitless, strict: true })).toThrow('qualification provenance unavailable');
    } finally { fs.rmdirSync(gitless); }
    const state = await routePortal(page);
    await page.goto(`${ORIGIN}/#/dashboard`);
    await expect(page.locator('h1')).toHaveText('Home');
    let release;
    state.defer = { tool: 'bank_consolidation_queues', promise: new Promise(resolve => { release = resolve; }) };
    // The Dashboard paints its KPIs before its own deferred active-work read
    // (`bank_consolidation_queues` with explicit `space_ids`) may land, so only
    // reads shaped like the probe (no `space_ids`) are counted here.
    const probeReads = () => state.reads('bank_consolidation_queues').filter(call => !Object.hasOwn(call.arguments || {}, 'space_ids')).length;
    const before = probeReads();
    await page.evaluate(() => {
        window.__queueScopeProbe = fetch('/api/tool', { method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ tool: 'bank_consolidation_queues', arguments: {} }) }).then(r => r.json());
    });
    await expect.poll(probeReads).toBe(before + 1);
    // #781: below 768px primary navigation opens from the menu band.
    if (await page.locator('#sidebarMenuToggle').isVisible() && !await page.locator('#sidebar a[href="#/spaces"]').isVisible()) await page.locator('#sidebarMenuToggle').click();
    await page.locator('#sidebar a[href="#/spaces"]').click();
    await expect(page).toHaveURL(/#\/spaces$/);
    release();
    expect(await page.evaluate(() => window.__queueScopeProbe)).toMatchObject({ status: 'error', message: 'Synthetic invalid explicit queue scope' });
    expect(state.unexpected).toEqual([{ invalidQueueScope: { tool: 'bank_consolidation_queues', arguments: {}, routeAtDispatch: '#/dashboard' } }]);
    if (!REACT_ENTRY) return;
    await page.goto(`${ORIGIN}/#/spaces/demo/documents`);
    await expect(page.locator('[data-ontology-context="document"]')).toContainText('general');
    const rejected = [
        { space_id: 'demo', scope: 'mid_archive' },
        { space_id: 'other', scope: 'document' },
        { space_id: 'demo', scope: 'document', name: 'general' },
    ];
    for (const args of rejected) {
        const result = await page.evaluate(args => fetch('/api/tool', {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ tool: 'ontology_get', arguments: args }),
        }).then(response => response.json()), args);
        expect(result).toEqual({ status: 'error', message: 'Synthetic invalid ontology scope' });
    }
    expect(state.unexpected.slice(1)).toEqual(rejected.map(args => ({ invalidOntologyScope: {
        tool: 'ontology_get', arguments: args, routeAtDispatch: '#/spaces/demo/documents',
    } })));
});

for (const viewport of VIEWPORTS) {
    test(`634 contracts and integrated bundle capture — ${viewport.name}`, async ({ page }, info) => {
        await configureViewport(page, viewport);
        await page.clock.install();
        const state = await routePortal(page);
        // #1584: on React, LONG documents are the retired Space presentation (accepted
        // BASE1510/LONG1517 child suites and admin_space_switch_1520); jobs and graph remain.
        await enterLong(page, REACT_ENTRY ? 'jobs' : 'documents');
        if (!REACT_ENTRY) {
            await expect(page.locator('#sdDocumentsPage')).toHaveText('1–50 / 50');
            await expect(page.locator('[data-action="sd-document-inspect"]')).toHaveCount(50);
            expect(state.reads('long_document_get')).toHaveLength(0);
            await evidence(page, state, info, 'documents-full-page-before-selection', viewport);
            await page.locator('[data-action="sd-document-inspect"]').first().click();
            await expect(page.locator('#sdDocumentDetail')).toContainText('doc-1');
            expect(state.reads('long_document_get').at(-1).arguments).toEqual({ space_id: 'demo', document_id: 'doc-1', include_content: false });
            // Capture before any content activation can scroll the distant inspector.
            await evidence(page, state, info, 'documents-first-selection', viewport);
            await page.locator('[data-action="sd-document-content"]').click();
            await expect(page.locator('#sdDocumentDetail pre')).toContainText(HOSTILE);
            expect(state.reads('long_document_get').at(-1).arguments.include_content).toBe(true);
            await evidence(page, state, info, 'documents-explicit-content', viewport);
            await closeDocumentInspector(page);
            await page.getByRole('tab', { name: 'Documents', exact: true }).click();
            await page.locator('[data-action="sd-document-inspect"]').last().click();
            await expect(page.locator('#sdDocumentDetail')).toContainText('doc-50');
            await evidence(page, state, info, 'documents-last-selection', viewport);
            await page.locator('[data-action="sd-document-content"]').click();
            await expect(page.locator('#sdDocumentDetail')).toContainText('binary content');
            expect(state.reads('long_document_get').at(-1).arguments).toMatchObject({ document_id: 'doc-50', include_content: true });
            await closeDocumentInspector(page);
            await page.locator('#sdDocumentQuery').fill('team-02/');
            await page.locator('[data-action="sd-documents-apply"]').click();
            await expect(page.locator('#sdDocumentsPage')).toHaveText('1–1 / 1');
            expect(state.reads('long_document_list').at(-1).arguments).toMatchObject({ limit: 50, offset: 0, query: 'team-02/' });
        }

        if (REACT_ENTRY) {
            const activity = page.locator('.hm-activity');
            const selected = page.getByRole('dialog', { name: 'Indexing', exact: true });
            const first = activity.locator('[data-activity-key="indexing:primary:ingest-1"]');
            await expect(activity.locator('[data-activity-key^="indexing:primary:"]')).toHaveCount(50);
            const operationCalls = () => state.calls.filter(call => call.tool !== 'system_health');
            const off = operationCalls().length;
            await page.clock.runFor(60001);
            expect(operationCalls()).toHaveLength(off);
            await evidence(page, state, info, 'activity-full-page-before-selection', viewport);
            await first.getByRole('button', { name: /^Details / }).click();
            await expect(selected).toContainText('42%');
            expect(state.reads('long_ingest_status')).toHaveLength(0);
            await evidence(page, state, info, 'activity-first-selection', viewport);
            await selected.getByRole('button', { name: 'Cancel indexing…', exact: true }).click();
            const confirmation = page.getByRole('dialog', { name: 'Cancel indexing', exact: true });
            await expect(confirmation).toContainText('ingest-1');
            expect(state.reads('long_ingest_cancel')).toHaveLength(0);
            await page.keyboard.press('Escape');
            expect(state.reads('long_ingest_cancel')).toHaveLength(0);
            await selected.getByRole('button', { name: 'Cancel indexing…', exact: true }).click();
            await confirmation.getByRole('button', { name: 'Confirm request', exact: true }).click();
            await expect(activity).toContainText('Cancellation requested at the next phase boundary.');
            expect(state.reads('long_ingest_cancel').map(call => call.arguments)).toEqual([{ space_id: 'demo', job_id: 'ingest-1' }]);
            state.jobs[0] = { ...state.jobs[0], status: 'cancelled', current_step: 'cancelled', finished_at: '2026-09-30T12:02:00Z' };
            await selected.getByRole('button', { name: 'Refresh operation', exact: true }).click();
            await expect(selected).toContainText('Cancelled');
            await expect(activity).toContainText('Cancellation requested at the next phase boundary.');
            const terminal = operationCalls().length;
            await page.clock.runFor(60001);
            expect(operationCalls()).toHaveLength(terminal);
            await evidence(page, state, info, 'activity-terminal-keeps-cancellation-outcome', viewport);
            await page.keyboard.press('Escape');
            state.jobs = [];
            await page.locator('#portalRefresh').click();
            await expect(activity.locator('[data-activity-key^="indexing:primary:"]')).toHaveCount(0);
            await expect(selected).toHaveCount(0);
            await expect(activity).toContainText('Cancellation requested at the next phase boundary.');
            expect(state.reads('long_ingest_cancel')).toHaveLength(1);
            await evidence(page, state, info, 'activity-empty-history-keeps-cancellation-outcome', viewport);
        } else {
        await page.getByRole('tab', { name: 'Ingestion jobs', exact: true }).click();
        await expect(page.locator('#sdIngestPage')).toHaveText('1–50 / 50');
        await expect(page.locator('[data-action="sd-ingest-inspect"]')).toHaveCount(50);
        const off = state.calls.length;
        await page.clock.runFor(60001);
        expect(state.calls).toHaveLength(off);
        await evidence(page, state, info, 'jobs-full-page-before-selection', viewport);
        await page.locator('[data-action="sd-ingest-inspect"]').first().click();
        await expect(page.locator('#sdIngestDetail')).toContainText('ingest-1');
        await expect(page.locator('#sdIngestDetail')).toContainText('42%');
        expect(state.reads('long_ingest_status')).toHaveLength(0);
        await evidence(page, state, info, 'jobs-first-selection', viewport);
        // Other fixture jobs finish while this selected job is being followed.
        // Terminal detail must stop only once no visible job still needs follow.
        state.jobs = state.jobs.map((job, i) => i && ['running', 'queued'].includes(job.status)
            ? { ...job, status: 'succeeded', current_step: 'done', progress_percent: 100, finished_at: '2026-09-30T12:02:00Z' } : job);
        await autoRefreshControl(page).check();
        await expect.poll(() => page.evaluate(() => PortalRefresh.state().busy)).toBe(false);
        const tick = state.calls.length;
        await page.clock.runFor(15001);
        await expect.poll(() => state.calls.length).toBe(tick + 1);
        expect(state.calls.at(-1).tool).toBe('long_ingest_list');
        await expect.poll(() => page.evaluate(() => PortalRefresh.state().busy)).toBe(false);
        state.hiddenJob = 'ingest-1';
        const missing = state.calls.length;
        await page.clock.runFor(15001);
        await expect.poll(() => state.calls.length).toBe(missing + 2);
        expect(state.calls.slice(missing).map(call => call.tool)).toEqual(['long_ingest_list', 'long_ingest_status']);
        await page.locator('#sdIngestDetail [data-action="sd-ingest-cancel"]').click();
        // The React shell confirms in the DS dialog; the legacy entry in #adminModal.
        await expect(page.locator(REACT_ENTRY ? '[role="dialog"]' : '#adminModal')).toContainText('ingest-1');
        expect(state.reads('long_ingest_cancel')).toHaveLength(0);
        await page.keyboard.press('Escape');
        expect(state.reads('long_ingest_cancel')).toHaveLength(0);
        await page.locator('#sdIngestDetail [data-action="sd-ingest-cancel"]').click();
        if (REACT_ENTRY) await page.getByRole('dialog', { name: 'Cancel ingestion' }).getByRole('button', { name: 'Request cancellation', exact: true }).click();
        else await page.locator('#modalConfirmBtn').click();
        const cancellation = page.locator('#sdIngestCancelResult');
        await expect(cancellation).toContainText('ingest-1');
        await expect(cancellation).toContainText('Cancellation requested');
        await expect(cancellation).toContainText('Updated');
        // §17.4 keeps the dated outcome outside an inspector that may close.
        await tabTo(page, cancellation.getByRole('button', { name: 'Check cancellation result', exact: true }));
        await evidence(page, state, info, 'jobs-cancellation-outcome', viewport);
        expect(state.reads('long_ingest_cancel').map(call => call.arguments)).toEqual([{ space_id: 'demo', job_id: 'ingest-1' }]);
        await expect.poll(() => page.evaluate(() => PortalRefresh.state().busy)).toBe(false);
        state.jobs[0] = { ...state.jobs[0], status: 'cancelled', current_step: 'cancelled', finished_at: '2026-09-30T12:02:00Z' };
        await page.clock.runFor(15001);
        await expect(page.locator('#sdIngestDetail')).toContainText(/cancelled/i);
        await expect(cancellation).toContainText('Job status: Cancelled');
        await expect.poll(() => page.evaluate(() => PortalRefresh.state().busy)).toBe(false);
        const terminal = state.calls.length;
        await page.clock.runFor(60001);
        expect(state.calls).toHaveLength(terminal);
        state.jobs = [];
        const emptyHistory = state.calls.length;
        await page.locator('[data-action="sd-long-refresh"]').click();
        await expect(page.locator('[data-action="sd-ingest-inspect"]')).toHaveCount(0);
        await expect(page.locator('#sdIngestDetail')).toBeHidden();
        await expect(page.locator('#sdIngestList')).toContainText('No ingestion history available');
        await expect(cancellation).toContainText('ingest-1');
        await expect(cancellation).toContainText('Job status: Cancelled');
        await expect(cancellation).toContainText('Updated');
        expect(state.calls.slice(emptyHistory).map(call => call.tool)).toEqual(['long_ingest_list']);
        expect(state.reads('long_ingest_cancel')).toHaveLength(1);
        // The checked outcome keeps the original response one disclosure away
        // (a DS Collapsible in React, a native details in the legacy entry).
        const disclosure = REACT_ENTRY ? cancellation.getByRole('button', { name: 'Cancellation request response', exact: true }) : cancellation.locator('summary');
        await disclosure.click();
        await expect(REACT_ENTRY ? cancellation : cancellation.locator('details')).toContainText('Cancellation requested at the next phase boundary.');
        await disclosure.click();
        await evidence(page, state, info, 'jobs-empty-history-keeps-cancellation-outcome', viewport);
        }
        // #1873: the former Graph tab is now the shared public explorer.
        // Its dense selection, hostile content, Fit and no-read assertions run
        // in the four #627 dense journeys in admin_portal_634.acceptance.spec.mjs.
    });
}

test('634 ownership: late graph read cannot paint after navigating to Documents', async ({ page }) => {
    const state = await routePortal(page);
    let release, released = false;
    const delayed = structuredClone(state.graph);
    delayed.archive = true;
    const sentinelNode = delayed.graph_view.nodes.find(node => node.node_type === 'entity');
    expect(sentinelNode).toBeTruthy();
    sentinelNode.label = 'Vault-only late sentinel';
    state.defer = { tool: 'graph_status', matches: req => req.arguments.include_graph === true && req.arguments.archive === true,
        body: delayed, onReleased: () => { released = true; }, promise: new Promise(resolve => { release = resolve; }) };
    await page.goto(`${ORIGIN}/#/spaces/demo/long/graph`);
    await expect.poll(() => state.reads('graph_status').filter(c => c.arguments.include_graph === true && c.arguments.archive === true).length).toBe(1);
    // The explorer is modal; browser navigation changes the route while its
    // delayed read is in flight without trying to click an inert tab behind it.
    await page.evaluate(() => { location.hash = '#/spaces/demo/documents'; });
    await expect(page.locator('[data-space-base="demo"]')).toBeVisible();
    await page.getByRole('tab', { name: 'Document graph', exact: true }).click();
    // #2701: the document graph body is the relations explorer itself (questions moved to the header palette).
    const graph = page.locator('[data-knowledge-corpus="document"]');
    await expect(graph.getByRole('tab', { name: 'Relations', exact: true })).toHaveCount(0);
    await expect.poll(() => state.reads('graph_status').filter(c => c.arguments.include_graph === true && !c.arguments.archive).length).toBe(1);
    // Observe the Documents snapshot before releasing the held Vault reply.
    await expect(graph).toContainText('160 / 267 nodes · 320 / 420 relations received');
    const search = graph.getByRole('searchbox', { name: 'Find a node' });
    await search.fill('Vault-only late sentinel');
    await expect(graph.getByText('No matching node')).toBeVisible();
    release();
    await expect.poll(() => released).toBe(true);
    // Give a transport that ignores abort time to deliver its late response.
    await page.waitForTimeout(800);
    await expect(graph.getByText('No matching node')).toBeVisible();
    await expect(graph.getByRole('button', { name: 'Inspect Vault-only late sentinel' })).toHaveCount(0);
    await expect(page).toHaveURL(/\/documents$/);
    expect(state.reads('graph_status').filter(c => c.arguments.include_graph === true)).toHaveLength(2);
    expect(state.unexpected).toEqual([]);
});

test('634 errors retain real catalog data and warnings without false empty state', async ({ page }, info) => {
    test.skip(REACT_ENTRY, '#1584: Retired React Space presentation; replaced by accepted BASE1510/LONG1517 child suites and admin_space_switch_1520');
    await configureViewport(page, VIEWPORTS[0]);
    const state = await routePortal(page, { documentEnvelope: { partial: true, warnings: [{ message: `Synthetic partial catalog. ${HOSTILE}` }] } });
    await enterLong(page, 'documents');
    await expect(page.locator('#sdDocumentsList')).toContainText('Synthetic partial catalog');
    state.fail = { tool: 'long_document_list' };
    await page.locator('[data-action="sd-long-refresh"]').click();
    await expect(page.locator('#sdDocumentsFreshness')).toContainText('Synthetic service unavailable');
    await expect(page.locator('[data-action="sd-document-inspect"]')).toHaveCount(50);
    await evidence(page, state, info, 'documents-partial-read-error', VIEWPORTS[0]);
});

// #1871: the status variants are read where the documents are: the Documents tab carries the documentary status and the
// Memory Vault the capture summary, both from the one graph_status read the Space already performs.
for (const viewport of VIEWPORTS) {
    test(`634 status response variants stay honest beside the content — ${viewport.name}`, async ({ page }, info) => {
        await configureViewport(page, viewport);
        const state = await routePortal(page);
        await page.goto(`${ORIGIN}/#/spaces/demo/documents`);
        const status = page.locator('[data-lstat="documents"]');
        await expect(status).toContainText('Connected and reachable');
        const healthReads = () => state.reads('system_health').length;
        await expect.poll(healthReads).toBe(1);
        const base = structuredClone(state.graph);
        for (const [name, overrides, expected] of [
            ['healthy', {}, 'Connected and reachable'],
            ['unbound', { connected: false, embedded: true, bound: false }, 'Waiting for the first ingestion'],
            ['unreachable', { reachable: false, error: `Synthetic Graph outage ${HOSTILE}` }, 'Embedded long runtime unreachable'],
            ['unknown-binding', { reachable: false, binding: null }, 'binding unknown'],
            ['explicit-unreachable', { reachable: false, binding: 'explicit', config: { ontology: 'general', url: 'https://synthetic.invalid/mcp', memory_id: 'synthetic-memory' } }, 'Explicit long runtime unreachable'],
            ['partial', { graph_stats: { entity_count: 217 } }, 'Partial LONG status'],
        ]) {
            state.graph = { ...base, ...overrides };
            state.pendingPartial = name === 'partial';
            const before = state.reads('graph_status').length;
            const healthBefore = healthReads();
            await page.locator('#portalRefresh').click();
            await expect.poll(() => state.reads('graph_status').length).toBeGreaterThan(before);
            await expect.poll(healthReads).toBe(healthBefore + 1);
            await expect(status).toContainText(expected);
            if (name === 'healthy') await expect(status).not.toContainText('Partial LONG status');
            if (name === 'unbound') {
                await expect(status).toContainText('Unbound');
                await expect(status).toContainText('Graph statistics unavailable');
            }
            if (name === 'partial') {
                await status.getByRole('button', { name: 'Diagnostics', exact: true }).click();
                const diagnostics = page.getByRole('dialog', { name: 'Documents diagnostics', exact: true });
                await expect(diagnostics.getByLabel('Document graph inventory').locator('dd'))
                    .toHaveText(['Unavailable', '217', 'Unavailable']);
            }
            await evidence(page, state, info, `status-${name}`, viewport);
        }
        // #2699: a zero backlog is not a capture problem, so Long shows no capture alert and no backlog figure; it is
        // never presented as proof that every MID file is indexed.
        state.pendingPartial = false;
        state.graph = { ...base, mid_archive_projection: { pending: 0, oldest_at: null } };
        const healthBeforeNavigation = healthReads();
        await page.goto(`${ORIGIN}/#/spaces/demo/memory/long`);
        await expect(page.locator('.hm-lmem')).not.toHaveAttribute('data-lmem-state', 'loading');
        await expect(page.locator('[data-lstat="capture"], [data-lstat-pending], .hm-lmem-body > .hm-lstat')).toHaveCount(0);
        await expect(page.locator('.hm-lmem')).not.toContainText(/Captures pending|every current MID file is indexed/);
        expect(healthReads()).toBe(healthBeforeNavigation);
    });
}
