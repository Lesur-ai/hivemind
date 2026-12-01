import { autoRefreshControl, REACT_ENTRY } from './fixtures/portal-entry.mjs';
// Final Dashboard contract (§5.2/§17.3), controlled data and real static bundle.
import { expect } from '@playwright/test';
import { test, homeInventory as inventory, tabTo, routePortal, configureViewport, evidence, VIEWPORTS, ORIGIN, HOSTILE } from './fixtures/portal-634.mjs';
// This suite qualifies the retained legacy recency tiles in the explicit legacy
// run. React Home has its own always-React scope, permission and refresh oracles
// in home_1460.spec.mjs.
test.skip(REACT_ENTRY, 'The recency tiles exist only in the legacy entry; React Home is qualified by home_1460.');
const cards = page => page.locator('#dashRecentSpaces article');
const ids = page => cards(page).evaluateAll(elements => elements.map(el => el.dataset.space));
async function ready(page, state) {
    await page.goto(`${ORIGIN}/#/dashboard`);
    await expect(page.locator('#dashInventoryFreshness')).toContainText('Updated');
    await expect.poll(() => page.evaluate(() => PortalRefresh.state().busy)).toBe(false);
    expect(state.reads('system_health')).toHaveLength(0);
}
async function bounded(page, state, expected) {
    expect(await ids(page)).toEqual(expected);
    expect(state.reads('space_list').map(call => call.arguments)).toEqual([{ include_counts: false }]);
    // #698: the live queue is read only for spaces with active work; these inventories have none.
    expect(state.reads('bank_consolidation_queues')).toHaveLength(0);
    expect(state.reads('space_activity_summary')).toHaveLength(0);
    // #1458: the operation list belongs to Operator tools > Operations; the Dashboard never reads it.
    expect(state.reads('space_activity_operations')).toHaveLength(0);
    for (const tool of ['live_read', 'space_info']) expect(state.reads(tool)).toHaveLength(0);
    await expect(page.locator('#dashPrevPage, #dashNextPage')).toHaveCount(0);
    // #699: no notes reader, instance overview or promotional hero; activity is always shown.
    for (const selector of ['.dash-notes', '.dash-diagnostics', '.dash-hero', '#dashNoteSpace', '#dashHealthCard']) await expect(page.locator(selector)).toHaveCount(0);
    await expect(page.locator('h1')).toHaveText('Home');
    await expect(page.locator('#dashKpis')).toHaveCount(0);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
}
for (const viewport of VIEWPORTS) for (const count of [0, 1, 20, 25]) {
    test(`#633 temporal inventory ${count}, responsive cards and scoped reads — ${viewport.name}`, async ({ page }, info) => {
        await configureViewport(page, viewport);
        const data = inventory(count), state = await routePortal(page, data); await ready(page, state);
        if (count > 1) {
            expect(data.expectedRecent).not.toEqual(data.spaces.map(s => s.space_id).sort());
            expect(data.expectedRecent).not.toEqual(data.spaces.toReversed().map(s => s.space_id));
        }
        const limit = viewport.name === 'desktop' ? 6 : viewport.name === 'tablet' ? 4 : viewport.name === 'mobile' ? 2 : 2;
        const expected = data.expectedRecent.slice(0, limit);
        await evidence(page, state, info, `home-inventory-${count}`, viewport); await bounded(page, state, expected);
        for (const id of expected) {
            const card = page.locator(`#dashRecentSpaces article[data-space="${id}"]`), source = data.spaces.find(s => s.space_id === id);
            await expect(card).toContainText('Lifetime totals');
            expect((await card.locator(REACT_ENTRY ? 'p[title]' : '.dash-space-card-heading [title]').getAttribute('title')).split(' · ')[0]).toBe(source.last_consolidation);
            await expect(card.locator('dd')).toHaveText([String(source.consolidation_count), String(source.total_notes_processed)]);
            await expect(card).toContainText(HOSTILE); await expect(card.locator('img')).toHaveCount(0);
        }
    });
}
test('#633 timezone order, ASCII ties, invalid dates and unavailable counters', async ({ page, context }, info) => {
    const viewport = VIEWPORTS[0]; await configureViewport(page, viewport);
    const spaces = [
        { space_id: 'tie-A', last_consolidation: '2026-09-30T14:00:00+02:00', consolidation_count: 2, total_notes_processed: 50 },
        { space_id: 'a-oldest', last_consolidation: '2026-09-30T10:00:00Z', consolidation_count: 1, total_notes_processed: 20 },
        { space_id: 'z-latest', last_consolidation: '2026-09-30T13:00:00Z', consolidation_count: Number.MAX_SAFE_INTEGER + 1 },
        { space_id: 'tie-z', last_consolidation: '2026-09-30T12:00:00Z', consolidation_count: -1, total_notes_processed: '60' },
        { space_id: 'never', last_consolidation: null, consolidation_count: 0, total_notes_processed: 0 },
        { space_id: 'impossible', last_consolidation: '2026-02-30T12:00:00Z' },
        { space_id: 'unqualified', last_consolidation: '2026-09-30T13:00:00' },
        { space_id: '<invalid>', last_consolidation: '2026-09-30T15:00:00Z' },
    ];
    const state = await routePortal(page, { spaces, lanes: spaces.map(s => ({ space_id: s.space_id, lane_state: 'idle', queued_count: 0 })) });
    await ready(page, state); await bounded(page, state, ['z-latest', 'tie-A', 'tie-z', 'a-oldest']);
    await expect(page.locator('#dashCardScope')).toContainText('2 consolidation date(s) unavailable');
    for (const id of ['tie-z', 'z-latest']) await expect(page.locator(`#dashRecentSpaces article[data-space="${id}"] dd`)).toHaveText(['Unavailable', 'Unavailable']);
    await evidence(page, state, info, 'home-date-order-invalid-counters', viewport);
    for (const kind of ['ascii', 'reverse']) {
        const mutantPage = await context.newPage(); await configureViewport(mutantPage, viewport);
        const mutant = await routePortal(mutantPage, { spaces, lanes: state.lanes, mutationDashboardOrder: kind });
        await ready(mutantPage, mutant);
        const expected = ['z-latest', 'tie-A', 'tie-z', 'a-oldest'];
        const actual = await ids(mutantPage);
        expect(actual).not.toEqual(expected);
        await expect(bounded(mutantPage, mutant, expected)).rejects.toThrow('toEqual');
        mutant.observations = { rankingRejected: { kind, expected, actual } };
        await evidence(mutantPage, mutant, info, `mutation-ranking-${kind}`, viewport);
        expect(mutant.mutation.kind).toBe(`dashboard ranking ${kind}`);
        await mutantPage.close();
    }
});
for (const variant of ['invalid', 'missing-history', 'never']) {
    test(`#633 ${variant} dates never fabricate recency or read queues`, async ({ page }, info) => {
        const viewport = VIEWPORTS[0]; await configureViewport(page, viewport);
        const space = { space_id: 'demo', consolidation_count: variant === 'never' ? 0 : 3, total_notes_processed: variant === 'never' ? 0 : 50,
            last_consolidation: variant === 'invalid' ? 'not-an-ISO-date' : null };
        const state = await routePortal(page, { spaces: [space], lanes: [] }); await ready(page, state); await bounded(page, state, []);
        await evidence(page, state, info, `home-date-${variant}`, viewport);
        await expect(page.locator('#dashSpacesEmpty')).toContainText(variant === 'never' ? 'No consolidations yet' : 'Consolidation dates unavailable');
    });
}
test('#633 resize changes only the visible tiles and preserves surviving focus', async ({ page }, info) => {
    const viewport = VIEWPORTS[0]; await configureViewport(page, viewport);
    const state = await routePortal(page, inventory(25)); await ready(page, state);
    const recent = state.expectedRecent;
    const reads = state.calls.length;
    const link = cards(page).first().getByRole('link', { name: recent[0], exact: true }); await tabTo(page, link);
    await page.setViewportSize({ width: 390, height: 844 }); await expect(cards(page)).toHaveCount(2); await expect(link).toBeFocused();
    expect(await ids(page)).toEqual(recent.slice(0, 2));
    // #698: tiles are navigation only; resizing reads nothing.
    expect(state.calls).toHaveLength(reads);
    await evidence(page, state, info, 'home-resize-mobile', VIEWPORTS[2]);
    await page.setViewportSize({ width: 1920, height: 2160 }); await expect(cards(page)).toHaveCount(12);
    expect(state.reads('space_list')).toHaveLength(1);
    expect(state.calls).toHaveLength(reads);
    await expect(link).toBeFocused(); await evidence(page, state, info, 'home-resize-cap12', { name: 'large-cap12', width: 1920, height: 2160 });
});
test('#633 late inventory, busy resize, opt-in tick and read budget', async ({ page }, info) => {
    const viewport = VIEWPORTS[0]; await configureViewport(page, viewport); await page.clock.install();
    const data = inventory(25); let release;
    const state = await routePortal(page, { ...data, defer: { tool: 'space_list', promise: new Promise(resolve => { release = resolve; }) } });
    await page.goto(`${ORIGIN}/#/dashboard`); await expect.poll(() => state.reads('space_list').length).toBe(1);
    expect(state.reads('bank_consolidation_queues')).toHaveLength(0); await expect(page.locator('#dashSpacesEmpty')).toContainText('Loading');
    expect(state.reads('space_activity_summary'), 'the statistics wait for the inventory read of the same cycle').toHaveLength(0);
    await page.setViewportSize({ width: 390, height: 844 }); release(); await expect(cards(page)).toHaveCount(2);
    await expect.poll(() => page.evaluate(() => PortalRefresh.state().busy)).toBe(false);
    expect(state.reads('bank_consolidation_queues')).toHaveLength(0);
    const baseline = state.calls.length; await page.clock.runFor(60001); expect(state.calls).toHaveLength(baseline);
    // Home does not refresh the Analytics summary; no inventory, operations or
    // notes are read by its timer, and GET /health is never read by a timer (§18.3).
    await autoRefreshControl(page).check();
    const before = state.calls.length, healthBefore = state.healthReads; await page.clock.runFor(15001);
    await expect.poll(() => page.evaluate(() => PortalRefresh.state().busy)).toBe(false);
    const cycle = calls => calls.map(call => call.tool).sort();
    expect(cycle(state.calls.slice(before))).toEqual([]);
    await page.clock.runFor(15001); await expect.poll(() => page.evaluate(() => PortalRefresh.state().busy)).toBe(false);
    expect(cycle(state.calls.slice(before))).toEqual([]);
    expect(state.healthReads, 'auto-refresh cycles never read GET /health').toBe(healthBefore);
    expect(state.reads('live_read')).toHaveLength(0);
    expect(state.reads('space_list')).toHaveLength(1);
    expect(state.reads('space_list').every(call => call.arguments.include_counts === false)).toBe(true);
    expect(state.reads('system_health')).toHaveLength(0); await evidence(page, state, info, 'home-late-catalog-budget', VIEWPORTS[2]);
});
for (const failure of ['metadata', 'analytics', 'partial']) {
    test(`#633 ${failure} error remains distinguishable from idle and empty`, async ({ page }, info) => {
        const viewport = VIEWPORTS[0]; await configureViewport(page, viewport);
        const state = await routePortal(page, inventory(25)); await ready(page, state); const previous = await ids(page);
        if (failure !== 'metadata') {
            await page.evaluate(() => { location.hash = '#/analytics'; });
            await expect(page.locator('#dashKpis .dash-kpi')).toHaveCount(6);
        }
        const kpis = failure === 'metadata' ? '' : await page.locator('#dashKpis').innerHTML();
        // #698: the statistics fail on their own; a refused answer keeps the last figures, labelled stale.
        if (failure === 'partial') state.fail = { tool: 'space_activity_operations', message: `Synthetic denied ${HOSTILE}` };
        else state.fail = { tool: failure === 'metadata' ? 'space_list' : 'space_activity_summary', message: `Synthetic ${failure} unavailable ${HOSTILE}` };
        await page.locator('#portalRefresh').click(); await expect.poll(() => page.evaluate(() => PortalRefresh.state().busy)).toBe(false);
        if (failure === 'metadata') expect(await ids(page)).toEqual(previous);
        if (failure === 'metadata') await expect(page.locator('#dashInventoryFreshness')).toContainText('Synthetic metadata unavailable');
        if (failure === 'analytics') {
            await expect(page.locator('#dashScope')).toContainText('Refresh failed: showing the last data');
            expect(await page.locator('#dashKpis').innerHTML()).toBe(kpis);
        }
        if (failure === 'partial') {
            // A refused operation read cannot hide the independently measured Analytics series. (#2118: the
            // Operations page that stated that refusal is retired; Home states its own, see home_1460.)
            await expect(page.locator('#dashOperations')).toHaveCount(0);
            expect(await page.locator('#dashKpis').innerHTML()).toBe(kpis);
            await expect(page.locator('[data-panel="analytics-tokens"]')).toContainText('Measured tokens');
        }
        await expect(page.locator('#dashPage img')).toHaveCount(0);
        for (const tool of ['live_read', 'space_info']) expect(state.reads(tool)).toHaveLength(0);
        await evidence(page, state, info, `home-${failure}-error`, viewport);
    });
}
