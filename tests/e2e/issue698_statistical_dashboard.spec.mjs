/** Issue #698: the interactive statistical Dashboard on the real Portal bundle, answered with
 * real payloads of the delivered read surface (tests/dashboard_698_payloads.py). Nothing here
 * is a production measure. Captures go to HIVEMIND_QA698_CAPTURE_DIR or proof-artifacts/portal-qa-698. */

import { playwrightTimeout } from './timeout-budget.mjs';
import { test, expect } from '@playwright/test';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { createHash } from 'node:crypto';
import {compareDashboardDesignSystem} from './fixtures/dashboard-design-system.mjs';
import { payloads } from './fixtures/dashboard-698.mjs';
import { REACT_ENTRY, smallTouchTargets, autoRefreshControl, selectRefreshInterval } from './fixtures/portal-entry.mjs';
import { getOrigin, serveStatic, setup as setupPortal } from './fixtures/analytics-harness.mjs';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(HERE, '../..');
const PROOF = process.env.HIVEMIND_QA698_CAPTURE_DIR || path.join(ROOT, 'proof-artifacts/portal-qa-698');
const VIEWPORTS = [[1440, 900], [768, 1024], [390, 844]];
const FORBIDDEN_TOOLS = ['system_health', 'live_read', 'space_info', 'bank_consolidation_status', 'admin_list_tokens'];
// #1458 moved the operation list, active work and service diagnostics to an Operations page; #2118 retired
// it: drill-downs open the Activity of a known space and the diagnostics are in Configuration › Overview.

serveStatic(test);
test.beforeAll(() => { fs.mkdirSync(PROOF, { recursive: true }); });

// Same filter value oracle on native legacy selects and the DS Select popup.
async function selectFilter(page, name, value) {
    if (!REACT_ENTRY) { await page.locator(`select[data-filter="${name}"]`).selectOption(value); return; }
    const label = await page.evaluate(({ name, value }) => {
        const m = PortalDashboardModel;
        const dictionaries = { family:m.FAMILY_LABELS, outcome:{ ...m.OUTCOME_LABELS, active:'Active (queued, running, blocked)' }, rankBy:m.RANK_LABELS, origin:m.ORIGIN_LABELS };
        const defaults = { space:'All spaces', family:'All families', outcome:'All results', origin:'Any origin' };
        return !value ? defaults[name] : name === 'limit' ? `${value} rows` : dictionaries[name]?.[value] || value;
    }, { name, value });
    await page.locator(`[data-dashboard-filter="${name}"]`).getByRole('combobox').click();
    await page.getByRole('listbox').getByRole('option', { name:label, exact:true }).click();
    await expectFilter(page, name, value);
}
async function expectFilter(page, name, value) {
    await expect(page.locator(REACT_ENTRY ? `input[name="dash-${name}"]` : `select[data-filter="${name}"]`)).toHaveValue(value);
}

const noOverflow = page => page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1 && document.querySelector('.content').scrollWidth <= document.querySelector('.content').clientWidth + 1);
const setup = (page, options = {}) => setupPortal(page, { hash: '#/analytics', ...options });
const ready = async page => {
    await expect(page.locator('#dashKpis .dash-kpi')).toHaveCount(6);
    for (const [panel, region] of [['operations', 'dashTimeline'], ['results', 'dashResults'], ['ranking', 'dashRanking'], ['durations', 'dashDurations'], ['compaction', 'dashCompaction'], ['long', 'dashLong'], ['pending', 'dashBacklog']]) {
        if (!await page.locator(`#${region}`).isVisible()) await page.locator(`[data-panel="analytics-${panel}"]`).getByText('Details', { exact: true }).first().click();
    }
};
const toDashboard = page => page.evaluate(() => { location.hash = '#/analytics'; });
const hashOf = page => page.evaluate(() => location.hash);
const settled = page => expect.poll(() => page.evaluate(() => PortalRefresh.state().busy)).toBe(false);

// #700 gap: the existing entry oracle above uses 12 spaces and an active job.
// Keep that oracle; measure refresh independently with 100 inventory entries.
// #1458: the Dashboard cycle is the summary only (#2118 retired the Operations cycle).
for (const active of [false, true]) {
    test(`700 refresh request budget at 100 spaces, analytics, active=${active}`, async ({ page }, testInfo) => {
        const P = payloads();
        const spaces = [...P.spaces, ...Array.from({ length: 100 - P.spaces.length }, (_, i) => `qa-extra-${i}`)];
        const summary = () => {
            const body = structuredClone(P.summary_admin_7d);
            body.scope.spaces_count = 100;
            if (!active) for (const family of Object.values(body.families)) {
                if (family.active) for (const key of Object.keys(family.active)) family.active[key] = 0;
            }
            return body;
        };
        const state = await setup(page, { active, spaces, summary, hash: '#/analytics' });
        await ready(page);
        await settled(page);
        expect(await page.evaluate(() => PortalRefresh.state().enabled)).toBe(false);
        await page.clock.install();
        await page.evaluate(() => PortalRefresh.configure({ enabled: true, intervalSeconds: 15 }));
        const count = state.calls.length;
        const begin = performance.now();
        await page.clock.runFor(15_000);
        await settled(page);
        const calls = state.calls.slice(count);
        expect(calls.filter(call => call.tool === 'space_activity_summary')).toHaveLength(1);
        expect(calls.filter(call => call.tool === 'space_activity_operations')).toHaveLength(0);
        expect(calls.filter(call => call.tool === 'bank_consolidation_queues')).toHaveLength(0);
        // Automatic refresh uses the shared controller and never fans out per space.
        expect(calls.filter(call => call.tool === 'space_list')).toHaveLength(0);
        expect(calls.filter(call => FORBIDDEN_TOOLS.includes(call.tool))).toEqual([]);
        expect(calls).toHaveLength(1);
        await testInfo.attach(`700-refresh-analytics-${active ? 'active' : 'idle'}.json`, {
            body: Buffer.from(JSON.stringify({ synthetic: true, spaces: 100, active, elapsed_ms: performance.now() - begin, calls })),
            contentType: 'application/json',
        });
    });
}

