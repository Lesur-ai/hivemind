// #781 compact Space frame and joint SHORT/MID reading on the real admin bundle.
// Contract: DESIGN/hivemind/ADMIN_CONSOLE_DESIGN.md §17.10; PLAN-781.
import { test, expect } from '@playwright/test';
import fs from 'node:fs';
import path from 'node:path';
import { serveSpace, ORIGIN, RENDERINGS, READ_ONLY_ALLOWLIST, HOSTILE, LONG_NAME, notes, spaceContrast } from './fixtures/space-frame-781.mjs';
import { PORTAL_BOOTSTRAP, REACT_ENTRY, smallTouchTargets } from './fixtures/portal-entry.mjs';

// #1520 preserves this complete legacy-renderer oracle on the legacy entry.
// React composition equivalents: SV-BASE/ACTIVITY/SHORT/MID/LONG/SETTINGS and SWITCH.
test.skip(REACT_ENTRY, 'Legacy Space renderer; selected React route uses the accepted Space V2 module suites');
import { compareDashboardDesignSystem } from './fixtures/dashboard-design-system.mjs';
import { FACET, MEMORY_BAR, NOTE, expectSpaceDetailsClosed, openSpaceDetails, selectShortCategory, shortCategory, tierToggle } from './fixtures/space-hooks.mjs';

const JOINT_ENTRY = ['space_info', 'live_read', 'bank_list', 'bank_read'];

async function open(page, rendering, route, options = {}) {
    await page.setViewportSize({ width: rendering.width, height: rendering.height });
    const state = await serveSpace(page, options);
    await page.goto(`${ORIGIN}/#/spaces/${options.spaceId || 'billing-api'}/${route}`);
    await expect(page.locator('html')).toHaveAttribute('data-hm-bootstrap', PORTAL_BOOTSTRAP);
    await expect(page.locator('#loginOverlay')).toHaveCSS('opacity', '0');
    await expect(page.locator('#sdBankMarkdown h1')).toHaveCount(1);
    await expect(page.locator(`#sdShortBody ${NOTE}`).first()).toBeAttached();
    await page.evaluate(() => document.fonts.ready);
    return state;
}

async function capture(page, info, name) {
    const file = info.outputPath(`${name}.png`);
    await page.screenshot({ path: file });
    if (process.env.HIVEMIND_QA1352_DIR) {
        fs.mkdirSync(process.env.HIVEMIND_QA1352_DIR, { recursive: true });
        fs.copyFileSync(file, path.join(process.env.HIVEMIND_QA1352_DIR, `${name}.png`));
    }
    await info.attach(name, { path: file, contentType: 'image/png' });
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1), `${name}: no horizontal page overflow`).toBe(true);
}

const top = (page, selector) => page.locator(selector).first().evaluate(node => node.getBoundingClientRect().top);
const memoryTools = state => state.tools().filter(tool => tool !== 'system_whoami');

