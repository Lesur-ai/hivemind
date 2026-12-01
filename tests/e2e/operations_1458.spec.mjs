/** Issue #1458 delivered a deployment-wide Operations page in Operator tools; #2118 retired it. Operations are read
 * in each space's Activity tab, Operator tools are for operator sessions only, and an old Operations link never shows
 * a deployment-wide view. Real Portal bundle, answered with the delivered read payloads
 * (tests/dashboard_698_payloads.py). Nothing here is a production measure. */

import { test, expect } from '@playwright/test';
import { REACT_ENTRY } from './fixtures/portal-entry.mjs';
import { serveStatic } from './fixtures/analytics-harness.mjs';
import { OPS, hashOf, open, operatorLinks } from './fixtures/operations-1458.mjs';

serveStatic(test);

const OPERATOR = ['configuration', 'maintenance'];
const goto = (page, hash) => page.evaluate(next => { location.hash = next; }, hash);
const noGlobalOperations = page => expect(page.locator('#dashOperations, [data-operation-row]'), 'no deployment-wide operation list').toHaveCount(0);
const operationReads = state => state.tool('space_activity_operations');

// ═══════════════ 1. Operator tools follow the operator capability ═══════════════

for (const [label, options, links] of [
    ['a settled administrator', {}, OPERATOR],
    ['a settled manage session', { permissions: ['read', 'write', 'manage'] }, []],
    ['a settled write session', { permissions: ['write'] }, []],
    ['a settled read-only session', { permissions: ['read'] }, []],
    ['a settled local deployment', { local: true, permissions: ['read'] }, []],
]) {
    test(`2118 ${label}: Operator tools entries`, async ({ page }) => {
        await page.setViewportSize({ width: 1440, height: 900 });
        await open(page, { ...options, hash: '#/dashboard' });
        await expect(page.locator('h1')).toHaveText('Home');
        await expect.poll(() => operatorLinks(page)).toEqual(links);
        if (REACT_ENTRY) await expect(page.locator('#sidebarOperatorGroup')).toBeVisible({ visible: links.length > 0 });
        for (const retired of ['operations', 'backups']) await expect(page.locator(`a[data-nav="${retired}"]`)).toHaveCount(0);
    });
}

test('2118 the mobile navigation of a manage session lists no Operator tools', async ({ page }) => {
    test.skip(!REACT_ENTRY, 'The navigation drawer belongs to the React shell');
    await page.setViewportSize({ width: 390, height: 844 });
    await open(page, { permissions: ['read', 'write', 'manage'], hash: '#/dashboard' });
    await expect(page.locator('h1')).toHaveText('Home');
    await page.getByRole('button', { name: 'Menu' }).first().click();
    await expect(page.locator('a[data-nav="spaces"]:visible').first()).toBeVisible();
    for (const name of ['configuration', 'maintenance', 'operations', 'backups']) await expect(page.locator(`a[data-nav="${name}"]:visible`)).toHaveCount(0);
});

test('2118 an unsettled identity lists no operator entry until an operator identity settles', async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    let release;
    const gate = new Promise(resolve => { release = resolve; });
    const state = await open(page, { hash: '#/dashboard', whoami: () => gate });
    await expect.poll(() => state.tool('system_whoami').length).toBe(1);
    expect(await operatorLinks(page)).toEqual([]);
    release();
    await expect.poll(() => operatorLinks(page)).toEqual(OPERATOR);
});

// R1-F2: a direct Operator link opened before the identity settles, or after the boot identity
// came back empty, mounts nothing and reads nothing; a settled operator then gets the view.
test('2118 a direct Operator link waits for a settled identity and never mounts on a failed one', async ({ page, context }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    let release;
    const gate = new Promise(resolve => { release = resolve; });
    const state = await open(page, { hash: '#/operator/configuration', whoami: () => gate });
    await expect.poll(() => state.tool('system_whoami').length).toBe(1);
    await goto(page, '#/operator/maintenance');
    await expect(page.locator('#content')).toContainText('Operator tools open once your access is confirmed.');
    expect(state.tool('admin_configuration'), 'no Configuration read while unresolved').toEqual([]);
    await expect(page.locator('h1', { hasText: /Configuration|Maintenance/ })).toHaveCount(0);
    release();
    await expect(page.locator('h1')).toHaveText('Maintenance');
    expect(await hashOf(page)).toBe('#/operator/maintenance');

    const failed = await context.newPage();
    const other = await open(failed, { hash: '#/operator/configuration', whoami: async () => ({ client_name: '' }) });
    await expect.poll(() => other.tool('system_whoami').length).toBe(1);
    await expect(failed.locator('#content')).toContainText('Operator tools open once your access is confirmed.');
    expect(other.tool('admin_configuration'), 'no Configuration read after a failed identity').toEqual([]);
    expect(await operatorLinks(failed)).toEqual([]);
    await failed.close();
});

