// #1515 SV-SHORT: the production Memory composition (SHORT table, filters,
// reader, guarded consolidation, Short / Mid / Long switch) mounted through the
// existing non-public host port. Synthetic data only; every /api/tool request
// is recorded. Reuses the #781 SHORT oracles (facets, refresh, read-only,
// hostile data) for the new component, and extends the #1510 fixture.
import { playwrightTimeout } from './timeout-budget.mjs';
import { test, expect } from '@playwright/test';
import fs from 'node:fs';
import path from 'node:path';
import { serveSpace, mountSpaceMemory, notes, ORIGIN, RENDERINGS, spaceContrast, HOSTILE } from './fixtures/space-frame-781.mjs';
import { REACT_ENTRY, smallTouchTargets } from './fixtures/portal-entry.mjs';
import { compareDashboardDesignSystem } from './fixtures/dashboard-design-system.mjs';

test.skip(!REACT_ENTRY, 'The Memory composition belongs to the existing React bootstrap');
const memory = page => page.locator('[data-space-base] .hm-space-short');
async function open(page, options = {}, mount = {}) {
    const state = await serveSpace(page, { realLimits: true, hasMore: false, ...options });
    await page.goto(`${ORIGIN}/#/dashboard`);
    await expect(page.locator('#loginOverlay')).toHaveCSS('opacity', '0');
    await expect(page.locator('html')).toHaveAttribute('data-hm-bootstrap', 'react-shell');
    expect(await mountSpaceMemory(page, mount)).toBe(true);
    await expect(page.locator('[data-space-base]')).toHaveAttribute('data-read-status', 'ready');
    return state;
}
async function capture(page, info, name, { fullPage = true } = {}) {
    await page.evaluate(() => document.fonts.ready);
    const file = info.outputPath(`${name}.png`);
    await page.screenshot({ path: file, fullPage });
    if (process.env.HIVEMIND_QA1515_DIR) {
        fs.mkdirSync(process.env.HIVEMIND_QA1515_DIR, { recursive: true });
        fs.copyFileSync(file, path.join(process.env.HIVEMIND_QA1515_DIR, `${name}.png`));
    }
    await info.attach(name, { path: file, contentType: 'image/png' });
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
}
const many = count => Array.from({ length: count }, (_, index) => ({
    filename: `bulk-${String(index).padStart(4, '0')}.md`, timestamp: new Date(Date.parse('2026-10-11T12:00:00Z') - index * 60000).toISOString(),
    agent: index % 2 ? 'claude-review' : 'codex-billing', category: index % 3 ? 'progress' : 'decision', tags: [], content: `Bulk note ${index}`,
}));
const liveReads = state => state.calls.filter(call => call.tool === 'live_read').map(call => call.arguments);
// #2156: Short, Mid and Long are Space tabs; the Memory layer switch no longer exists.
const spaceTabs = page => page.getByRole('tablist', { name: 'Space sections', exact: true });
const tierSwitch = page => spaceTabs(page).getByRole('tab').filter({ hasText: /^(Short|Mid|Long)$/ });

