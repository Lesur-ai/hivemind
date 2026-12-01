// The shared #1458 harness serves the real Portal bundle and scoped API fixtures.
import { test, expect } from '@playwright/test';
import { serveStatic } from './fixtures/analytics-harness.mjs';
import { open, hashOf, period, selectFilter } from './fixtures/operations-1458.mjs';
import { payloads } from './fixtures/dashboard-698.mjs';

import { REACT_ENTRY } from './fixtures/portal-entry.mjs';

serveStatic(test);

for (const [label, options, expected] of [
    ['administrator', {}, ['dashboard', 'spaces', 'consolidation', 'audit', 'analytics']],
    ['writer', { permissions: ['write'] }, ['dashboard', 'spaces', 'consolidation', 'audit', 'analytics']],
    ['read-only', { permissions: ['read'] }, ['dashboard', 'spaces', 'analytics']],
    ['local', { local: true, permissions: ['read'] }, ['dashboard', 'spaces', 'consolidation', 'analytics']],
]) {
    test(`1459 ${label} sees Analytics last and can open its direct link`, async ({ page }) => {
        const state = await open(page, { ...options, hash: '#/analytics' });
        await expect.poll(() => page.locator('#sidebarNav a').evaluateAll(links => links.map(a => a.dataset.nav).filter(name => name !== 'mesh'))).toEqual(expected);
        await expect(page.locator('#sidebarNav a').last()).toHaveAttribute('data-nav', 'analytics');
        expect(await hashOf(page)).toBe('#/analytics');
        await expect(page.locator('h1')).toHaveText('Analytics');
        await expect(page.locator('#dashKpis .dash-kpi')).toHaveCount(6);
        await expect(page.locator('[data-panel^="analytics-"]')).toHaveCount(10);
        await expect(page.locator('[data-panel="analytics-tokens"]')).toContainText('Measured tokens');
        const pending = page.locator('#analytics-pending');
        await expect(pending.getByRole('heading', { name: 'Pending notes in scope' })).toBeVisible();
        await expect(pending.locator('.hm-analytics-mark')).toHaveAttribute('aria-label', /^Scoped total, \d+(?: of \d+)? spaces? reporting:/);
        if (options.local) {
            expect(state.tool('space_activity_summary')).toHaveLength(1);
            await expect(page.locator('#dashPage')).not.toContainText('Graph volumes');
            await expect(page.locator('#dashService')).toHaveCount(0);
        }
    });
}

test('1459 measured daily charts work beyond one history page', async ({ page }) => {
    const state = await open(page, { hash: '#/analytics' });
    const fixture = payloads().summary_executed_7d;
    expect(Object.values(fixture.families.consolidation.outcomes).reduce((a, b) => a + b, 0)).toBeGreaterThan(100);
    const chart = page.locator('[data-panel="analytics-tokens"]');
    await expect(chart).toContainText('Measured tokens');
    const first = fixture.consolidation_activity.buckets[0];
    await expect(chart.locator('.hm-analytics-day, .dash-analytics-day').first()).toContainText((first.prompt_tokens + first.completion_tokens).toLocaleString('en-US'));
    await chart.getByText('Details', { exact: true }).first().click();
    await expect(chart).toContainText('121');
    expect(state.tool('space_activity_operations')).toHaveLength(0);
});

// #2118: a result mark opens the Activity of its space; the unscoped marks offer none (operations_1458).
test('1459 result drilldown hands the selected family to the space Activity', async ({ page }) => {
    await open(page, { hash: '#/analytics?space=infra' });
    const chart = page.locator('[data-panel="analytics-results"]');
    await chart.getByText('Details', { exact: true }).first().click();
    const success = chart.locator('[data-action="dash-outcome"][data-family="consolidation"][data-outcome="succeeded"]');
    await expect(success).toBeVisible();
    await expect(success).toHaveAccessibleName(/Open activity of infra/);
    await success.click();
    await expect.poll(() => hashOf(page)).toBe('#/spaces/infra/activity?family=consolidation');
    await page.goBack();
    await expect(page.locator('h1')).toHaveText('Analytics');
});