test('2118 signing out wipes every operator entry', async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    await open(page, { hash: '#/dashboard' });
    await page.route('**/api/logout', route => route.fulfill({ status: 200, contentType: 'application/json', body: '{"status":"ok"}' }));
    await expect.poll(() => operatorLinks(page)).toEqual(OPERATOR);
    await page.evaluate(() => document.getElementById('logoutBtn').click());
    await expect(page.locator('#loginOverlay')).toBeVisible();
    await expect.poll(() => operatorLinks(page)).toEqual([]);
});

// ═══════════════ 2. Direct links and old bookmarks ═══════════════

test('2118 #/operator and the Operator tools routes open for an operator only', async ({ page, context }) => {
    await open(page, { hash: '#/operator' });
    await expect.poll(() => hashOf(page)).toBe('#/operator/configuration');
    await goto(page, '#/operator/maintenance');
    await expect.poll(() => hashOf(page)).toBe('#/operator/maintenance');
    for (const permissions of [['read', 'write', 'manage'], ['read']]) {
        const other = await context.newPage();
        const state = await open(other, { permissions, hash: '#/operator' });
        await expect.poll(() => hashOf(other), `${permissions.join('+')}: bare route`).toBe('#/dashboard');
        for (const target of ['#/operator/configuration', '#/operator/maintenance']) {
            await goto(other, target);
            await expect.poll(() => hashOf(other), `${target} stays closed to ${permissions.join('+')}`).toBe('#/dashboard');
            await expect(other.locator('h1')).toHaveText('Home');
        }
        expect(state.tool('admin_configuration'), 'no operator view read').toEqual([]);
        await other.close();
    }
});

for (const [label, permissions] of [['an administrator', undefined], ['a read-only session', ['read']]]) {
    test(`2118 an old Operations or Backups bookmark opens a space or the Spaces list for ${label}`, async ({ page }) => {
        await page.setViewportSize({ width: 1440, height: 900 });
        const state = await open(page, { ...(permissions ? { permissions } : {}), hash: '#/dashboard' });
        await expect(page.locator('h1')).toHaveText('Home');
        // Home's own bounded attention read (failed and blocked, all authorized spaces) settles before the old links.
        await expect.poll(() => operationReads(state).length).toBeGreaterThan(0);
        const before = operationReads(state).length;
        for (const [old, destination] of [
            [OPS, '#/spaces'],
            [`${OPS}?window=24h&family=compaction`, '#/spaces'],
            [`${OPS}?space=billing-api&family=consolidation&outcome=failed`, '#/spaces/billing-api/activity?family=consolidation'],
            [`${OPS}?space=billing-api&family=long_document`, '#/spaces/billing-api/activity?source=documents&family=indexing'],
            [`${OPS}?space=billing-api&space=docs-portal`, '#/spaces'],
            ['#/operator/backups', '#/spaces'],
        ]) {
            await goto(page, old);
            await expect.poll(() => hashOf(page), old).toBe(destination);
            await noGlobalOperations(page);
        }
        expect(operationReads(state).slice(before).filter(call => !call.arguments.space_ids), 'no deployment-wide operation read').toEqual([]);
    });
}

// ═══════════════ 3. Analytics drill-downs open the space's Activity ═══════════════

test('2118 Analytics offers drill-downs only with a known space and opens that space Activity', async ({ page }) => {
    test.skip(!REACT_ENTRY, 'The Analytics drill-down gate is rendered by the React view');
    await page.setViewportSize({ width: 1440, height: 900 });
    await open(page, { hash: '#/analytics' });
    await expect(page.locator('#dashKpis .dash-kpi')).toHaveCount(6);
    const expand = name => page.locator(`[data-panel="analytics-${name}"]`).getByText('Details', { exact: true }).first().click();
    // All authorized spaces: aggregate marks open nothing.
    await expand('long');
    await expect(page.locator('[data-action="dash-inspect"]')).toHaveCount(0);
    await expand('durations');
    await expect(page.locator('#dashDurations button[data-action="dash-bin"]')).toHaveCount(0);
    await expect(page.locator('[data-action="dash-outcome"]')).toHaveCount(0);
    // A matrix cell names its space.
    await expand('ranking');
    const cell = page.locator('#dashMatrix [data-action="dash-cell"][data-index="1"]').first();
    const space = await cell.getAttribute('data-space');
    await cell.click();
    await expect.poll(() => hashOf(page)).toBe(`#/spaces/${space}/activity`);
    await noGlobalOperations(page);
    // With a space filter, the family travels.
    await goto(page, `#/analytics?space=${space}`);
    await expect(page.locator('#dashKpis .dash-kpi')).toHaveCount(6);
    await expand('long');
    await page.locator('[data-action="dash-inspect"][data-family="long_document"]').first().click();
    await expect.poll(() => hashOf(page)).toBe(`#/spaces/${space}/activity?source=documents&family=indexing`);
});