for (const rendering of RENDERINGS.slice(0, 3)) for (const theme of ['light', 'dark']) {
    test(`SHORT table ${rendering.name} ${theme}`, async ({ page }, info) => {
        await page.setViewportSize(rendering);
        await page.addInitScript(theme => localStorage.setItem('hivemind.portal.theme', theme), theme);
        const state = await open(page, {});
        const short = memory(page);
        await expect(short.getByRole('table', { name: 'Live notes' })).toBeVisible();
        await expect(short.locator('tbody tr[tabindex]')).toHaveCount(12);
        await expect(short.getByRole('columnheader')).toHaveText(['Note', 'Category', 'Tags', 'Agent', 'Received']);
        // #1943 design review: a complete, unfiltered list carries no status line and no footer.
        await expect(short.getByTestId('short-coverage')).toHaveText('');
        await expect(short.locator('[data-short-end]')).toHaveCount(0);
        expect(liveReads(state)).toEqual([{ space_id: 'billing-api', limit: 100 }]);
        // Exactly one segment is selected, in the reference toolbar position.
        const segments = tierSwitch(page);
        await expect(spaceTabs(page).getByRole('tab')).toHaveText(['Overview', 'Short', 'Mid', 'Long', 'Documents', 'Activity', 'Settings']);
        await expect(page.getByRole('tablist', { name: 'Memory layer', exact: true })).toHaveCount(0);
        expect(await segments.evaluateAll(nodes => nodes.map(node => node.getAttribute('aria-selected')))).toEqual(['true', 'false', 'false']);
        expect(await smallTouchTargets(page, '[data-space-base] .hm-space-short button')).toEqual([]);
        expect((await spaceContrast(page, '[data-space-base]')).failures).toEqual([]);
        await capture(page, info, `1515-${rendering.name}-${theme}`);
        await compareDashboardDesignSystem(page, `1515-${rendering.name}-${theme}`, null,
            { scope: '[data-space-base] .hm-coss', minimum: 10, screen: 'space', outputDir: process.env.HIVEMIND_QA1515_DIR });
        const row = short.getByRole('row', { name: 'Open note by codex-billing' }).first();
        await row.click();
        const drawer = page.getByRole('dialog', { name: 'codex-billing · decision' });
        await expect(drawer).toHaveAttribute('data-slot', 'drawer-popup');
        await expect(drawer).toHaveAttribute('data-side', 'right');
        await expect.poll(() => drawer.evaluate(node => Math.abs(node.getBoundingClientRect().right - innerWidth))).toBeLessThanOrEqual(1);
        const width = await drawer.evaluate(node => node.getBoundingClientRect().width);
        expect(Math.abs(width - Math.min(720, rendering.width * 0.92))).toBeLessThanOrEqual(1);
        await expect(drawer.getByTestId('short-note-content')).toHaveText(state.notes[0].content);
        const details = drawer.getByRole('button', { name: 'Technical details' });
        await expect(details).toHaveCSS('padding-top', '6px');
        expect((await spaceContrast(page, '[data-slot="drawer-popup"]')).failures).toEqual([]);
        expect(await smallTouchTargets(page, '[data-slot="drawer-popup"] button')).toEqual([]);
        await compareDashboardDesignSystem(page, `1515-note-drawer-${rendering.name}-${theme}`, null,
            { scope: '[data-slot="drawer-popup"] .hm-coss', minimum: 3, screen: 'space', outputDir: process.env.HIVEMIND_QA1515_DIR });
        await capture(page, info, `1515-note-drawer-${rendering.name}-${theme}`, { fullPage: false });
        await details.click();
        await expect(drawer.getByText('note-000.md', { exact: true })).toBeVisible();
        expect(await smallTouchTargets(page, '[data-slot="drawer-popup"] button')).toEqual([]);
        await drawer.getByRole('button', { name: 'Close', exact: true }).click();
        await expect(drawer).toHaveCount(0);
        await expect(row).toBeFocused();
        state.notes = []; state.hasMore = false;
        await page.locator('#portalRefresh').click();
        await expect(short.getByRole('heading', { name: 'No live notes waiting' })).toBeVisible();
        await capture(page, info, `1515-empty-${rendering.name}-${theme}`);
        state.realLimits = false; state.hasMore = true;
        await short.getByRole('searchbox', { name: 'Search loaded live notes' }).fill('not loaded');
        const readsBeforePartial = liveReads(state).length;
        await page.locator('#portalRefresh').click();
        await expect.poll(() => liveReads(state).length).toBeGreaterThan(readsBeforePartial);
        await expect(short).toHaveAttribute('data-short-complete', 'false');
        await expect(short.getByRole('heading', { name: 'No loaded note matches' })).toBeVisible();
        await expect(short.getByRole('button', { name: 'Clear search and filters' })).toBeVisible();
        await expect(short.getByTestId('short-coverage-note')).toContainText('apply to the loaded notes only');
        await capture(page, info, `1515-partial-no-match-${rendering.name}-${theme}`);
        expect(state.errors).toEqual([]); expect(state.unexpected).toEqual([]);
    });
}