test('1459 result and daily measured marks open the Activity of the displayed space and family', async ({ page }) => {
    const fixture = payloads();
    const state = await open(page, { hash: '#/analytics?space=infra', summary: () => structuredClone(fixture.summary_infra_7d) });
    const bar = page.locator('[data-panel="analytics-results"] [data-family="consolidation"][data-outcome="all_terminal"]');
    await expect(bar).toContainText('7');
    await bar.click();
    await expect.poll(() => hashOf(page)).toBe('#/spaces/infra/activity?family=consolidation');
    await page.goBack();
    await expect(page.locator('h1')).toHaveText('Analytics');
    const tokens = page.locator('[data-panel="analytics-tokens"] [data-action="dash-analytics-day"]').first();
    await expect(tokens).toHaveAttribute('data-family', 'consolidation');
    await tokens.click();
    await expect.poll(() => hashOf(page)).toBe('#/spaces/infra/activity?family=consolidation');
    expect(state.tool('space_activity_operations').filter(call => call.arguments.space_ids !== 'infra'), 'no deployment-wide operation read').toEqual([]);
});

test('1459 Analytics owns detailed statistics while Home integrates ACT and FEED (#1460)', async ({ page }) => {
    const state = await open(page, { hash: '#/dashboard' });
    await expect(page.locator('h1')).toHaveText('Home');
    await expect(page.locator('#dashKpis')).toHaveCount(0);
    if (REACT_ENTRY) {
        await expect(page.locator('[data-home-chart]')).toHaveCount(4);
        await expect.poll(() => state.tool('space_activity_operations').length).toBe(1);
        expect(state.tool('space_activity_summary')).toHaveLength(1);
        expect(state.tool('space_hourly_summaries')).toHaveLength(1);
        expect(state.tool('space_activity_operations')[0].arguments).toEqual({ window: '7d', space_ids: '', outcomes: 'failed,blocked', limit: 10 });
    } else {
        await expect(page.locator('#dashRecentSpaces article').first()).toBeVisible();
        for (const tool of ['space_activity_summary', 'space_hourly_summaries', 'space_activity_operations']) expect(state.tool(tool)).toHaveLength(0);
    }
});

test('1459 waits for identity before showing Analytics and wipes it on logout', async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    let release;
    const gate = new Promise(resolve => { release = resolve; });
    const state = await open(page, { hash: '#/analytics', whoami: () => gate });
    await expect.poll(() => state.tool('system_whoami').length).toBe(1);
    await expect.poll(() => page.locator('#sidebarNav a').evaluateAll(links => links.map(a => a.dataset.nav))).toEqual(['dashboard', 'spaces']);
    await expect(page.locator('#dashPage')).toHaveCount(0);
    expect(state.tool('space_activity_summary')).toHaveLength(0);
    release();
    await expect(page.locator('#dashKpis .dash-kpi')).toHaveCount(6);
    await page.route('**/api/logout', route => route.fulfill({ status: 200, contentType: 'application/json', body: '{"status":"ok"}' }));
    await page.evaluate(() => document.getElementById('logoutBtn').click());
    await expect(page.locator('#loginOverlay')).toBeVisible();
    await expect(page.locator('#dashKpis .dash-kpi')).toHaveCount(0);
    await expect.poll(() => page.locator('#sidebarNav a').evaluateAll(links => links.map(a => a.dataset.nav))).toEqual(['dashboard', 'spaces']);
});

test('1459 an identity without a settled principal cannot open Analytics directly', async ({ page }) => {
    const state = await open(page, { hash: '#/analytics', whoami: () => ({ client_name: '' }) });
    await expect.poll(() => hashOf(page)).toBe('#/dashboard');
    await expect(page.locator('h1')).toHaveText('Home');
    await expect.poll(() => page.locator('#sidebarNav a').evaluateAll(links => links.map(a => a.dataset.nav))).toEqual(['dashboard', 'spaces']);
    expect(state.tool('space_activity_summary')).toHaveLength(0);
});

test('1459 a rejected space link is cleared before any analytics read', async ({ page }) => {
    const state = await open(page, { hash: '#/analytics?space=not-authorized' });
    await expect(page.locator('#opsNotices')).toContainText('not available to this session');
    await expect(page.locator('#dashKpis .dash-kpi')).toHaveCount(6);
    expect(state.tool('space_activity_summary').every(call => call.arguments.space_ids !== 'not-authorized')).toBe(true);
    expect(state.tool('space_activity_operations').every(call => call.arguments.space_ids !== 'not-authorized')).toBe(true);
    expect(await hashOf(page)).toBe('#/analytics');
});

