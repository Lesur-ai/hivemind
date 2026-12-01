// Empty-state acceptance for the integrated Portal contract; ordinary CI, no xfail/skip.
import { playwrightTimeout } from './timeout-budget.mjs';
import { expect as baseExpect } from '@playwright/test';
import { test, routePortal, configureViewport, enterLong, evidence, VIEWPORTS, ORIGIN, HOSTILE, REACT_ENTRY } from './fixtures/portal-634.mjs';

const expect = baseExpect.configure({ timeout: playwrightTimeout(5000) });
const panels = {
    documents: { tab: 'Documents', tool: 'long_document_list', list: '#sdDocumentsList', detail: '#sdDocumentDetail', inspect: 'sd-document-inspect', page: 'sd-documents-page', empty: /no documents/i },
    jobs: { tab: 'Ingestion jobs', tool: 'long_ingest_list', list: REACT_ENTRY ? '.hm-activity' : '#sdIngestList', detail: REACT_ENTRY ? '[role="dialog"]' : '#sdIngestDetail', inspect: 'sd-ingest-inspect', page: 'sd-ingest-page', empty: REACT_ENTRY ? /no recent operation reported/i : /no ingestion (?:jobs|history)/i },
    graph: { tool: 'graph_status' }, // Routed explorer is exercised in the graph branches below.
};
const idle = { space_id: 'demo', lane_state: 'idle', queued_count: 0, running_job: null, queued_jobs: [], latest_jobs: [], guarantee: 'best_effort_in_process' };

async function noInspector(page, selector) {
    if (!await page.locator(selector).count()) return;
    const box = await page.locator(selector).boundingBox();
    expect.soft(box?.height || 0, 'No large phantom inspector without a selection').toBeLessThan(100);
}
async function noPagination(page, panel) {
    if (!panel.page) return;
    const buttons = REACT_ENTRY && panel === panels.jobs
        ? page.getByRole('navigation', { name: 'Documents ingestion pages' }).getByRole('button')
        : page.locator(`[data-action="${panel.page}"]`);
    for (const button of await buttons.all()) {
        if (await button.isVisible()) await expect.soft(button, 'An empty page has no active pager').toBeDisabled();
    }
}
async function noHomePager(page) {
    await expect.soft(page.locator('#dashPrevPage'), 'No Previous spaces control on Dashboard').toBeHidden();
    await expect.soft(page.locator('#dashNextPage'), 'No Next spaces control on Dashboard').toBeHidden();
}
async function framed(page) {
    expect.soft(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1), 'Empty state fits viewport').toBe(true);
}
async function frameEmptyState(page, region, viewport) {
    // The legacy empty state, or the design system EmptyState (title, description, actions) of a migrated panel.
    const parts = region.locator('.state-empty h3, .state-empty .state-hint, .state-empty .btn, [data-slot="empty-state"] :is([data-slot="empty-state-title"], [data-slot="empty-state-description"], button, a)');
    expect(await parts.count()).toBeGreaterThanOrEqual(2);
    for (const part of await parts.all()) await expect(part).toBeVisible();
    const rectangles = () => parts.evaluateAll(elements => elements.map(el => el.getBoundingClientRect().toJSON()));
    const topbarBottom = await page.locator('#portalTopbar').evaluate(el => el.getBoundingClientRect().bottom);
    const wheels = [];
    await page.mouse.move(viewport.width - 30, viewport.height - 30);
    for (let step = 0; step < 5; step++) {
        const boxes = await rectangles();
        const delta = boxes.some(r => r.bottom > viewport.height) ? 200 : boxes.some(r => r.top < topbarBottom) ? -200 : 0;
        if (!delta) break;
        await page.mouse.wheel(0, delta); wheels.push(delta);
        await expect.poll(async () => (await rectangles()).map(r => r.y)).not.toEqual(boxes.map(r => r.y));
    }
    await expect.poll(async () => (await rectangles()).every(r => r.top >= topbarBottom && r.bottom <= viewport.height)).toBe(true);
    return { wheels, topbarBottom, rectangles: await rectangles(), framing: 'Bounded native wheel; title, hint and actions fully inside the unobscured viewport' };
}

// #699: Dashboard empty states are one compact line inside the first screen.
async function oneLineState(page, region, viewport) {
    const line = region.locator(REACT_ENTRY ? '.hm-home-state' : '.state-empty--compact');
    await expect(line).toHaveCount(1);
    await line.scrollIntoViewIfNeeded();
    const box = await line.boundingBox();
    expect(box.height, 'one-line empty state').toBeLessThanOrEqual(64);
    expect(box.y + box.height, 'empty state inside the viewport').toBeLessThanOrEqual(viewport.height);
    return { framing: 'One compact line (#699)', box };
}

