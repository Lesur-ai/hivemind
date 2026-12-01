// Strict final recipe, included in ordinary Admin E2E CI by *.spec.mjs.
// Known base defects remain ordinary failing assertions, with no xfail/skip.
import { playwrightTimeout } from './timeout-budget.mjs';
import { expect as baseExpect } from '@playwright/test';
import { test, tabTo, expectModernSelectedClear, expectModernLabelAssociation, routePortal, configureViewport, enterLong, closeDocumentInspector, evidence, expectReachableDetail, VIEWPORTS, ORIGIN, HOSTILE } from './fixtures/portal-634.mjs';
import { REACT_ENTRY, documentFilter } from './fixtures/portal-entry.mjs';

const expect = baseExpect.configure({ timeout: playwrightTimeout(5000) });
const action = (page, name) => page.locator(`[data-action="${name}"]`);
async function frame(page) {
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
    expect(await page.locator('.content').evaluate(el => el.scrollWidth <= el.clientWidth + 1)).toBe(true);
}
async function touch(locator, viewport) {
    if (viewport.width !== 390) return;
    // React DS controls keep a 32px box inside a 44px ::after pointer region
    // (PR #1356 R1-F1); measure it as smallTouchTargets does.
    const box = REACT_ENTRY ? await locator.evaluate(el => {
        const r = el.getBoundingClientRect(), p = getComputedStyle(el, '::after');
        const expanded = p.content === '""' && p.position === 'absolute';
        return { width: expanded ? Math.max(r.width, parseFloat(p.width) || 0, parseFloat(p.minWidth) || 0) : r.width,
            height: expanded ? Math.max(r.height, parseFloat(p.height) || 0, parseFloat(p.minHeight) || 0) : r.height };
    }) : await locator.boundingBox();
    expect(box.height, 'Mobile action target height').toBeGreaterThanOrEqual(44);
    expect(box.width, 'Mobile action target width').toBeGreaterThanOrEqual(44);
}
async function focusedRing(locator) {
    await expect(locator).toBeFocused();
    const ring = await locator.evaluate(el => {
        const s = getComputedStyle(el);
        return s.outlineStyle !== 'none' && Number.parseFloat(s.outlineWidth) >= 2 || s.boxShadow !== 'none';
    });
    expect(ring, 'Keyboard focus has a visible outline or shadow').toBe(true);
}
for (const viewport of VIEWPORTS) {
    test(`#630 named rail and drawer keyboard journey — ${viewport.name}`, async ({ page }, info) => {
        await configureViewport(page, viewport);
        const state = await routePortal(page);
        await page.goto(`${ORIGIN}/#/dashboard`);
        await expect(page.locator('h1')).toHaveText('Home');
        await evidence(page, state, info, 'navigation-rail', viewport);
        if (viewport.width < 1024 || viewport.zoom) await page.getByRole('button', { name: /menu/i }).click();
        for (const [href, name] of [['#/dashboard', 'Home'], ['#/spaces', 'Spaces'], ['#/consolidation', 'Consolidation'], ['#/audit', 'Audit'], ...(REACT_ENTRY ? [] : [['#/access', 'Access']]), ['#/analytics', 'Analytics'], ['#/operator/configuration', 'Configuration'], ['#/operator/maintenance', 'Maintenance']]) {
            await expect(page.locator(`#sidebar a[href="${href}"]:not(.sidebar-brand)`)).toHaveAccessibleName(name);
        }
        // #1740: a token session has no identity screen since legacy token administration was removed.
        await expect(page.locator('#sidebar a[href="#/identity"]')).toHaveCount(0);
        // #699: the operator navigation no longer links to /live.
        await expect(page.locator('#sidebar a[href="/live"]')).toHaveCount(0);
        const spaces = page.getByRole('link', { name: 'Spaces', exact: true });
        await tabTo(page, spaces);
        await focusedRing(spaces);
        await page.keyboard.press('Enter');
        await expect(page).toHaveURL(/#\/spaces$/);
        // #781: below 768px the closed menu band hides its links; the state stays on the link.
        // The React shell renders them only in the open drawer, so it is read there.
        const narrow = viewport.width < 1024 || viewport.zoom;
        if (!(REACT_ENTRY && narrow)) await expect(page.locator('#sidebar a[href="#/spaces"]:not(.sidebar-brand)')).toHaveAttribute('aria-current', 'page');
        if (narrow) {
            // React: navigation closes the drawer (admin_react_shell_1196); its Close menu button then goes.
            if (REACT_ENTRY) await expect(page.getByRole('dialog', { name: 'Primary' })).toBeHidden();
            await page.getByRole('button', { name: REACT_ENTRY ? 'Menu' : /menu/i, exact: REACT_ENTRY }).click();
            await expect(spaces).toHaveAccessibleName('Spaces');
            await expect(page.locator('#sidebar a[href="#/spaces"]:not(.sidebar-brand)')).toHaveAttribute('aria-current', 'page');
            await evidence(page, state, info, 'navigation-open-menu', viewport);
            await page.keyboard.press('Escape');
            await expect(page.getByRole('button', { name: REACT_ENTRY ? 'Menu' : /menu/i, exact: REACT_ENTRY })).toBeFocused();
        }
        await frame(page);
    });

    test(`#627 dense graph search, relation, neighbor, Back — ${viewport.name}`, async ({ page }, info) => {
        await configureViewport(page, viewport);
        const state = await routePortal(page);
        await page.goto(`${ORIGIN}/#/spaces/demo/documents/graph`);
        await expect.poll(() => state.reads('system_health').map(call => call.arguments)).toEqual([{}]);
        // Only the scheduled reader is disabled. Any request made by the graph still counts.
        await page.evaluate(() => PortalRefresh.setHealthReader(null));
        const dialog = page.getByRole('dialog', { name: /Knowledge graph/ });
        await expect(dialog).toContainText('160 / 267 nodes · 320 / 420 relations received');
        await expect(dialog.locator('.hm-space-graph-legend')).toContainText('Document');
        await dialog.getByRole('button', { name: 'All nodes' }).click();
        await expect(dialog.locator('.hm-space-graph-node')).toHaveCount(160);
        await expect(dialog.locator('.hm-space-graph-edge')).toHaveCount(320);
        await expectModernLabelAssociation(dialog);
        await page.waitForLoadState('networkidle');
        const requests = state.calls.length;
        await dialog.getByRole('searchbox', { name: 'Find a node' }).fill('Entity 51');
        const selected = dialog.locator('.hm-space-graph-list button').first();
        await tabTo(page, selected); await page.keyboard.press('Enter');
        const details = dialog.locator('[data-graph-details]');
        await expect(details).toContainText('Synthetic evidence for entity 51');
        await expect(details.locator('img')).toHaveCount(0);
        await expect(details).toContainText(/outgoing/i);
        await expect(details).toContainText(/incoming/i);
        await expect(dialog.locator('[data-graph-bounded]')).toContainText(/snapshot/);
        await dialog.getByRole('button', { name: 'Show neighborhood' }).click();
        await expect(dialog.locator('.hm-space-graph-node')).toHaveCount(5);
        await expectModernSelectedClear(dialog, 'n51');
        await expectModernLabelAssociation(dialog);
        const labels = dialog.locator('.hm-space-graph-canvas [data-label-for]');
        expect(await labels.evaluateAll(nodes => nodes.every(n => n.getBoundingClientRect().height >= 10))).toBe(true);
        await evidence(page, state, info, 'graph-selected-before-neighbor', viewport);
        const neighbor = details.getByRole('button', { name: /Entity 52/ }).first();
        await tabTo(page, neighbor); await page.keyboard.press('Enter');
        await expect(details).toContainText('Synthetic evidence for entity 52');
        await dialog.getByRole('button', { name: '← Back' }).click();
        await expect(details).toContainText('Synthetic evidence for entity 51');
        const zoom = dialog.getByRole('button', { name: 'Zoom in' });
        await touch(zoom, viewport); await zoom.click();
        await dialog.getByRole('button', { name: 'Fit graph' }).click();
        expect(state.calls).toHaveLength(requests);
        expect(state.reads('long_query')).toHaveLength(0);
        await frame(page);
        await evidence(page, state, info, 'graph-neighbor-return', viewport);

        // Reuse the same server projection with a dense, 120-neighbor hub.
        const projection = state.graph.graph_view, selectedId = 'n51';
        const hubNeighbors = projection.nodes.filter(node => node.id !== selectedId).slice(0, 120);
        projection.edges = [...hubNeighbors.map((node, i) => ({ id: `caption-hub-${i}`, from: selectedId, to: node.id, type: 'RELATED_TO', weight: 1 })),
            ...projection.edges.filter(edge => edge.from !== selectedId && edge.to !== selectedId).slice(0, 200)];
        // #2697: the Space header draws the Memory vault graph (archive) and the Documents graph together, so a page load
        // reads each graph once: one read per graph and per page load, never twice, and none on search, selection,
        // neighbourhood, zoom or fit (asserted above).
        const graphReadsOf = archive => () => state.reads('graph_status')
            .filter(call => call.arguments.include_graph === true && (call.arguments.archive === true) === archive).length;
        const vaultReads = graphReadsOf(true), documentReads = graphReadsOf(false);
        const [beforeVault, beforeDocuments] = [vaultReads(), documentReads()];
        await page.reload();
        await expect.poll(vaultReads).toBe(beforeVault + 1);
        await expect.poll(documentReads).toBe(beforeDocuments + 1);
        await expect(dialog).toContainText('160 / 267 nodes · 320 / 420 relations received');
        await dialog.getByRole('searchbox', { name: 'Find a node' }).fill('Entity 51');
        await dialog.locator('.hm-space-graph-list button').first().click();
        await dialog.getByRole('button', { name: 'Show neighborhood' }).click();
        await expect(dialog.locator('.hm-space-graph-node')).toHaveCount(121);
        await expectModernSelectedClear(dialog, selectedId);
        await expectModernLabelAssociation(dialog);
        expect(vaultReads()).toBe(beforeVault + 1);
        expect(documentReads()).toBe(beforeDocuments + 1);
        expect(state.reads('long_query')).toHaveLength(0);
        await evidence(page, state, info, 'graph-selected-linked-caption', viewport);
    });

    for (const index of [0, 49]) {
        test(`#629 full 50-row homonym selection ${index + 1}, detail and return — ${viewport.name}`, async ({ page }, info) => {
            test.skip(REACT_ENTRY, '#1584: Retired React Space presentation; replaced by accepted BASE1510/LONG1517 child suites and admin_space_switch_1520');
            await configureViewport(page, viewport);
            const state = await routePortal(page);
            await enterLong(page, 'documents');
            const inspect = action(page, 'sd-document-inspect').nth(index);
            await expect(action(page, 'sd-document-inspect')).toHaveCount(50);
            await evidence(page, state, info, `documents-list-select-${index + 1}`, viewport);
            const rowBefore = inspect.locator('xpath=ancestor::tr');
            await expect(rowBefore.locator('.sd-document-path [title]')).toHaveAttribute('title', state.documents[index].source_path);
            await expect(rowBefore.locator(`[title="${state.documents[index].sha256}"]`)).toBeVisible();
            // A native select in the legacy entry, the DS combobox in React (#1203).
            if (REACT_ENTRY) await expect.soft(documentFilter(page, 'status')).toHaveAttribute('role', 'combobox');
            else await expect.soft(page.locator('#sdDocumentStatus')).toHaveJSProperty('tagName', 'SELECT');
            await expect.soft(page.locator('[data-action="sd-documents-page"][data-step="-1"]')).toBeDisabled();
            await expect.soft(page.locator('[data-action="sd-documents-page"][data-step="1"]')).toBeDisabled();
            await touch(inspect, viewport);
            await tabTo(page, inspect);
            await focusedRing(inspect);
            await page.keyboard.press('Enter');
            await expect(page.locator('#sdDocumentDetail')).toContainText(`doc-${index + 1}`);
            await evidence(page, state, info, `documents-detail-select-${index + 1}`, viewport);
            await expectReachableDetail(page, '#sdDocumentInspector');
            if (viewport.name === 'desktop') {
                const statusGeometry = await page.locator('#sdDocumentsList tbody tr').nth(index === 49 ? 44 : 4).evaluate(row => {
                    const cell = row.children[1], next = row.children[2], range = document.createRange();
                    range.selectNodeContents(cell);
                    return { suppliedStatus: cell.innerText, statusLabel: range.getBoundingClientRect().toJSON(), statusCell: cell.getBoundingClientRect().toJSON(), versionCell: next.getBoundingClientRect().toJSON() };
                });
                state.observations = { unknownDocumentStatus: statusGeometry };
                await evidence(page, state, info, `documents-status-cell-select-${index + 1}`, viewport);
                expect.soft(statusGeometry.statusLabel.right, 'Supplied status must not obscure the neighboring version metadata').toBeLessThanOrEqual(statusGeometry.versionCell.left + 1);
            }
            const row = await inspect.evaluate(el => el.closest('tr, article')?.outerHTML || '');
            // The DS Table marks its selected row with data-selected (selected-row fill token).
            expect(row, 'Selected row must have explicit feedback').toMatch(REACT_ENTRY ? /data-selected=""/ : /aria-selected="true"|is-selected|selected-row/);
            await expect(page.locator('#sdDocumentDetail')).toContainText(state.documents[index].repo_path);
            await expect(page.locator('#sdDocumentDetail')).toContainText(state.documents[index].last_ingest_job_id);
            expect(state.reads('long_document_get').every(req => !req.arguments.include_content)).toBe(true);
            await action(page, 'sd-document-content').click();
            if (index === 49) await expect(page.locator('#sdDocumentDetail')).toContainText(/binary|text preview.*unavailable/i);
            else await expect(page.locator('#sdDocumentDetail')).toContainText(HOSTILE);
            await closeDocumentInspector(page);
            await expect(inspect).toBeFocused();
            await frame(page);
            await evidence(page, state, info, `documents-return-select-${index + 1}`, viewport);
        });
    }

    test(`#631 healthy overview binding, volumes and supplied distribution — ${viewport.name}`, async ({ page }, info) => {
        await configureViewport(page, viewport);
        const state = await routePortal(page);
        await enterLong(page);
        if (REACT_ENTRY) {
            const status = page.getByRole('region', { name: 'Documents status', exact: true });
            await expect(status).toContainText(/embedded/i);
            await status.getByRole('button', { name: 'Diagnostics', exact: true }).click();
            const diagnostics = page.getByRole('dialog', { name: 'Documents diagnostics', exact: true });
            await expect(diagnostics).toContainText('The current extraction definition is shown under Document ontology.');
            for (const type of Object.keys(state.graph.graph_stats.entity_types)) await expect(diagnostics).toContainText(type);
            const { document_count, entity_count, relation_count } = state.graph.graph_stats;
            await expect(diagnostics.getByLabel('Document graph inventory').locator('dd')).toHaveText(
                [document_count, entity_count, relation_count].map(String),
            );
            await evidence(page, state, info, 'overview-status-beside-documents', viewport);
            await page.keyboard.press('Escape');
            await expect(diagnostics).toBeHidden();
            await expect(page.locator('[data-ontology-context="document"]')).toContainText('general');
            await page.goto(`${ORIGIN}/#/spaces/demo/memory/long`);
            // #2699: Long shows capture problems only, as alerts; the capture summary block and its backlog figure are gone.
            await expect(page.locator('.hm-lmem')).not.toHaveAttribute('data-lmem-state', 'loading');
            await expect(page.getByRole('region', { name: 'Capture to the Memory Vault', exact: true })).toHaveCount(0);
            await expect(page.locator('.hm-lmem')).not.toContainText('Captures pending indexing');
            await evidence(page, state, info, 'overview-capture-beside-vault', viewport);
            await frame(page);
            return;
        }
        const body = page.locator('#sdLongBody');
        await evidence(page, state, info, 'overview-healthy', viewport);
        await expect(body).toContainText(/embedded/i);
        await expect(body).toContainText('general');
        for (const type of Object.keys(state.graph.graph_stats.entity_types)) await expect(body).toContainText(type);
        await expect(body).toContainText('Captures pending indexing');
        await expect(body).toContainText(/zero backlog does not mean every current MID file is indexed/i);
        expect(state.reads('graph_status').map(req => req.arguments.include_graph)).toEqual([false]);
        expect(state.reads('long_document_list')).toHaveLength(0);
        await frame(page);
    });

    test(`#632 50 jobs, failure diagnostic, focused detail and return — ${viewport.name}`, async ({ page }, info) => {
        // 4-6 s locally, up to 20 s on the nightly runners: the larger of 3x local and 1.5x the longest nightly (#2852).
        test.setTimeout(45_000);
        await configureViewport(page, viewport);
        const state = await routePortal(page);
        await enterLong(page, 'jobs');
        if (REACT_ENTRY) {
            const activity = page.getByRole('region', { name: 'Space activity', exact: true });
            const row = index => activity.locator(`[data-activity-key="indexing:primary:ingest-${index}"]`);
            await expect(activity.getByRole('button', { name: /^Details / })).toHaveCount(50);
            await expect(activity).toContainText('Progress: 42%');
            await evidence(page, state, info, 'jobs-mixed-activity', viewport);
            for (const index of [4, 1, 50]) {
                const inspect = row(index).getByRole('button', { name: /^Details / });
                await touch(inspect, viewport);
                await tabTo(page, inspect);
                await page.keyboard.press('Enter');
                const dialog = page.getByRole('dialog', { name: 'Indexing', exact: true });
                await expect(dialog).toContainText(`ingest-${index}`);
                if (index === 4) {
                    await expect(dialog).toContainText('invalid_content');
                    await dialog.getByText('Ontology diagnostics', { exact: true }).click();
                    await expect(dialog).toContainText(HOSTILE);
                    await expect(dialog.locator('img')).toHaveCount(0);
                }
                await evidence(page, state, info, `jobs-activity-selected-${index}`, viewport);
                await page.keyboard.press('Escape');
                await expect(inspect).toBeFocused();
            }
            await page.getByRole('combobox', { name: 'History status', exact: true }).click();
            await page.getByRole('option', { name: 'Queued', exact: true }).click();
            await page.getByRole('button', { name: 'Apply criteria', exact: true }).click();
            await expect.poll(() => state.reads('long_ingest_list').at(-1).arguments).toMatchObject({ limit: 50, offset: 0, status: 'queued' });
            await frame(page);
            return;
        }
        await expect(action(page, 'sd-ingest-inspect')).toHaveCount(50);
        await evidence(page, state, info, 'jobs-mixed-list', viewport);
        await expect.soft(page.locator('#sdIngestList')).toContainText('42%');
        await expect.soft(page.locator('#sdIngestList')).not.toContainText('in_memory_best_effort');
        await expect.soft(page.locator('[data-action="sd-ingest-page"][data-step="1"]')).toBeDisabled();
        await expect.soft(page.locator('[data-action="sd-ingest-page"][data-step="-1"]')).toBeDisabled();
        const inspect = action(page, 'sd-ingest-inspect').nth(3);
        await touch(inspect, viewport);
        await tabTo(page, inspect);
        await page.keyboard.press('Enter');
        await expect(page.locator('#sdIngestDetail')).toContainText('ingest-4');
        await evidence(page, state, info, 'jobs-failure-selected', viewport);
        await expectReachableDetail(page, '#sdIngestDetail');
        await expect(page.locator('#sdIngestDetail')).toContainText('invalid_content');
        await expect(page.locator('#sdIngestDetail')).toContainText(HOSTILE);
        await expect(page.locator('#sdIngestDetail img')).toHaveCount(0);
        await page.getByRole('button', { name: /close.*job|back to.*jobs/i }).click();
        await expect(inspect).toBeFocused();
        for (const index of [0, 49]) {
            const boundary = action(page, 'sd-ingest-inspect').nth(index);
            await tabTo(page, boundary); await page.keyboard.press('Enter');
            await expect(page.locator('#sdIngestDetail')).toContainText(`ingest-${index + 1}`);
            await expectReachableDetail(page, '#sdIngestDetail');
            await evidence(page, state, info, `jobs-boundary-${index + 1}`, viewport);
            await page.getByRole('button', { name: 'Close job inspector', exact: true }).click();
            await expect(boundary).toBeFocused();
        }
        if (REACT_ENTRY) {
            await page.locator('#sdIngestStatus').click();
            await page.getByRole('listbox').getByRole('option', { name: 'Queued', exact: true }).click();
        } else await page.locator('#sdIngestStatus').selectOption('queued');
        await action(page, 'sd-ingest-apply').click();
        // The request leaves after the click returns: poll the recorded read instead of racing it.
        await expect.poll(() => state.reads('long_ingest_list').at(-1).arguments).toMatchObject({ limit: 50, offset: 0, status: 'queued' });
        await frame(page);
    });

    test(`#698 active work and recent operations keep a concise main path, discoverable diagnostics — ${viewport.name}`, async ({ page }, info) => {
        await configureViewport(page, viewport);
        const state = await routePortal(page);
        // #2118: the deployment-wide Operations page is retired; a space's Activity lists its active work and
        // its recent operations, each with its drawer.
        await page.goto(`${ORIGIN}/#/spaces/demo/activity?family=consolidation`);
        const activity = page.getByRole('region', { name: 'Space activity', exact: true });
        const running = activity.locator('.hm-activity-running [data-activity-key="consolidation:primary:consol-running"]');
        await expect(running).toContainText('Running');
        await evidence(page, state, info, 'activity-mixed-activity', viewport);
        await expect(page.locator('.dash-notes, .dash-diagnostics')).toHaveCount(0);
        expect(state.reads('live_read')).toHaveLength(0);
        expect((await running.innerText()).match(/qa-agent/g) || []).toHaveLength(1);
        await expect.soft(running).not.toContainText('bank_consolidation_status');
        // Diagnostics stay one explicit action away, escaped, and Escape returns focus to the opener.
        const details = running.getByRole('button', { name: /^Details/ });
        await tabTo(page, details);
        await page.keyboard.press('Enter');
        const modal = page.getByRole('dialog');
        await expect(modal).toContainText('bank_consolidation_status');
        await expect(modal.locator('img')).toHaveCount(0);
        await evidence(page, state, info, 'activity-diagnostics-detail', viewport);
        await page.keyboard.press('Escape');
        await expect(details).toBeFocused();
        // Results are the recent operations: a failure is stated as text and opens its own detail.
        const failed = activity.getByRole('table', { name: 'Activity' }).locator('[data-activity-key="consolidation:primary:consol-partial"]');
        await expect(failed).toContainText('Failed');
        const detail = failed.getByRole('button', { name: /^Details/ });
        await tabTo(page, detail);
        await page.keyboard.press('Enter');
        await expect(modal).toContainText('consol-partial');
        await page.keyboard.press('Escape');
        await expect(detail).toBeFocused();
        expect(state.unexpected).toEqual([]);
        await frame(page);
    });
}

for (const panel of ['documents', 'jobs']) {
    test(`#${panel === 'documents' ? '629' : '632'} empty and malformed pages disable navigation (${panel})`, async ({ page }, info) => {
        test.skip(REACT_ENTRY && panel === 'documents', '#1584: Retired React Space presentation; replaced by accepted BASE1510/LONG1517 child suites and admin_space_switch_1520');
        await configureViewport(page, VIEWPORTS[0]);
        const state = await routePortal(page, { documents: [], jobs: [] });
        await enterLong(page, panel);
        if (REACT_ENTRY && panel === 'jobs') {
            const activity = page.getByRole('region', { name: 'Space activity', exact: true });
            await expect(activity).toContainText('No recent operation reported');
            await expect(page.getByRole('dialog')).toHaveCount(0);
            const pager = activity.getByRole('navigation', { name: 'Documents ingestion pages' });
            for (const button of await pager.getByRole('button').all()) await expect(button).toBeDisabled();
            state.jobEnvelope = { offset: '<b>spoof</b>', count: -1 };
            await page.locator('#portalRefresh').click();
            await expect(activity).toContainText('Activity history unavailable');
            await expect(pager).toHaveCount(0);
            await expect(activity.locator('b')).toHaveCount(0);
            await evidence(page, state, info, 'jobs-malformed-activity-page', VIEWPORTS[0]);
            return;
        }
        const prefix = panel === 'documents' ? 'sd-documents' : 'sd-ingest';
        await evidence(page, state, info, `${panel}-empty`, VIEWPORTS[0]);
        await expect(action(page, `${prefix}-page`)).toHaveCount(2);
        for (const button of await action(page, `${prefix}-page`).all()) await expect.soft(button).toBeDisabled();
        const selector = panel === 'documents' ? '#sdDocumentDetail' : '#sdIngestDetail';
        const box = await page.locator(selector).count() ? await page.locator(selector).boundingBox() : null;
        expect.soft(box?.height || 0, 'Empty inspector does not reserve a large reading pane').toBeLessThan(100);
        state[panel === 'documents' ? 'documentEnvelope' : 'jobEnvelope'] = { offset: '<b>spoof</b>', count: -1 };
        await action(page, 'sd-long-refresh').click();
        await expect(page.locator(panel === 'documents' ? '#sdDocumentsPage' : '#sdIngestPage')).toContainText('Pagination unavailable');
        for (const button of await action(page, `${prefix}-page`).all()) await expect(button).toBeDisabled();
        await expect(page.locator('#sdLongBody b')).toHaveCount(0);
    });
}