test('search, FilterBar, stable sort, columns and note reader act on the loaded notes', async ({ page }, info) => {
    const bullets = 'same instant\n- Use decimal amounts\n- Preserve the currency code';
    const state = await open(page, { notes: [...notes(12), { ...notes(1)[0], filename: 'tie-a.md', agent: 'zeta', content: HOSTILE }, { ...notes(1)[0], filename: 'tie-b.md', agent: 'zeta', content: bullets }] });
    const short = memory(page);
    const rows = short.locator('tbody tr[tabindex]');
    await expect(rows).toHaveCount(14);
    // #1943 SH-3: the one-line preview drops the list markers; the reader keeps the exact note bytes.
    const bulleted = rows.filter({ hasText: 'same instant' });
    expect(await bulleted.locator('.hm-space-short-cell').evaluate(node => node.textContent)).toBe('same instant · Use decimal amounts · Preserve the currency code');
    await bulleted.click();
    expect(await page.getByRole('dialog').getByTestId('short-note-content').evaluate(node => node.textContent)).toBe(bullets);
    await page.keyboard.press('Escape');
    await expect(page.getByRole('dialog')).toHaveCount(0);
    // Search covers content, agent, category and tags of the loaded notes only.
    await short.getByRole('searchbox', { name: 'Search loaded live notes' }).fill('retry loop');
    await expect(rows).toHaveCount(1);
    await expect(short.getByTestId('short-coverage')).toHaveText('1 of 14 notes');
    // A complete read can identify a no-match across the whole loaded list.
    await short.getByRole('searchbox', { name: 'Search loaded live notes' }).fill('absent-from-complete-list');
    await expect(rows).toHaveCount(0);
    await expect(short.getByRole('heading', { name: 'No notes match' })).toBeVisible();
    await expect(short.getByText('Notes that are not loaded are not searched.')).toHaveCount(0);
    await expect(short.getByTestId('short-coverage')).toHaveText('0 of 14 notes');
    await expect(short.getByRole('button', { name: 'Clear search and filters' })).toBeVisible();
    await capture(page, info, '1515-complete-no-match');
    await short.getByRole('searchbox', { name: 'Search loaded live notes' }).fill('');
    // FilterBar: Agent is one of the four fields, values come from the loaded notes.
    await short.getByRole('button', { name: 'Filter', exact: true }).click();
    await expect(page.getByRole('option', { name: /^(Agent|Category|Tag|Received)$/ })).toHaveText(['Agent', 'Category', 'Tag', 'Received']);
    await page.getByRole('option', { name: 'Agent', exact: true }).click();
    await page.getByRole('option', { name: 'cursor-ui' }).click();
    await capture(page, info, '1515-filter-values');
    await page.keyboard.press('Escape');
    await expect(rows).toHaveCount(3);
    await expect(short.getByTestId('short-coverage')).toHaveText('3 of 14 notes');
    expect(liveReads(state).every(read => !('agent' in read) && !('category' in read))).toBe(true);
    await short.getByRole('button', { name: /Clear all/ }).click();
    await expect(rows).toHaveCount(14);
    // Stable sort: equal keys keep a deterministic order, and re-sorting twice is idempotent.
    const received = short.getByRole('columnheader', { name: 'Received' });
    await expect(received).toHaveAttribute('aria-sort', 'descending');
    const agent = short.getByRole('columnheader', { name: 'Agent' });
    await agent.getByRole('button').click();
    await expect(agent).toHaveAttribute('aria-sort', 'descending');
    const order = () => rows.evaluateAll(trs => trs.map(tr => tr.getAttribute('aria-label') + '|' + tr.textContent.slice(0, 20)));
    const first = await order();
    await agent.getByRole('button').click(); await agent.getByRole('button').click();
    expect(await order()).toEqual(first);
    // Columns: Note stays, the others can be hidden.
    await short.getByRole('button', { name: 'Display options' }).click();
    await page.getByRole('checkbox', { name: 'Tags' }).click();
    await page.keyboard.press('Escape');
    await expect(short.getByRole('columnheader')).toHaveText(['Note', 'Category', 'Agent', 'Received']);
    // Reader: hostile text stays literal, keyboard opens the row, Escape returns focus.
    await short.getByRole('searchbox', { name: 'Search loaded live notes' }).fill('onerror');
    const row = rows.first();
    await row.focus(); await page.keyboard.press('Enter');
    const dialog = page.getByRole('dialog');
    await expect(dialog.getByTestId('short-note-content')).toHaveText(HOSTILE);
    await capture(page, info, '1515-note-reader');
    expect(await page.evaluate(() => window.__portal781Xss)).toBeUndefined();
    await page.keyboard.press('Escape');
    await expect(dialog).toHaveCount(0);
    await expect(row).toBeFocused();
    expect(state.errors).toEqual([]); expect(state.unexpected).toEqual([]);
});

