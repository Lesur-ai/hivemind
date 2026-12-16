// #1197 recovery: the Spaces list, the Space frame, Memory (SHORT/MID) and
// Active work of the React entry against the pinned DS catalogue, with
// the accepted Dashboard reference's viewport, theme and state contract.
// Real compiled bundle; synthetic API data only. Screenshots and per-node
// comparison records go to HIVEMIND_QA1197_DIR when it is set.
import fs from 'node:fs';
import path from 'node:path';
import { test, expect } from '@playwright/test';
import { compareDashboardDesignSystem } from './fixtures/dashboard-design-system.mjs';
import { REACT_ENTRY } from './fixtures/portal-entry.mjs';
import { ORIGIN as PORTAL_ORIGIN, routePortal } from './fixtures/portal-634.mjs';
import { serveSpace, ORIGIN as SPACE_ORIGIN, HOSTILE } from './fixtures/space-frame-781.mjs';

test.skip(!REACT_ENTRY, 'DS presentation exists only in the React entry; the legacy entry keeps its own oracles.');

const VIEWPORTS = [[1440, 900], [768, 1024], [390, 844]];
const OUT = process.env.HIVEMIND_QA1197_DIR;
const SPACES_SCOPE = '.hm-coss,[data-slot="spinner"],.hm-shell-chrome *,#spacesPage *,#portalSpaceFrame *,.hm-memory *,.hm-activity *,[data-base-ui-portal] *';

async function prepare(page, theme, [width, height]) {
    await page.setViewportSize({ width, height });
    await page.addInitScript(value => { try { localStorage.setItem('hivemind.portal.theme', value); } catch (_) { /* */ } }, theme);
}

async function record(page, label) {
    if (!OUT) return;
    fs.mkdirSync(path.join(OUT, 'screens'), { recursive: true });
    await page.screenshot({ path: path.join(OUT, 'screens', `${label}.png`), fullPage: true, animations: 'disabled' });
}

async function audit(page, label, interaction) {
    await page.evaluate(() => document.fonts.ready);
    const theme = await page.locator('html').getAttribute('data-hm-theme');
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1), `${label}: no horizontal page overflow`).toBe(true);
    // The migrated roots, the chrome and DS body portals; retained legacy fragments
    // are not catalogue presentation. Narrow screens close the sidebar into a
    // drawer: fewer chrome nodes, still a real audit.
    const screen = await page.locator('html').getAttribute('data-hm-screen');
    await compareDashboardDesignSystem(page, `1197-${label}`, interaction, { scope: SPACES_SCOPE, screen, exclude: '.hm-legacy-fragment', minimum: 50 });
    await record(page, `${label}-${theme}`);
}

for (const theme of ['light', 'dark']) {
    for (const viewport of VIEWPORTS) {
        const size = `${viewport[0]}x${viewport[1]}`;
        test(`${theme} ${size}: Spaces list, search focus and launcher dialog`, async ({ page }) => {
            await prepare(page, theme, viewport);
            const state = await routePortal(page, {});
            await page.goto(`${PORTAL_ORIGIN}/#/spaces`);
            await expect(page.locator('#spacesPage tbody tr').first()).toBeVisible();
            await expect(page.locator('html')).toHaveAttribute('data-hm-theme', theme);
            await audit(page, `spaces-${size}`);
            await audit(page, `spaces-search-focus-${size}`, { kind: 'focus', target: '#spacesSearch' });
            if (viewport[0] === 1440) await audit(page, `spaces-row-hover-${size}`, { kind: 'hover', target: '#spacesPage tbody tr[data-space-row]' });
            await page.locator('[data-action="spaces-start-consolidation"]').first().click();
            await expect(page.getByRole('dialog', { name: 'Start a consolidation' })).toBeVisible();
            await audit(page, `spaces-launcher-${size}`);
            // #1446: the selection bar, then the batch confirmation.
            await page.getByRole('dialog').getByRole('button', { name: 'Cancel' }).click();
            await page.getByRole('checkbox', { name: 'Select all loaded spaces' }).click();
            await expect(page.getByRole('region', { name: 'Selected spaces' })).toContainText('1 selected');
            await audit(page, `spaces-selection-${size}`);
            await page.getByRole('region', { name: 'Selected spaces' }).getByRole('button', { name: 'Consolidate' }).click();
            await expect(page.getByRole('dialog', { name: 'Consolidate 1 space' })).toBeVisible();
            await audit(page, `spaces-batch-${size}`);
            // #1449: the FilterBar's Consolidation values, then its chip.
            await page.getByRole('dialog').getByRole('button', { name: 'Cancel' }).click();
            await openField(page, 'Consolidation');
            await page.getByRole('option', { name: 'No recent history', exact: true }).click();
            await expect(filterChip(page, 'Consolidation')).toContainText('No recent history');
            await expect(page.locator('#spacesPage tbody tr').first()).toBeVisible();
            await audit(page, `spaces-filter-${size}`);
            await page.keyboard.press('Escape');
            await audit(page, `spaces-status-tag-${size}`);
            expect(state.errors).toEqual([]);
        });

        test(`${theme} ${size}: Space frame and Memory reader, details and filters`, async ({ page }) => {
        test.skip(true, "Retired React Space presentation; replaced by accepted BASE1510/LONG1517 child suites and admin_space_switch_1520");
            await prepare(page, theme, viewport);
            const state = await serveSpace(page);
            await page.goto(`${SPACE_ORIGIN}/#/spaces/billing-api/memory/short`);
            await expect(page.locator('#sdShortBody [data-note-id]').first()).toBeVisible();
            await audit(page, `memory-short-${size}`);
            await page.locator('[data-space-details]').getByRole('button', { name: 'Space details' }).click();
            await expect(page.locator('#sdFrameDetails')).toBeVisible();
            await audit(page, `frame-details-${size}`);
            if (viewport[0] < 1024) {
                await page.getByRole('button', { name: /^Filters/ }).click();
                await expect(page.locator('#sdShortAgent')).toBeVisible();
                await audit(page, `memory-filters-${size}`);
                await page.getByRole('button', { name: 'MID Memory Bank', exact: true }).click();
            }
            await expect(page.locator('#sdBankMarkdown h1')).toBeVisible();
            await audit(page, `memory-mid-${size}`);
            await audit(page, `memory-file-tab-focus-${size}`, { kind: 'focus', target: '#sdFileTabs [role="tab"][aria-selected="true"]' });
            expect(state.errors).toEqual([]);
            expect(state.unexpected).toEqual([]);
        });

        test(`${theme} ${size}: Active work rows`, async ({ page }) => {
        test.skip(true, "Retired React Space presentation; replaced by accepted BASE1510/LONG1517 child suites and admin_space_switch_1520");
            await prepare(page, theme, viewport);
            const state = await routePortal(page, {});
            await page.goto(`${PORTAL_ORIGIN}/#/spaces/demo/activity`);
            await expect(page.locator('#sdActivityList > li')).toHaveCount(5);
            await expect(page.locator('#sdActivityFreshness')).not.toBeEmpty();
            await audit(page, `activity-${size}`);
            expect(state.errors).toEqual([]);
        });
    }

    // Applicable loading, empty, error, partial, unreadable and hostile states.
    test(`${theme}: Spaces empty and error states`, async ({ page }) => {
        await prepare(page, theme, VIEWPORTS[0]);
        await routePortal(page, {});
        await page.goto(`${PORTAL_ORIGIN}/#/spaces`);
        await expect(page.locator('#spacesPage tbody tr').first()).toBeVisible();
        await page.locator('#spacesSearch').fill('no-such-space');
        await expect(page.locator('#spacesTableWrap')).toContainText('No spaces match your search');
        await audit(page, 'spaces-empty-search-1440x900');
        const failing = await page.context().newPage();
        await failing.setViewportSize({ width: 1440, height: 900 });
        await routePortal(failing, { fail: { tool: 'space_list', message: 'Synthetic inventory unavailable' } });
        await failing.goto(`${PORTAL_ORIGIN}/#/spaces`);
        await expect(failing.locator('#spacesTableWrap')).toContainText('Synthetic inventory unavailable');
        await expect(failing.locator('#spacesTableWrap [data-action="spaces-refresh"]')).toBeVisible();
        await audit(failing, 'spaces-error-1440x900');
    });

    test(`${theme}: Memory errors, empty bank, hostile notes and fail-closed frame`, async ({ page }) => {
        test.skip(true, "Retired React Space presentation; replaced by accepted BASE1510/LONG1517 child suites and admin_space_switch_1520");
        await prepare(page, theme, VIEWPORTS[0]);
        const hostile = [{ filename: 'h.md', timestamp: '2026-10-11T10:00:00Z', agent: HOSTILE, category: 'issue', tags: [HOSTILE], content: `${HOSTILE} \`code\`` }];
        // Non-text server values stay text, as in the legacy markup.
        const state = await serveSpace(page, { hive: 'resync_required', notes: hostile, bank: {}, description: HOSTILE, created_by: { injected: HOSTILE } });
        await page.goto(`${SPACE_ORIGIN}/#/spaces/billing-api/memory/short`);
        await expect(page.locator('#sdShortBody [data-note-id]')).toHaveCount(1);
        await expect(page.locator('#sdMidBody')).toContainText('No bank files');
        await expect(page.locator('#sdFrameAlert [role="alert"]')).toContainText('RESYNC REQUIRED');
        expect(await page.evaluate(() => window.__portal781Xss)).toBeUndefined();
        await page.locator('[data-space-details]').getByRole('button', { name: 'Space details' }).click();
        await expect(page.locator('#sdFrameDetails')).toContainText(HOSTILE);
        await expect(page.locator('#sdFrameDetails')).toContainText('[object Object]');
        expect(state.errors).toEqual([]);
        await audit(page, 'memory-hostile-failclosed-1440x900');
        const release = state.hold('live_read');
        await page.locator('#portalRefresh').click();
        await expect(page.locator('#sdShortBody [data-note-id]')).toHaveCount(1); // retained while reading
        release();
        const failing = await page.context().newPage();
        await failing.setViewportSize({ width: 1440, height: 900 });
        await failing.addInitScript(value => { try { localStorage.setItem('hivemind.portal.theme', value); } catch (_) { /* */ } }, theme);
        const broken = await serveSpace(failing);
        await failing.route(`${SPACE_ORIGIN}/api/tool`, async route => {
            const tool = route.request().postDataJSON().tool;
            if (tool === 'live_read' || tool === 'bank_list') return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ status: 'error', message: `Synthetic ${tool} failure` }) });
            return route.fallback();
        });
        await failing.goto(`${SPACE_ORIGIN}/#/spaces/billing-api/memory/short`);
        await expect(failing.locator('#sdShortBody')).toContainText('Synthetic live_read failure');
        await expect(failing.locator('#sdMidEmpty')).toContainText('Synthetic bank_list failure');
        await audit(failing, 'memory-errors-1440x900');
        expect(broken.errors).toEqual([]);
    });

    test(`${theme}: unreadable Space and loading frame`, async ({ page }) => {
        test.skip(true, "Retired React Space presentation; replaced by accepted BASE1510/LONG1517 child suites and admin_space_switch_1520");
        await prepare(page, theme, VIEWPORTS[0]);
        const state = await routePortal(page, { fail: { tool: 'space_info', message: 'Synthetic space unavailable' } });
        await page.goto(`${PORTAL_ORIGIN}/#/spaces/demo/memory/short`);
        await expect(page.locator('#portalSpaceFrame')).toContainText('Synthetic space unavailable');
        await audit(page, 'space-error-1440x900');
        expect(state.errors).toEqual([]);
    });
}

