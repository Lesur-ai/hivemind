import { test, expect } from '@playwright/test';
import fs from 'node:fs';
import path from 'node:path';
import { serveSpace, mountSpaceBase, ORIGIN, RENDERINGS, spaceContrast, HOSTILE } from './fixtures/space-frame-781.mjs';
import { REACT_ENTRY, smallTouchTargets } from './fixtures/portal-entry.mjs';
import { compareDashboardDesignSystem } from './fixtures/dashboard-design-system.mjs';

test.skip(!REACT_ENTRY, 'The new composition belongs to the existing React bootstrap');
async function open(page, options = {}) {
    const state = await serveSpace(page, options);
    await page.goto(`${ORIGIN}/#/dashboard`);
    await expect(page.locator('#loginOverlay')).toHaveCSS('opacity', '0');
    await expect(page.getByRole('heading', { name: 'Home', exact: true })).toBeVisible();
    await expect(page.locator('html')).toHaveAttribute('data-hm-bootstrap', 'react-shell');
    expect(await mountSpaceBase(page)).toBe(true);
    await expect(page.locator('[data-space-base]')).toHaveAttribute('data-read-status', 'ready');
    return state;
}
async function capture(page, info, name) {
    await page.evaluate(() => document.fonts.ready);
    const file = info.outputPath(`${name}.png`);
    await page.screenshot({ path: file, fullPage: true });
    if (process.env.HIVEMIND_QA1510_DIR) {
        fs.mkdirSync(process.env.HIVEMIND_QA1510_DIR, { recursive: true });
        fs.copyFileSync(file, path.join(process.env.HIVEMIND_QA1510_DIR, `${name}.png`));
    }
    await info.attach(name, { path: file, contentType: 'image/png' });
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
}
async function capture1516(page, info, name) {
    await page.evaluate(() => document.fonts.ready);
    const file = info.outputPath(`${name}.png`);
    await page.screenshot({ path: file, fullPage: true });
    if (process.env.HIVEMIND_QA1516_DIR) {
        fs.mkdirSync(process.env.HIVEMIND_QA1516_DIR, { recursive: true });
        fs.copyFileSync(file, path.join(process.env.HIVEMIND_QA1516_DIR, `${name}.png`));
    }
    await info.attach(name, { path: file, contentType: 'image/png' });
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
}
async function capture1516Viewport(page, info, name, selector) {
    await page.evaluate(() => document.fonts.ready);
    await page.evaluate(selector => {
        const node = document.querySelector(selector);
        node.scrollIntoView({ block: 'start', behavior: 'instant' });
        const stickyBottom = [...document.querySelectorAll('body *')].reduce((bottom, element) => {
            const style = getComputedStyle(element), rect = element.getBoundingClientRect();
            return ['fixed', 'sticky'].includes(style.position) && rect.top <= 1 && rect.bottom > 0 && rect.height < innerHeight / 2
                ? Math.max(bottom, rect.bottom) : bottom;
        }, 0);
        if (stickyBottom) window.scrollBy(0, -stickyBottom - 12);
    }, selector);
    const file = info.outputPath(`${name}.png`);
    await page.screenshot({ path: file, fullPage: false, animations: 'disabled' });
    if (process.env.HIVEMIND_QA1516_DIR) {
        fs.mkdirSync(process.env.HIVEMIND_QA1516_DIR, { recursive: true });
        fs.copyFileSync(file, path.join(process.env.HIVEMIND_QA1516_DIR, `${name}.png`));
    }
    await info.attach(name, { path: file, contentType: 'image/png' });
}
async function resolvedColor(page, token) {
    return page.evaluate(name => {
        const probe = document.createElement('span');
        probe.style.color = `var(${name})`;
        document.body.append(probe);
        const color = getComputedStyle(probe).color;
        probe.remove();
        return color;
    }, token);
}