// Heavy qualification inputs are generated explicitly by tests.analytics_700,
// outside ordinary PR runs. No skipped test or fixture fallback can qualify
// this axis: the #700 command must supply the source-bound load payload file.
if (process.env.HIVEMIND_QA700_PAYLOADS) {
    const load = JSON.parse(fs.readFileSync(process.env.HIVEMIND_QA700_PAYLOADS, 'utf8'));
    if (load.synthetic !== true || load.spaces?.length !== 100 || !load.source_sha256) throw new Error('700 requires the real, source-bound synthetic 100-space workload');
    for (const [relative, digest] of Object.entries(load.source_sha256)) {
        const file = path.resolve(ROOT, relative);
        if (!file.startsWith(ROOT + path.sep) || createHash('sha256').update(fs.readFileSync(file)).digest('hex') !== digest) throw new Error(`700 load payload source is stale: ${relative}`);
    }
    for (const [width, height] of VIEWPORTS) {
        test(`700 load payload renders at ${width}x${height}`, async ({ page }, testInfo) => {
            const errors = []; page.on('pageerror', error => errors.push(error.message));
            await page.setViewportSize({ width, height });
            const started = performance.now();
            const state = await setup(page, { spaces: load.spaces, active: false,
                summary: args => structuredClone(load[`summary_admin_${args.window}`]) });
            await ready(page); await settled(page);
            await expect(page.locator('#dashScope')).toContainText('100 spaces');
            await expect(page.locator('#dashRanking .dash-bar-row')).toHaveCount(20);
            await expect(page.locator('#dashMatrix [data-action="dash-cell"]')).toHaveCount(25 * 7);
            await expect(page.locator('#dashTimeline [data-action="dash-bucket"]')).toHaveCount(7);
            await expect(page.locator('#dashOperations')).toHaveCount(0);
            expect(await noOverflow(page)).toBe(true);
            for (const id of ['dashKpis', 'dashMatrix']) {
                await page.locator(`#${id}`).scrollIntoViewIfNeeded();
                await testInfo.attach(`700-${id}-${width}.png`, { body: await page.screenshot(), contentType: 'image/png' });
            }
            expect(state.requests.filter(href => !href.startsWith(getOrigin()))).toEqual([]);
            expect(errors).toEqual([]);
            await testInfo.attach('700-load-render.json', { body: Buffer.from(JSON.stringify({
                synthetic: true, width, height, elapsed_ms: performance.now() - started, source_sha256: load.source_sha256,
            })), contentType: 'application/json' });
        });
    }
}

// ═══════════════ Composition, three viewports, no sideways page scroll ═══════════════
for (const [width, height] of VIEWPORTS) {
    test(`698 every Dashboard region renders from real payloads at ${width}x${height}`, async ({ page }) => {
        const errors = []; page.on('pageerror', error => errors.push(error.message));
        await page.setViewportSize({ width, height });
        const state = await setup(page);
        await ready(page);
        for (const id of ['dashFilters', 'dashScope', 'dashKpis', 'dashTimeline', 'dashResults', 'dashRanking', 'dashDurations', 'dashCompaction', 'dashLong', 'dashMatrix', 'dashBacklog']) {
            await expect(page.locator(`#${id}`)).not.toBeEmpty();
        }
        // #1458/#2118: operation inspection and diagnostics are not Analytics content.
        for (const id of ['dashActive', 'dashService', 'dashOperations', 'dashJobSnapshot']) await expect(page.locator(`#${id}`)).toHaveCount(0);
        await expect(page.locator('#dashTimeline [data-action="dash-bucket"]')).toHaveCount(7);
        await expect(page.locator('#dashRanking .dash-bar-row')).toHaveCount(12);
        await expect(page.locator('#dashDurations .dash-dist')).toHaveCount(4);
        await expect(page.locator('#dashMatrix [data-action="dash-cell"]')).toHaveCount(12 * 7);
        await expect(page.locator('#dashKpis')).toContainText('Notes received');
        await expect(page.locator('#dashKpis')).toContainText('88.5%');
        await page.getByRole('button', { name: 'Collection details' }).click();
        await expect(page.locator('#dashCoverage').getByText(/Server was down/)).toBeVisible();
        expect(await noOverflow(page), `page scrolls sideways at ${width}px`).toBe(true);
        await settled(page);
        // One Dashboard cycle: the inventory and the summary. No operation page, no live lookup.
        // #804: the shell, not the Dashboard, reads the cached service heartbeat once per session;
        // that single system_health read is a cache read, never a dependency probe.
        expect(state.calls.filter(call => call.tool === 'system_health')).toHaveLength(1);
        expect(state.calls.map(call => call.tool).filter(name => !['system_whoami', 'system_health'].includes(name)).sort()).toEqual(['space_activity_summary', 'space_list']);
        expect(state.calls.filter(call => FORBIDDEN_TOOLS.includes(call.tool) && call.tool !== 'system_health')).toEqual([]);
        // Nothing leaves the origin: no CDN, no remote font, no beacon.
        expect(state.requests.filter(href => !href.startsWith(getOrigin()))).toEqual([]);
        for (const id of ['dashKpis', 'dashTimeline', 'dashMatrix']) {
            await page.locator(`#${id}`).scrollIntoViewIfNeeded();
            await page.screenshot({ path: path.join(PROOF, `dashboard-${id}-${width}x${height}.png`) });
        }
        expect(errors).toEqual([]);
    });

}