for (const rendering of RENDERINGS.slice(0, 3)) {
    test(`626 automatic consolidation policy and trigger ${rendering.name}`, async ({ page }, info) => {
        const state = await open(page, rendering, 'memory/short', { automaticConsolidation: {
            threshold: 50, source: 'instance', state: 'waiting', reason: 'below_threshold',
            last_check: { checked_at: '2026-10-28T10:00:00Z', pending_notes: 49 },
        } });
        const theme = process.env.HIVEMIND_QA626_THEME || 'light';
        if (REACT_ENTRY) {
            const control = page.getByRole('button', { name: 'Dark theme', exact: true });
            if (await control.getAttribute('aria-pressed') !== String(theme === 'dark')) await control.click();
            await expect(page.locator('html')).toHaveAttribute('data-hm-theme', theme);
        }
        const panel = page.locator('#sdShortPanel');
        await expect(panel).toContainText('Threshold: 50 eligible notes · Instance default');
        await expect(panel).toContainText('49 pending notes (eligibility not evaluated)');
        await expect(panel).toContainText('Last eligibility check');
        const refresh = async policy => {
            state.automaticConsolidation = policy;
            await page.locator('#portalRefresh').click();
            await expect(page.locator('#portalRefresh')).toBeEnabled();
        };
        await refresh({ threshold: 75, source: 'space', state: 'running', reason: 'note_threshold' });
        await expect(panel).toContainText('Automatic consolidation running');
        await expect(panel).toContainText('75 eligible notes · Space override');
        await expect(panel).not.toContainText('Last eligibility check');
        await expect(panel.getByRole('button', { name: 'Start a consolidation' })).toBeEnabled();
        await capture(page, info, `626-running-${rendering.name}-${theme}`);
        if (REACT_ENTRY) await compareDashboardDesignSystem(page, `626-running-${rendering.name}`, null,
            { scope: '#sdShortPanel .hm-coss', minimum: 5, screen: 'space', outputDir: process.env.HIVEMIND_QA626_DS_DIR });
        for (const policy of [
            { threshold: 0, source: 'space', state: 'disabled', reason: 'disabled_by_policy' },
            { threshold: 75, source: 'space', state: 'queued', reason: 'note_threshold' },
            { threshold: null, source: null, state: 'not_applicable', reason: 'native_maintenance_unqualified' },
            { threshold: null, source: null, state: 'blocked', reason: 'automatic_state_invalid' },
            { threshold: 50, source: 'instance', state: 'blocked', reason: 'automatic_run_needs_attention' },
        ]) {
            await refresh(policy);
            const expected = policy.state === 'disabled' ? 'Automatic consolidation disabled'
                : policy.state === 'queued' ? 'Automatic consolidation queued'
                : policy.state === 'not_applicable' ? 'Automatic consolidation unavailable' : 'Automatic consolidation needs attention';
            await expect(panel).toContainText(expected);
            await expect(panel.getByRole('button', { name: 'Start a consolidation' })).toBeEnabled();
        }
        await expect(panel).toContainText('apply manual compaction');
        await expect(panel).toContainText('global consolidation that processes notes without a maintenance error');
        await capture(page, info, `626-paused-${rendering.name}-${theme}`);
        if (REACT_ENTRY) await compareDashboardDesignSystem(page, `626-paused-${rendering.name}`, null,
            { scope: '#sdShortPanel .hm-coss', minimum: 5, screen: 'space', outputDir: process.env.HIVEMIND_QA626_DS_DIR });
        state.responses = { space_info: { status: 'error', message: 'Synthetic metadata failure' } };
        await page.locator('#portalRefresh').click();
        await expect(panel).toContainText('Automatic consolidation status could not be refreshed');
        await expect(panel).toContainText('Showing the last known setting');
        await expect(panel).toContainText('Threshold: 50 eligible notes');
        const job = { job_id: 'consol_626_automatic', space_id: 'billing-api', status: 'running',
            agent: '', scope_label: 'All agents', requested_by: 'automatic', queue_position: 1,
            trigger: { kind: 'note_threshold', threshold: 50, source: 'instance', eligible_notes: 52 },
            progress: { phase: 'batch_running', notes_total: 52, notes_done: 2, batch_size: 2, batches_total: 26, batches_done: 1 },
        };
        state.lane = { space_id: 'billing-api', lane_state: 'running', running_job: job, queued_jobs: [], latest_jobs: [job], queued_count: 0 };
        state.responses = { bank_consolidation_status: job };
        await page.evaluate(() => { location.hash = '#/spaces/billing-api/consolidation'; });
        const details = page.locator('[data-action="consol-job"][data-job-id="consol_626_automatic"]').first();
        await details.focus(); await page.keyboard.press('Enter');
        await expect(page.locator('#consolJobSnapshot')).toContainText('52 eligible notes · threshold 50 (instance default)');
        await expect(page.locator('#consolJobSnapshot')).toContainText('Automatic consolidation');
        await capture(page, info, `626-job-${rendering.name}-${theme}`);
        await page.keyboard.press('Escape');
        expect(state.calls.filter(call => call.tool === 'space_auto_consolidation' || call.tool === 'bank_consolidate')).toEqual([]);
        expect(state.errors).toEqual([]); expect(state.unexpected).toEqual([]);
    });
}

for (const rendering of RENDERINGS) {
    for (const tier of ['short', 'mid']) {
        test(`${rendering.name} ${tier}: compact frame and reading start in the first screen`, async ({ browser }, info) => {
            const page = await browser.newPage({ deviceScaleFactor: rendering.deviceScaleFactor || 1 });
            const state = await open(page, rendering, `memory/${tier}`);
            const heading = page.getByRole('heading', { level: 1, name: 'Space billing-api', exact: true });
            await expect(heading).toHaveText('billing-api');
            await expect(page.getByRole('navigation', { name: 'Breadcrumb' }).getByRole('link', { name: 'Spaces' })).toHaveAttribute('href', '#/spaces');
            await expect(page.locator('#sdFrameCounts')).toHaveText('412 notes · 3 bank files');
            await expectSpaceDetailsClosed(page);
            expect(memoryTools(state), 'one joint Memory read, no other section').toEqual(JOINT_ENTRY);

            const joint = await page.locator(MEMORY_BAR).isHidden();
            if (rendering.width >= 1024) expect(joint, 'desktop shows both panels').toBe(true);
            if (joint) {
                const shortBox = await page.locator('#sdShortPanel').boundingBox(), midBox = await page.locator('#sdMidPanel').boundingBox();
                expect(midBox.x).toBeGreaterThan(shortBox.x + shortBox.width - 1);
                await expect(page.locator('#sdShortPanel')).toBeVisible();
                await expect(page.locator('#sdMidPanel')).toBeVisible();
                await expect(page.locator('#sdShortFilters')).toBeVisible();
            } else {
                await expect(page.locator(tier === 'short' ? '#sdShortPanel' : '#sdMidPanel')).toBeVisible();
                await expect(page.locator(tier === 'short' ? '#sdMidPanel' : '#sdShortPanel')).toBeHidden();
                await expect(tierToggle(page, tier)).toHaveAttribute('aria-pressed', 'true');
            }
            const viewportHeight = rendering.height;
            if (joint || tier === 'short') expect(await top(page, `#sdShortBody ${NOTE}`), 'first SHORT note starts in the first screen').toBeLessThan(viewportHeight - 24);
            if (joint || tier === 'mid') expect(await top(page, '#sdBankMarkdown'), 'MID Markdown starts in the first screen').toBeLessThan(viewportHeight - 4);
            expect(state.errors).toEqual([]);
            expect(state.unexpected).toEqual([]);
            await capture(page, info, `after-${rendering.name}-${tier}`);
            await page.close();
        });
    }
}