test('incremental loading honors the read bound, has_more and the loaded-subset statement', async ({ page }, info) => {
    const state = await open(page, { notes: many(650) });
    const short = memory(page);
    const rows = short.locator('tbody tr[tabindex]');
    await expect(rows).toHaveCount(100);
    await capture(page, info, '1515-partial-subset');
    await expect(short.getByTestId('short-coverage')).toHaveText('Newest 100 of 412 loaded');
    await expect(short).toHaveAttribute('data-short-complete', 'false');
    await expect(short.getByTestId('short-coverage-note')).toContainText('apply to the loaded notes only');
    await short.getByRole('searchbox', { name: 'Search loaded live notes' }).fill('Bulk note 7');
    await expect(short.getByTestId('short-coverage')).toHaveText(/^\d+ of the newest 100 loaded notes$/);
    await short.getByRole('searchbox', { name: 'Search loaded live notes' }).fill('');
    // While the page loads the control says so and cannot be pressed twice.
    const release = state.hold('live_read');
    await short.getByRole('button', { name: 'Load 100 more notes' }).click();
    await expect(short.getByRole('button', { name: 'Loading…' })).toBeDisabled();
    release();
    await expect(rows).toHaveCount(200);
    // A refresh already in flight was requested with the old limit: the click made
    // during it must still produce a read with the new one.
    const hold = state.hold('live_read');
    await page.locator('#portalRefresh').click();
    await expect.poll(() => liveReads(state).length).toBe(3);
    await short.getByRole('button', { name: 'Load 100 more notes' }).click();
    hold();
    await expect(rows).toHaveCount(300);
    for (const count of [400, 500]) {
        await short.getByRole('button', { name: 'Load 100 more notes' }).click();
        await expect(rows).toHaveCount(count);
    }
    // At the server bound there is no control left and the limit never exceeds it.
    await expect(short.getByRole('button', { name: /more notes/ })).toHaveCount(0);
    await expect(short.getByTestId('short-coverage-note')).toContainText('Only the newest 500 notes can be loaded');
    expect(liveReads(state).map(read => read.limit)).toEqual([100, 200, 200, 300, 400, 500]);
    // A refresh keeps the page size (no reset to 100, no growth).
    await page.locator('#portalRefresh').click();
    await expect.poll(() => liveReads(state).length).toBe(7);
    expect(liveReads(state).at(-1).limit).toBe(500);
    await expect(rows).toHaveCount(500);
    expect(state.errors).toEqual([]);
});