for (const viewport of [VIEWPORTS[0], VIEWPORTS[2]]) {
    for (const manager of [true, false]) {
        test(`#633 zero visible spaces, relevant ${manager ? 'manager' : 'writer'} actions — ${viewport.name}`, async ({ page }, info) => {
            await configureViewport(page, viewport);
            const state = await routePortal(page, { spaces: [], lanes: [], permissions: manager ? ['read', 'write', 'manage', 'admin'] : ['read', 'write'] });
            await page.goto(`${ORIGIN}/#/dashboard`);
            await expect(page.locator(REACT_ENTRY ? '.hm-home-activity' : '#dashSpacesEmpty')).toContainText(REACT_ENTRY ? 'Nothing to recap yet' : 'No spaces yet.');
            state.observations = { emptyStateFraming: await oneLineState(page, page.locator(REACT_ENTRY ? '.hm-home-activity' : '#dashSpacesEmpty'), viewport) };
            await evidence(page, state, info, `home-zero-spaces-${manager ? 'manager' : 'writer'}`, viewport);
            await noHomePager(page);
            if (REACT_ENTRY) await expect(page.locator('#dashStartConsolidationBtn')).toHaveCount(0);
            else await expect.soft(page.locator('#dashStartConsolidationBtn')).toBeDisabled();
            await expect.soft(page.locator('#dashAddNotes')).toHaveCount(0);
            // #698/#1458/#2118: no space, no active work: Home has no work strip (the deployment-wide Operations
            // page is retired) and the statistics are an explicit state, never a loading loop.
            await expect.soft(page.locator('#dashActive')).toHaveCount(0);
            await expect.soft(page.locator('#dashKpis')).toHaveCount(0);
            // Home budgets stop here; following Create space has its own reads.
            expect(state.reads('bank_consolidation_queues')).toHaveLength(0);
            expect(state.reads('live_read')).toHaveLength(0);
            // #804: the shell reads the cached service heartbeat once per session (never a probe).
            await expect.poll(() => state.reads('system_health').length).toBe(1);
            const create = page.locator('#dashSpacesEmpty').getByRole('link', { name: /create a space/i });
            if (REACT_ENTRY) {
                await expect(page.getByRole('heading', { name: 'Your spaces start here' })).toBeVisible();
                await expect(page.locator('[data-home-chart]')).toHaveCount(1);
                await expect(page.locator('.hm-home-histogram, .hm-home-totals')).toHaveCount(0);
                await expect(page.getByRole('button', { name: 'Consolidate stale', exact: true })).toHaveCount(0);
                await page.evaluate(() => { location.hash = '#/spaces'; });
                await expect(page.locator('#spacesTableWrap').getByRole('button', { name: 'Create space', exact: true })).toHaveCount(manager ? 1 : 0);
                await framed(page);
                return;
            }
            if (manager) {
                await expect.soft(create).toBeVisible();
                await create.click();
                await expect(page).toHaveURL(/#\/spaces$/);
                await expect.soft(page.locator('#spacesTableWrap').getByRole('button', { name: 'Create space', exact: true })).toBeVisible();
            } else {
                await expect.soft(create).toHaveCount(0);
            }
            await framed(page);
        });
    }

    test(`#633 idle space and explicit empty notes are complete states — ${viewport.name}`, async ({ page }, info) => {
        await configureViewport(page, viewport);
        const state = await routePortal(page, { spaces: [{ space_id: 'demo', live_notes_count: 0, bank_files_count: 0 }], lanes: [idle], notes: [] });
        await page.goto(`${ORIGIN}/#/dashboard`);
        await expect(page.locator('#dashActive')).toHaveCount(0);
        expect(state.reads('live_read')).toHaveLength(0);
        await expect(page.locator(REACT_ENTRY ? '.hm-home-activity' : '#dashSpacesEmpty')).toContainText(REACT_ENTRY ? 'Nothing to recap yet' : 'No consolidations yet.');
        expect(state.reads('bank_consolidation_queues')).toHaveLength(0);
        // #699: the Dashboard no longer reads notes; they stay in Space › Memory.
        await expect(page.locator('.dash-notes, #dashNoteSpace, #dashNotesPanel')).toHaveCount(0);
        state.observations = { emptyStateFraming: await oneLineState(page, page.locator(REACT_ENTRY ? '.hm-home-activity' : '#dashSpacesEmpty'), viewport) };
        await evidence(page, state, info, 'home-idle-and-empty-notes', viewport);
        await noHomePager(page);
        await expect.soft(page.locator(REACT_ENTRY ? '.hm-home-activity' : '#dashSpacesEmpty')).not.toContainText(/loading|not loaded|unavailable/i);
        expect(state.reads('bank_consolidation_queues')).toHaveLength(0);
        expect(state.reads('live_read')).toHaveLength(0);
        // #804: the shell reads the cached service heartbeat once per session (never a probe).
        await expect.poll(() => state.reads('system_health').length).toBe(1);
        await framed(page);
    });

    for (const name of Object.keys(panels)) {
        const panel = panels[name];
        test(`#634 zero ${name}, no pager or phantom inspector — ${viewport.name}`, async ({ page }, info) => {
            test.skip(REACT_ENTRY && name === 'documents', '#1584: Retired React Space presentation; replaced by accepted BASE1510/LONG1517 child suites and admin_space_switch_1520');
            await configureViewport(page, viewport);
            const state = await routePortal(page, { documents: [], jobs: [] });
            state.graph.graph_view = { status: 'ok', nodes: [], edges: [], node_count: 0, edge_count: 0, total_node_count: 0, total_edge_count: 0, truncated: false };
            state.graph.graph_stats = { document_count: 0, entity_count: 0, relation_count: 0, entity_types: {} };
            if (name === 'graph') {
                await page.goto(`${ORIGIN}/#/spaces/demo/documents/graph`);
                const dialog = page.getByRole('dialog', { name: /Knowledge graph/ });
                await expect(dialog).toContainText('No document is indexed yet');
                await expect(dialog).not.toContainText(/loading|unavailable/i);
                await expect(dialog.locator('[data-graph-details], .hm-space-graph-node')).toHaveCount(0);
                await expect(dialog.getByRole('button', { name: 'Open Documents' })).toBeVisible();
                await expect(dialog.getByRole('button', { name: 'Open Overview' })).toBeVisible();
                await evidence(page, state, info, 'graph-zero', viewport);
                expect(state.reads('long_document_get')).toHaveLength(0);
                expect(state.reads('long_ingest_status')).toHaveLength(0);
                await framed(page);
                return;
            }
            await enterLong(page, name);
            if (REACT_ENTRY && name === 'jobs') await expect(page.getByRole('button', { name: /^Details |Cancel indexing/ })).toHaveCount(0);
            await expect(page.locator(panel.list)).toContainText(panel.empty);
            if (REACT_ENTRY && name === 'jobs') await page.locator('.hm-activity [data-slot="empty-state"]').scrollIntoViewIfNeeded();
            state.observations = { emptyStateFraming: await frameEmptyState(page, page.locator(panel.list), viewport) };
            await evidence(page, state, info, `${name}-zero`, viewport);
            await noPagination(page, panel);
            await noInspector(page, panel.detail);
            if (panel.inspect) await expect.soft(page.locator(`[data-action="${panel.inspect}"]`)).toHaveCount(0);
            await expect.soft(page.locator(panel.list)).not.toContainText(/loading|unavailable/i);
            expect(state.reads('long_document_get')).toHaveLength(0);
            expect(state.reads('long_ingest_status')).toHaveLength(0);
            await framed(page);
        });

        test(`#634 ${name} loading and first-read failure cannot masquerade as empty — ${viewport.name}`, async ({ page }, info) => {
            test.skip(REACT_ENTRY && name === 'documents', '#1584: Retired React Space presentation; replaced by accepted BASE1510/LONG1517 child suites and admin_space_switch_1520');
            await configureViewport(page, viewport);
            const state = await routePortal(page);
            if (name === 'graph') {
                let release;
                const matches = req => req.arguments.include_graph === true && !req.arguments.archive;
                state.defer = { tool: 'graph_status', matches, promise: new Promise(resolve => { release = resolve; }) };
                state.fail = { tool: 'graph_status', matches, message: `Synthetic unavailable graph. ${HOSTILE}` };
                await page.goto(`${ORIGIN}/#/spaces/demo/documents/graph`);
                const dialog = page.getByRole('dialog', { name: /Knowledge graph/ });
                await expect(dialog).toContainText('Loading the knowledge graph');
                await expect(dialog).not.toContainText(/No document is indexed|not enough linked/i);
                await evidence(page, state, info, 'graph-loading', viewport);
                const response = page.waitForResponse(r => r.url().endsWith('/api/tool') && r.request().postDataJSON().tool === 'graph_status' && r.request().postDataJSON().arguments.include_graph === true);
                release(); await response;
                await expect(dialog).toContainText('Could not load the knowledge graph');
                await expect(dialog).not.toContainText(/No document is indexed|not enough linked|Loading the knowledge graph/i);
                await expect(dialog.locator('[data-graph-details], .hm-space-graph-node')).toHaveCount(0);
                await expect(dialog.locator('img')).toHaveCount(0);
                await evidence(page, state, info, 'graph-first-read-failure', viewport);
                expect(state.reads('graph_status').filter(call => matches(call))).toHaveLength(1);
                await framed(page);
                return;
            }
            if (REACT_ENTRY && name === 'jobs') {
                let release;
                state.defer = { tool: 'long_ingest_list', promise: new Promise(resolve => { release = resolve; }) };
                state.fail = { tool: 'long_ingest_list', message: `Synthetic unavailable jobs. ${HOSTILE}` };
                await page.goto(`${ORIGIN}/#/spaces/demo/activity?source=documents&family=indexing&status=failed`);
                const activity = page.getByRole('region', { name: 'Space activity', exact: true });
                await expect(activity).toContainText('Reading activity');
                await expect(activity).not.toContainText(panels.jobs.empty);
                await evidence(page, state, info, 'jobs-activity-loading', viewport);
                release();
                await expect(activity).toContainText('Activity history unavailable');
                await expect(activity.locator('[data-slot="empty-state"]')).not.toContainText('clear the filters');
                await expect(activity).not.toContainText(panels.jobs.empty);
                await expect(page.getByRole('dialog')).toHaveCount(0);
                await noPagination(page, panels.jobs);
                await evidence(page, state, info, 'jobs-activity-unavailable', viewport);
                await framed(page);
                return;
            }
            await enterLong(page);
            let release;
            state.defer = { tool: panel.tool, promise: new Promise(resolve => { release = resolve; }) };
            state.fail = { tool: panel.tool, message: `Synthetic unavailable ${name}. ${HOSTILE}` };
            const before = state.reads(panel.tool).length;
            if (REACT_ENTRY && name === 'graph') await page.evaluate(() => { location.hash = '#/spaces/demo/documents/graph'; });
            else await page.getByRole('tab', { name: panel.tab, exact: true }).click();
            await expect.poll(() => state.reads(panel.tool).length).toBe(before + 1);
            // The React jobs panel is its own host, outside the legacy #sdLongBody.
            const body = page.locator(REACT_ENTRY && name === 'jobs' ? '#sdJobsReactHost' : '#sdLongBody');
            await expect(body).toContainText(/loading/i);
            await evidence(page, state, info, `${name}-loading`, viewport);
            await expect.soft(page.locator(panel.list)).not.toContainText(panel.empty);
            const response = page.waitForResponse(r => r.url().endsWith('/api/tool') && r.request().postDataJSON().tool === panel.tool);
            release();
            await response;
            await expect(body).toContainText(`Synthetic unavailable ${name}`);
            await evidence(page, state, info, `${name}-first-read-failure`, viewport);
            await expect.soft(page.locator(panel.list)).not.toContainText(panel.empty);
            await expect.soft(body).not.toContainText(/loading/i);
            await noInspector(page, panel.detail);
            await noPagination(page, panel);
            expect(state.reads(panel.tool)).toHaveLength(before + 1);
            await framed(page);
        });
    }

    for (const name of ['documents', 'jobs']) {
        const panel = panels[name];
        test(`#634 ${name} filter without results remains distinct from empty inventory — ${viewport.name}`, async ({ page }, info) => {
            test.skip(REACT_ENTRY && name === 'documents', '#1584: Retired React Space presentation; replaced by accepted BASE1510/LONG1517 child suites and admin_space_switch_1520');
            await configureViewport(page, viewport);
            const state = await routePortal(page);
            await enterLong(page, name);
            if (REACT_ENTRY && name === 'jobs') {
                const activity = page.getByRole('region', { name: 'Space activity', exact: true });
                await expect(activity.getByRole('button', { name: /^Details / })).toHaveCount(50);
                await page.getByRole('textbox', { name: 'Ingestion batch', exact: true }).fill('no-such-synthetic-batch');
                await page.getByRole('button', { name: 'Apply criteria', exact: true }).click();
                await expect(activity).toContainText('No operation matches');
                expect(state.reads('long_ingest_list').at(-1).arguments).toMatchObject({ batch_id: 'no-such-synthetic-batch', limit: 50, offset: 0 });
                await expect(page.getByRole('dialog')).toHaveCount(0);
                await noPagination(page, panels.jobs);
                expect(state.jobs).toHaveLength(50);
                await evidence(page, state, info, 'jobs-activity-filter-no-results', viewport);
                const clear = page.getByRole('button', { name: 'Clear criteria', exact: true });
                await clear.focus(); await page.keyboard.press('Enter');
                await expect(page.getByRole('textbox', { name: 'Ingestion batch', exact: true })).toHaveValue('');
                await expect(activity.locator('[data-activity-key^="indexing:primary:"]').getByRole('button', { name: /^Details / })).toHaveCount(50);
                await expect(clear).toBeFocused();
                await framed(page);
                return;
            }
            await expect(page.locator(`[data-action="${panel.inspect}"]`)).toHaveCount(50);
            if (name === 'documents') await page.locator('#sdDocumentQuery').fill('no-such-synthetic-source');
            else await page.locator('#sdIngestBatch').fill('no-such-synthetic-batch');
            await page.locator(`[data-action="${name === 'documents' ? 'sd-documents-apply' : 'sd-ingest-apply'}"]`).click();
            await expect(page.locator(panel.list)).toContainText(/no .*match/i);
            expect(state.reads(panel.tool).at(-1).arguments).toMatchObject(name === 'documents'
                ? { query: 'no-such-synthetic-source', limit: 50, offset: 0 }
                : { batch_id: 'no-such-synthetic-batch', limit: 50, offset: 0 });
            await evidence(page, state, info, `${name}-filter-no-results`, viewport);
            await noPagination(page, panel);
            await noInspector(page, panel.detail);
            await expect.soft(page.locator(`[data-action="${panel.inspect}"]`)).toHaveCount(0);
            expect(state[name]).toHaveLength(50);
            await page.getByRole('button', { name: 'Clear filters', exact: true }).click();
            await expect(page.locator(`[data-action="${panel.inspect}"]`)).toHaveCount(50);
            expect(state.reads(panel.tool).at(-1).arguments).toMatchObject(name === 'documents' ? { query: '', status: '', offset: 0 } : { batch_id: '', status: '', offset: 0 });
            await framed(page);
        });
    }

    test(`#629 partial empty catalog shows incompleteness and warning — ${viewport.name}`, async ({ page }, info) => {
        test.skip(REACT_ENTRY, '#1584: Retired React Space presentation; replaced by accepted BASE1510/LONG1517 child suites and admin_space_switch_1520');
        await configureViewport(page, viewport);
        const state = await routePortal(page, { documents: [], documentEnvelope: { partial: true, total_count: null, warnings: [{ message: `Synthetic incomplete catalog ${HOSTILE}` }] } });
        await enterLong(page, 'documents');
        await expect(page.locator('#sdDocumentsList')).toContainText(/partial/i);
        await expect(page.locator('#sdDocumentsList')).toContainText('Synthetic incomplete catalog');
        await evidence(page, state, info, 'documents-partial-empty', viewport);
        await expect.soft(page.locator('#sdDocumentsPage')).toContainText(/unavailable|unknown|—/i);
        await noPagination(page, panels.documents);
        await noInspector(page, panels.documents.detail);
        await framed(page);
    });

    test(`#632 writer permission has no empty-history mutation actions — ${viewport.name}`, async ({ page }, info) => {
        await configureViewport(page, viewport);
        const state = await routePortal(page, { permissions: ['read', 'write'], jobs: [] });
        await enterLong(page, 'jobs');
        await expect(page.locator(panels.jobs.list)).toContainText(panels.jobs.empty);
        await evidence(page, state, info, 'jobs-empty-writer-permission', viewport);
        await expect.soft(page.locator('[data-action="sd-ingest-cancel"]')).toHaveCount(0);
        if (REACT_ENTRY) await expect(page.getByRole('button', { name: /Cancel indexing|Retry consolidation|Start a consolidation/ })).toHaveCount(0);
        await noPagination(page, panels.jobs);
        await noInspector(page, panels.jobs.detail);
        expect(state.reads('long_ingest_cancel')).toHaveLength(0);
        expect(state.calls.filter(call => /^(admin_|backup_|space_(create|delete|update)|bank_(repair|compact|gc))/.test(call.tool))).toHaveLength(0);
        await framed(page);
    });
}