test('698 touch targets reach 44 px on a narrow screen and the charts scroll inside their panel', async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await setup(page);
    await ready(page);
    const smallTargets = () => REACT_ENTRY
        ? smallTouchTargets(page, '#dashPage button, #dashPage [role="combobox"]', { chrome: true })
        : page.evaluate(() => {
            const found = [];
            const selectors = '.dash-seg, .dash-series-toggle, .dash-count, .dash-chip, select.form-input, .dash-page .btn-sm, .dash-bar-row, .dash-space-link, .dash-bucket, .dash-cell, button.dash-bin, summary';
            for (const el of document.querySelectorAll(`#dashPage ${selectors.split(', ').join(', #dashPage ')}`)) {
                const r = el.getBoundingClientRect();
                if (r.width === 0 || r.height === 0) continue;
                const needsWidth = el.matches('.dash-bucket, .dash-cell, button.dash-bin');
                if (r.height < 43.5 || (needsWidth && r.width < 43.5)) found.push(`${el.tagName}.${el.className} ${Math.round(r.width)}x${Math.round(r.height)}`);
            }
            return [...new Set(found)];
        });
    expect(await smallTargets()).toEqual([]);
    const chart = page.locator('#dashTimeline .dash-chart-scroll');
    expect(await chart.evaluate(el => el.scrollWidth >= el.clientWidth)).toBe(true);
    await page.locator('#dashMatrix .dash-matrix-scroll').scrollIntoViewIfNeeded();
    expect(await noOverflow(page)).toBe(true);
    // The hourly chart: 24 buckets of at least 44 px inside the scroller.
    await page.getByRole('button', { name: '24h', exact: true }).click();
    await expect(page.locator('#dashTimeline [data-action="dash-bucket"]')).toHaveCount(24);
    expect((await page.locator('#dashTimeline [data-action="dash-bucket"]').first().boundingBox()).width).toBeGreaterThanOrEqual(43.5);
    expect(await chart.evaluate(el => el.scrollWidth > el.clientWidth)).toBe(true);
    expect(await noOverflow(page)).toBe(true);
});

// ═══════════════ Keyboard and table equivalents ═══════════════
test('698 the timeline, matrix and histogram are keyboard-operable with table equivalents', async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    const state = await setup(page);
    await ready(page);
    // Series toggle by keyboard.
    const compaction = page.locator('#dashTimeline [data-family="compaction"]');
    await compaction.focus();
    await page.keyboard.press('Space');
    await expect(page.locator('#dashTimeline [data-family="compaction"]')).toHaveAttribute('aria-pressed', 'false');
    await expect(page.locator('#dashTimeline .dash-bar.dash-fam-compaction')).toHaveCount(0);
    await expect(page.locator('#dashTimeline [data-family="compaction"]')).toBeFocused();
    await page.keyboard.press('Space');
    await expect(page.locator('#dashTimeline .dash-bar.dash-fam-compaction').first()).toBeVisible();
    // One tab stop on the bucket row; arrows move it. #2118: without a known space a bucket opens nothing.
    await expect(page.locator('#dashTimeline [data-action="dash-bucket"][tabindex="0"]')).toHaveCount(1);
    await page.locator('#dashTimeline [data-action="dash-bucket"][tabindex="0"]').focus();
    await expect(page.locator('#dashTimeline [data-action="dash-bucket"][data-index="6"]')).toBeFocused();
    await page.keyboard.press('ArrowLeft'); await page.keyboard.press('ArrowLeft');
    await expect(page.locator('#dashTimeline [data-action="dash-bucket"][data-index="4"]')).toBeFocused();
    await expect(page.locator('#dashTimeline [data-action="dash-bucket"][tabindex="0"]')).toHaveCount(1);
    await expect(page.locator('#dashTimeline [data-readout-target]')).toContainText('(UTC day)');
    await page.keyboard.press('Home'); await expect(page.locator('#dashTimeline [data-action="dash-bucket"][data-index="0"]')).toBeFocused();
    // #1458: the Dashboard keeps no in-page selection; the drill-down is a hand-off.
    await expect(page.locator('#dashTimeline [data-action="dash-bucket"][aria-pressed="true"], #dashTimeline .dash-bucket.is-selected')).toHaveCount(0);
    await page.keyboard.press('Enter');
    await expect(page.locator('#dashTimeline [data-action="dash-bucket"][data-index="0"]')).toBeFocused();
    expect(await hashOf(page)).toBe('#/analytics');
    // The matrix is one tab stop; arrows move by row and column; Enter opens the Activity of the cell's space.
    await page.locator('#dashMatrix [data-action="dash-cell"][tabindex="0"]').focus();
    await page.keyboard.press('ArrowDown'); await page.keyboard.press('ArrowRight');
    await expect(page.locator('#dashMatrix [data-action="dash-cell"][data-row="1"][data-col="1"]')).toBeFocused();
    await page.keyboard.press('End'); await expect(page.locator('#dashMatrix [data-action="dash-cell"][data-row="1"][data-col="6"]')).toBeFocused();
    await page.keyboard.press('Control+Home'); await expect(page.locator('#dashMatrix [data-action="dash-cell"][data-row="0"][data-col="0"]')).toBeFocused();
    await expect(page.locator('#dashMatrix [data-action="dash-cell"][aria-pressed="true"], #dashMatrix .dash-cell.is-selected')).toHaveCount(0);
    await page.keyboard.press('Enter');
    await expect.poll(() => hashOf(page)).toBe(`#/spaces/${P_SPACE_TOP}/activity`);
    // Scoped to one space, a bucket opens its Activity and a histogram bin the Activity of its family.
    const toScoped = async () => { await page.evaluate(space => { location.hash = `#/analytics?space=${space}`; }, P_SPACE_TOP); await ready(page); };
    await toScoped();
    await page.locator('#dashTimeline [data-action="dash-bucket"][tabindex="0"]').focus();
    await page.keyboard.press('Enter');
    await expect.poll(() => hashOf(page)).toBe(`#/spaces/${P_SPACE_TOP}/activity`);
    await toScoped();
    await page.locator('#dashDurations .dash-dist').first().locator('button[data-action="dash-bin"][tabindex="0"]').focus();
    await page.keyboard.press('Enter');
    await expect.poll(() => hashOf(page)).toBe(`#/spaces/${P_SPACE_TOP}/activity?family=consolidation`);
    expect(state.tool('space_activity_operations'), 'no deployment-wide operation read').toEqual([]);
    // Table equivalents list every bucket, every series.
    await toDashboard(page); await ready(page);
    await page.locator('#dashTimeline').getByText('Show as a table', { exact:true }).click();
    await expect(page.locator('#dashTimeline :is(.dash-equivalent,.hm-dashboard-equivalent) table tbody tr')).toHaveCount(7);
    await expect(page.locator('#dashTimeline :is(.dash-equivalent,.hm-dashboard-equivalent) table thead th')).toHaveCount(6);
    await expect(page.locator('#dashMatrix table[data-roving="grid"] thead th')).toHaveCount(8);
});
const P_SPACE_TOP = 'billing-api';