test('narrow switch and filters disclosure are keyboard operable and never read', async ({ page }, info) => {
    const long = `# Active context\n\n${'- A long reading line\n'.repeat(120)}`;
    const state = await open(page, RENDERINGS[2], 'memory/short', { bank: { 'activeContext.md': long, 'progress.md': '# Progress\n' } });
    const before = state.calls.length;
    const mid = page.getByRole('button', { name: 'MID Memory Bank', exact: true });
    await mid.focus(); await page.keyboard.press('Enter');
    await expect(mid).toBeFocused();
    await expect(mid).toHaveAttribute('aria-pressed', 'true');
    await expect(page.locator('#sdMidPanel')).toBeVisible();
    await expect(page.locator('#sdShortPanel')).toBeHidden();
    await expect(page).toHaveURL(/#\/spaces\/billing-api\/memory\/mid$/);
    await page.locator('#sdBankPreview').evaluate(node => { node.scrollTop = 240; });
    const short = page.getByRole('button', { name: 'SHORT Live notes', exact: true });
    await short.focus(); await page.keyboard.press(' ');
    await expect(page.locator('#sdShortPanel')).toBeVisible();
    await mid.click(); await short.click();
    await mid.click();
    expect(await page.locator('#sdBankPreview').evaluate(node => node.scrollTop), 'the reader keeps its position across switches').toBe(240);
    await short.click();
    const toggle = page.getByRole('button', { name: /^Filters/ });
    await expect(toggle).toHaveAttribute('aria-expanded', 'false');
    await expect(page.locator('#sdShortFilters')).toBeHidden();
    await toggle.focus(); await page.keyboard.press('Enter');
    await expect(toggle).toHaveAttribute('aria-expanded', 'true');
    await expect(shortCategory(page)).toBeVisible();
    await capture(page, info, 'mobile-filters-open');
    expect(state.calls.length, 'switching and disclosure perform no read').toBe(before);
    await selectShortCategory(page, 'decision');
    await page.getByRole('button', { name: 'Apply filters' }).click();
    await expect.poll(() => state.calls.length).toBe(before + 1);
    expect(state.calls.at(-1)).toMatchObject({ tool: 'live_read', arguments: { category: 'decision' } });
    await expect(toggle).toHaveAccessibleName('Filters 1');
});

test('desktop facets count returned notes, apply SHORT-only filters and keep the MID reader', async ({ page }, info) => {
    const state = await open(page, RENDERINGS[0], 'memory/short');
    const facets = page.locator('#sdShortFacets');
    await expect(facets).toContainText('Counts cover the 12 returned notes · partial: more notes match these filters.');
    const agent = facets.getByRole('button', { name: /codex-billing\s*3/ });
    await expect(agent).toHaveAttribute('aria-pressed', 'false');
    const reader = page.locator('#sdBankPreview');
    await reader.evaluate(node => { node.scrollTop = 0; });
    const before = state.calls.length;
    await agent.click();
    await expect(facets.getByRole('button', { name: /codex-billing\s*3/ })).toHaveAttribute('aria-pressed', 'true');
    await expect.poll(() => state.tools().slice(before)).toEqual(['live_read']);
    expect(state.calls.at(-1).arguments.agent).toBe('codex-billing');
    await expect(page.locator('#sdShortAgent')).toHaveValue('codex-billing');
    await expect(page.locator(`#sdShortBody ${NOTE}`)).toHaveCount(3);
    await expect(page.locator('#sdBankMarkdown h1')).toHaveText('Active context');
    await capture(page, info, 'desktop-agent-facet');
    await facets.getByRole('button', { name: /codex-billing\s*3/ }).click();
    await expect.poll(() => state.calls.at(-1).arguments.agent).toBe('');
});

test('shell Refresh rereads both panels; same-name MID content updates keep selection and position', async ({ page }) => {
    const state = await open(page, RENDERINGS[0], 'memory/mid');
    await page.getByRole('tab', { name: 'progress.md' }).click();
    await expect(page.locator('#sdBankMarkdown h1')).toHaveText('Progress');
    state.bank['progress.md'] = `# Progress\n\n${'- Long reading line\n'.repeat(80)}`;
    await page.locator('#portalRefresh').click();
    await expect(page.locator('#sdBankMarkdown li')).toHaveCount(80);
    const reader = page.locator('#sdBankPreview');
    await reader.evaluate(node => { node.scrollTop = 300; });
    state.bank['progress.md'] = `# Progress\n\n${'- Updated reading line\n'.repeat(80)}`;
    const before = state.calls.length;
    await page.locator('#portalRefresh').click();
    await expect(page.locator('#sdBankMarkdown li').first()).toHaveText('Updated reading line');
    expect(state.tools().slice(before).sort()).toEqual(['bank_list', 'bank_read', 'live_read', 'space_info']);
    expect(state.calls.filter(call => call.tool === 'bank_read').at(-1).arguments.filename).toBe('progress.md');
    await expect(page.getByRole('tab', { name: 'progress.md' })).toHaveAttribute('aria-selected', 'true');
    expect(await reader.evaluate(node => node.scrollTop)).toBe(300);
});

test('late responses after a route change do not paint, and Memory reads stay inside Memory', async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    const state = await serveSpace(page);
    const release = state.hold('live_read');
    await page.goto(`${ORIGIN}/#/spaces/billing-api/memory/short`);
    await expect.poll(() => state.tools()).toContain('live_read');
    await page.getByRole('tab', { name: 'Rules', exact: true }).click();
    await expect(page.locator('#sdRulesPanel')).toBeVisible();
    const before = state.calls.length;
    release();
    await page.waitForTimeout(200);
    await expect(page.locator('#sdShortBody')).toHaveCount(0);
    expect(state.calls.length).toBe(before);
    expect(state.tools()).not.toContain('graph_status');
    expect(state.errors).toEqual([]);
});