test('refresh keeps filters, sort and the opened note, and says when the note left SHORT', async ({ page }) => {
    const fixtureNotes = notes();
    fixtureNotes[4].content += '\nKeep the note readable while scrolling.\n'.repeat(80);
    const state = await open(page, { notes: fixtureNotes });
    const short = memory(page);
    const rows = short.locator('tbody tr[tabindex]');
    await short.getByRole('searchbox', { name: 'Search loaded live notes' }).fill('note 4');
    await short.getByRole('columnheader', { name: 'Agent' }).getByRole('button').click();
    await rows.first().click();
    const drawer = page.getByRole('dialog');
    await expect(drawer).toContainText('note 4');
    const panel = drawer.locator('[data-slot="drawer-panel"]');
    await panel.evaluate(node => { node.scrollTop = node.scrollHeight; });
    await expect.poll(() => panel.evaluate(node => node.scrollTop)).toBeGreaterThan(0);
    await expect(drawer.getByRole('button', { name: 'Close', exact: true })).toBeInViewport();
    // The note is consolidated away server-side: the refresh must not close the reader.
    state.notes = state.notes.filter(note => note.filename !== 'note-004.md');
    // The open reader blocks background interaction: trigger refresh directly.
    await page.evaluate(() => document.getElementById('portalRefresh').click());
    await expect(drawer.getByText('No longer in the loaded notes')).toBeVisible();
    await expect(drawer).toContainText('note 4');
    await page.keyboard.press('Escape');
    await expect(short.getByRole('searchbox', { name: 'Search loaded live notes' })).toHaveValue('note 4');
    await expect(short.getByRole('heading', { name: 'No notes match' })).toBeVisible();
    await expect(short.getByText('Notes that are not loaded are not searched.')).toHaveCount(0);
    await short.getByRole('button', { name: 'Clear search and filters' }).click();
    await expect(rows).toHaveCount(11);
    await expect(short.getByRole('columnheader', { name: 'Agent' })).toHaveAttribute('aria-sort', 'descending');
    expect(state.errors).toEqual([]);
});

test('consolidation names its scope, never sends the table view and is guarded by permission', async ({ page }, info) => {
    const state = await open(page, {});
    state.responses = { bank_consolidate: { status: 'running', job_id: 'job-1' } };
    const short = memory(page);
    await short.getByRole('searchbox', { name: 'Search loaded live notes' }).fill('note 4');
    await short.getByRole('button', { name: 'Consolidate', exact: true }).click();
    const dialog = page.getByRole('dialog');
    // The narrower scope is the default even for a manager.
    await expect(dialog.getByRole('radio', { name: /My notes/ })).toBeChecked();
    await expect(dialog.getByTestId('consolidate-scope')).toContainText('412 notes are waiting in this space across all agents; only those written as ops-lesur are consolidated.');
    await expect(dialog.getByTestId('consolidate-scope')).toContainText('Search and filters don’t apply: the server picks the notes, including ones not loaded here.');
    await dialog.getByRole('radio', { name: /All agents/ }).click();
    await expect(dialog.getByTestId('consolidate-scope')).toHaveText('412 notes are waiting in this space. Search and filters don’t apply: the server picks the notes, including ones not loaded here.');
    await capture(page, info, '1515-consolidate-scope');
    await dialog.getByRole('radio', { name: /My notes/ }).click();
    await dialog.getByRole('button', { name: 'Consolidate', exact: true }).click();
    await expect(dialog.getByText('Consolidation running')).toBeVisible();
    const sent = state.calls.filter(call => call.tool === 'bank_consolidate');
    expect(sent.map(call => call.arguments)).toEqual([{ space_id: 'billing-api', agent: 'ops-lesur' }]);
    // The job is the server's: SHORT is read again afterwards, not edited locally.
    await expect.poll(() => liveReads(state).length).toBeGreaterThan(1);
    await dialog.getByRole('button', { name: 'Close', exact: true }).first().click();
    // All agents, and an unconfirmed outcome stays visible without retry.
    state.responses = { bank_consolidate: { status: 'error', message: 'Lane busy' } };
    await short.getByRole('button', { name: 'Consolidate', exact: true }).click();
    await page.getByRole('dialog').getByRole('radio', { name: /All agents/ }).click();
    await page.getByRole('dialog').getByRole('button', { name: 'Consolidate', exact: true }).click();
    await expect(page.getByRole('dialog')).toContainText('Lane busy');
    expect(state.calls.filter(call => call.tool === 'bank_consolidate').at(-1).arguments).toEqual({ space_id: 'billing-api', agent: '' });
    expect(state.calls.filter(call => call.tool === 'bank_consolidate')).toHaveLength(2);
    await page.getByRole('dialog').getByRole('button', { name: 'Close', exact: true }).first().click();
    // #1943 SH-2: an agent session (above) never shows the all-agent total; a person, whose
    // only scope is every agent's notes, sees it from a current space read and not a stale one.
    await page.evaluate(() => HivemindLegacyHost.session.setIdentity({ auth_mode: 'browser', client_name: 'user@example.org', permissions: ['read', 'write', 'manage'] }));
    await page.locator('#portalRefresh').click();
    await expect(short.getByRole('button', { name: 'Consolidate 412 notes', exact: true })).toHaveAttribute('data-variant', 'primary');
    // A known zero reads as the reference: nothing to consolidate, and the action is off.
    state.notesCount = 0;
    await page.locator('#portalRefresh').click();
    await expect(short.getByRole('button', { name: 'Nothing to consolidate', exact: true })).toBeDisabled();
    state.responses = { space_info: { status: 'error', message: 'boom' } };
    await page.locator('#portalRefresh').click();
    await expect(short.getByRole('button', { name: 'Consolidate', exact: true })).toBeEnabled();
    expect(state.errors).toEqual([]);
});