// #1429: the Linear-style list of the React entry, against a paged synthetic
// inventory (spaceListResponse follows the #1427/#1428 contract). Existing
// oracles above keep the catalogue paint, states and launcher; these add the
// list behaviour no earlier case exercises (isolated scroll, paging, LONG
// states, server sort and Consolidation filter, column display, live refresh).
// #2810: the free-form owner label is removed; MANY keeps one so the
// fixture's stripping also proves a stored legacy label is never shown.
const LONG_STATES = [
    { state: 'known', documents: 12 }, { state: 'known', documents: 0 }, { state: 'unknown', documents: null, reason: 'invalid_response' },
    { state: 'unavailable', documents: null, reason: 'timeout' }, { state: 'not_connected', documents: null, reason: null },
];
const MANY = Array.from({ length: 120 }, (_, i) => ({
    space_id: `space-${String(i).padStart(3, '0')}`, description: `Synthetic space ${i}`, owner: ['ana', 'ben', ''][i % 3],
    created_at: new Date(Date.UTC(2026, 0, 1 + i)).toISOString(), last_consolidation: i % 4 ? new Date(Date.UTC(2026, 9, 1, i % 24)).toISOString() : null,
    live_notes_count: i, bank_files_count: i % 7, long: { ...LONG_STATES[i % 5], as_of: '2026-10-29T12:00:00Z' },
}));
const idleLanes = spaces => spaces.map(s => ({ space_id: s.space_id, lane_state: 'idle', queued_count: 0, running_job: null, queued_jobs: [], latest_jobs: [] }));
const listRows = page => page.locator('#spacesPage tbody tr:not([data-spaces-end])');
const scroller = page => page.locator('#spacesTableWrap [data-slot="table-container"]');
// #1449 filters are the DS FilterBar (DS#99): "Filter" (then "Add filter") picks a
// field and opens its values; each field shows as one removable chip.
const filterBar = page => page.locator('#spacesFilters');
async function openField(page, field) {
    const add = filterBar(page).getByRole('button', { name: 'Add filter' });
    await ((await add.count()) ? add : filterBar(page).getByRole('button', { name: 'Filter', exact: true })).click();
    await page.getByRole('option', { name: field, exact: true }).click();
}
async function addFilter(page, field, values) {
    await openField(page, field);
    for (const value of values) await page.getByRole('option', { name: value, exact: true }).click();
    await page.keyboard.press('Escape');
}
const filterChip = (page, field) => filterBar(page).getByRole('group', { name: `${field} is` });
const removeFilter = (page, field) => filterBar(page).getByRole('button', { name: `Remove ${field} filter` }).click();
const toBottom = page => scroller(page).evaluate(el => { el.scrollTop = el.scrollHeight; });

async function serveMany(page, options = {}) {
    const state = await routePortal(page, { spaces: MANY, lanes: idleLanes(MANY), ...options });
    await page.goto(`${PORTAL_ORIGIN}/#/spaces`);
    await expect(listRows(page)).toHaveCount(Math.min((options.spaces || MANY).length, 50));
    return state;
}

test('1429: only the table scrolls, with frozen header and Space column, at every viewport', async ({ page }) => {
    for (const [width, height] of VIEWPORTS) {
        await page.setViewportSize({ width, height });
        await serveMany(page);
        // The Sidebar re-lays out the page when the width changes (DS#80); measure once
        // its finite animations have ended (flaky on main otherwise: 1 of 4 runs).
        await page.waitForFunction(() => document.getAnimations().every(animation => animation.playState !== 'running'
            || animation.effect?.getComputedTiming().iterations === Infinity));
        expect(await page.evaluate(() => document.documentElement.scrollHeight <= innerHeight && document.documentElement.scrollWidth <= innerWidth), `${width}x${height}: no page scroll`).toBe(true);
        await scroller(page).evaluate(el => { el.scrollTop = 400; el.scrollLeft = 160; });
        const box = await scroller(page).boundingBox();
        const head = await page.locator('#spacesPage thead th').first().boundingBox();
        const firstCell = await listRows(page).nth(12).locator('td').first().boundingBox();
        expect(Math.round(head.y), `${width}: header stays at the top of the table`).toBe(Math.round(box.y));
        expect(Math.round(firstCell.x), `${width}: Space column stays at the start`).toBe(Math.round(box.x));
        // #1446: writers' selection column leads; the Space column stays frozen right after it.
        const nameCell = await listRows(page).nth(12).locator('.hm-spaces-name').locator('xpath=ancestor::td[1]').boundingBox();
        expect(Math.round(nameCell.x), `${width}: Space column stays after the selection column`).toBe(Math.round(firstCell.x + firstCell.width));
        expect(await page.evaluate(() => scrollY)).toBe(0);
    }
});

test('1429: pages load on approach, once each, then the list reports its end', async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    const state = await serveMany(page);
    await toBottom(page);
    await expect(listRows(page)).toHaveCount(100);
    await toBottom(page);
    await expect(listRows(page)).toHaveCount(120);
    await expect(page.locator('[data-spaces-end]')).toHaveText('All 120 spaces loaded');
    await expect(page.locator('.hm-spaces-loaded')).toHaveText('120 of 120 loaded');
    expect(new Set(await page.locator('#spacesPage .hm-spaces-name').allTextContents()).size).toBe(120);
    const lists = state.reads('space_list');
    expect(lists).toHaveLength(3);
    expect(lists.map(call => call.arguments.limit)).toEqual([50, 50, 50]);
    expect(lists.map(call => !!call.arguments.cursor)).toEqual([false, true, true]);
    expect(lists.every(call => call.arguments.include_long === true && call.arguments.include_counts === true)).toBe(true);
    // Each page reads the queues of its own spaces only.
    expect(state.reads('bank_consolidation_queues')).toEqual([]);
    expect(state.unexpected).toEqual([]);
    expect(state.errors).toEqual([]);
});

test('1429: a failed page keeps the loaded rows and Retry continues; a stale cursor restarts', async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    const failures = ['error', 'cursor_invalid'];
    await routePortal(page, { spaces: MANY, lanes: idleLanes(MANY) });
    await page.route('**/api/tool', route => {
        const req = route.request().postDataJSON();
        if (req.tool !== 'space_list' || !req.arguments.cursor || !failures.length) return route.fallback();
        const failure = failures.shift();
        return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(failure === 'error'
            ? { status: 'error', message: 'Synthetic page failure' }
            : { status: 'error', code: 'cursor_invalid', message: 'The cursor is invalid or no longer applies' }) });
    });
    await page.goto(`${PORTAL_ORIGIN}/#/spaces`);
    await expect(listRows(page)).toHaveCount(50);
    await toBottom(page);
    const end = page.locator('[data-spaces-end]');
    await expect(end).toContainText("Couldn't load more spaces");
    await expect(end).toContainText('Synthetic page failure');
    await expect(listRows(page)).toHaveCount(50);
    await end.getByRole('button', { name: 'Retry' }).click();
    // The retried cursor is now stale: the list restarts from its first page.
    await expect(page.locator('#spacesQueueWarnings')).toContainText('restarted from the top');
    await expect(listRows(page)).toHaveCount(50);
    await expect(listRows(page).first().locator('.hm-spaces-name')).toHaveText('space-000');
});