for (const rendering of RENDERINGS.slice(0, 3)) for (const theme of ['light', 'dark']) {
    test(`production frame ${rendering.name} ${theme}`, async ({ page }, info) => {
        await page.setViewportSize(rendering);
        await page.addInitScript(theme => localStorage.setItem('hivemind.portal.theme', theme), theme);
        const state = await open(page, { hive: 'hivemind_healthy' });
        const frame = page.locator('[data-space-base]');
        await expect(frame.getByRole('heading', { level: 1 })).toHaveText('billing-api');
        await expect(frame.locator('.hm-space-base-title [data-slot="badge"]')).toHaveText('Shared · Project Mesh');
        await expect(frame.locator('.hm-space-base-heading > [data-slot="badge"]')).toHaveCount(0);
        await expect(frame.getByRole('button', { name: 'Back', exact: true })).toBeVisible();
        // #3325: a common space has no owner, and "Created by" and "Created" are read in Settings, never in the header
        // (admin_space_settings_1518, admin_space_switch_1520): the header keeps the four counts.
        await expect(frame.locator('dl dt')).toHaveText(['Live notes', 'Bank files', 'Memory vault', 'Documents']);
        await expect(frame.locator('dl [data-slot="badge"]')).toHaveText(['SHORT', 'MID', 'LONG', 'DOCS']);
        expect(await frame.locator('dl [data-slot="badge"]').evaluateAll(nodes => nodes.map(node => node.dataset.color))).toEqual(['blue', 'purple', 'teal', 'orange']);
        await expect(frame.locator('.hm-space-base-header [data-created-by]')).toHaveCount(0);
        await expect(frame.locator('.hm-space-base-header')).not.toContainText(/Created/);
        await expect(page.locator('#portalTopbarCrumbs').getByRole('link', { name: 'Spaces' })).toHaveAttribute('href', '#/spaces');
        const avatar = frame.locator('.hm-space-base-hero > [data-slot="avatar"]');
        await expect(avatar).toHaveCSS('width', '56px'); await expect(avatar).toHaveCSS('height', '56px');
        await expect(frame.locator('dl > div').nth(2)).toHaveText('Memory vaultLONG—');
        await expect(frame.locator('dl > div').nth(3)).toHaveText('DocumentsDOCS—');
        await expect(frame.getByRole('group', { name: 'Space graph', exact: true })).toBeVisible();
        expect(state.tools().filter(tool => tool === 'space_rules')).toEqual([]);
        expect(await smallTouchTargets(page, '[data-space-base] button')).toEqual([]);
        const geometry = await frame.evaluate(node => {
            const rect = n => { const r = n.getBoundingClientRect(); return { x:r.x,y:r.y,right:r.right,bottom:r.bottom }; };
            const box = selector => rect(node.querySelector(selector));
            return { identity:box('.hm-space-base-identity'), graph:box('.hm-space-base-graph'), tabs:box('.hm-space-base-tabs'),
                frame:rect(node), content:rect(document.getElementById('content')), main:rect(document.querySelector('[data-slot="app-shell-main"]')),
                avatar:box('.hm-space-base-hero > [data-slot="avatar"]'), title:box('h1'),
                list:box('.hm-space-base-properties'), properties:[...node.querySelectorAll('dl > div')].map(rect) };
        });
        // #3325: the strip ends with its last row of counts; no empty row stays where the two properties were.
        expect(geometry.list.y).toBeCloseTo(Math.min(...geometry.properties.map(p => p.y)), 0);
        expect(geometry.list.bottom).toBeCloseTo(Math.max(...geometry.properties.map(p => p.bottom)), 0);
        expect(geometry.frame.x).toBe(geometry.main.x);
        expect(geometry.frame.right).toBe(geometry.main.right);
        expect(geometry.identity.x - geometry.frame.x, 'reference band gutter at every width').toBe(24);
        if (rendering.width > 900) expect((geometry.graph.right - geometry.graph.x) / (geometry.identity.right - geometry.identity.x)).toBeCloseTo(1.15, 2);
        const mainTab = frame.getByRole('tab', { name: 'Overview', exact: true });
        await expect(mainTab).toHaveCSS('font-size', '16px');
        await expect(mainTab).toHaveCSS('min-height', '48px');
        await expect(mainTab).toHaveCSS('padding-left', '0px');
        await expect(mainTab).toHaveCSS('padding-right', '0px');
        // #1693: five section labels need about 451px. They fit the tablet and desktop widths; on a phone the strip scrolls
        // horizontally (never wraps or clips its labels) and keeps the selected tab visible.
        const strip = await frame.getByRole('tablist').evaluate(n => ({ fits: n.scrollWidth <= n.clientWidth + 1, overflow: getComputedStyle(n.closest('.hm-space-base-tabs')).overflowX }));
        if (rendering.width >= 768) expect(strip.fits, 'all five section labels fit the reference widths').toBe(true);
        else expect(strip.overflow, 'a narrow strip scrolls instead of wrapping').toBe('auto');
        expect(Math.abs(geometry.avatar.y - geometry.title.y)).toBeLessThanOrEqual(1);
        await expect(frame.getByRole('group', { name: 'Space graph', exact: true })).toBeEmpty();
        if (rendering.width <= 900) {
            // #1966: the single column names the current section right under the identity, the graph follows the tab strip.
            expect(geometry.tabs.y).toBeGreaterThanOrEqual(geometry.identity.bottom);
            expect(geometry.graph.y).toBeGreaterThanOrEqual(geometry.tabs.bottom);
        } else {
            expect(geometry.graph.x).toBeGreaterThan(geometry.identity.x);
            // OV-1 restores the narrower source identity column: the inventory values remain together, alone since #3325.
            expect(geometry.properties).toHaveLength(4);
            expect(new Set(geometry.properties.map(p => p.y)).size).toBe(1);
        }
        if (process.env.HIVEMIND_QA1510_DIR) {
            fs.mkdirSync(process.env.HIVEMIND_QA1510_DIR, { recursive: true });
            fs.writeFileSync(path.join(process.env.HIVEMIND_QA1510_DIR, `1510-${rendering.name}-${theme}-geometry.json`), JSON.stringify(geometry, null, 2));
        }
        expect((await spaceContrast(page, '[data-space-base]')).failures).toEqual([]);
        await capture(page, info, `1510-${rendering.name}-${theme}-shared`);
        await compareDashboardDesignSystem(page, `1510-${rendering.name}-${theme}`, null,
            { scope: '[data-space-base] .hm-coss', minimum: 10, screen: 'space', outputDir: process.env.HIVEMIND_QA1510_DIR });
        // The approved atlas-mobile reference is local. Its header has no
        // shared badge; retain that presentation as the primary capture.
        state.hive = 'local_only';
        await page.locator('#portalRefresh').click();
        await expect(frame.locator('.hm-space-base-title [data-slot="badge"]')).toHaveCount(0);
        expect(await page.evaluate(() => document.documentElement.scrollHeight <= innerHeight + 1)).toBe(true);
        await capture(page, info, `1510-${rendering.name}-${theme}`);
        // Manual activation: arrows move focus, then Enter selects the module.
        const overview = frame.getByRole('tab', { name: 'Overview', exact: true });
        await overview.focus(); await page.keyboard.press('ArrowRight');
        await expect(overview).toHaveAttribute('aria-selected', 'true');
        await page.keyboard.press('Enter');
        await expect(frame.getByRole('tab', { name: 'Short', exact: true })).toHaveAttribute('aria-selected', 'true');
        await expect(frame.getByRole('tab', { name: 'Short', exact: true })).toBeFocused();
        await expect(frame.getByRole('tabpanel', { name: 'Short', exact: true })).toHaveAttribute('aria-labelledby', await frame.getByRole('tab', { name: 'Short', exact: true }).getAttribute('id'));
        await expect(frame.getByRole('tabpanel', { name: 'Short', exact: true })).toContainText('Memory module slot');
        expect(state.tools().filter(tool => tool === 'space_rules')).toEqual([]);
        await frame.getByRole('tab', { name: 'Settings', exact: true }).click();
        await expect(frame.getByRole('tabpanel', { name: 'Settings', exact: true })).toContainText('Settings module loaded');
        expect(state.tools().filter(tool => tool === 'space_rules')).toHaveLength(1);
        await frame.getByRole('button', { name: 'Back', exact: true }).click();
        await expect(page.locator('#portalTopbarCrumbs')).toHaveCount(0);
        await expect(frame).toHaveCount(0);
        expect(state.errors).toEqual([]); expect(state.unexpected).toEqual([]);
    });
}