// ═══════════════ Filters and drill-down from the panels ═══════════════
test('698 filters are consistent across the Dashboard and a space view is the same filter', async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    const state = await setup(page);
    await ready(page);
    await selectFilter(page, 'space', 'docs-portal');
    await expect(page.locator('#dashScope')).toContainText('Space docs-portal');
    await expect.poll(() => state.tool('space_activity_summary').at(-1).arguments.space_ids).toBe('docs-portal');
    await page.getByRole('button', { name: '24h', exact: true }).click();
    await expect(page.locator('#dashScope')).toContainText('Last 24 hours');
    await expect(page.locator('#dashTimeline [data-action="dash-bucket"]')).toHaveCount(24);
    await selectFilter(page, 'family', 'consolidation');
    await selectFilter(page, 'outcome', 'failed');
    await expect(page.locator('#dashScope')).toContainText('Consolidations');
    await expect(page.locator('#dashScope')).toContainText('Failed only');
    const last = state.tool('space_activity_summary').at(-1).arguments;
    expect(last).toEqual({ window: '24h', space_ids: 'docs-portal', families: 'consolidation', outcomes: 'failed', rank_by: 'operations', compare: true });
    expect(state.tool('space_list').length, 'a filter change never re-reads the inventory').toBe(1);
    // Analytics measures come from the single scoped summary, without a history page or fan-out.
    expect(state.tool('space_activity_operations')).toHaveLength(0);
    await expect(page.locator('[data-dashboard-filter="origin"], [data-dashboard-filter="limit"], select[data-filter="origin"], select[data-filter="limit"]')).toHaveCount(0);
    await page.getByRole('button', { name: 'Reset', exact: true }).click();
    await expect(page.locator('#dashScope')).toContainText('Last 7 days');
    expect(state.tool('space_activity_summary').at(-1).arguments).toEqual({ window: '7d', space_ids: '', families: '', outcomes: 'succeeded,partial,failed', rank_by: 'operations', compare: true });
    await expect(page.getByRole('button', { name: 'Reset', exact: true })).toBeDisabled();
    // The ranking and a count apply the same global filters.
    const rankedSpace = page.locator('#dashRanking [data-action="dash-space"]').nth(1);
    const selectedSpace = await rankedSpace.getAttribute('data-key');
    await rankedSpace.click();
    await expectFilter(page, 'space', selectedSpace);
    // #2118: scoped to that space, a count opens the Activity of the space on its family.
    await page.locator('#dashResults button[data-family="consolidation"][data-outcome="failed"]').click();
    await expect.poll(() => hashOf(page)).toBe(`#/spaces/${selectedSpace}/activity?family=consolidation`);
    await toDashboard(page); await ready(page);
    const operationReadsBeforeRank = state.tool('space_activity_operations').length;
    await selectFilter(page, 'rankBy', 'notes_received');
    await expect.poll(() => state.tool('space_activity_summary').at(-1).arguments.rank_by).toBe('notes_received');
    expect(state.tool('space_activity_operations')).toHaveLength(operationReadsBeforeRank);
});