test('LONG shows one empty label for zero and unbound spaces', async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    const spaces = MANY.map((row, i) => ({ ...row,
        vault: i < 2 ? { state: 'known', documents: i === 0 ? 4 : 1 } : { state: 'not_connected' },
    }));
    await serveMany(page, { spaces });
    const long = index => listRows(page).nth(index).locator('[data-long-state]');
    await expect(long(0)).toHaveText('12');
    await expect(long(1)).toHaveText('No documents yet');
    await expect(long(1)).toHaveAttribute('data-long-state', 'known');
    await expect(long(2)).toHaveText('Unknown');
    await expect(long(3)).toHaveText('Unavailable');
    await expect(long(4)).toHaveText('No documents yet');
    await expect(long(0)).toHaveAttribute('title', /^As of /);
    const vault = index => listRows(page).nth(index).locator('[data-vault-state]');
    await expect(vault(0)).toHaveText('4 captures');
    await expect(vault(1)).toHaveText('1 capture');
    await expect(vault(2)).toHaveText('No captures yet');
});

// #2810 rewrote this case: the Owner sort and filter are gone; the Consolidation
// filter carries the removable-tag oracle.
test('1429: only server sorts are offered; a filter is a removable tag', async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    const state = await serveMany(page, { spaces: STATUSED });
    const head = name => page.locator('#spacesPage thead th').filter({ hasText: new RegExp(`^${name}$`) });
    for (const name of ['Description', 'Consolidation', 'Action']) await expect(head(name).locator('button')).toHaveCount(0);
    // #1449: SHORT, MID and LONG sort on the server (#1448), as the other columns do.
    const name = index => listRows(page).nth(index).locator('.hm-spaces-name');
    await head('Short-term memory').getByRole('button').click();
    await expect.poll(() => state.reads('space_list').at(-1).arguments).toMatchObject({ sort: 'short', order: 'asc', statuses: [] });
    await expect(head('Short-term memory')).toHaveAttribute('aria-sort', 'ascending');
    await head('Short-term memory').getByRole('button').click();
    await expect(head('Short-term memory')).toHaveAttribute('aria-sort', 'descending');
    await expect(name(0)).toHaveText('space-119');
    await head('Mid-term memory').getByRole('button').click();
    await expect.poll(() => state.reads('space_list').at(-1).arguments).toMatchObject({ sort: 'mid', order: 'asc' });
    await expect(name(0)).toHaveText('space-000');
    await head('Documents').getByRole('button').click();
    await head('Documents').getByRole('button').click();
    await expect.poll(() => state.reads('space_list').at(-1).arguments).toMatchObject({ sort: 'long', order: 'desc' });
    await expect(head('Documents')).toHaveAttribute('aria-sort', 'descending');
    await expect(listRows(page).first().locator('[data-long-state]')).toHaveText('12');
    // Values without a known count stay after the known ones: the server's order, untouched.
    await toBottom(page);
    await expect(listRows(page)).toHaveCount(100);
    await toBottom(page);
    await expect(page.locator('[data-spaces-end]')).toHaveText('All 120 spaces loaded');
    const states = await page.locator('#spacesPage tbody [data-long-state]').evaluateAll(cells => cells.map(cell => cell.dataset.longState));
    expect(states.slice(0, 48).every(value => value === 'known')).toBe(true);
    expect(states.slice(48).every(value => value !== 'known')).toBe(true);
    await head('Space').getByRole('button').click();
    await expect.poll(() => state.reads('space_list').at(-1).arguments).toMatchObject({ sort: 'name', order: 'asc' });
    expect(state.reads('space_list').at(-1).arguments.statuses).toEqual([]);
    await expect(head('Space')).toHaveAttribute('aria-sort', 'ascending');
    await head('Last consolidated').getByRole('button').click();
    await expect(head('Last consolidated')).toHaveAttribute('aria-sort', 'ascending');
    await expect(head('Space')).not.toHaveAttribute('aria-sort', /./);
    await expect.poll(() => state.reads('space_list').at(-1).arguments).toMatchObject({ sort: 'last_consolidation', order: 'asc' });
    await head('Last consolidated').getByRole('button').click();
    await expect(head('Last consolidated')).toHaveAttribute('aria-sort', 'descending');
    await expect.poll(() => state.reads('space_list').at(-1).arguments).toMatchObject({ sort: 'last_consolidation', order: 'desc' });
    // #2810: no Owner column, sort or filter field.
    await expect(head('Owner')).toHaveCount(0);
    await expect(page.locator('#spacesPage [data-sort="owner"]')).toHaveCount(0);
    // Consolidation filter: multi-select, one removable chip.
    await openField(page, 'Consolidation');
    await page.getByRole('option', { name: 'Running', exact: true }).click();
    await expect.poll(() => state.reads('space_list').at(-1).arguments.statuses).toEqual(['running']);
    await page.keyboard.press('Escape');
    await expect(filterChip(page, 'Consolidation')).toContainText('Running');
    await expect(listRows(page)).toHaveCount(12);
    await expect(page.locator('.hm-spaces-loaded')).toHaveText('12 of 12 loaded');
    await expect(page.locator('.hm-spaces-title')).toContainText('120');
    await removeFilter(page, 'Consolidation');
    await expect.poll(() => state.reads('space_list').at(-1).arguments.statuses).toEqual([]);
    await expect(listRows(page)).toHaveCount(50);
    expect(state.reads('space_list').every(call => call.arguments.owners === undefined && call.arguments.sort !== 'owner')).toBe(true);
    expect(state.errors).toEqual([]);
});

// #2810 regression. Superseded by #2810: '1449: the Owner filter refuses a
// 21st owner and keeps chips equal to the applied filter' and '1449: an owner
// longer than 256 characters cannot be chosen as a filter' (the Owner filter,
// its 20-value and 256-character limits no longer exist). A stored legacy
// label is never shown, offered as a column, sort or filter, nor sent.
test('2810: the removed owner label has no column, sort, filter or space_list argument', async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    const label = 'legacy-owner-label';
    // The raw key never leaves the server; its value comes back only as a marked "Created by".
    const createdBy = { source: 'legacy_owner', kind: null, id: null, name: 'Alice (1.6 label)' };
    const fallback = { source: 'default', kind: 'user', id: 'u-7', name: 'Operator' };
    const state = await serveMany(page, { spaces: MANY.map((space, index) => ({
        ...space, owner: label, created_by: index === 1 ? fallback : createdBy,
    })) });
    await expect(page.locator('#spacesPage thead th:not([data-row-select])')).toHaveText(['Space', 'Description', 'Created by', 'Short-term memory', 'Mid-term memory', 'Memory Vault', 'Documents', 'Consolidation', 'Last consolidated', 'Action']);
    await expect(page.locator('#spacesPage [data-sort="owner"]')).toHaveCount(0);
    // #2810: "Created by" is read-only: no sort control, no filter option, never a query argument.
    await expect(page.locator('#spacesPage thead th').filter({ hasText: 'Created by' }).locator('button, [data-sort]')).toHaveCount(0);
    await expect(listRows(page).first().locator('[data-created-by="legacy_owner"]')).toHaveText('Alice (1.6 label)From legacy Owner field');
    await expect(listRows(page).nth(1).locator('[data-created-by="default"]')).toHaveText('OperatorDefault attribution');
    await expect(page.locator('#spacesPage')).not.toContainText(label);
    await page.locator('#spacesDisplayBtn').click();
    await expect(page.getByRole('checkbox', { name: 'Created', exact: true })).toBeVisible();
    await expect(page.getByRole('checkbox', { name: 'Owner', exact: true })).toHaveCount(0);
    await page.keyboard.press('Escape');
    await filterBar(page).getByRole('button', { name: 'Filter', exact: true }).click();
    await expect(page.getByRole('option', { name: 'Consolidation', exact: true })).toBeVisible();
    await expect(page.getByRole('option', { name: 'Owner', exact: true })).toHaveCount(0);
    await expect(page.getByRole('option', { name: 'Created by', exact: true })).toHaveCount(0);
    await page.keyboard.press('Escape');
    await expect(filterBar(page)).not.toContainText('owners');
    await expect(page.locator('#spacesFilterProblem')).toHaveCount(0);
    await toBottom(page);
    await expect(listRows(page)).toHaveCount(100);
    await expect(page.locator('#spacesPage')).not.toContainText(label);
    expect(state.reads('space_list').every(call => call.arguments.owners === undefined && call.arguments.sort !== 'owner'
        && call.arguments.sort !== 'created_by' && !('created_by' in call.arguments))).toBe(true);
    expect(state.errors).toEqual([]);
});

// #1449: the Consolidation filter runs on the server (#1448); chosen statuses
// are the values of one removable chip. The designer removed the per-option
// counts with the FilterBar (2026-10-29), so opening it reads nothing. Status
// lists are a 60 s snapshot: a continuation refused after expiry restarts the
// list with fresh values.
const STATUS_OF = i => i % 10 === 0 ? 'running' : i % 10 === 1 ? 'failed' : i % 10 === 2 ? 'queued' : 'no_recent_history';
const STATUSED = MANY.map((space, i) => ({ ...space, consolidation_status: STATUS_OF(i) }));