test('read-only session keeps the frame and joint reading inside the allowlist without actions', async ({ page }, info) => {
    const state = await open(page, RENDERINGS[0], 'memory/short', { permissions: ['read'],
        automaticConsolidation: { threshold: 50, source: 'instance', state: 'waiting', reason: 'below_threshold' } });
    await expect(page.locator('#sdShortPanel')).toContainText('Threshold: 50 eligible notes · Instance default');
    await expect(page.locator('#portalReadOnlyBadge')).toBeVisible();
    await expect(page.getByRole('tablist', { name: 'Space sections' }).getByRole('tab')).toHaveText(['Memory', 'Long memory', 'Documents', 'Rules']);
    for (const action of ['sd-confirm-consolidate', 'sd-compact-dry', 'sd-confirm-graph-push']) {
        await expect(page.locator(`[data-action="${action}"]`)).toHaveCount(0);
    }
    await page.locator('#sdShortFacets').getByRole('button', { name: /claude-review/ }).click();
    await expect.poll(() => state.calls.at(-1).arguments.agent).toBe('claude-review');
    expect(state.refusals).toEqual([]);
    for (const tool of state.tools()) expect(READ_ONLY_ALLOWLIST.has(tool), tool).toBe(true);
    await capture(page, info, 'read-only-desktop');
});

for (const label of ['resync_required', 'unsafe', 'surprise_state']) {
    test(`${label}: fail-closed state stays visible outside the closed details`, async ({ page }, info) => {
        await open(page, RENDERINGS[2], 'memory/short', { hive: label });
        await expectSpaceDetailsClosed(page);
        const alert = page.locator('#sdFrameAlert [role="alert"]');
        await expect(alert).toBeVisible();
        expect(await alert.evaluate(node => !!node.closest('details'))).toBe(false);
        await expect(page.locator('#sdFrameStatus')).toContainText(/fail-closed|surprise_state/);
        await capture(page, info, `fail-closed-${label}`);
    });
}

test('long names and hostile note values stay literal without overflow at every width', async ({ browser }, info) => {
    for (const rendering of RENDERINGS) {
        const page = await browser.newPage({ deviceScaleFactor: rendering.deviceScaleFactor || 1 });
        const hostile = notes(4).map((note, index) => ({ ...note, agent: index ? note.agent : HOSTILE, content: index === 2 ? HOSTILE : note.content, tags: [HOSTILE] }));
        const state = await open(page, rendering, 'memory/short', { spaceId: LONG_NAME, notes: hostile, description: HOSTILE });
        await expect(page.getByRole('heading', { level: 1, name: `Space ${LONG_NAME}`, exact: true })).toHaveText(LONG_NAME);
        await openSpaceDetails(page);
        await expect(page.locator('#sdFrameDetails')).toContainText(HOSTILE);
        expect(await page.evaluate(() => window.__portal781Xss)).toBeUndefined();
        expect(state.errors).toEqual([]);
        await capture(page, info, `long-hostile-${rendering.name}`);
        await page.close();
    }
});