// ═══════════════ States: loading, partial, stale, unavailable, incomplete history ═══════════════
test('698 each panel states loading, partial failure, stale data and incomplete history locally', async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    let release;
    const state = await setup(page, { summary: () => new Promise(resolve => { release = resolve; }) });
    await expect(page.locator('#dashNotice')).toContainText('Loading activity…');
    await expect(page.locator('#dashOperations')).toHaveCount(0);
    expect(await page.locator('#dashKpis').innerHTML()).toBe('');
    await expect.poll(() => typeof release).toBe('function');
    state.summary = args => structuredClone(state.P[`summary_admin_${args.window}`]);
    release(structuredClone(state.P.summary_admin_7d));
    await ready(page);
    await expect(page.locator('#dashNotice')).toBeEmpty();
    // 30 days: no comparison without 60 days of coverage, and the reason is stated.
    await page.getByRole('button', { name: '30d', exact: true }).click();
    await expect(page.locator('#dashTimeline [data-action="dash-bucket"]')).toHaveCount(30);
    await expect(page.locator('#dashKpis')).not.toContainText('No comparison:');
    await page.getByRole('button', { name: 'KPI details' }).click();
    const comparison = page.getByRole('listitem').filter({ hasText: 'No comparison: collection started too recently.' });
    await expect(comparison).toHaveCount(1);
    await expect(comparison).toBeVisible();
    await expect(page.locator('#dashKpis')).not.toContainText('previous 30d');
    // A section that failed server-side is named; the others stay.
    state.summary = args => { const s = structuredClone(state.P.summary_admin_7d); s.ranking = null; s.status = 'partial'; s.errors = [{ section: 'ranking', code: 'section_failed' }]; return s; };
    await page.getByRole('button', { name: '7d', exact: true }).click();
    await expect(page.locator('#dashRanking')).toContainText('could not be built (section_failed)');
    await expect(page.locator('#dashKpis .dash-kpi')).toHaveCount(6);
    await expect(page.locator('#dashMatrix [data-action="dash-cell"]').first()).toBeVisible();
    // The timeline section failing leaves the KPI figures (without trends) and every other panel.
    state.summary = args => { const s = structuredClone(state.P.summary_admin_7d); s.series = null; s.status = 'partial'; s.errors = [{ section: 'series', code: 'section_failed' }]; return s; };
    await page.getByRole('button', { name: '30d', exact: true }).click();
    await expect(page.locator('#dashTimeline')).toContainText('could not be built (section_failed)');
    await expect(page.locator('#dashNotice')).toBeEmpty();
    await expect(page.locator('#dashKpis .dash-kpi')).toHaveCount(6);
    await expect(page.locator('#dashKpis .dash-spark')).toHaveCount(0);
    await expect(page.locator('#dashMatrix [data-action="dash-cell"]').first()).toBeVisible();
    // An uncollected family is a stated gap, not zeros.
    state.summary = args => { const s = structuredClone(state.P.summary_admin_7d); s.series.compaction = null; s.compaction = { collected: false, reason: 'not_collected' }; s.kpis.compactions_executed = { value: null, unit: 'operations', reason: 'not_collected' }; return s; };
    await page.getByRole('button', { name: '24h', exact: true }).click();
    await expect(page.locator('#dashCompaction')).toContainText('Not collected for this period.');
    await expect(page.locator('#dashKpis [data-kpi="compactions_executed"] .dash-kpi-value')).toHaveText('—');
    await expect(page.locator('#dashTimeline [data-family="compaction"] .dash-series-total')).toHaveText('—');
    await expect(page.locator('#dashTimeline [data-action="dash-bucket"]').first()).toHaveAttribute('aria-label', /Compactions not collected/);
    // A refresh that fails keeps the last data of these filters, labelled with its time.
    state.summary = args => structuredClone(state.P.summary_admin_7d);
    await page.getByRole('button', { name: '7d', exact: true }).click();
    await ready(page);
    await settled(page); // a refresh asked during a cycle joins that cycle: let it end first
    const before = await page.locator('#dashKpis').innerHTML();
    state.summary = () => ({ status: 'error', code: 'internal', message: 'boom' });
    await page.evaluate(() => PortalRefresh.refresh().catch(() => {}));
    await expect(page.locator('#dashScope')).toContainText('Refresh failed: showing the last data');
    expect(await page.locator('#dashKpis').innerHTML()).toBe(before);
    // A failing operation read cannot hide the Analytics summary or other panels.
    state.summary = args => structuredClone(state.P.summary_admin_7d);
    state.operations = () => ({ status: 'error', code: 'internal', message: 'boom' });
    await settled(page);
    await selectFilter(page, 'family', 'compaction');
    await ready(page);
    await expect(page.locator('#dashKpis .dash-kpi')).toHaveCount(6);
});

for (const [name, answer, copy, homeCopy] of [
    ['disabled', { status: 'disabled' }, /disabled on this instance/, /Activity collection is off/],
    ['warming', { status: 'unavailable', reason: 'index_warming' }, /warming up/, /warming up/],
    ['unreadable', { status: 'ok', as_of: 'x', window: { buckets: [] } }, /unexpected shape/, /unexpected shape/],
]) {
    test(`698 ${name} analytics is one honest notice and the rest of the page works`, async ({ page }) => {
        await page.setViewportSize({ width: 768, height: 1024 });
        await setup(page, { summary: () => answer });
        await expect(page.locator('#dashNotice')).toContainText(copy);
        await expect(page.locator('#dashKpis')).toBeEmpty();
        expect(await noOverflow(page)).toBe(true);
        await page.screenshot({ path: path.join(PROOF, `dashboard-state-${name}.png`) });
        await page.evaluate(() => { location.hash = '#/dashboard'; });
        if (REACT_ENTRY) {
            // #2136: unavailable analytics is one neutral Home panel, not four empty charts.
            await expect(page.locator('[data-home-chart]')).toHaveCount(1);
            await expect(page.locator('[data-home-chart="histogram"]')).toContainText(homeCopy);
            await expect(page.locator('#homeActivityTitle')).toHaveText('Hourly summaries');
        } else await expect(page.locator('#dashRecentSpaces article').first()).toBeVisible();
    });

}