test('read-only session, hostile display text, refresh failure and ownership disposal', async ({ page }, info) => {
    const state = await open(page, { permissions: ['read'], description: HOSTILE,
        created_by: { source: 'legacy_owner', kind: null, id: null, name: HOSTILE } });
    const frame = page.locator('[data-space-base]');
    await expect(frame.locator('.hm-space-base-title [data-slot="badge"]')).toHaveCount(0);
    await expect(frame).toContainText(HOSTILE);
    expect(await page.evaluate(() => window.__portal781Xss)).toBeUndefined();
    expect(state.refusals).toEqual([]);
    state.responses = { space_info: { status: 'error', message: 'private server body' } };
    await page.locator('#portalRefresh').click();
    await expect(frame).toHaveAttribute('data-read-status', 'stale');
    // #2156: a failed refresh over loaded values is a quiet status beside the title; no banner while there are values to show.
    const quiet = frame.locator('.hm-space-base-title .hm-space-base-stale');
    await expect(quiet).toHaveText(/^Refresh failed · values from \d{2}:\d{2}$/);
    await expect(quiet).toHaveAttribute('role', 'status');
    await expect(frame.locator('[data-slot="banner"]')).toHaveCount(0);
    await expect(frame).toContainText(HOSTILE);
    await expect(frame).not.toContainText('Showing last known');
    await expect(frame).not.toContainText('private server body');
    await capture(page, info, '1510-stale-read-only');
    state.responses = { space_info: { status: 'error', message: "Access denied to space 'billing-api'" } };
    await page.locator('#portalRefresh').click();
    await expect(frame).toHaveAttribute('data-read-status', 'unauthorized');
    await expect(frame).not.toContainText(HOSTILE);
    await expect(frame.getByRole('tabpanel')).toBeEmpty();
    // Refused access keeps its banner, and the quiet status is gone with the values.
    await expect(frame.locator('[data-slot="banner"]')).toContainText('Space access unavailable');
    await expect(frame.locator('.hm-space-base-stale')).toHaveCount(0);
    await capture(page, info, '1510-unauthorized');
    // A page with nothing to show (first read failed) keeps the red banner.
    state.responses = { space_info: { status: 'error', message: 'private server body' } };
    expect(await mountSpaceBase(page, { spaceId: 'never-read' })).toBe(true);
    await expect(frame).toHaveAttribute('data-read-status', 'error');
    await expect(frame.locator('[data-slot="banner"]')).toContainText('Could not load space');
    await expect(frame.locator('.hm-space-base-stale')).toHaveCount(0);
    await page.evaluate(() => showLogin('Session expired.'));
    await expect(frame).toHaveCount(0); await expect(page.locator('#portalTopbarCrumbs')).toHaveCount(0);
    expect(state.errors).toEqual([]);
});

test('two spaces, aborted late response, logout/relogin and no duplicate refresh registration', async ({ page }, info) => {
    const state = await open(page);
    const release = state.hold('space_info');
    await page.locator('#portalRefresh').click();
    await expect(page.locator('[data-space-base]')).toHaveAttribute('data-read-status', 'loading');
    await capture(page, info, '1510-loading');
    expect(await mountSpaceBase(page, { spaceId: 'second-space' })).toBe(true);
    release();
    await expect(page.locator('[data-space-base]')).toHaveAttribute('data-space-base', 'second-space');
    await expect(page.locator('[data-space-base]')).toHaveAttribute('data-read-status', 'ready');
    await expect(page.locator('#portalTopbarCrumbs')).toContainText('second-space');
    const before = state.calls.length;
    await page.locator('#portalRefresh').click();
    await expect(page.locator('#portalRefresh')).toBeEnabled();
    expect(state.calls.slice(before).filter(call => call.tool === 'space_info')).toHaveLength(1);
    await page.evaluate(() => showLogin());
    await expect(page.locator('[data-space-base]')).toHaveCount(0);
    // #3123: the next session starts on reload, not from a token typed in the card.
    await page.reload();
    await expect(page.locator('#loginOverlay')).toHaveCSS('opacity', '0');
    await expect(page.locator('[data-space-base]')).toHaveCount(0);
    await expect(page.locator('#portalTopbarCrumbs')).toHaveCount(0);
    // R1-F3: a child-owned scoped reader supplies the real LONG field; the
    // frame never invents graph data on space_info or silently treats null as 0.
    state.responses = { graph_status: { status: 'ok', graph_stats: { document_count: 42 } } };
    expect(await mountSpaceBase(page, { longCounts: true })).toBe(true);
    const documents = page.locator('[data-space-base] dl > div').nth(3);
    await expect(documents).toHaveText('DocumentsDOCS42');
    // The test composition supplies no Memory Vault count: unknown, never 0.
    await expect(page.locator('[data-space-base] dl > div').nth(2)).toHaveText('Memory vaultLONG—');
    state.responses.graph_status = { status: 'partial', graph_stats: { document_count: 0 } };
    await page.locator('#portalRefresh').click();
    await expect(documents).toHaveText('DocumentsDOCS0');
    state.responses.graph_status = { status: 'ok', graph_stats: { document_count: -1 } };
    await page.locator('#portalRefresh').click();
    await expect(documents).toHaveText('DocumentsDOCS—');
    expect(await mountSpaceBase(page, { emptySlots: true })).toBe(true);
    await expect(page.locator('[data-space-base]')).toHaveAttribute('data-read-status', 'ready');
    await expect(page.getByRole('tabpanel')).toBeEmpty();
    await expect(page.getByRole('group', { name: 'Space graph', exact: true })).toBeEmpty();
    expect(state.errors).toEqual([]);
});

test('production MID bank composition reads only the MID Memory tier', async ({ page }) => {
    const state = await open(page);
    expect(await mountSpaceBase(page, { tab: 'memory', tier: 'mid', memoryComposition: true })).toBe(true);
    const frame = page.locator('[data-space-base]');
    await expect(frame.locator('[data-mid-reader]')).toBeVisible();
    // Short, Mid and Long are Space tabs of their own (#2156): the Memory layer switch is gone.
    await expect(frame.getByRole('tablist', { name: 'Space sections', exact: true }).getByRole('tab')).toHaveText(['Overview', 'Short', 'Mid', 'Long', 'Documents', 'Activity', 'Settings']);
    await expect(frame.getByRole('tab', { name: 'Mid', exact: true })).toHaveAttribute('aria-selected', 'true');
    await expect(frame.getByRole('tablist', { name: 'Memory layer', exact: true })).toHaveCount(0);
    await expect(frame).not.toContainText('Mid isn’t available here yet');
    await expect(frame.getByRole('table', { name: 'Live notes' })).toHaveCount(0);
    expect(state.tools().filter(tool => tool === 'live_read')).toHaveLength(0);
    expect(state.tools().filter(tool => tool === 'bank_list')).toHaveLength(1);
    await page.evaluate(() => window.__spaceBaseController.select('memory', 'short'));
    await expect(frame.locator('[data-memory-tier="short"]')).toBeVisible();
    await expect(frame.getByRole('table', { name: 'Live notes' })).toBeVisible();
    expect(state.tools().filter(tool => tool === 'bank_list')).toHaveLength(1);
    await page.evaluate(() => window.__spaceBaseController.select('memory', 'long'));
    await expect(frame.locator('[data-memory-tier="long"]')).toContainText('Memory Vault isn’t available here yet');
    expect(state.tools().filter(tool => tool === 'bank_list')).toHaveLength(1);
    await page.evaluate(() => window.__spaceBaseController.select('memory', 'mid'));
    await expect(frame.locator('[data-mid-reader]')).toBeVisible();
    await expect(frame).not.toContainText('Mid isn’t available here yet');
    expect(state.tools().filter(tool => tool === 'bank_list')).toHaveLength(2);
    expect(state.errors).toEqual([]);
});