test('write without manage cannot pick All agents; a read-only session cannot consolidate', async ({ page }) => {
    const write = await open(page, { permissions: ['read', 'write'] });
    const short = memory(page);
    await short.getByRole('button', { name: 'Consolidate', exact: true }).click();
    const dialog = page.getByRole('dialog');
    await expect(dialog.getByRole('radio', { name: /All agents/ })).toBeDisabled();
    await expect(dialog.getByRole('radio', { name: /My notes/ })).toBeChecked();
    expect(write.calls.filter(call => call.tool === 'bank_consolidate')).toEqual([]);
    await page.keyboard.press('Escape');
    write.permissions = ['read'];
    await page.evaluate(() => HivemindLegacyHost.session.setIdentity({ client_name: 'ops-lesur', permissions: ['read'] }));
    await page.locator('#portalRefresh').click();
    const button = short.getByRole('button', { name: 'Consolidate', exact: true });
    await expect(button).toBeDisabled();
    await expect(button).toHaveAttribute('title', 'Write permission is required');
    // Reading keeps working and the read-only allowlist is respected.
    await expect(short.locator('tbody tr[tabindex]')).toHaveCount(12);
    expect(write.refusals).toEqual([]);
});

test('loading, empty, error, stale and unauthorized states', async ({ page }, info) => {
    const state = await serveSpace(page, { realLimits: true, hasMore: false, notes: [] });
    await page.goto(`${ORIGIN}/#/dashboard`);
    await expect(page.locator('#loginOverlay')).toHaveCSS('opacity', '0');
    const release = state.hold('live_read');
    expect(await mountSpaceMemory(page)).toBe(true);
    const short = memory(page);
    await expect(short.getByRole('status').filter({ hasText: 'Loading live notes' })).toBeVisible();
    await capture(page, info, '1515-loading');
    release();
    await expect(short.getByRole('heading', { name: 'No live notes waiting' })).toBeVisible();
    await expect(short).toHaveAttribute('data-short-complete', 'true');
    await capture(page, info, '1515-empty');
    await short.getByRole('searchbox', { name: 'Search loaded live notes' }).fill('not loaded');
    await expect(short.getByRole('heading', { name: 'No live notes waiting' })).toBeVisible();
    await expect(short.getByTestId('short-coverage')).toHaveText('');
    await expect(short.getByRole('button', { name: 'Clear search and filters' })).toBeVisible();
    state.realLimits = false; state.hasMore = true; state.notes = [];
    await page.locator('#portalRefresh').click();
    await expect(short.getByRole('heading', { name: 'No loaded note matches' })).toBeVisible();
    await expect(short.getByRole('button', { name: 'Clear search and filters' })).toBeVisible();
    await expect(short.getByTestId('short-coverage-note')).toContainText('apply to the loaded notes only');
    await expect(short.getByRole('heading', { name: 'No live notes waiting' })).toHaveCount(0);
    await capture(page, info, '1515-partial-no-match');
    await short.getByRole('button', { name: 'Clear search and filters' }).click();
    await expect(short.getByRole('heading', { name: 'No notes loaded' })).toBeVisible();
    await expect(short.getByTestId('short-coverage-note')).toContainText('More notes exist on the server');
    await expect(short.getByRole('heading', { name: 'No live notes waiting' })).toHaveCount(0);
    state.notes = notes(3);
    await page.locator('#portalRefresh').click();
    await expect(short.locator('tbody tr[tabindex]')).toHaveCount(3);
    state.responses = { live_read: { status: 'error', message: 'private server body' } };
    await page.locator('#portalRefresh').click();
    await expect(short.getByText('Showing the last loaded notes')).toBeVisible();
    await expect(short.locator('tbody tr[tabindex]')).toHaveCount(3);
    await expect(page.locator('[data-space-base]')).not.toContainText('private server body');
    await capture(page, info, '1515-stale');
    await short.getByRole('button', { name: 'Try again' }).click();
    state.responses = { live_read: { status: 'error', message: "Access denied to space 'billing-api'" } };
    await page.locator('#portalRefresh').click();
    await expect(short.getByText('Live notes unavailable')).toBeVisible();
    await expect(short.locator('tbody tr')).toHaveCount(0);
    await capture(page, info, '1515-unauthorized');
    expect(await mountSpaceMemory(page, { spaceId: 'second-space' })).toBe(true);
    state.responses = { live_read: { status: 'error', message: 'boom' } };
    await page.locator('#portalRefresh').click();
    await expect(memory(page).getByText('Couldn’t load live notes')).toBeVisible();
    await expect(memory(page).getByRole('button', { name: 'Try again' })).toBeVisible();
    await capture(page, info, '1515-error');
    expect(state.errors).toEqual([]);
});