test('mobile menu band exposes a visible menu button and the existing drawer', async ({ page }, info) => {
    await open(page, RENDERINGS[2], 'memory/short');
    if (REACT_ENTRY) {
        // The React document's DS Drawer is a body portal, not #sidebar's
        // legacy mobile band. Keep the legacy assertions intact below.
        const toggle = page.locator('#sidebarMenuToggle button');
        expect(await smallTouchTargets(page, '#sidebarMenuToggle button')).toEqual([]);
        await toggle.focus(); await page.keyboard.press('Enter');
        const drawer = page.getByRole('dialog', { name: 'Primary' });
        await expect(drawer).toBeVisible();
        await expect(toggle).toHaveAttribute('aria-expanded', 'true');
        await expect(drawer.locator('a[data-nav="spaces"]')).toBeVisible();
        await capture(page, info, 'mobile-drawer-open-react');
        await page.keyboard.press('Escape');
        await expect(drawer).toBeHidden();
        await expect(toggle).toHaveAttribute('aria-expanded', 'false');
        await expect(toggle).toBeFocused();
        await page.setViewportSize({ width: 768, height: 1024 });
        expect((await page.locator('[data-slot="sidebar"]').first().boundingBox()).width, 'tablet keeps the DS rail').toBeLessThan(100);
        return;
    }
    const band = await page.locator('#sidebar').boundingBox();
    expect(band.width).toBe(390);
    expect(band.height).toBeLessThanOrEqual(56);
    const toggle = page.locator('#sidebarMenuToggle');
    const icon = await toggle.locator('svg').boundingBox();
    expect(icon.width).toBeGreaterThan(0);
    await expect(page.locator('#sidebarNav')).toBeHidden();
    await toggle.focus(); await page.keyboard.press('Enter');
    await expect(toggle).toHaveAttribute('aria-expanded', 'true');
    await expect(page.locator('#sidebarNav a[data-nav="spaces"]')).toBeVisible();
    await capture(page, info, 'mobile-drawer-open');
    await page.keyboard.press('Escape');
    await expect(toggle).toHaveAttribute('aria-expanded', 'false');
    await expect(toggle).toBeFocused();
    await expect(page.locator('#sidebarNav')).toBeHidden();
    const tablet = await page.setViewportSize({ width: 768, height: 1024 });
    expect(tablet).toBeUndefined();
    expect((await page.locator('#sidebar').boundingBox()).width, 'tablet keeps the rail').toBeLessThan(100);
});

// R1-F1 (#793): in the two-column layout the filter row is bounded and scrolls,
// so dense counters never collapse the SHORT timeline.
for (const height of [700, 560]) {
    test(`two-column Memory keeps SHORT readable with dense counters at 1100x${height}`, async ({ page }, info) => {
        const dense = notes(36).map((note, index) => ({ ...note, agent: `agent-${String(index % 12).padStart(2, '0')}-${'with-a-long-descriptive-name-'.repeat(2)}` }));
        await open(page, { width: 1100, height }, 'memory/short', { notes: dense });
        const width = await page.locator('#sdTierPanel').evaluate(node => node.getBoundingClientRect().width);
        expect(width, 'the Memory region uses the two-column layout').toBeGreaterThanOrEqual(720);
        expect(width).toBeLessThan(960);
        await expect(page.locator(MEMORY_BAR)).toBeHidden();
        await expect(page.locator(`#sdShortFacets ${FACET}`)).toHaveCount(18);
        const feed = await page.locator('#sdShortBody').evaluate(node => ({ height: node.clientHeight, scroll: node.scrollHeight }));
        expect(feed.height, 'the SHORT feed keeps a usable height').toBeGreaterThanOrEqual(160);
        expect(feed.scroll).toBeGreaterThan(feed.height);
        const firstNote = page.locator(`#sdShortBody ${NOTE}`).first();
        if (height < 700) await firstNote.scrollIntoViewIfNeeded(); // very short windows scroll the page, never the timeline away
        await expect(firstNote).toBeInViewport();
        const filters = await page.locator('#sdShortFilters').evaluate(node => ({ height: node.clientHeight, scroll: node.scrollHeight, overflow: getComputedStyle(node).overflowY }));
        expect(filters.overflow).toBe('auto');
        expect(filters.scroll, 'dense filters scroll inside their bounded row').toBeGreaterThan(filters.height);
        await page.locator('#sdShortApply, [data-action="sd-apply-short-filters"]').first().scrollIntoViewIfNeeded();
        await expect(page.locator('[data-action="sd-apply-short-filters"]')).toBeInViewport();
        await capture(page, info, `two-column-dense-${height}`);
    });
}