test('MID reading guide groups sparse and custom files, keeps unknown dates unknown, and sanitizes content', async ({ page }, info) => {
    const state = await open(page);
    state.lastConsolidation = new Date(Date.now() - 22 * 60 * 60 * 1000).toISOString();
    state.bank = {
        'activeContext.md': '# Current focus\n\nRead this first.',
        'progress.md': '# Progress\n\n- Shipped.',
        'decisions.md': `# Additional\n\n${HOSTILE}\n\n${'A'.repeat(1100)}`,
    };
    state.unknownModified = ['decisions.md'];
    expect(await mountSpaceBase(page, { tab: 'memory', tier: 'mid', memoryComposition: true })).toBe(true);
    const frame = page.locator('[data-space-base]');
    await expect(frame.locator('[data-mid-reader]')).toBeVisible();
    const table = frame.getByRole('table', { name: 'Memory Bank files' });
    const toolbar = frame.locator('.hm-space-memory .hm-space-toolbar');
    await expect(toolbar).toContainText('3 files · 7 consolidations · Last SHORT → MID · 22 h ago');
    await expect(frame.locator('.hm-space-memory .hm-space-toolbar').getByRole('button', { name: 'See files tree' })).toBeVisible();
    await expect(frame.locator('.hm-space-mid-heading, .hm-space-mid-intro')).toHaveCount(0);
    await expect(frame.locator('[data-mid-group] strong')).toHaveText(['Current focus', 'Progress', 'Other files']);
    await expect(frame.locator('[data-mid-group]').filter({ hasText: 'Read first' })).toHaveCount(0);
    await expect(frame.locator('[data-mid-file="activeContext.md"]')).toContainText('Start here');
    // The badge marks the file in the list and, once it is the open file, in the reader head (#2700).
    await expect(frame.locator('[data-mid-file]').getByText('Start here')).toHaveCount(1);
    await expect(frame.locator('.hm-mid-reader-head').getByText('Start here')).toHaveCount(1);
    await expect(frame.locator('.hm-space-mid-end')).toHaveText('Existing files change when needed.');
    // Three columns: the "What it holds" column is gone (#2700).
    await expect(table.locator('[data-slot="table-head"]')).toHaveText(['File', 'Size', 'Updated']);
    await expect(frame.locator('.hm-space-mid-muted')).toHaveCount(0);
    await expect(frame.locator('[data-mid-file]')).toHaveCount(3);
    await expect(frame.locator('[data-mid-file="activeContext.md"]')).toBeVisible();
    await expect(frame.locator('[data-mid-file="activeContext.md"]')).toContainText('Start here');
    await expect(frame.locator('[data-mid-file="decisions.md"] .hm-space-mid-file-name')).toHaveCSS('font-weight', '500');
    await expect(frame.locator('[data-mid-file="decisions.md"] .hm-space-mid-date-unknown')).toHaveCSS('font-size', '14px');
    await expect(frame.locator('[data-mid-file="decisions.md"]')).toContainText('1.1 KB');
    await expect(frame.getByRole('row', { name: /Read decisions\.md/ })).toContainText('Not recorded');
    expect(state.tools().filter(tool => tool === 'bank_list')).toHaveLength(1);
    // The file to start from, activeContext.md, is read on arrival: the one read of this view so far.
    await expect.poll(() => state.tools().filter(tool => tool === 'bank_read').length).toBe(1);
    const reader = frame.locator('.hm-archive-shelf-reader');
    await expect(reader.getByRole('heading', { name: 'activeContext.md' })).toBeVisible();
    await expect(frame.locator('[data-mid-file="activeContext.md"]')).toHaveAttribute('aria-current', 'true');

    const opener = frame.locator('[data-mid-file="decisions.md"]');
    await opener.click();
    await expect(page.getByRole('dialog')).toHaveCount(0);
    await expect(reader.getByRole('heading', { name: 'decisions.md' })).toBeVisible();
    await expect(opener).toHaveAttribute('aria-current', 'true');
    await expect(frame.locator('[data-mid-file="activeContext.md"]')).not.toHaveAttribute('aria-current');
    await expect(reader.getByRole('heading', { name: 'Additional' })).toBeVisible();
    await expect(reader).not.toContainText('Built on');
    await expect(reader).toContainText('Memory Bank file');
    await expect(reader).toContainText('Updated Not recorded');
    await expect(reader.locator('img')).toHaveCount(0);
    expect(await page.evaluate(() => window.__portal781Xss)).toBeUndefined();
    expect(state.tools().filter(tool => tool === 'bank_read')).toHaveLength(2);
    state.lastConsolidation = null;
    await page.locator('#portalRefresh').click();
    await expect(toolbar).toContainText('3 files · 7 consolidations · Last SHORT → MID · time not recorded');
    await capture1516(page, info, '1516-mid-unknown-consolidation-time');
    expect(state.errors).toEqual([]);
    await frame.locator('[data-mid-file="activeContext.md"]').click();
    await expect(frame.locator('.hm-archive-shelf-reader').getByRole('heading', { name: 'activeContext.md' })).toBeVisible();
    await expect(frame.locator('.hm-archive-shelf-reader')).not.toContainText('Built on');
    await capture(page, info, '1516-mid-sparse-custom-dark');
});