// PR #1485 R3: space_list has no "match nothing" filter. Two Consolidation
// conditions with no status in common are refused, never sent as a stand-in
// owner a real space could carry.
test('1449: conditions with no value in common explicitly match nothing', async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    const spaces = STATUSED.map((space, i) => i === 0 ? { ...space, owner: '\u0000no-match' } : space);
    const state = await serveMany(page, { spaces });
    const lists = () => state.reads('space_list');
    await addFilter(page, 'Consolidation', ['Running']);
    await expect.poll(() => lists().at(-1).arguments.statuses).toEqual(['running']);
    await expect(listRows(page)).toHaveCount(12);
    const reads = lists().length;
    // A second Consolidation condition, then a status the first one excludes.
    await openField(page, 'Consolidation');
    await page.getByRole('option', { name: 'Failed', exact: true }).click();
    await expect.poll(() => lists().at(-1).arguments.match_none).toBe(true);
    await expect(page.getByRole('option', { name: 'Failed', exact: true })).toHaveAttribute('aria-selected', 'true');
    await page.keyboard.press('Escape');
    expect(lists()).toHaveLength(reads + 1);
    expect(lists().every(call => !(call.arguments.owners || []).length)).toBe(true);
    await expect(listRows(page)).toHaveCount(0);
    await expect(filterChip(page, 'Consolidation')).toHaveCount(2);
    await expect(page.locator('#spacesPage')).toContainText('No spaces match your search');
    await expect(page.locator('.hm-spaces-title')).toContainText('120');
    await expect(page.locator('#spacesPage [data-action="spaces-open-create"]')).toHaveCount(1);
    await filterBar(page).getByRole('button', { name: 'Remove Consolidation filter' }).last().click();
    await expect.poll(() => lists().at(-1).arguments.match_none).toBe(false);
    await expect(listRows(page)).toHaveCount(12);
    expect(state.errors).toEqual([]);
});

test('1449: the Consolidation filter narrows the list on the server; its statuses form one removable chip', async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    const state = await serveMany(page, { spaces: STATUSED });
    const lists = () => state.reads('space_list');
    await openField(page, 'Consolidation');
    await expect(page.getByRole('option')).toHaveCount(7);
    expect(lists()).toHaveLength(1);
    await page.getByRole('option', { name: 'Running', exact: true }).click();
    await expect.poll(() => lists().at(-1).arguments).toMatchObject({ statuses: ['running'], sort: 'name', include_counts: true, include_long: true });
    await page.getByRole('option', { name: 'Failed', exact: true }).click();
    await expect.poll(() => lists().at(-1).arguments.statuses).toEqual(['running', 'failed']);
    await page.keyboard.press('Escape');
    const chip = filterChip(page, 'Consolidation');
    await expect(chip).toContainText('Running');
    await expect(chip).toContainText('Failed');
    await expect(listRows(page)).toHaveCount(24);
    await expect(page.locator('.hm-spaces-loaded')).toHaveText('24 of 24 loaded');
    await expect(page.locator('.hm-spaces-title')).toContainText('120');
    // No count read: every space_list call is a page of the list.
    expect(lists().filter(call => call.arguments.limit === 1)).toEqual([]);
    await removeFilter(page, 'Consolidation');
    await addFilter(page, 'Consolidation', ['Failed']);
    await expect.poll(() => lists().at(-1).arguments.statuses).toEqual(['failed']);
    await expect(listRows(page)).toHaveCount(12);
    // Combined with search: nothing matches, the empty state names the filters.
    await page.locator('#spacesSearch').fill('space-002');
    await expect(page.locator('#spacesTableWrap')).toContainText('No spaces match your search');
    await expect(page.locator('#spacesTableWrap')).toContainText('clear the filters');
    await removeFilter(page, 'Consolidation');
    await expect.poll(() => lists().at(-1).arguments.statuses).toEqual([]);
    await expect(listRows(page)).toHaveCount(1);
    await expect(filterChip(page, 'Consolidation')).toHaveCount(0);
    expect(state.unexpected).toEqual([]);
    expect(state.errors).toEqual([]);
});

test('1449: an expired status snapshot restarts the list', async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    let expireNext = false;
    await routePortal(page, { spaces: STATUSED, lanes: idleLanes(STATUSED) });
    await page.route('**/api/tool', async route => {
        const req = route.request().postDataJSON();
        if (req.tool !== 'space_list') return route.fallback();
        if (expireNext && req.arguments.cursor) {
            expireNext = false;
            return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ status: 'error', code: 'cursor_invalid', message: 'The cursor is invalid or no longer applies' }) });
        }
        return route.fallback();
    });
    await page.goto(`${PORTAL_ORIGIN}/#/spaces`);
    await expect(listRows(page)).toHaveCount(50);
    await addFilter(page, 'Consolidation', ['No recent history']);
    await expect(listRows(page)).toHaveCount(50);
    expireNext = true;
    await toBottom(page);
    await expect(page.locator('#spacesQueueWarnings')).toContainText('Counts and statuses are kept for 60 s');
    await expect(listRows(page)).toHaveCount(50);
    await expect(listRows(page).first().locator('.hm-spaces-name')).toHaveText('space-003');
});

test('1429: Display keeps the chosen columns per browser and ignores unusable storage', async ({ page, context }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    await serveMany(page);
    await page.evaluate(() => localStorage.setItem('hivemind.portal.spaces.columns',
        JSON.stringify(['description', 'createdBy', 'notes', 'files', 'long', 'consolidation', 'last'])));
    await page.reload();
    await expect(listRows(page)).toHaveCount(50);
    const heads = () => page.locator('#spacesPage thead th').allTextContents();
    expect(await heads()).not.toContain('Created');
    expect(await heads()).toContain('Memory Vault');
    await page.locator('#spacesDisplayBtn').click();
    await expect(page.getByRole('checkbox', { name: 'Space', exact: true })).toBeDisabled();
    await page.getByRole('checkbox', { name: 'Description', exact: true }).click();
    await page.getByRole('checkbox', { name: 'Memory Vault', exact: true }).click();
    await page.getByRole('checkbox', { name: 'Created', exact: true }).click();
    await page.keyboard.press('Escape');
    await expect.poll(heads).toContain('Created');
    expect(await heads()).not.toContain('Description');
    expect(JSON.parse(await page.evaluate(() => localStorage.getItem('hivemind.portal.spaces.columns.v2')))).not.toContain('description');
    await page.reload();
    await expect(listRows(page)).toHaveCount(50);
    expect(await heads()).not.toContain('Memory Vault');
    expect(await heads()).toContain('Created');
    expect(await heads()).not.toContain('Description');
    // Unknown keys or a throwing storage fall back to the default columns.
    await page.evaluate(() => localStorage.setItem('hivemind.portal.spaces.columns.v2', JSON.stringify(['owner', 'bogus'])));
    await page.reload();
    // #2810: a saved 'owner' key is dropped, and 'bogus' alone still falls back.
    await expect(page.locator('#spacesPage thead th:not([data-row-select])')).toHaveText(['Space', 'Description', 'Created by', 'Short-term memory', 'Mid-term memory', 'Memory Vault', 'Documents', 'Consolidation', 'Last consolidated', 'Action']);
    const broken = await context.newPage();
    await broken.setViewportSize({ width: 1440, height: 900 });
    await broken.addInitScript(() => { Storage.prototype.getItem = () => { throw new Error('blocked'); }; Storage.prototype.setItem = () => { throw new Error('blocked'); }; });
    await serveMany(broken);
    await expect(broken.locator('#spacesPage thead th:not([data-row-select])')).toHaveText(['Space', 'Description', 'Created by', 'Short-term memory', 'Mid-term memory', 'Memory Vault', 'Documents', 'Consolidation', 'Last consolidated', 'Action']);
    await broken.locator('#spacesDisplayBtn').click();
    await expect(broken.getByRole('checkbox', { name: 'Owner', exact: true })).toHaveCount(0);
    await broken.getByRole('checkbox', { name: 'Description', exact: true }).click();
    await expect(broken.locator('#spacesPage thead th').filter({ hasText: /^Description$/ })).toHaveCount(0);
});

test('1429: read-only sessions have no Action column; writers reach it by keyboard', async ({ page, context }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    await serveMany(page, { permissions: ['read'] });
    await expect(page.locator('#spacesPage thead th').filter({ hasText: 'Action' })).toHaveCount(0);
    await expect(page.locator('[data-action="spaces-start-consolidation"], [data-action="spaces-open-create"]')).toHaveCount(0);
    await expect(page.locator('#spacesPage').getByRole('checkbox')).toHaveCount(0); // #1446: no selection either
    await expect(listRows(page).first().locator('[data-spaces-activity]')).toHaveJSProperty('tagName', 'SPAN');
    await expect(listRows(page).first().locator('[data-spaces-activity]')).not.toHaveAttribute('title', /server memory/);
    const writer = await context.newPage();
    await writer.setViewportSize({ width: 1440, height: 900 });
    await serveMany(writer);
    const action = listRows(writer).first().locator('[data-action="spaces-start-consolidation"]');
    await expect(action).toHaveAccessibleName('Consolidate space-000');
    await action.focus();
    await writer.keyboard.press('Enter');
    await expect(writer.getByRole('dialog', { name: 'Start a consolidation' })).toBeVisible();
});