// #1352 covers the theme compatibility of retained fragments, not their DS
// migration (#1197). One route matrix reuses the existing Space API fixture.
for (const rendering of RENDERINGS.slice(0, 3)) for (const theme of ['light', 'dark']) {
    test(`Space theme compatibility ${rendering.name} ${theme}: every tab and route detail`, async ({ page }, info) => {
        test.skip(!REACT_ENTRY, 'The explicit legacy entry has no theme feature; existing oracles exercise it.');
        await page.setViewportSize({ width: rendering.width, height: rendering.height });
        const state = await serveSpace(page);
        await page.goto(`${ORIGIN}/#/spaces/billing-api/memory/short`);
        await page.addStyleTag({ content: '*,*::before,*::after{animation:none!important;transition:none!important}' });
        await expect(page.locator('html')).toHaveAttribute('data-hm-bootstrap', 'react-shell');
        // Use the actual theme control: storage keys are an implementation detail.
        const themeControl = page.getByRole('button', { name: 'Dark theme', exact: true });
        await expect(themeControl).toBeVisible();
        if (await themeControl.getAttribute('aria-pressed') !== String(theme === 'dark')) await themeControl.click();
        await expect(page.locator('html')).toHaveAttribute('data-hm-theme', theme);
        const routes = ['memory/short', 'memory/mid', 'activity', 'consolidation', 'long/overview', 'documents', 'documents/jobs', 'documents/graph', 'documents/overview', 'long/graph', 'long/ontology', 'rules', 'access', 'backups', 'maintenance'];
        for (const route of routes) {
            await page.evaluate(route => { location.hash = `#/spaces/billing-api/${route}`; }, route);
            await expect(page.locator('#portalSpaceFrame')).toBeVisible();
            await expect(page.locator('#sdFrameCounts')).toContainText('412 notes');
            // Only the DS island that mirrors the active theme (ontology inspector)
            // may carry data-hm-theme; any other nested value is a forced boundary.
            await expect(page.locator('#content [data-hm-theme]:not(.hm-ontology)'), `${route}: no nested theme boundary`).toHaveCount(0);
            await expect(page.locator(`#content .hm-ontology[data-hm-theme]:not([data-hm-theme="${theme}"])`), `${route}: DS islands follow the active theme`).toHaveCount(0);
            if (route.startsWith('memory/')) await expect(page.locator(`#sdShortBody ${NOTE}`).first()).toBeAttached();
            // Let the real renderer settle before sampling async sections.
            await expect(page.locator('#content .state-loading, #content [aria-busy="true"]')).toHaveCount(0);
            // Reuse #1197's cross-entry hook after its DS details migration.
            if (await page.locator('[data-space-details] button[aria-expanded="false"]').count()) await openSpaceDetails(page);
            await expect(page.locator('#sdFrameDetails')).toBeVisible();
            const contrast = await spaceContrast(page);
            expect(contrast.samples, `${route}: real text is audited`).toBeGreaterThan(12);
            expect(contrast.failures, `${route}: text, links and controls >= 4.5:1`).toEqual([]);
            const surface = await page.locator('.hm-legacy-island').evaluate(el => {
                const probe = document.createElement('div');
                probe.style.backgroundColor = 'var(--hm-elevation-surface-default)';
                el.append(probe);
                const result = { actual: getComputedStyle(el).backgroundColor, expected: getComputedStyle(probe).backgroundColor };
                probe.remove(); return result;
            });
            expect(surface.actual, `${route}: same semantic surface as Dashboard`).toBe(surface.expected);
            await capture(page, info, `${rendering.name}-${theme}-${route.replaceAll('/', '-')}`);
        }
        // Theme changes apply without reload and the bridge cannot leak after exit.
        await themeControl.click();
        await expect(page.locator('html')).toHaveAttribute('data-hm-theme', theme === 'dark' ? 'light' : 'dark');
        await page.evaluate(() => { location.hash = '#/spaces'; });
        await expect(page.locator('#portalSpaceFrame')).toHaveCount(0);
        await expect(page.locator('.hm-space-island')).toHaveCount(0);
        expect(state.errors).toEqual([]);
        expect(state.unexpected).toEqual([]);
    });
}