test('1459 a response released after logout cannot restore Analytics', async ({ page }) => {
    const state = await open(page, { hash: '#/analytics' });
    await expect(page.locator('#dashKpis .dash-kpi')).toHaveCount(6);
    await expect.poll(() => page.evaluate(() => PortalRefresh.state().busy)).toBe(false);
    let release;
    state.summary = () => new Promise(resolve => { release = resolve; });
    await page.evaluate(() => { void PortalRefresh.refresh().catch(() => {}); });
    await expect.poll(() => typeof release).toBe('function');
    await page.route('**/api/logout', route => route.fulfill({ status: 200, contentType: 'application/json', body: '{"status":"ok"}' }));
    await page.evaluate(() => document.getElementById('logoutBtn').click());
    await expect(page.locator('#loginOverlay')).toBeVisible();
    release(structuredClone(state.P.summary_executed_7d));
    await expect(page.locator('#dashKpis .dash-kpi')).toHaveCount(0);
    await expect(page.locator('#sidebarNav a[data-nav="analytics"]')).toHaveCount(0);
});

test('1459 period filters issue scoped reads and keep their return context', async ({ page }) => {
    const state = await open(page, { hash: '#/analytics?space=infra' });
    await expect(page.locator('#dashKpis .dash-kpi')).toHaveCount(6);
    for (const window of ['24h', '30d', '7d']) {
        await period(page, window).click();
        await expect.poll(() => state.tool('space_activity_summary').at(-1)?.arguments).toMatchObject({ window, space_ids: 'infra' });
    }
    await page.locator('[data-panel="analytics-results"]').getByText('Details', { exact: true }).first().click();
    await page.locator('[data-panel="analytics-results"] [data-action="dash-outcome"][data-family="compaction"][data-outcome="succeeded"]').click();
    await expect.poll(() => hashOf(page)).toBe('#/spaces/infra/activity?family=compaction');
    await page.goBack();
    await expect.poll(() => hashOf(page)).toBe('#/analytics?space=infra');
    await expect(page.locator('#dashKpis .dash-kpi')).toHaveCount(6);
});

test('1459 details stay open when the period changes', async ({ page }) => {
    await open(page, { hash: '#/analytics' });
    await expect(page.locator('#dashKpis .dash-kpi')).toHaveCount(6);
    await page.locator('[data-panel="analytics-ranking"]').getByText('Details', { exact: true }).first().click();
    await expect(page.locator('#dashRanking')).toBeVisible();
    await period(page, '24h').click();
    await expect(page.locator('#dashKpis .dash-kpi')).toHaveCount(6);
    await expect(page.locator('#dashRanking')).toBeVisible();
});

test('1459 retains the terminal-state timeline through an explicit result filter', async ({ page }) => {
    const state = await open(page, { hash: '#/analytics' });
    await expect(page.locator('#dashKpis .dash-kpi')).toHaveCount(6);
    await selectFilter(page, 'outcome', 'all_terminal');
    await expect.poll(() => state.tool('space_activity_summary').at(-1)?.arguments.outcomes).toBe('succeeded,partial,failed,cancelled,no_action,skipped,unknown');
    await expect(page.locator('[data-panel="analytics-operations"]')).toContainText('source series includes terminal non-executions');
    await page.locator('[data-panel="analytics-operations"]').getByText('Details', { exact: true }).first().click();
    await expect(page.locator('#dashTimeline [data-action="dash-bucket"]')).toHaveCount(7);
    expect(await hashOf(page)).toContain('outcome=all_terminal');
});

test('1459 a late response cannot replace a newer period', async ({ page }) => {
    const state = await open(page, { hash: '#/analytics' });
    await expect(page.locator('#dashKpis .dash-kpi')).toHaveCount(6);
    let release;
    const gate = new Promise(resolve => { release = resolve; });
    state.summary = async args => {
        if (args.window === '24h') { await gate; return state.P.summary_admin_24h; }
        return state.P[`summary_admin_${args.window}`];
    };
    await period(page, '24h').click();
    await expect.poll(() => state.tool('space_activity_summary').at(-1)?.arguments.window).toBe('24h');
    await period(page, '30d').click();
    release();
    await expect.poll(() => state.tool('space_activity_summary').at(-1)?.arguments.window).toBe('30d');
    await expect(page.locator('#dashScope')).toContainText('30 days');
    await expect(page.locator('#dashKpis .dash-kpi')).toHaveCount(6);
    await expect(page.locator('#dashScope')).not.toContainText('24 hours');
});