test('Settings tree includes each returned file once and keeps children whose parents are missing', async ({ page }, info) => {
    const state = await open(page);
    state.bank = {
        'progress.md': '# Progress\n\nReady.',
        'custom path.md': '# Extra\n\nReadable.',
        'productContext.md': '# Product\n\nContext.',
    };
    expect(await mountSpaceBase(page, { tab: 'memory', tier: 'mid', memoryComposition: true })).toBe(true);
    const frame = page.locator('[data-space-base]');
    await expect(frame.locator('[data-mid-reader]')).toBeVisible();
    await frame.getByRole('button', { name: 'See files tree' }).click();
    await expect(frame.getByRole('tab', { name: 'Settings', exact: true })).toHaveAttribute('aria-selected', 'true');
    const tree = frame.getByRole('tree', { name: 'Memory Bank structure' });
    await expect(tree).toBeVisible();
    await expect(frame.getByRole('heading', { name: 'Memory Bank structure MID' })).toBeVisible();
    await expect(tree.getByRole('treeitem')).toHaveCount(3);
    const names = await tree.getByRole('treeitem').evaluateAll(nodes => nodes.map(node => node.querySelector('[data-slot="tree-item-row"]')?.textContent.trim()));
    expect(names).toEqual(['progress.md', 'custom path.md', 'productContext.md']);
    await expect(tree.locator('[role="treeitem"][aria-expanded]')).toHaveCount(0);
    await expect(frame.locator('#hmSpaceMidBankTree')).toBeFocused();
    expect(state.tools().filter(tool => tool === 'bank_list')).toHaveLength(2);
    // The tree reads no file: the only read is the Mid reader's own, the first file opened on arrival.
    expect(state.tools().filter(tool => tool === 'bank_read')).toHaveLength(1);
    expect(state.errors).toEqual([]);
    await capture(page, info, '1516-settings-bank-tree');
});

test('MID file list and file content errors can be retried', async ({ page }) => {
    const state = await open(page);
    const frame = page.locator('[data-space-base]');
    state.responses.bank_list = { status: 'error', message: 'Synthetic list error' };
    expect(await mountSpaceBase(page, { tab: 'memory', tier: 'mid', memoryComposition: true })).toBe(true);
    await expect(frame.getByText('Couldn’t load the Memory Bank')).toBeVisible();
    // The seven section tabs scroll inside the half-width header column at this viewport; their hit regions are checked at the three renderings above.
    expect(await smallTouchTargets(page, '[data-space-base] button:not([role="tab"])')).toEqual([]);
    delete state.responses.bank_list;
    await frame.getByRole('button', { name: 'Retry' }).click();
    await expect(frame.locator('[data-mid-reader] [data-mid-file="activeContext.md"]')).toBeVisible();

    const reader = frame.locator('.hm-archive-shelf-reader');
    await expect(reader.getByRole('heading', { name: 'Active context' })).toBeVisible();
    state.responses.bank_read = { status: 'error', message: 'Synthetic read error' };
    await frame.locator('[data-mid-file="progress.md"]').click();
    await expect(reader.getByText('Couldn’t read progress.md')).toBeVisible();
    await expect(reader).toContainText('Synthetic read error');
    expect(await smallTouchTargets(page, '.hm-archive-shelf-reader button')).toEqual([]);
    delete state.responses.bank_read;
    await reader.getByRole('button', { name: 'Retry' }).click();
    await expect(reader.getByRole('heading', { name: 'Progress', exact: true })).toBeVisible();
    expect(state.errors).toEqual([]);
});

test('stale MID inventory and Settings tree errors keep 44 px retry targets', async ({ page }) => {
    const state = await open(page);
    state.bank = { 'activeContext.md': '# Focus\n\nRead.', 'progress.md': '# Progress\n\nDone.' };
    expect(await mountSpaceBase(page, { tab: 'memory', tier: 'mid', memoryComposition: true })).toBe(true);
    const frame = page.locator('[data-space-base]');
    await expect(frame.locator('[data-mid-file]')).toHaveCount(2);
    state.responses.bank_list = { status: 'error', message: 'Synthetic stale list error' };
    await page.evaluate(() => window.__spaceBaseController.refresh().catch(() => {}));
    await expect(frame).toContainText('Showing the last available file list');
    expect(await smallTouchTargets(page, '[data-space-base] button:not([role="tab"])')).toEqual([]);
    delete state.responses.bank_list;
    await frame.getByRole('button', { name: 'Retry' }).click();
    await expect(frame.locator('[data-mid-reader]')).toBeVisible();

    state.responses.bank_list = { status: 'error', message: 'Synthetic Settings list error' };
    // See files tree focuses the tree heading and scrolls it to the top, smoothly
    // unless the user prefers reduced motion (SettingsBankTree). Measured during
    // that scroll, the probes of the Space header controls passing under the
    // sticky topbar land on its buttons ("Back ... intercepted by BUTTON" in CI,
    // reproduced at 8x CPU throttling); measured before it, the tree Retry is
    // still below the probed area. Reduced motion makes the scroll instant, in
    // the same effect as the focus, so the targets are measured on the settled
    // page, where the topbar legitimately covers the controls scrolled under it.
    await page.emulateMedia({ reducedMotion: 'reduce' });
    await frame.getByRole('button', { name: 'See files tree' }).click();
    await expect(frame.getByText('Couldn’t load the file tree')).toBeVisible();
    await expect(page.locator('#hmSpaceMidBankTree')).toBeFocused();
    expect(await smallTouchTargets(page, '[data-space-base] button:not([role="tab"])', { chrome: true })).toEqual([]);
    delete state.responses.bank_list;
    await frame.getByRole('button', { name: 'Retry' }).click();
    await expect(frame.getByRole('tree', { name: 'Memory Bank structure' })).toBeVisible();
    expect(state.errors).toEqual([]);
});

test('MID reader discards an in-flight read when its Space route changes', async ({ page }) => {
    const state = await open(page);
    const frame = page.locator('[data-space-base]');
    // The file to start from opens on arrival: its read is the one held.
    const release = state.hold('bank_read');
    expect(await mountSpaceBase(page, { tab: 'memory', tier: 'mid' })).toBe(true);
    await expect(frame.locator('.hm-archive-shelf-reader')).toContainText('Loading activeContext.md');
    expect(await mountSpaceBase(page, { spaceId: 'second-space', tab: 'memory' })).toBe(true);
    release();
    await expect(page.locator('[data-space-base]')).toHaveAttribute('data-space-base', 'second-space');
    await expect(page.locator('.hm-archive-shelf-reader')).toHaveCount(0);
    await expect(page.locator('[data-space-base]')).not.toContainText('Multi-currency invoicing');
    expect(state.errors).toEqual([]);
});