test('1429: the 60 s refresh of active jobs keeps the reading position', async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.clock.install();
    const lanes = idleLanes(MANY);
    lanes[60] = { ...lanes[60], lane_state: 'running', running_job: { job_id: 'run-60', space_id: MANY[60].space_id, status: 'running', progress: { notes_done: 3, notes_total: 4 } } };
    const state = await serveMany(page, { lanes });
    await toBottom(page);
    await expect(listRows(page)).toHaveCount(100);
    await scroller(page).evaluate(el => { el.scrollTop = 1500; });
    const before = await scroller(page).evaluate(el => el.scrollTop);
    const reads = state.reads('space_list').length;
    await page.clock.fastForward(61_000);
    await expect.poll(() => state.reads('space_list').length).toBe(reads + 1);
    expect(state.reads('space_list').at(-1).arguments).toEqual({ include_counts: false });
    expect(state.reads('bank_consolidation_queues')).toEqual([]);
    expect(await scroller(page).evaluate(el => el.scrollTop)).toBe(before);
    await expect(page.locator('#spacesPage [role="progressbar"]')).toHaveAttribute('aria-valuenow', '75');
});

test('1429: a refresh drops the page read still in flight', async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    await routePortal(page, { spaces: MANY, lanes: idleLanes(MANY) });
    let release, entered, holdNextPage = true;
    const held = new Promise(resolve => { release = resolve; });
    const pageEntered = new Promise(resolve => { entered = resolve; });
    await page.route('**/api/tool', async route => {
        const req = route.request().postDataJSON();
        if (req.tool !== 'space_list' || !req.arguments.cursor || !holdNextPage) return route.fallback();
        holdNextPage = false;
        entered();
        await held;
        return route.fallback();
    });
    await page.goto(`${PORTAL_ORIGIN}/#/spaces`);
    await expect(listRows(page)).toHaveCount(50);
    await toBottom(page);
    await expect(page.locator('[data-spaces-end]')).toContainText('Loading more spaces');
    await pageEntered;
    const resume = release;
    await page.locator('#spacesRefreshBtn').click();
    await expect(page.locator('#spacesRefreshBtn')).toBeEnabled();
    resume();
    await expect(page.locator('.hm-spaces-loaded')).toHaveText(/^(50|100) of 120 loaded$/);
    // Whatever the timing, the stale page never lands twice beside the new list.
    await expect.poll(async () => new Set(await page.locator('#spacesPage .hm-spaces-name').allTextContents()).size)
        .toBe(await listRows(page).count());
    await expect(listRows(page).first().locator('.hm-spaces-name')).toHaveText('space-000');
});

// R1-1 (PR #1451 round 1): a live queue read still in flight when the list
// restarts must not overwrite the new list's queues or stop its refresh.
test('1429: a live queue answer from before a restart neither hides activity nor stops polling', async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.clock.install();
    const lanes = idleLanes(MANY);
    // #2810: space-001 is loaded both by name and by last consolidation (the restart sort).
    lanes[1] = { ...lanes[1], lane_state: 'running', running_job: { job_id: 'run-1', space_id: MANY[1].space_id, status: 'running', progress: { notes_done: 1, notes_total: 2 } } };
    const state = await routePortal(page, { spaces: MANY, lanes });
    let queueReads = 0, release, held = null;
    await page.route('**/api/tool', async route => {
        const req = route.request().postDataJSON();
        if (req.tool !== 'space_list' || ++queueReads !== 2) return route.fallback();
        held = new Promise(resolve => { release = resolve; });
        await held;
        // The stale answer says every requested space is idle.
        return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ status: 'ok', spaces: MANY.map(space => ({ ...space, consolidation: idleLanes([space])[0] })) }) });
    });
    await page.goto(`${PORTAL_ORIGIN}/#/spaces`);
    await expect(listRows(page)).toHaveCount(50);
    const running = page.locator('#spacesPage [data-spaces-activity]').filter({ hasText: 'Running' });
    await expect(running).toHaveCount(1);
    await page.clock.fastForward(61_000);
    await expect.poll(() => queueReads).toBe(2);
    // Restart the list (sort) while the live read is held.
    await page.locator('#spacesPage [data-sort="last_consolidation"]').click();
    await expect.poll(() => state.reads('space_list').at(-1).arguments.sort).toBe('last_consolidation');
    await expect(page.locator('#spacesRefreshBtn')).toBeEnabled();
    await expect(running).toHaveCount(1);
    release();
    await expect.poll(() => state.reads('space_list').length).toBeGreaterThanOrEqual(2);
    await expect(running).toHaveCount(1);
    await expect(page.locator('#spacesRefreshBtn')).toBeEnabled();
    // Polling continues for the new list.
    const before = queueReads;
    await page.clock.fastForward(61_000);
    await expect.poll(() => queueReads).toBeGreaterThan(before);
});

// R1-2 (PR #1451 round 1): a maximum-length name keeps the frozen Space
// column narrow enough on a phone to reach the other columns.
test('1429: a 64-character space name does not cover the table on a phone', async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    const longId = 'a' + 'x'.repeat(63);
    const spaces = [{ ...MANY[1], space_id: longId }, ...MANY.slice(2, 30)];
    await routePortal(page, { spaces, lanes: idleLanes(spaces) });
    await page.goto(`${PORTAL_ORIGIN}/#/spaces`);
    const first = listRows(page).first();
    await expect(first.locator('.hm-spaces-name')).toHaveText(longId);
    await expect(first).toHaveAccessibleName(`Open ${longId}`);
    const box = await scroller(page).boundingBox();
    // #1446: the frozen region is the selection column plus the Space column.
    const nameCell = await first.locator('.hm-spaces-name').locator('xpath=ancestor::td[1]').boundingBox();
    expect(nameCell.x + nameCell.width - box.x, 'the frozen columns leave most of the table visible').toBeLessThanOrEqual(box.width * 0.5);
    // Every other column, the Action button included, can be scrolled into an unobstructed view.
    for (const target of [first.locator('td').nth(3), first.locator('[data-action="spaces-start-consolidation"]')]) {
        await target.scrollIntoViewIfNeeded();
        expect(await target.evaluate(el => {
            const r = el.getBoundingClientRect();
            return el.closest('td').contains(document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2));
        }), 'not covered by the frozen column').toBe(true);
    }
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
});

// R1-1 round 2 (PR #1451): the two orderings that outlived the first fix.
// (a) the 60 s tick fires while a restart is loading; (b) a live read from the
// previous list outlasts the new list's next tick. Neither may hide activity
// or stop the live refresh.
for (const ordering of ['tick during restart', 'old read outlasts next tick']) {
    test(`1429: live refresh survives a restart (${ordering})`, async ({ page }) => {
        await page.setViewportSize({ width: 1440, height: 900 });
        await page.clock.install();
        const lanes = idleLanes(MANY);
        // #2810: space-001 is loaded both by name and by last consolidation (the restart sort).
        lanes[1] = { ...lanes[1], lane_state: 'running', running_job: { job_id: 'run-1', space_id: MANY[1].space_id, status: 'running', progress: { notes_done: 1, notes_total: 2 } } };
        const state = await routePortal(page, { spaces: MANY, lanes });
        // Gates: hold the restart's page read, and/or the next live queue read,
        // which then answers that every space is idle (a stale picture).
        const gates = { list: null, live: null };
        const gate = name => { let open; const promise = new Promise(resolve => { open = resolve; }); gates[name] = { promise, open, armed: true }; };
        let queueReads = 0;
        await page.route('**/api/tool', async route => {
            const req = route.request().postDataJSON();
            if (req.tool === 'space_list' && req.arguments.sort === 'last_consolidation' && gates.list?.armed) {
                gates.list.armed = false;
                gates.list.held = true;
                await gates.list.promise;
                return route.fallback();
            }
            if (req.tool !== 'space_list') return route.fallback();
            queueReads += 1;
            if (!gates.live?.armed) return route.fallback();
            gates.live.armed = false;
            await gates.live.promise;
            return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ status: 'ok', spaces: MANY.map(space => ({ ...space, consolidation: idleLanes([space])[0] })) }) });
        });
        await page.goto(`${PORTAL_ORIGIN}/#/spaces`);
        await expect(listRows(page)).toHaveCount(50);
        const running = page.locator('#spacesPage [data-spaces-activity]').filter({ hasText: 'Running' });
        await expect(running).toHaveCount(1);
        const lastSort = page.locator('#spacesPage [data-sort="last_consolidation"]');
        // The list sorted by last consolidation is shown (its queues applied) once
        // space-025, the second space consolidated at 01:00, comes second.
        const restarted = () => expect(listRows(page).nth(1).locator('.hm-spaces-name')).toHaveText('space-025');
        if (ordering === 'tick during restart') {
            gate('list');
            gate('live');
            await lastSort.click();
            await expect.poll(() => gates.list.held).toBe(true);
            const before = queueReads;
            await page.clock.fastForward(61_000); // the tick lands while the restart is loading
            await page.waitForTimeout(300);
            // Only a live read started during the restart may take the stale answer.
            if (gates.live.armed) gates.live.armed = false;
            gates.list.open();
            await restarted(); // the restarted page itself now carries its lanes
            await restarted();
            gates.live.open();
        } else {
            gate('live');
            await page.clock.fastForward(61_000); // live read of the first list, held
            await expect.poll(() => queueReads).toBe(2);
            await lastSort.click();
            await expect.poll(() => queueReads).toBe(3); // the new page's queue read
            await restarted();
            await page.clock.fastForward(61_000); // the new list's tick is not blocked by the held read
            await expect.poll(() => queueReads).toBe(4);
            gates.live.open();
        }
        await expect(running).toHaveCount(1);
        await page.clock.fastForward(1_000);
        await expect(running).toHaveCount(1);
        // The live refresh keeps going for the new list.
        const settled = queueReads;
        await page.clock.fastForward(61_000);
        await expect.poll(() => queueReads).toBeGreaterThan(settled);
        await expect(running).toHaveCount(1);
        await expect(page.locator('#spacesRefreshBtn')).toBeEnabled();
    });
}