for (const rendering of RENDERINGS.slice(0, 3)) for (const theme of ['light', 'dark']) {
    test(`Space theme states ${rendering.name} ${theme}: fail-closed, empty, error, overlay and catalogue`, async ({ page }, info) => {
        test.skip(!REACT_ENTRY, 'Theme compatibility belongs to the React entry.');
        await page.setViewportSize(rendering);
        const state = await serveSpace(page, { hive: 'unsafe', notes: [], bank: {}, responses: { graph_status: { status: 'error', message: 'Projection temporarily unavailable' } } });
        await page.goto(`${ORIGIN}/#/spaces/billing-api/memory/short`);
        await page.addStyleTag({ content: '*,*::before,*::after{animation:none!important;transition:none!important}' });
        const control = page.getByRole('button', { name: 'Dark theme', exact: true });
        await expect(control).toBeVisible();
        if (await control.getAttribute('aria-pressed') !== String(theme === 'dark')) await control.click();
        await expect(page.locator('#sdFrameAlert [role="alert"]')).toBeVisible();
        await expect(page.locator('#sdShortBody')).not.toContainText('Loading');
        await expect(page.locator('#sdBankMarkdown')).not.toContainText('Loading');
        expect((await spaceContrast(page)).failures, 'Fail-closed / empty / disabled states').toEqual([]);
        await capture(page, info, `states-${rendering.name}-${theme}-unsafe-empty`);
        // Catalogue paint is sampled from the actual pinned Storybook when
        // requested for author qualification; nightly uses the same archive.
        await compareDashboardDesignSystem(page, `space-${rendering.name}`, null, { scope: '#portalSpaceFrame .hm-coss', minimum: 5, screen: '' });
        expect(await smallTouchTargets(page, '#portalSpaceFrame .hm-coss:is(button,a)', { horizontal: true }), 'Catalogue controls retain real 44px targets').toEqual([]);
        await page.evaluate(() => { location.hash = '#/spaces/billing-api/long/overview'; });
        await expect(page.locator('#sdLongBody')).toContainText('unavailable');
        expect((await spaceContrast(page)).failures, 'LONG failure feedback').toEqual([]);
        await capture(page, info, `states-${rendering.name}-${theme}-projection-error`);
        state.hive = 'local_only';
        await page.evaluate(() => { location.hash = '#/spaces/billing-api/rules'; });
        await page.getByRole('button', { name: 'Edit rules', exact: true }).click();
        await expect(page.locator('#adminModal')).toBeVisible();
        await page.locator('#sdRulesInput').fill('# Updated rules\n\nPreserve durable decisions.\n');
        await page.locator('#modalConfirmBtn').click();
        await expect(page.locator('#sdRulesChanges')).toBeVisible();
        expect((await spaceContrast(page, '#adminModal')).failures, 'Body portal, review diff, enabled/disabled controls').toEqual([]);
        await capture(page, info, `states-${rendering.name}-${theme}-rules-review`);
        // The hosted React rules editor's secondary action is its DS Cancel button.
        const secondary = page.locator('#adminModal').getByRole('button', { name: 'Cancel', exact: true });
        await secondary.hover();
        expect((await spaceContrast(page, '#adminModal')).failures, 'Hover paint').toEqual([]);
        await secondary.focus();
        expect((await spaceContrast(page, '#adminModal')).failures, 'Focus paint').toEqual([]);
        await page.keyboard.press('Escape');
        await expect(page.locator('#adminModal')).toBeHidden();
        expect(state.errors).toEqual([]);
        expect(state.unexpected).toEqual([]);
    });
}

for (const rendering of RENDERINGS.slice(0, 3)) for (const theme of ['light', 'dark']) {
    test(`Space theme pending ${rendering.name} ${theme}: loading, retained stale data and read-only`, async ({ page }, info) => {
        test.skip(!REACT_ENTRY, 'Theme compatibility belongs to the React entry.');
        await page.setViewportSize(rendering);
        const state = await serveSpace(page, { permissions: ['read'] });
        const release = state.hold('space_info');
        await page.goto(`${ORIGIN}/#/spaces/billing-api/memory/short`);
        await page.addStyleTag({ content: '*,*::before,*::after{animation:none!important;transition:none!important}' });
        const themeControl = page.getByRole('button', { name: 'Dark theme', exact: true });
        await expect(themeControl).toBeVisible();
        if (await themeControl.getAttribute('aria-pressed') !== String(theme === 'dark')) await themeControl.click();
        await expect(page.locator('#content')).toContainText('Loading');
        expect((await spaceContrast(page)).failures, 'Loading paint').toEqual([]);
        await capture(page, info, `pending-${rendering.name}-${theme}-loading`);
        release();
        await expect(page.locator(`#sdShortBody ${NOTE}`).first()).toBeVisible();
        await expect(page.getByRole('tab', { name: 'Access', exact: true })).toHaveCount(0);
        await expect(page.getByRole('tab', { name: 'Maintenance', exact: true })).toHaveCount(0);
        state.responses = { live_read: { status: 'error', message: 'Refresh failed; previous notes retained.' } };
        await page.locator('#portalRefresh').click();
        await expect(page.locator('#content')).toContainText('Refresh failed');
        await expect(page.locator(`#sdShortBody ${NOTE}`).first()).toBeVisible();
        expect((await spaceContrast(page)).failures, 'Stale, readonly and unauthorized actions').toEqual([]);
        await capture(page, info, `pending-${rendering.name}-${theme}-stale-readonly`);
        expect(state.errors).toEqual([]);
        expect(state.refusals).toEqual([]);
        for (const tool of state.tools()) expect(READ_ONLY_ALLOWLIST.has(tool), tool).toBe(true);
    });
}