test('1459 summary supplies reconciled measured daily series without an operation page', async ({ page }) => {
    const fixture = payloads();
    const state = await open(page, { hash: '#/analytics?space=infra&window=24h',
        summary: () => structuredClone(fixture.summary_infra_24h) });
    await expect(page.locator('#dashKpis .dash-kpi')).toHaveCount(6);
    await expect(page.locator('[data-panel="analytics-notes"]')).toContainText('16');
    await expect(page.locator('[data-panel="analytics-tokens"]')).toContainText('Measured tokens');
    expect(state.tool('space_activity_summary')).toHaveLength(1);
    expect(state.tool('space_activity_operations')).toHaveLength(0);
    expect(state.tool('space_activity_summary')[0].arguments.space_ids).toBe('infra');
});

test('1459 selected space shows its pending-note snapshot with coverage', async ({ page }) => {
    const fixture = payloads();
    await open(page, { hash: '#/analytics?space=infra', summary: () => structuredClone(fixture.summary_infra_7d) });
    const chart = page.locator('[data-panel="analytics-pending"]');
    await expect(chart).toContainText('infra');
    await expect(chart).toContainText('19');
    await expect(chart).toContainText('1 of 1 space reporting');
    await expect(chart.getByText(/Snapshot gauge/)).toBeHidden();
    await chart.getByRole('button', { name: 'Details', exact: true }).click();
    await expect(chart.getByText(/Snapshot gauge/)).toBeVisible();
});

test('1974 Analytics presents aggregate coverage and distinguishes timing populations', async ({ page }) => {
    const data = structuredClone(payloads().summary_executed_7d);
    data.backlog.short_pending = { value: 112, reporting: 19, missing: 2 };
    data.coverage.pending_records = 8;
    data.families.consolidation.notes_processed = { sum: 0, reported: 1, of: 3 };
    data.kpis.notes_received.processed = 0;
    const timings = (n, excluded, p95 = null) => ({ n, excluded, p95, p50: p95, max: p95 });
    const distribution = sample => ({ execution_s: sample, wait_s: sample });
    data.distributions = { consolidation: distribution(timings(1, 0, 0)), compaction: distribution(timings(0, 0)),
        long_document: distribution(timings(0, 2)), long_archive: null };
    const state = await open(page, { hash: '#/analytics', summary: () => data });

    const processed = page.getByRole('group', { name: 'Notes processed: 0, Partial reporting' });
    await expect(processed.getByText('Partial reporting', { exact: true })).toBeVisible();
    await expect(page.locator('[data-kpi="notes_received"]')).not.toContainText('0 processed');
    const notes = page.locator('#analytics-notes');
    await expect(notes.getByText(/The processed count covers reporting operations only/)).toBeVisible();
    await notes.getByRole('button', { name: 'Details', exact: true }).click();
    await expect(notes.getByText(/0 \(1 of 3 reported\)/)).toBeVisible();

    const pending = page.locator('#analytics-pending');
    await expect(pending.getByRole('heading', { name: 'Pending notes in scope' })).toBeVisible();
    await expect(pending.locator('.hm-analytics-mark')).toHaveCount(1);
    await expect(pending.locator('.hm-analytics-mark')).toContainText('19 of 21 spaces reporting');
    await expect(pending.locator('.hm-analytics-mark')).toContainText('112');

    const coverage = page.locator('#dashCoverage');
    await expect(coverage.getByRole('note')).toHaveText('Partial history for the selected period.');
    const details = coverage.getByRole('button', { name: 'Collection details' });
    await expect(details).toHaveAttribute('aria-expanded', 'false');
    await details.focus();
    await page.keyboard.press('Enter');
    await expect(details).toBeFocused();
    await expect(coverage.getByText(/8 records pending history export/)).toBeVisible();
    await page.keyboard.press('Space');
    await expect(details).toHaveAttribute('aria-expanded', 'false');

    const durations = page.locator('[data-panel="analytics-durations"]');
    await expect(durations.locator('.hm-analytics-mark')).toHaveCount(2);
    await expect(durations.locator('.hm-analytics-mark strong')).toHaveText(['0 s', '0 s']);
    await durations.getByRole('button', { name: 'Details', exact: true }).click();
    await expect(durations.getByText('No matching runs recorded.', { exact: true })).toBeVisible();
    await expect(durations.getByText(/No timings reported/).first()).toBeVisible();
    await expect(durations.getByText('Not collected for this period.', { exact: true })).toBeVisible();
    expect(state.tool('space_activity_summary')).toHaveLength(1);
    expect(state.tool('space_activity_operations')).toHaveLength(0);
});