// #1446: bulk consolidation from the list. The arbitrated contract: the
// selection is cleared when the list reloads (search, filter, sort, Refresh)
// and kept by paging; at most 50 per batch; one existing bank_consolidate per
// space, one at a time in display order, after a fresh queue read that skips
// spaces already running or queued.
const pick = (page, id) => page.getByRole('checkbox', { name: `Select ${id}`, exact: true });
const selectAll = page => page.getByRole('checkbox', { name: 'Select all loaded spaces' });
const bar = page => page.getByRole('region', { name: 'Selected spaces' });
// The bar slides open and pushes the rows down; pointer geometry is read once it has settled.
const barSettled = page => expect.poll(() => page.evaluate(() => document.getAnimations()
    .filter(animation => animation.effect?.target?.closest?.('[data-slot="selection-bar"]')).length)).toBe(0);

// Scripted bank_consolidate answers; records order and concurrency.
async function serveConsolidate(page, answers = {}) {
    const sent = { calls: [], inflight: 0, most: 0 };
    await page.route(`${PORTAL_ORIGIN}/api/tool`, async route => {
        const req = route.request().postDataJSON();
        if (req.tool !== 'bank_consolidate') return route.fallback();
        sent.calls.push(req.arguments);
        sent.most = Math.max(sent.most, ++sent.inflight);
        await new Promise(resolve => setTimeout(resolve, 30));
        sent.inflight -= 1;
        const body = answers[req.arguments.space_id] || { status: 'queued', job_id: `job-${req.arguments.space_id}`, space_id: req.arguments.space_id };
        if (body === 'abort') return route.abort();
        if (body === 'empty') return route.fulfill({ status: 200, contentType: 'application/json', body: '' });
        return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
    });
    return sent;
}

test('1446: selected spaces consolidate one at a time; running ones are skipped and every outcome is reported', async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    const lanes = idleLanes(MANY);
    lanes[1] = { ...lanes[1], lane_state: 'running', running_job: { job_id: 'run-1', space_id: MANY[1].space_id, status: 'running', progress: {} } };
    const state = await serveMany(page, { lanes });
    const sent = await serveConsolidate(page, {
        'space-000': { status: 'running', job_id: 'job-0', space_id: 'space-000' },
        'space-002': { status: 'error', message: 'Synthetic refusal for space-002' },
        'space-004': 'abort',
        'space-005': 'empty', // unconfirmed: the job may have been accepted
    });
    for (const id of ['space-000', 'space-001', 'space-002', 'space-003', 'space-004', 'space-005']) await pick(page, id).click();
    await expect(bar(page)).toContainText('6 selected');
    await expect(listRows(page).nth(0)).toHaveAttribute('data-selected', '');
    await expect(listRows(page).nth(6)).not.toHaveAttribute('data-selected', '');
    await expect(selectAll(page)).toHaveAttribute('aria-checked', 'mixed');
    await bar(page).getByRole('button', { name: 'Consolidate' }).click();
    const dialog = page.getByRole('dialog', { name: 'Consolidate 6 spaces' });
    await expect(dialog.locator('[data-batch-space]')).toHaveText(['space-000', 'space-001', 'space-002', 'space-003', 'space-004', 'space-005']);
    await dialog.getByRole('combobox', { name: 'Notes to consolidate' }).click();
    await page.getByRole('option', { name: 'All agents' }).click();
    const queueReads = state.calls.filter(call => call.tool === 'bank_consolidation_queues').length;
    await dialog.getByRole('button', { name: 'Consolidate 6 spaces' }).click();
    const report = page.getByRole('dialog', { name: 'Consolidation results' });
    await expect(report).toBeVisible();
    expect(await report.locator('[data-batch-space]').evaluateAll(items => items.map(item => [item.dataset.batchSpace, item.dataset.outcome])))
        .toEqual([['space-000', 'running'], ['space-001', 'already'], ['space-002', 'refused'], ['space-003', 'queued'], ['space-004', 'unknown'], ['space-005', 'unknown']]);
    await expect(report.locator('[data-batch-space="space-002"]')).toContainText('Synthetic refusal for space-002');
    for (const id of ['space-004', 'space-005']) await expect(report.locator(`[data-batch-space="${id}"]`).getByRole('link', { name: 'View jobs' })).toBeVisible();
    await expect(report).toContainText('2 accepted · 1 already active · 1 not started · 2 unknown');
    // Fresh queue read of exactly the batch before the first request, then one request at a time.
    const batchRead = state.calls.filter(call => call.tool === 'bank_consolidation_queues')[queueReads];
    expect(batchRead.arguments.space_ids).toBe('space-000,space-001,space-002,space-003,space-004,space-005');
    expect(sent.calls).toEqual(['space-000', 'space-002', 'space-003', 'space-004', 'space-005'].map(space_id => ({ space_id, agent: '' })));
    expect(sent.most).toBe(1);
    // Then the loaded rows' queues are read again, so the new jobs show.
    await expect.poll(() => state.reads('space_list').at(-1).arguments).toEqual({ include_counts: false });
    await report.getByText('Close', { exact: true }).click();
    await expect(report).toBeHidden();
    await expect(bar(page)).toHaveCount(0);
    expect(state.unexpected).toEqual([]);
});

test('1446: nothing is sent when the running jobs cannot be checked; writers consolidate their own notes', async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    const state = await serveMany(page, { permissions: ['read', 'write'] });
    const sent = await serveConsolidate(page);
    let failNext = true;
    await page.route(`${PORTAL_ORIGIN}/api/tool`, route => {
        const req = route.request().postDataJSON();
        if (req.tool !== 'bank_consolidation_queues' || req.arguments.space_ids !== 'space-003,space-007' || !failNext) return route.fallback();
        failNext = false;
        return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ status: 'error', message: 'Synthetic queue outage' }) });
    });
    await pick(page, 'space-007').click();
    await pick(page, 'space-003').click();
    await bar(page).getByRole('button', { name: 'Consolidate' }).click();
    const dialog = page.getByRole('dialog', { name: 'Consolidate 2 spaces' });
    await expect(dialog).toContainText('All agents requires manage or admin permission.');
    await dialog.getByRole('combobox', { name: 'Notes to consolidate' }).click();
    await expect(page.getByRole('option', { name: 'All agents' })).toHaveAttribute('aria-disabled', 'true');
    await page.keyboard.press('Escape');
    await dialog.getByRole('button', { name: 'Consolidate 2 spaces' }).click();
    await expect(dialog.getByRole('alert')).toContainText("Couldn't check the running jobs, so nothing was started.");
    expect(sent.calls).toEqual([]);
    await expect(dialog.locator('[data-batch-space]')).not.toContainText(['Nothing was submitted', 'Nothing was submitted']);
    await dialog.getByRole('button', { name: 'Consolidate 2 spaces' }).click();
    await expect(page.getByRole('dialog', { name: 'Consolidation results' })).toBeVisible();
    expect(sent.calls).toEqual([{ space_id: 'space-003', agent: 'qa-agent' }, { space_id: 'space-007', agent: 'qa-agent' }]);
    expect(state.unexpected).toEqual([]);
});

test('1446: the selection follows the list and a batch holds at most 50 spaces', async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    await serveMany(page);
    // Keyboard and the 44px pointer region.
    await pick(page, 'space-000').focus();
    await page.keyboard.press('Space');
    await expect(bar(page)).toContainText('1 selected');
    await barSettled(page);
    const region = await pick(page, 'space-001').locator('xpath=ancestor::*[@data-hit-region][1]').boundingBox();
    expect(region.width).toBeGreaterThanOrEqual(44);
    expect(region.height).toBeGreaterThanOrEqual(44);
    await page.mouse.click(region.x + 2, region.y + 2);
    await expect(pick(page, 'space-001')).toBeChecked();
    // Loading more keeps it; selecting every loaded row passes the batch limit.
    await toBottom(page);
    await expect(listRows(page)).toHaveCount(100);
    await expect(bar(page)).toContainText('2 selected');
    await selectAll(page).click();
    await expect(bar(page)).toContainText('100 selected');
    await expect(bar(page)).toContainText('50 max per batch');
    await expect(bar(page).getByRole('button', { name: 'Consolidate' })).toBeDisabled();
    await bar(page).getByRole('button', { name: 'Clear' }).click();
    await expect(bar(page)).toHaveCount(0);
    // Sort, search, Consolidation filter and Refresh each start a new list and clear it.
    const restarts = [
        () => page.locator('[data-sort="last_consolidation"]').click(),
        () => page.locator('#spacesSearch').fill('space-00'),
        () => addFilter(page, 'Consolidation', ['No recent history']),
        () => page.locator('#spacesRefreshBtn').click(),
    ];
    for (const restart of restarts) {
        const first = await listRows(page).first().locator('.hm-spaces-name').textContent();
        await pick(page, first).click();
        await expect(bar(page)).toContainText('1 selected');
        await restart();
        await expect(bar(page)).toHaveCount(0);
        await expect(page.locator('#spacesPage tbody').getByRole('checkbox', { checked: true })).toHaveCount(0);
    }
});