test('Short / Mid / Long: one selected segment, no SHORT read off the short tier, disposal on logout', async ({ page }, info) => {
    const state = await open(page, {});
    const segments = tierSwitch(page);
    const selected = () => segments.evaluateAll(nodes => nodes.map(node => node.getAttribute('aria-selected')));
    await page.getByRole('tab', { name: 'Mid', exact: true }).click();
    await expect.poll(selected).toEqual(['false', 'true', 'false']);
    await expect(page.locator('[data-memory-tier="mid"]')).toContainText('Mid · Memory Bank isn’t available here yet');
    await expect(memory(page).locator('table')).toHaveCount(0);
    await capture(page, info, '1515-mid-segment');
    const before = liveReads(state).length;
    await page.locator('#portalRefresh').click();
    await expect.poll(() => state.calls.filter(call => call.tool === 'space_info').length).toBeGreaterThan(1);
    expect(liveReads(state).length).toBe(before);
    // Keyboard: arrows move, Enter/Space select; Long is selectable and exclusive.
    await page.getByRole('tab', { name: 'Mid', exact: true }).focus();
    await page.keyboard.press('ArrowRight'); await page.keyboard.press('Enter');
    await expect.poll(selected).toEqual(['false', 'false', 'true']);
    await page.getByRole('tab', { name: 'Short', exact: true }).click();
    await expect.poll(selected).toEqual(['true', 'false', 'false']);
    await expect(memory(page).locator('tbody tr[tabindex]')).toHaveCount(12);
    expect(liveReads(state).length).toBe(before + 1);
    await page.evaluate(() => showLogin('Session expired.'));
    await expect(page.locator('[data-space-base]')).toHaveCount(0);
    expect(state.errors).toEqual([]);
});