for (const rendering of RENDERINGS.slice(0, 3)) for (const theme of ['light', 'dark']) {
    test(`Space populated theme ${rendering.name} ${theme}: revoked grants, documents, jobs and backups`, async ({ page }, info) => {
        test.skip(!REACT_ENTRY, 'Theme compatibility belongs to the React entry.');
        await page.setViewportSize(rendering);
        const doc = { document_id: 'theme-doc', filename: 'Theme document', source_path: '/repo/decisions.md', ingestion_status: 'cleanup_pending', sha256: 'a'.repeat(64), size_bytes: 1200, chunk_count: 3, last_ingest_job_id: 'theme-job' };
        const job = { job_id: 'theme-job', filename: 'Theme document', status: 'failed', current_step: 'failed', error: 'Projection incomplete', updated_at: '2026-10-11T09:00:00Z', ontology_diagnostics: { relation_related_to: { count: 2, denominator: 8, rate: .25 } } };
        const state = await serveSpace(page, { responses: {
            admin_list_tokens: { status: 'ok', tokens: [{ name: 'revoked-client', revoked: true, permissions: ['read'], space_ids: ['billing-api'] }, { name: 'active-client', permissions: ['admin'], space_ids: ['billing-api'] }] },
            long_document_list: { status: 'ok', documents: [doc], count: 1, total_count: 1, offset: 0, limit: 50 },
            long_document_get: { status: 'ok', document: doc },
            long_ingest_list: { status: 'ok', jobs: [job], count: 1, total: 1, offset: 0, limit: 50 },
            long_ingest_status: job,
            backup_list: { status: 'ok', filtered_by_token: true, backups: [{ backup_id: 'billing-api/theme-backup', space_id: 'billing-api', timestamp: '2026-10-11T09:00:00Z', files_count: 3, total_size: 4200 }] },
        } });
        await page.addInitScript(theme => localStorage.setItem('hivemind.portal.theme', theme), theme);
        await page.goto(`${ORIGIN}/#/spaces/billing-api/access`);
        await page.addStyleTag({ content: '*,*::before,*::after{animation:none!important;transition:none!important}' });
        await expect(page.locator('html')).toHaveAttribute('data-hm-theme', theme);
        for (const [route, text] of [['access', 'revoked-client'], ['documents', 'Theme document'], ['documents/jobs', 'Theme document'], ['backups', 'Restore']]) {
            await page.evaluate(route => { location.hash = `#/spaces/billing-api/${route}`; }, route);
            await expect(page.locator('#content')).toContainText(text);
            expect((await spaceContrast(page)).failures, `${route}: populated rows and status text`).toEqual([]);
            const row = page.locator('#sdSpacePanel tbody tr').first();
            if (await row.count()) { await row.hover(); expect((await spaceContrast(page)).failures, `${route}: row hover`).toEqual([]); }
            if (route === 'documents') {
                await page.locator('[data-action="sd-document-inspect"]').first().click();
                await expect(page.locator('#sdDocumentDetail')).toContainText('theme-job');
                expect((await spaceContrast(page, '#content, #adminModal, [data-slot="drawer-popup"]')).failures, 'Document detail').toEqual([]);
                if (await page.locator('#adminModal').isVisible()) await page.keyboard.press('Escape');
            }
            if (route === 'documents/jobs') {
                await page.locator('[data-action="sd-ingest-inspect"]').first().click();
                await expect(page.locator('#sdIngestDetail')).toContainText('Projection incomplete');
                expect((await spaceContrast(page)).failures, 'Job diagnostics').toEqual([]);
            }
            if (route === 'backups') {
                // Space backups confirm deletion in the DS Dialog (BackupsView), not the legacy #adminModal.
                await page.getByRole('button', { name: 'Delete backup billing-api/theme-backup', exact: true }).click();
                const confirmation = page.getByRole('dialog', { name: 'Delete backup', exact: true });
                await expect(confirmation).toBeVisible();
                await expect(confirmation).toHaveCSS('opacity', '1');
                expect((await spaceContrast(page, '[role="dialog"]')).failures, 'Destructive confirmation paint').toEqual([]);
                await page.keyboard.press('Escape');
                await expect(confirmation).toBeHidden();
            }
            await capture(page, info, `populated-${rendering.name}-${theme}-${route.replaceAll('/', '-')}`);
        }
        expect(state.tools()).not.toContain('backup_delete');
        expect(state.errors).toEqual([]);
    });
}