test('698 a late answer of an old filter never paints over the newer one', async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    const gates = [];
    const state = await setup(page);
    await ready(page);
    const original = state.summary;
    state.summary = args => new Promise(resolve => gates.push({ families: args.families, release: () => { const s = original(args); s.coverage.collection_started_at = args.families === 'consolidation' ? '2026-01-01T12:00:00Z' : '2026-01-02T12:00:00Z'; resolve(s); } }));
    await selectFilter(page, 'family', 'consolidation');
    await expect.poll(() => gates.length).toBe(1);
    await selectFilter(page, 'family', 'compaction');
    gates.shift().release();
    await expect.poll(() => gates.length).toBe(1);
    await expect(page.locator('#dashKpis')).toBeEmpty();
    gates.shift().release();
    await ready(page);
    await page.getByRole('button', { name: 'Collection details' }).click();
    await expect(page.locator('#dashCoverage')).toContainText('Collected since 2026-01-02');
    await expect(page.locator('#dashCoverage')).not.toContainText('2026-01-01');
    await expect(page.locator('#dashScope')).toContainText('Compactions');
});

// ═══════════════ Permissions ═══════════════
test('698 a read-only scoped session sees only its scope and no write or instance-wide surface', async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    const state = await setup(page, { permissions: ['read'] });
    await ready(page);
    await expect(page.locator('#dashService')).toHaveCount(0);
    await expect(page.locator('#dashLong')).not.toContainText('Graph volumes');
    await expect(page.locator('#dashStartConsolidationBtn')).toHaveCount(0);
    await expect(page.locator('#dashScope')).toContainText('3 spaces');
    if (REACT_ENTRY) {
        await page.getByRole('combobox', { name:'Space', exact:true }).click();
        await expect(page.getByRole('listbox').getByRole('option')).toHaveCount(1 + 3);
        await page.keyboard.press('Escape');
    } else await expect(page.locator('select[data-filter="space"] option')).toHaveCount(1 + 3);
    // The scoped payload is the only one ever drawn: no space outside the scope appears anywhere.
    const outside = state.P.spaces.filter(space => !state.P.scoped_spaces.includes(space));
    const textOf = () => page.locator('#dashPage').innerText();
    for (const space of outside) expect(await textOf(), `${space} must not appear for a scoped session`).not.toContain(space);
    await page.screenshot({ path: path.join(PROOF, 'dashboard-read-only-scoped.png'), fullPage: true });
    expect(state.calls.filter(call => FORBIDDEN_TOOLS.includes(call.tool))).toEqual([]);
    // #2118: the operation list of the retired Operations page is read in each space's Activity; a read-only
    // session has no Operator tools (operations_1458) and so no service diagnostics.
});

// #2118: the service diagnostics moved from the retired Operations page to Configuration › Overview.
test('698 an administrator sees the Graph volumes on the Dashboard and the service diagnostics in Configuration, collapsed until asked', async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    const state = await setup(page);
    await ready(page);
    await expect(page.locator('#dashService')).toHaveCount(0);
    await (REACT_ENTRY ? page.locator('#dashLong').getByRole('button', { name:/Graph volumes/ }) : page.locator('#dashLong summary')).click();
    await expect(page.locator('#dashLong')).toContainText('dest-a1');
    const original = state.tools;
    state.tools = (name, args, ...rest) => name === 'admin_configuration' ? { status: 'ok', sections: [] } : original(name, args, ...rest);
    await page.evaluate(() => { location.hash = '#/operator/configuration'; });
    const service = page.locator('[data-config-diagnostics] .hm-dashboard-service');
    await expect(service).toBeVisible();
    await expect(service.getByRole('button')).toHaveAttribute('aria-expanded', 'false');
    await service.getByRole('button').click();
    await expect(service).toContainText('No availability figure is derived');
    await expect(service).toContainText('/api/tool');
    expect(state.tool('space_activity_summary').at(-1).arguments).toEqual({ window: '24h' });
    expect(state.tool('space_activity_operations'), 'no operation page is read for the diagnostics').toEqual([]);
});

test('698 an expired session returns to sign-in and paints nothing of the old data', async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    const state = await setup(page, { hash: '#/analytics' });
    await ready(page);
    state.tools = () => ({ __http: 401, body: { status: 'error', message: 'Unauthorized' } });
    await page.evaluate(() => PortalRefresh.refresh().catch(() => {}));
    await expect(page.locator('#loginOverlay')).toBeVisible();
    await expect(page.locator('#loginError')).toContainText('Session expired');
    // The React login keeps 44px pointer regions on its controls (#1196 recovery,
    // accepted Dashboard reference). #3123: the card has no token input; here the
    // identity service is unavailable, so its control is the Retry button.
    await expect(page.locator('#loginOverlay button').first()).toBeVisible();
    expect(await smallTouchTargets(page, '#loginOverlay :is(button, [data-slot="input-control"])')).toEqual([]);
    await expect(page.locator('#dashKpis .dash-kpi')).toHaveCount(0);
    if (REACT_ENTRY) await expect(page.getByRole('dialog')).toHaveCount(0);
});