test('choosing a file while another read is loading waits for it, shows no false error and keeps the rows enabled', async ({ page }) => {
    const state = await open(page);
    state.bank = { 'activeContext.md': '# Current focus\n\nRead this first.', 'progress.md': '# Progress\n\n- Shipped.' };
    // The first file opens on arrival and its read is held: the read action is busy.
    const release = state.hold('bank_read');
    expect(await mountSpaceBase(page, { tab: 'memory', tier: 'mid' })).toBe(true);
    const reader = page.locator('.hm-archive-shelf-reader');
    await expect(reader).toContainText('Loading activeContext.md');
    const other = page.locator('[data-mid-file="progress.md"]');
    await other.click();
    await expect(reader).toContainText('Loading progress.md');
    await expect(other).toBeEnabled();
    await expect(other).toBeFocused();
    await expect(other).toHaveAttribute('aria-current', 'true');
    release();
    await expect(reader.getByRole('heading', { name: 'Progress', exact: true })).toBeVisible();
    await expect(reader).not.toContainText('Couldn’t read progress.md');
    await expect(reader).not.toContainText('Read this first.');
    expect(state.errors).toEqual([]);
});

test('refresh keeps the open MID file and expanded Settings tree mounted', async ({ page }) => {
    const state = await open(page);
    state.bank = {
        'activeContext.md': '# Current focus\n\nRead this first.',
        'progress.md': '# Progress\n\n- Shipped.',
    };
    expect(await mountSpaceBase(page, { tab: 'memory', tier: 'mid', memoryComposition: true })).toBe(true);
    const frame = page.locator('[data-space-base]');
    // The file to start from is open on arrival.
    const drawer = frame.locator('.hm-archive-shelf-reader');
    await expect(drawer.getByRole('heading', { name: 'Current focus' })).toBeVisible();
    const date = drawer.locator('.hm-mid-reader-meta span');
    await expect(date).toHaveAttribute('title', '2026-10-11 08:14:00+00:00');
    const releaseDrawerRefresh = state.hold('bank_list');
    const releaseFileRead = state.hold('bank_read');
    const drawerRefresh = page.evaluate(() => window.__spaceBaseController.refresh());
    await expect(frame).toContainText('Refreshing Memory Bank files…');
    await expect(drawer).toBeVisible();
    await expect(drawer.getByRole('heading', { name: 'Current focus' })).toBeVisible();
    await expect(date).toHaveAttribute('title', '2026-10-11 08:14:00+00:00');
    const listedDate = '2026-10-12T08:14:00Z';
    const readDate = '2026-10-13T08:14:00Z';
    state.responses.bank_list = { status: 'ok', files: [
        { filename: 'activeContext.md', size: 24, last_modified: listedDate },
        { filename: 'progress.md', size: 20 },
    ] };
    state.responses.bank_read = { status: 'ok', filename: 'activeContext.md',
        content: '# Current focus\n\nRefreshed content.', last_modified: readDate };
    releaseDrawerRefresh();
    await drawerRefresh;
    await expect(frame.locator('[data-mid-file="activeContext.md"] [title]')).toHaveAttribute('title', listedDate);
    await expect.poll(() => state.tools().filter(tool => tool === 'bank_read').length).toBe(2);
    await expect(drawer).toBeVisible();
    await expect(drawer).toContainText('Read this first.');
    await expect(drawer).not.toContainText('Refreshed content.');
    await expect(date).toHaveAttribute('title', '2026-10-11 08:14:00+00:00');
    releaseFileRead();
    await expect(drawer.getByRole('heading', { name: 'Current focus' })).toBeVisible();
    await expect(drawer).toContainText('Refreshed content.');
    await expect(date).toHaveAttribute('title', readDate);
    delete state.responses.bank_list;
    delete state.responses.bank_read;

    await page.getByRole('button', { name: 'See files tree' }).click();
    const tree = page.getByRole('tree', { name: 'Memory Bank structure' });
    await expect(tree.getByRole('treeitem')).toHaveCount(2);
    await expect(tree.locator('[role="treeitem"][aria-expanded]')).toHaveCount(1);
    const active = tree.locator('[data-slot="tree-item-row"]').filter({ hasText: 'activeContext.md' }).locator('xpath=ancestor::*[@role="treeitem"][1]');
    await expect(active).toHaveAttribute('aria-expanded', 'true');
    const releaseTreeRefresh = state.hold('bank_list');
    const treeRefresh = page.evaluate(() => window.__spaceBaseController.refresh());
    await expect(frame).toContainText('Refreshing Memory Bank files…');
    await expect(tree).toBeVisible();
    await expect(active).toHaveAttribute('aria-expanded', 'true');
    releaseTreeRefresh();
    await treeRefresh;
    await expect(active).toHaveAttribute('aria-expanded', 'true');

    // Search found no existing late-focus assertion. The request belongs to
    // the Settings visit and is discarded when the user leaves before load.
    await page.evaluate(() => window.__spaceBaseController.select('memory', 'mid'));
    await expect(frame.locator('[data-mid-reader]')).toBeVisible();
    const releaseUnfinishedTree = state.hold('bank_list');
    await frame.getByRole('button', { name: 'See files tree' }).click();
    await expect(frame).toContainText('Loading Memory Bank files…');
    await page.evaluate(() => window.__spaceBaseController.select('memory', 'short'));
    releaseUnfinishedTree();
    await page.getByRole('tab', { name: 'Settings', exact: true }).click();
    await expect(tree.getByRole('treeitem')).toHaveCount(2);
    await expect(page.locator('#hmSpaceMidBankTree')).not.toBeFocused();
    expect(state.errors).toEqual([]);
});

test('prototype-named additional files remain ordinary readable files', async ({ page }) => {
    const state = await open(page);
    state.bank = Object.assign(Object.create(null), {
        constructor: '# Constructor\n\nText.',
        hasOwnProperty: '# Own property\n\nText.',
        toString: '# String\n\nText.',
    });
    expect(await mountSpaceBase(page, { tab: 'memory', tier: 'mid' })).toBe(true);
    const frame = page.locator('[data-space-base]');
    await expect(frame.locator('[data-mid-file]')).toHaveCount(3);
    const opener = frame.locator('[data-mid-file="constructor"]');
    await opener.click();
    const drawer = frame.locator('.hm-archive-shelf-reader');
    await expect(drawer.getByRole('heading', { name: 'constructor', exact: true })).toBeVisible();
    await expect(drawer.getByRole('heading', { name: 'Constructor', exact: true })).toBeVisible();
    await expect(drawer).not.toContainText('Built on');
    expect(state.errors).toEqual([]);
});