// PR #1463 R1-2: a live queue read still in flight when a batch ends predates
// its jobs; its answer is dropped and the queues are read again, so the new
// job shows and the 60 s refresh keeps running. The read stays owed when the
// tab is hidden as the old answer arrives, and runs when the tab is shown; if
// that read fails, the next 60 s tick retries it (R3).
const setHidden = (page, hidden) => page.evaluate(value => {
    Object.defineProperty(document, 'hidden', { configurable: true, get: () => value });
    document.dispatchEvent(new Event('visibilitychange'));
}, hidden);
for (const mode of ['visible', 'hidden', 'failed read']) test(`1446: a live read from before the batch cannot hide the jobs it started (${mode})`, async ({ page }) => {
    const hide = mode !== 'visible';
    let failNext = mode === 'failed read';
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.clock.install();
    const lanes = idleLanes(MANY);
    const running = id => ({ space_id: id, lane_state: 'running', queued_count: 0, queued_jobs: [], latest_jobs: [],
        running_job: { job_id: `run-${id}`, space_id: id, status: 'running', progress: {} } });
    lanes[1] = running('space-001');
    const state = await serveMany(page, { lanes });
    const loaded = MANY.slice(0, 50).map(space => space.space_id).join(',');
    let release, held = false, answered = false;
    const stale = new Promise(resolve => { release = resolve; });
    await page.route(`${PORTAL_ORIGIN}/api/tool`, async route => {
        const req = route.request().postDataJSON();
        if (req.tool === 'bank_consolidate') {
            const id = req.arguments.space_id;
            state.lanes[state.lanes.findIndex(lane => lane.space_id === id)] = running(id);
            return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ status: 'running', job_id: `job-${id}`, space_id: id }) });
        }
        if (req.tool === 'space_list' && req.arguments.limit === undefined && held && answered && failNext) {
            failNext = false; // the owed read on return fails once
            state.calls.push(req);
            return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ status: 'error', message: 'Synthetic queue outage' }) });
        }
        if (req.tool !== 'space_list' || req.arguments.limit !== undefined || held) return route.fallback();
        held = true; // the first live tick: answer later with the pre-batch, all-idle state
        state.lanes[1] = idleLanes([MANY[1]])[0]; // meanwhile space-001's job ends: no other job stays active
        state.calls.push(req);
        await stale;
        await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ status: 'ok', spaces: MANY.map(space => ({ ...space, consolidation: idleLanes([space])[0] })) }) });
        answered = true;
    });
    await pick(page, 'space-000').click();
    await pick(page, 'space-001').click();
    await bar(page).getByRole('button', { name: 'Consolidate' }).click();
    await page.clock.fastForward(61_000);
    await expect.poll(() => held).toBe(true);
    await page.getByRole('dialog', { name: 'Consolidate 2 spaces' }).getByRole('button', { name: 'Consolidate 2 spaces' }).click();
    const report = page.getByRole('dialog', { name: 'Consolidation results' });
    for (const id of ['space-000', 'space-001']) await expect(report.locator(`[data-batch-space="${id}"]`)).toHaveAttribute('data-outcome', 'running');
    const reads = state.reads('space_list').length;
    if (hide) await setHidden(page, true);
    release();
    if (hide) {
        // Hidden: nothing is read, the owed read waits for the tab.
        await expect.poll(() => answered).toBe(true);
        await page.clock.runFor(1_000);
        await page.clock.fastForward(61_000);
        expect(state.reads('space_list').length).toBe(reads);
        await setHidden(page, false);
    }
    if (mode === 'failed read') {
        // The read on return fails; the tab stays shown and the next tick retries.
        await expect.poll(() => failNext).toBe(false);
        await expect(page.locator('#spacesFreshness')).toHaveAttribute('data-stale', 'true');
        await page.clock.fastForward(61_000);
        await expect.poll(() => state.reads('space_list').length).toBe(reads + 2);
    }
    else await expect.poll(() => state.reads('space_list').length).toBe(reads + 1);
    expect(state.reads('space_list').at(-1).arguments).toEqual({ include_counts: false });
    const fresh = state.reads('space_list').length;
    await report.getByText('Close', { exact: true }).click();
    await expect(listRows(page).nth(0).locator('[data-spaces-activity]')).toContainText('Running');
    // Still live: the next tick reads again.
    await page.clock.fastForward(61_000);
    await expect.poll(() => state.reads('space_list').length).toBe(fresh + 1);
    expect(state.unexpected).toEqual([]);
});

// OP6 closes the 36/300-space integration gap: real compiled DS/controller,
// synthetic authorized catalog responses. Timings include the search debounce.
for (const count of [36, 300]) test(`1492: ${count} spaces, catalog paging and whole interaction timing`, async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    const spaces = Array.from({ length: count }, (_, i) => ({ ...MANY[i % MANY.length], space_id: `space-${String(i).padStart(3, '0')}`, consolidation_status: STATUS_OF(i) }));
    const state = await routePortal(page, { spaces, lanes: idleLanes(spaces) });
    const timings = {};
    let start = performance.now();
    await page.goto(`${PORTAL_ORIGIN}/#/spaces`);
    await expect(listRows(page)).toHaveCount(Math.min(count, 50));
    timings.first_ms = performance.now() - start;
    await page.locator('#spacesDisplayBtn').click();
    await page.getByRole('checkbox', { name: 'Created', exact: true }).click();
    await page.keyboard.press('Escape');
    for (const [label, sort] of [['Short-term memory', 'short'], ['Mid-term memory', 'mid'], ['Documents', 'long'], ['Created', 'created_at'], ['Last consolidated', 'last_consolidation'], ['Space', 'name']]) {
        start = performance.now();
        await page.locator('#spacesPage thead th').filter({ hasText: new RegExp(`^${label}$`) }).getByRole('button').click();
        await expect.poll(() => state.reads('space_list').at(-1).arguments.sort).toBe(sort);
        await expect(page.locator('#spacesRefreshBtn')).toBeEnabled();
        await expect(listRows(page)).toHaveCount(Math.min(count, 50));
        timings[`${sort}_ms`] = performance.now() - start;
    }
    if (count === 300) {
        for (const loaded of [100, 150, 200, 250, 300]) {
            await toBottom(page);
            await expect(listRows(page)).toHaveCount(loaded);
        }
        await expect(page.locator('[data-spaces-end]')).toHaveText('All 300 spaces loaded');
    }
    start = performance.now();
    await page.locator('#spacesSearch').fill('space-00');
    await expect(listRows(page)).toHaveCount(10);
    timings.search_with_debounce_ms = performance.now() - start;
    start = performance.now();
    // #2810: the Consolidation filter replaces the removed Owner filter (space-000 running, space-001 failed).
    await addFilter(page, 'Consolidation', ['Running', 'Failed']);
    await expect(listRows(page)).toHaveCount(2);
    timings.filter_ms = performance.now() - start;
    expect(state.reads('bank_consolidation_queues')).toEqual([]);
    expect(state.calls.some(call => ['graph_status', 'space_info'].includes(call.tool))).toBe(false);
    expect(state.errors).toEqual([]);
    console.log(`OP6_DS n=${count} synthetic_catalog=true ${JSON.stringify(timings)}`);
    if (OUT) fs.writeFileSync(path.join(OUT, `timing-${count}.json`), JSON.stringify(timings, null, 2));
});

test('1492: restricted scope, failed refresh, revocation and logout discard stale client data', async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    const state = await routePortal(page, { spaces: MANY.slice(0, 60), lanes: idleLanes(MANY), permissions: ['read'] });
    await page.goto(`${PORTAL_ORIGIN}/#/spaces`);
    await expect(listRows(page)).toHaveCount(50);
    await expect(page.getByRole('checkbox', { name: 'Select all loaded spaces' })).toHaveCount(0);
    state.fail = { tool: 'space_list', message: 'Catalog is rebuilding' };
    await page.locator('#spacesRefreshBtn').click();
    await expect(page.locator('#spacesPage')).toContainText('Catalog is rebuilding');
    await expect(listRows(page)).toHaveCount(50);
    state.fail = null;
    state.spaces = MANY.slice(0, 3);
    await page.locator('#spacesRefreshBtn').click();
    await expect(listRows(page)).toHaveCount(3);
    let release;
    const held = new Promise(resolve => { release = resolve; });
    state.defer = { tool: 'space_list', promise: held, body: { status: 'ok', spaces: MANY, total: MANY.length } };
    await page.locator('#spacesSearch').fill('pending');
    await expect.poll(() => state.reads('space_list').at(-1).arguments.query).toBe('pending');
    await page.evaluate(() => doLogout());
    release();
    await expect(page.locator('#spacesPage')).toHaveCount(0);
    await expect(page.locator('#loginOverlay')).toBeVisible();
    expect(state.errors).toEqual([]);
});