// ═══════════════ Accessibility ═══════════════
const unnamedControls = page => page.evaluate(() => {
    const out = [];
    const nameOf = el => (el.getAttribute('aria-label') || el.getAttribute('aria-labelledby') && document.getElementById(el.getAttribute('aria-labelledby'))?.textContent || el.textContent || (el.labels && el.labels[0]?.textContent) || '').trim();
    for (const el of document.querySelectorAll('#dashPage button, #dashPage select, #dashPage [role="img"], #dashPage [role="group"], #dashPage table')) {
        const hasCaption = el.tagName === 'TABLE' && el.querySelector('caption');
        if (!nameOf(el) && !hasCaption) out.push(`${el.tagName}.${el.className}`);
    }
    return out;
});

test('698 every Dashboard control and image has an accessible name and motion can be reduced', async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.emulateMedia({ reducedMotion: 'reduce' });
    await setup(page);
    await ready(page);
    expect(await unnamedControls(page)).toEqual([]);
    if(REACT_ENTRY) expect(await page.locator('#dashPage [data-slot="button"]').evaluateAll(nodes=>nodes.every(el=>getComputedStyle(el).transitionProperty==='none'))).toBe(true);
    await expect(page.locator('#dashMatrix table')).toHaveAttribute('data-roving', 'grid');
    const headings = await page.locator('#dashPage h2').allInnerTexts();
    expect(headings).toEqual(expect.arrayContaining(['Executed operations per day', 'Results by family', 'Busiest spaces', 'Execution and queue wait', 'Compaction before and after', 'LONG document and archive ingestion', 'Pending notes in scope', 'SHORT and MID size by space']));
    expect(headings).not.toContain('Operations');
});