for (const rendering of RENDERINGS.slice(0, 3)) for (const theme of ['light', 'dark']) {
    test(`MID reader and Settings tree actual build ${rendering.name} ${theme}`, async ({ page }, info) => {
        await page.setViewportSize(rendering);
        await page.addInitScript(theme => localStorage.setItem('hivemind.portal.theme', theme), theme);
        const state = await open(page);
        const beforeMid = state.tools().length;
        state.bank = {
            'activeContext.md': '# Current focus\n\nRead this first.\n\n## Context\n\nThis is the second level.\n\n### Details\n\nThis is the third level.\n\n- First list item.\n- Second list item.\n\n| Source | Purpose |\n| --- | --- |\n| bank_list | File metadata |\n\n' + 'The page scrolls through the whole file.\n\n'.repeat(60),
            'progress.md': '# Progress\n\n- Work shipped.',
            'projectbrief.md': '# Project\n\nGoals.',
            'productContext.md': '# Product\n\nContext.',
            'systemPatterns.md': '# Patterns\n\nArchitecture.',
            'techContext.md': '# Technology\n\nRuntime.',
            'decisions.md': '# Additional\n\nCustom context.',
        };
        // The file to start from opens beside the list on arrival: its read is held to check the loading state.
        const releaseRead = state.hold('bank_read');
        expect(await mountSpaceBase(page, { tab: 'memory', tier: 'mid', memoryComposition: true })).toBe(true);
        const frame = page.locator('[data-space-base]');
        const mid = frame.locator('[data-mid-reader]');
        const reader = mid.locator('.hm-archive-shelf-reader');
        await expect(frame.locator('.hm-space-memory .hm-space-toolbar')).toContainText(/Last SHORT → MID ·/);
        await expect(frame.getByRole('tab', { name: 'Mid', exact: true })).toHaveAttribute('aria-selected', 'true');
        await expect(frame).not.toContainText('Mid isn’t available here yet');
        await expect(mid.locator('[data-mid-group] strong')).toHaveText(['Current focus', 'Progress', 'Foundation', 'Other files']);
        // The badge shows in the list and, with activeContext.md open, in the reader head.
        await expect(mid.locator('[data-mid-file]').getByText('Start here')).toHaveCount(1);
        await expect(mid.locator('.hm-mid-reader-head').getByText('Start here')).toHaveCount(1);
        await expect(mid.locator('.hm-space-mid-end')).toHaveText('Existing files change when needed.');
        await expect(mid.getByRole('table', { name: 'Memory Bank files' }).locator('[data-slot="table-head"]')).toHaveText(['File', 'Size', 'Updated']);
        await expect(mid.locator('[data-mid-file]')).toHaveCount(7);
        await expect(mid.locator('[data-mid-file="activeContext.md"]')).toHaveAttribute('aria-current', 'true');
        await expect(mid.locator('[data-mid-file][aria-current="true"]')).toHaveCount(1);
        await expect(page.getByRole('dialog')).toHaveCount(0);
        // The read states of the reader: loading first (checked here), ready after the held read is released.
        await expect(reader).toContainText('Loading activeContext.md');
        expect(await spaceContrast(page, '.hm-archive-shelf-reader')).toMatchObject({ failures: [] });
        await capture1516Viewport(page, info, `1516-mid-reader-loading-${rendering.name}-${theme}`, '.hm-archive-shelf');
        releaseRead();
        await expect(reader.getByRole('heading', { name: 'Current focus' })).toBeVisible();
        expect(await spaceContrast(page, '[data-mid-reader]')).toEqual({ failures: [], samples: expect.any(Number) });
        expect(await smallTouchTargets(page, '[data-mid-reader] button')).toEqual([]);
        expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
        // The shelf: two columns beside each other above 900px, stacked at 900px and below; it reaches the bottom of
        // the window and the list stays in view under the Portal top bar while the page scrolls through the open file.
        const shelf = mid.locator('.hm-archive-shelf');
        const listBox = await mid.locator('.hm-archive-shelf-list').boundingBox();
        const readerBox = await reader.boundingBox();
        if (rendering.width > 900) {
            expect(readerBox.x).toBeGreaterThanOrEqual(listBox.x + listBox.width - 1);
            expect(listBox.width / (listBox.width + readerBox.width)).toBeCloseTo(0.4, 1);
            await expect(mid.locator('.hm-archive-shelf-list')).toHaveCSS('position', 'sticky');
        } else {
            expect(readerBox.y).toBeGreaterThanOrEqual(listBox.y + listBox.height - 1);
            await expect(mid.locator('.hm-archive-shelf-list')).toHaveCSS('position', 'static');
        }
        expect(await shelf.evaluate(node => node.getBoundingClientRect().top + window.scrollY + node.getBoundingClientRect().height))
            .toBeGreaterThanOrEqual(rendering.height - 1);
        const activeRowHeight = await mid.locator('[data-mid-file="activeContext.md"]').evaluate(node => node.getBoundingClientRect().height);
        expect(activeRowHeight).toBeGreaterThanOrEqual(44);
        await compareDashboardDesignSystem(page, `1516-mid-${rendering.name}-${theme}`, null,
            { scope: '[data-mid-reader] .hm-coss', minimum: 5, screen: 'space' });
        await capture1516(page, info, `1516-mid-${rendering.name}-${theme}`);
        await capture1516Viewport(page, info, `1516-mid-proof-build-${rendering.name}-${theme}`, '.hm-space-memory');

        const firstRow = mid.locator('[data-mid-file="activeContext.md"]');
        // The ready state: the file's head, "Built on" and its Markdown, in place beside the list.
        await expect(reader).toContainText('Memory Bank file');
        await expect(reader).toContainText(/Updated .+ ago/);
        await expect(reader.locator('.hm-space-mid-built-on')).toHaveText('Built on projectbrief.md and the three context files');
        await expect(reader.locator('[data-document-content] h1')).toHaveCSS('font-size', '24px');
        await expect(reader.locator('[data-document-content] h2')).toHaveCSS('font-size', '20px');
        await expect(reader.locator('[data-document-content] h3')).toHaveCSS('font-size', '16px');
        await expect(reader.locator('[data-document-content] h3')).toHaveCSS('font-weight', '500');
        await expect(reader.locator('[data-document-content] h1')).toHaveCSS('margin-top', '0px');
        await expect(reader.locator('[data-document-content] h2')).toHaveCSS('margin-top', '12px');
        await expect(reader.locator('[data-document-content] h3')).toHaveCSS('margin-top', '12px');
        expect(await reader.locator('[data-document-content] h3').evaluate(node => parseFloat(getComputedStyle(node).lineHeight))).toBeCloseTo(20.8, 1);
        await expect(reader.locator('[data-document-content] ul')).toHaveCSS('padding-left', '24px');
        await expect(reader.locator('[data-document-content] li')).toHaveText(['First list item.', 'Second list item.']);
        await expect(reader.locator('[data-document-content] th').first()).toHaveCSS('padding', '4px 8px');
        await expect(reader.locator('[data-document-content] td').first()).toHaveCSS('padding', '4px 8px');
        await expect(reader.locator('[data-document-content] table')).toHaveCSS('display', 'table');
        const expectedDivider = await resolvedColor(page, '--hm-space-mid-divider');
        await expect(reader.locator('[data-document-content] table th').first()).toHaveCSS('border-top-color', expectedDivider);
        await expect(reader.locator('[data-document-content] table td').first()).toHaveCSS('border-top-color', expectedDivider);
        await expect(reader.locator('.hm-space-mid-built-on')).toHaveCSS('border-bottom-color', await resolvedColor(page, '--hm-space-mid-divider-soft'));
        await expect(frame.locator('.hm-space-mid-end')).toHaveCSS('font-size', '12px');
        const builtOnColors = await reader.evaluate(node => ({
            label: getComputedStyle(node.querySelector('.hm-space-mid-built-on > span')).color,
            value: getComputedStyle(node.querySelector('.hm-space-mid-built-on')).color,
        }));
        expect(builtOnColors.label).not.toBe(builtOnColors.value);
        expect(await spaceContrast(page, '.hm-archive-shelf-reader')).toMatchObject({ failures: [] });
        expect(await smallTouchTargets(page, '.hm-archive-shelf-reader button')).toEqual([]);
        // The page scrolls through the open file, not the reader: the list stays in view under the Portal top bar.
        const pageHeight = await page.evaluate(() => document.scrollingElement.scrollHeight);
        expect(pageHeight).toBeGreaterThan(rendering.height);
        expect((await reader.boundingBox()).height).toBeGreaterThan(rendering.height);
        if (rendering.width > 900) {
            const covered = await shelf.evaluate(node => parseFloat(node.style.getPropertyValue('--hm-archive-shelf-covered')) || 0);
            // The measure found the Portal's sticky top bar, and the shelf starts below the top of the page.
            expect(covered).toBeGreaterThan(0);
            expect(parseFloat(await shelf.evaluate(node => node.style.getPropertyValue('--hm-archive-shelf-top')))).toBeGreaterThan(covered);
            const shelfTop = await shelf.evaluate(node => node.getBoundingClientRect().top + window.scrollY);
            await page.evaluate(top => window.scrollTo(0, top + 300), shelfTop);
            await expect.poll(() => mid.locator('.hm-archive-shelf-list').evaluate(node => Math.round(node.getBoundingClientRect().top))).toBe(covered);
            await page.evaluate(() => window.scrollTo(0, 0));
        }
        await compareDashboardDesignSystem(page, `1516-mid-reader-ready-${rendering.name}-${theme}`, null,
            { scope: '.hm-archive-shelf-reader .hm-coss', minimum: 0, screen: 'space' });
        await capture1516Viewport(page, info, `1516-mid-reader-ready-${rendering.name}-${theme}`, '.hm-archive-shelf');

        // The error state of a file read, with its retry, beside the list.
        state.responses.bank_read = { status: 'error', message: 'Synthetic read failure' };
        const secondRow = mid.locator('[data-mid-file="progress.md"]');
        await secondRow.click();
        await expect(secondRow).toHaveAttribute('aria-current', 'true');
        await expect(firstRow).not.toHaveAttribute('aria-current');
        await expect(reader.getByText('Couldn’t read progress.md')).toBeVisible();
        expect(await spaceContrast(page, '.hm-archive-shelf-reader')).toMatchObject({ failures: [] });
        expect(await smallTouchTargets(page, '.hm-archive-shelf-reader button')).toEqual([]);
        await compareDashboardDesignSystem(page, `1516-mid-reader-error-${rendering.name}-${theme}`, null,
            { scope: '.hm-archive-shelf-reader .hm-coss', minimum: 1, screen: 'space' });
        await capture1516Viewport(page, info, `1516-mid-reader-error-${rendering.name}-${theme}`, '.hm-archive-shelf');
        delete state.responses.bank_read;
        await reader.getByRole('button', { name: 'Retry' }).click();
        await expect(reader.getByRole('heading', { name: 'Progress', exact: true })).toBeVisible();
        await firstRow.click();
        await expect(reader.getByRole('heading', { name: 'Current focus' })).toBeVisible();

        await frame.getByRole('button', { name: 'See files tree' }).click();
        const tree = frame.getByRole('tree', { name: 'Memory Bank structure' });
        await expect(tree.getByRole('treeitem')).toHaveCount(7);
        await expect(tree.locator('[role="treeitem"][aria-expanded]')).toHaveCount(3);
        await expect(frame.locator('#hmSpaceMidBankTree')).toBeFocused();
        const treeGeometry = await frame.locator('.hm-space-mid-tree-layout').evaluate(layout => {
            const container = layout.getBoundingClientRect(), card = layout.firstElementChild.getBoundingClientRect();
            return { containerX: container.x, containerWidth: container.width, cardX: card.x };
        });
        if (rendering.width > 900) expect(treeGeometry.cardX).toBeGreaterThan(treeGeometry.containerX + treeGeometry.containerWidth / 2);
        else expect(Math.abs(treeGeometry.cardX - treeGeometry.containerX)).toBeLessThanOrEqual(1);
        await capture1516Viewport(page, info, `1516-tree-proof-build-${rendering.name}-${theme}`, '#hmSpaceMidBankTree');
        expect(await spaceContrast(page, '[role="tree"]')).toMatchObject({ failures: [] });
        expect(await smallTouchTargets(page, '[role="tree"] [data-slot="tree-item-row"]')).toEqual([]);
        await compareDashboardDesignSystem(page, `1516-tree-${rendering.name}-${theme}`, null,
            { scope: '[data-space-base] [data-slot]', minimum: 5, screen: 'space' });
        await capture1516(page, info, `1516-tree-${rendering.name}-${theme}`);
        expect(state.tools().filter(tool => tool === 'bank_list')).toHaveLength(2);
        expect(state.tools().filter(tool => tool === 'bank_read')).toHaveLength(4);
        expect(state.tools().slice(beforeMid).filter(tool => !['space_info', 'bank_list', 'bank_read', 'system_whoami', 'space_list', 'space_rules'].includes(tool))).toEqual([]);
        expect(state.errors).toEqual([]);
    });
}