// #2810 rewrote the two cases below on the Consolidation field. Superseded by
// #2810: the bounded owner_options ('Showing the first 200 owners') and the
// 256-character and literal owner values of '1492: repeated Owner
// intersections, incomplete conditions, 256-character and literal owners'.
for (const theme of ['light', 'dark']) test(`1492: repeated conditions retain every selected value (${theme})`, async ({ page }) => {
    await prepare(page, theme, VIEWPORTS[0]);
    const spaces = Array.from({ length: 300 }, (_, i) => ({ ...MANY[i % MANY.length], space_id: `space-${String(i).padStart(3, '0')}`, consolidation_status: STATUS_OF(i) }));
    const state = await serveMany(page, { spaces, lanes: idleLanes(spaces) });
    await expect(page.locator('#spacesFilters')).not.toContainText('owners');
    await page.locator('#spacesSearch').fill('space-250');
    await expect(listRows(page)).toHaveCount(1);
    await addFilter(page, 'Consolidation', ['Running']);
    await page.locator('#spacesSearch').fill('');
    await expect.poll(() => state.reads('space_list').at(-1).arguments.query).toBe('');
    await expect(page.locator('#spacesRefreshBtn')).toBeEnabled();
    const reads = state.reads('space_list').length;
    await openField(page, 'Consolidation'); // incomplete conditions do not filter
    expect(state.reads('space_list')).toHaveLength(reads);
    await page.getByRole('option', { name: 'Failed', exact: true }).click();
    await page.keyboard.press('Escape');
    await expect.poll(() => state.reads('space_list').at(-1).arguments.match_none).toBe(true);
    await expect(listRows(page)).toHaveCount(0);
    await filterChip(page, 'Consolidation').first().getByRole('button').filter({ hasText: 'Running' }).click();
    await expect(page.getByRole('option', { name: 'Running', exact: true })).toBeVisible();
    await expect(page.getByRole('option', { name: 'Running', exact: true })).toHaveAttribute('aria-selected', 'true');
    await audit(page, `repeated-condition-1440x900`);
    await page.keyboard.press('Escape');
    await filterBar(page).getByRole('button', { name: 'Remove Consolidation filter' }).last().click();
    await expect.poll(() => state.reads('space_list').at(-1).arguments).toMatchObject({ match_none: false, statuses: ['running'] });
    await expect(listRows(page)).toHaveCount(30);
    expect(state.reads('space_list').every(call => call.arguments.owners === undefined && call.arguments.sort !== 'owner')).toBe(true);
    expect(state.errors).toEqual([]);
});


test('1492: repeated Consolidation intersections and incomplete conditions', async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    const state = await serveMany(page, { spaces: STATUSED });
    const last = () => state.reads('space_list').at(-1).arguments;
    await addFilter(page, 'Consolidation', ['Running', 'Failed']);
    await expect(page.locator('.hm-spaces-loaded')).toHaveText('24 of 24 loaded');
    const before = state.reads('space_list').length;
    await openField(page, 'Consolidation');
    expect(state.reads('space_list')).toHaveLength(before);
    await page.getByRole('option', { name: 'Running', exact: true }).click();
    await expect.poll(() => last()).toMatchObject({ statuses: ['running'], match_none: false });
    await expect(listRows(page)).toHaveCount(12);
    await page.getByRole('option', { name: 'Failed', exact: true }).click();
    await expect.poll(() => last().statuses).toEqual(['running', 'failed']);
    await page.keyboard.press('Escape');
    await filterBar(page).getByRole('button', { name: 'Remove Consolidation filter' }).first().click();
    await expect.poll(() => last().statuses).toEqual(['running', 'failed']);
    await removeFilter(page, 'Consolidation');
    await expect.poll(() => last().statuses).toEqual([]);
    await addFilter(page, 'Consolidation', ['Queued']);
    await expect(listRows(page)).toHaveCount(12);
    await expect(listRows(page).first().locator('.hm-spaces-name')).toHaveText('space-002');
    await addFilter(page, 'Consolidation', ['Running']);
    await expect.poll(() => last().match_none).toBe(true);
    await expect(listRows(page)).toHaveCount(0);
    await expect(page.locator('#spacesPage')).toContainText('No spaces match your search');
    await audit(page, 'match-none-1440x900');
    await filterBar(page).getByRole('button', { name: 'Remove Consolidation filter' }).last().click();
    await expect(listRows(page)).toHaveCount(12);
    await expect(listRows(page).first().locator('.hm-spaces-name')).toHaveText('space-002');
    expect(state.errors).toEqual([]);
});


// #2810: the 'status' criterion (Consolidation filter) replaces the removed Owner filter.
for (const criterion of ['status', 'sort', 'search']) test(`1492: failed ${criterion} restart cannot retain selectable rows under new criteria`, async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    const state = await serveMany(page, { spaces: STATUSED });
    await pick(page, 'space-000').click();
    await expect(bar(page)).toContainText('1 selected');
    state.fail = { tool: 'space_list', message: 'Synthetic catalog unavailable' };
    if (criterion === 'status') await addFilter(page, 'Consolidation', ['Running']);
    if (criterion === 'sort') await page.locator('#spacesPage thead th').filter({ hasText: /^Last consolidated$/ }).getByRole('button').click();
    if (criterion === 'search') await page.locator('#spacesSearch').fill('space-01');
    await expect(page.locator('#spacesPage')).toContainText('Synthetic catalog unavailable');
    await expect(listRows(page)).toHaveCount(0);
    await expect(bar(page)).toHaveCount(0);
    if (criterion === 'status') await audit(page, 'changed-criteria-error-1440x900');
    state.fail = null;
    await page.getByRole('button', { name: 'Retry', exact: true }).click();
    await expect(listRows(page)).toHaveCount(criterion === 'status' ? 12 : criterion === 'search' ? 10 : 50);
    if (criterion === 'status') await expect(filterChip(page, 'Consolidation')).toContainText('Running');
    if (criterion === 'search') await expect(page.locator('#spacesSearch')).toHaveValue('space-01');
    expect(state.errors).toEqual([]);
});

// Known IDs remain operable while the derived observation is unverified.
for (const theme of ['light', 'dark']) for (const viewport of VIEWPORTS) test(`1492: unknown catalog row remains discoverable (${theme} ${viewport.join('x')})`, async ({ page }) => {
    await prepare(page, theme, viewport);
    const spaces = [
        { ...MANY[0], space_id: 'alpha', owner: 'ana', live_notes_count: 0, consolidation_status: 'running' },
        { ...MANY[1], space_id: 'omega', owner: 'ben', live_notes_count: 2 },
        { space_id: 'delta', owner: null, description: null, created_at: null, last_consolidation: null,
            live_notes_count: null, bank_files_count: null, catalog_freshness: 'unknown',
            long: { state: 'unknown', reason: 'catalog_unverified', documents: null, freshness: 'unknown', observed_at: null } },
    ];
    const state = await serveMany(page, { spaces, lanes: idleLanes(spaces) });
    await expect(listRows(page)).toHaveCount(3);
    const unknown = page.locator('[data-space-row="delta"]');
    await expect(unknown).toContainText('Space details unavailable');
    await expect(unknown).not.toContainText('Not specified');
    await expect(unknown).not.toContainText('Never');
    await expect(unknown.locator('[data-long-state="unknown"]')).toHaveText('Unknown');
    await expect(unknown.locator('td').filter({ hasText: /^—$/ })).toHaveCount(2); // SHORT and MID (Created is hidden by default)
    await audit(page, `catalog-unknown-${viewport.join('x')}`);
    // All viewports retain the same keyboard-operable sort, including offscreen cells.
    await page.locator('#spacesPage thead th').filter({ hasText: /^Short-term memory$/ }).getByRole('button').press('Enter');
    await expect(listRows(page).last().locator('.hm-spaces-name')).toHaveText('delta');
    await page.locator('#spacesSearch').fill('delta');
    await expect(listRows(page)).toHaveCount(1);
    await expect(unknown).toContainText('Space details unavailable');
    await page.locator('#spacesSearch').fill('');
    await expect(listRows(page)).toHaveCount(3);
    await addFilter(page, 'Consolidation', ['Running']);
    await expect(listRows(page).locator('.hm-spaces-name')).toHaveText('alpha');
    await removeFilter(page, 'Consolidation');
    await expect(listRows(page)).toHaveCount(3);
    await unknown.focus();
    await expect(unknown).toBeFocused();
    expect(state.errors).toEqual([]);
});

// #2810: the empty-vs-unknown owner half (Owner 'No owner' filter, 'Not
// specified' cell) is superseded by #2810; the same oracle stays on Description.
test('1492: retained metadata remains searchable and an empty description differs from unknown', async ({ page }) => {
    const long = { state: 'unknown', documents: null, freshness: 'unknown', reason: 'catalog_unverified' };
    const spaces = [
        { ...MANY[0], space_id: 'alpha', description: 'Previously observed description', owner: '', last_consolidation: null,
            catalog_freshness: 'unknown', observed_at: '2026-10-29T12:00:00Z', live_notes_count: null, bank_files_count: null, long },
        { space_id: 'beta', owner: null, description: null, catalog_freshness: 'unknown', observed_at: null,
            live_notes_count: null, bank_files_count: null, long },
        { ...MANY[1], space_id: 'gamma', description: '' },
    ];
    const state = await serveMany(page, { spaces, lanes: idleLanes(spaces) });
    const retained = page.locator('[data-space-row="alpha"]');
    await expect(retained).toContainText('Previously observed description');
    await expect(retained).toContainText('Never');
    await expect(page.locator('[data-space-row="beta"]')).toContainText('Space details unavailable');
    await expect(page.locator('[data-space-row="beta"]')).not.toContainText('No description');
    await expect(page.locator('[data-space-row="gamma"]')).toContainText('No description');
    await expect(page.locator('[data-space-row="gamma"]')).not.toContainText('Space details unavailable');
    await page.locator('#spacesSearch').fill('Previously observed');
    await expect(listRows(page)).toHaveCount(1);
    await expect(listRows(page).locator('.hm-spaces-name')).toHaveText('alpha');
    await page.locator('#spacesSearch').fill('');
    await expect(listRows(page)).toHaveCount(3);
    await expect(retained).toContainText('Previously observed description');
    expect(state.errors).toEqual([]);
});