test('a late SHORT response of a replaced mount never paints', async ({ page }) => {
    const state = await open(page, {});
    const release = state.hold('live_read');
    await page.locator('#portalRefresh').click();
    await expect.poll(() => state.defer.size).toBe(0);
    state.notes = notes(2).map(note => ({ ...note, content: 'secret of the old mount' }));
    expect(await mountSpaceMemory(page, { spaceId: 'second-space' })).toBe(true);
    release();
    await expect(page.locator('[data-space-base]')).toHaveAttribute('data-space-base', 'second-space');
    await expect(memory(page).locator('tbody tr[tabindex]')).toHaveCount(2);
    expect(state.errors).toEqual([]);
});

test('an access denial withdraws the opened note, in SHORT and in the space itself', async ({ page }) => {
    const state = await open(page, {});
    const short = memory(page);
    await short.locator('tbody tr[tabindex]').nth(3).click();
    const dialog = page.getByRole('dialog');
    await expect(dialog).toContainText('note 3');
    // space_info succeeds while live_read is refused: the reader and its content must go.
    state.responses = { live_read: { status: 'error', message: "Access denied to space 'billing-api'" } };
    await page.evaluate(() => document.getElementById('portalRefresh').click());
    await expect(short.getByText('Live notes unavailable')).toBeVisible();
    await expect(page.getByRole('dialog')).toHaveCount(0);
    await expect(page.locator('[data-space-base]')).not.toContainText('Decimal');
    // The space itself refused: the frame withdraws every slot; the note must not come back with access.
    state.responses = undefined;
    await page.evaluate(() => document.getElementById('portalRefresh').click());
    await expect(short.locator('tbody tr[tabindex]')).toHaveCount(12);
    await short.locator('tbody tr[tabindex]').nth(3).click();
    await expect(page.getByRole('dialog')).toContainText('note 3');
    state.responses = { space_info: { status: 'error', message: "Access denied to space 'billing-api'" } };
    await page.evaluate(() => document.getElementById('portalRefresh').click());
    await expect(page.locator('[data-space-base]')).toHaveAttribute('data-read-status', 'unauthorized');
    await expect(page.getByRole('dialog')).toHaveCount(0);
    state.responses = undefined;
    await page.evaluate(() => document.getElementById('portalRefresh').click());
    await expect(memory(page).locator('tbody tr[tabindex]')).toHaveCount(12);
    await expect(page.getByRole('dialog')).toHaveCount(0);
    expect(state.errors).toEqual([]);
});

test('paging and the coverage statement stay available when the loaded notes hold no match', async ({ page }, info) => {
    const bulk = many(600);
    bulk[250] = { ...bulk[250], content: 'the-only-needle' };
    const state = await open(page, { notes: bulk });
    const short = memory(page);
    await short.getByRole('searchbox', { name: 'Search loaded live notes' }).fill('the-only-needle');
    await expect(short.getByRole('heading', { name: 'No loaded note matches' })).toBeVisible();
    await expect(short.getByTestId('short-coverage-note')).toContainText('apply to the loaded notes only');
    await capture(page, info, '1515-no-match-more-pages');
    // The match is on a later page: reachable without clearing the query.
    await short.getByRole('button', { name: 'Load 100 more notes' }).click();
    await expect(short.getByRole('heading', { name: 'No loaded note matches' })).toBeVisible();
    await short.getByRole('button', { name: 'Load 100 more notes' }).click();
    await expect(short.locator('tbody tr[tabindex]')).toHaveCount(1);
    await expect(short.getByRole('searchbox', { name: 'Search loaded live notes' })).toHaveValue('the-only-needle');
    expect(liveReads(state).map(read => read.limit)).toEqual([100, 200, 300]);
    // At the bound with still no match the unreachable-notes statement remains.
    await short.getByRole('searchbox', { name: 'Search loaded live notes' }).fill('absent-everywhere');
    for (let count = 0; count < 2; count++) await short.getByRole('button', { name: 'Load 100 more notes' }).click();
    await expect(short.getByTestId('short-coverage-note')).toContainText('Only the newest 500 notes can be loaded', { timeout: playwrightTimeout(10000) });
    await expect(short.getByRole('button', { name: /more notes/ })).toHaveCount(0);
    expect(state.errors).toEqual([]);
});