// #1199 recovery: behavior alone cannot accept a frame around legacy panels.
// One oracle in the existing nightly catalogue; no PR admission expansion.
test('1199 complete DS presentation owns panels, controls and both themes', async ({ page }) => {
    test.skip(!REACT_ENTRY, 'Complete DS presentation belongs to the React entry.');
    // The complete serial presentation takes 5.5 min on native Linux (#1913).
    // This is harness capacity; all paint oracles and the job bound stay intact.
    test.setTimeout(playwrightTimeout(420000));
    await page.setViewportSize({width:1440,height:900});
    const state=await setup(page);
    await ready(page);
    const brand = page.locator('.hm-shell-brand');
    await expect(brand.locator('.hm-shell-wordmark')).toHaveCSS('font-family', /Newsreader/);
    await expect(brand.locator('.hm-shell-wordmark')).toHaveCSS('font-weight', '500');
    await expect(brand.locator('img')).toHaveAttribute('src', '/static/img/hivemind-mark-32.svg');
    await page.evaluate(() => document.fonts.ready);
    expect(await page.evaluate(() => document.fonts.check('500 24px Newsreader', 'hivemind'))).toBe(true);
    await expect(page.locator('#dashPage')).toHaveAttribute('data-dashboard-presentation', 'design-system');
    await expect(page.locator('#dashPage select:not([aria-hidden="true"])')).toHaveCount(0);
    await expect(page.getByRole('combobox', { name: 'Space', exact: true })).toBeVisible();
    await expect(page.getByRole('combobox', { name: 'Refresh interval', exact: true })).toBeVisible();
    await expect(page.locator('#portalTopbar select:not([aria-hidden="true"])')).toHaveCount(0);
    await autoRefreshControl(page).check();
    await selectRefreshInterval(page, '30');
    expect(await page.evaluate(() => ({enabled:PortalRefresh.state().enabled, intervalSeconds:PortalRefresh.state().intervalSeconds}))).toEqual({enabled:true, intervalSeconds:30});
    await autoRefreshControl(page).uncheck();
    for (const id of ['dashKpis','dashTimeline','dashResults','dashRanking','dashDurations','dashCompaction','dashLong','dashMatrix','dashBacklog']) {
        expect(await page.locator(`#${id}`).evaluate(el => getComputedStyle(el).fontFamily)).toContain('Instrument Sans');
        expect(await page.locator(`#${id}`).evaluate(el => !!el.closest('[data-slot="card"]') || !!el.querySelector('[data-slot="card"]'))).toBe(true);
    }
    await compareDashboardDesignSystem(page, 'overview');
    const light = await page.locator('#dashPage').evaluate(el => getComputedStyle(el).backgroundColor);
    await page.getByRole('button', { name: 'Dark theme', exact: true }).click();
    await expect(page.locator('html')).toHaveAttribute('data-hm-theme', 'dark');
    expect(await page.locator('#dashPage').evaluate(el => getComputedStyle(el).backgroundColor)).not.toBe(light);
    await expect(brand.locator('img')).toHaveAttribute('src', '/static/img/hivemind-mark-32-dark.svg');
    const darkText = await page.locator('#dashPage').evaluate(el => getComputedStyle(el).color);
    for (const value of await page.locator('#dashKpis .dash-kpi-value').all()) {
        await expect(value).toHaveCSS('color', darkText);
        expect(await value.evaluate(el => getComputedStyle(el).fontFamily)).toContain('Instrument Sans');
    }
    await compareDashboardDesignSystem(page, 'overview');
    // #2118: the operation table and its drawer, the active work and the service diagnostics of the retired
    // Operations page are not compared here any more.
    const original=state.tools;
    // #804 retired the System health dialog this presentation used to compare; the shared heartbeat
    // preview that replaced it is compared by "#804 health preview composition" in admin_react_shell_1196.
    let consolidate=()=>({status:'error',message:'Unknown outcome <safe diagnostic>'});
    state.tools=(name,args,...rest)=>name==='bank_consolidate'?consolidate():
        name==='bank_consolidation_queues' && args.space_ids==='' ? { status:'ok', denied_spaces:[],
            lanes:state.P.spaces.map(space_id=>({space_id,lane_state:'idle',queued_count:0,latest_jobs:[]})) } : original(name,args,...rest);
    const launcher=page.locator('#consolPage [data-action="consol-picker"]');
    for(const theme of ['light','dark']){
        if(await page.locator('html').getAttribute('data-hm-theme')!==theme)await page.getByRole('button',{name:'Dark theme',exact:true}).click();
        await page.evaluate(() => { location.hash = '#/dashboard'; });
        await expect(page.getByRole('button',{name:/^(Consolidate stale|Start a consolidation)$/})).toHaveCount(0);
        await compareDashboardDesignSystem(page,'secondary-hover',{kind:'hover',target:'#portalRefresh'});
        await toDashboard(page); await ready(page); await settled(page);
        const selects=async names=>{
            for(const name of names){
                const trigger=page.getByRole('combobox',{name,exact:true});
                await trigger.click();
                await expect(page.getByRole('listbox')).toBeVisible();
                await compareDashboardDesignSystem(page,`select-${name.toLowerCase().replaceAll(' ','-')}`);
                await expect(page.getByRole('listbox')).toBeVisible();
                await page.keyboard.press('Escape');
                await expect(page.getByRole('listbox')).toHaveCount(0);
            }
        };
        const regions=async list=>{
            for(const [region,name] of list){
                await page.locator(region).getByRole('button',{name,exact:true}).click();
                await compareDashboardDesignSystem(page,region.slice(1)+'-open');
                await page.locator(region).getByRole('button',{name,exact:true}).click();
            }
        };
        await selects(['Space','Family','Result','Rank by','Refresh interval']);
        await regions([['#dashTimeline','Show as a table']]);
        await expect(page.locator('#portalCheckServices')).toHaveCount(0);
        await page.evaluate(() => { location.hash = '#/consolidation'; });
        await expect(launcher).toBeVisible();
        await settled(page);
        await compareDashboardDesignSystem(page,'primary-hover',{kind:'hover',target:'#consolPage [data-action="consol-picker"]'});
        await compareDashboardDesignSystem(page,'primary-focus',{kind:'focus',target:'#consolPage [data-action="consol-picker"]'});
        await launcher.click();
        await expect(page.getByRole('dialog',{name:'Start a consolidation'})).toBeVisible();
        await expect(page.locator('#modalConfirmBtn')).toBeDisabled();
        await compareDashboardDesignSystem(page,'launcher');
        await page.getByRole('dialog').getByRole('combobox',{name:'Space',exact:true}).click();
        await page.getByRole('option',{name:'billing-api',exact:true}).click();
        await page.getByRole('dialog').getByRole('combobox',{name:'Notes to consolidate',exact:true}).click();
        await page.getByRole('option',{name:'All agents',exact:true}).click();
        await expect(page.locator('#modalConfirmBtn')).toHaveText('Start a consolidation');
        await compareDashboardDesignSystem(page,'launcher-selected');
        const count=state.tool('bank_consolidate').length;
        await page.locator('#modalConfirmBtn').click();
        await expect(page.getByRole('dialog',{name:'Consolidation not confirmed'})).toContainText('Unknown outcome <safe diagnostic>');
        expect(state.tool('bank_consolidate')).toHaveLength(count+1);
        expect(state.tool('bank_consolidate').at(-1).arguments).toEqual({space_id:'billing-api',agent:''});
        await expect(page.locator('#modalConfirmBtn')).toHaveCount(0);
        await expect(page.locator('#portalConsolidationForm')).toHaveCount(0);
        await compareDashboardDesignSystem(page,'launcher-unconfirmed');
        await page.keyboard.press('Escape');
        await expect(launcher).toBeFocused();
    }
    let finish;
    consolidate=()=>new Promise(resolve=>{finish=resolve;});
    await launcher.click();
    await page.getByRole('dialog').getByRole('combobox',{name:'Space',exact:true}).click();
    await page.getByRole('option',{name:'billing-api',exact:true}).click();
    await page.locator('#modalConfirmBtn').click();
    await expect(page.locator('#modalConfirmBtn')).toBeDisabled();
    await compareDashboardDesignSystem(page,'launcher-submitting');
    await page.keyboard.press('Escape');
    finish({status:'queued',space_id:'billing-api',job_id:'accepted-after-dismiss'});
    await expect(page.locator('[data-slot="toast-title"]')).toContainText('Consolidation queued');
    await expect(page.getByRole('dialog')).toHaveCount(0);
    await expect(page).toHaveURL(/#\/consolidation$/);
    await expect(page.locator('[data-slot="toast"]')).toHaveCount(0);
    await toDashboard(page); await ready(page); await settled(page);
    for(const width of [768,390]){
        await page.setViewportSize({width,height:width===768?1024:844});
        for(const theme of ['light','dark']){
            if(await page.locator('html').getAttribute('data-hm-theme')!==theme)await page.getByRole('button',{name:'Dark theme',exact:true}).click();
            await compareDashboardDesignSystem(page,`overview-${width}`);
            if(width===390){
                await page.getByRole('button',{name:'Menu',exact:true}).click();
                await expect(page.getByRole('dialog',{name:'Primary'})).toBeVisible();
                await compareDashboardDesignSystem(page,'navigation-drawer');
                await page.keyboard.press('Escape');
            }else{
                await page.locator('a[data-nav="dashboard"]').hover();
                await expect(page.getByRole('tooltip')).toBeVisible();
                await compareDashboardDesignSystem(page,'navigation-tooltip',{kind:'hover',target:'a[data-nav="dashboard"]'});
                await page.mouse.move(0,0);
            }
        }
    }


});
