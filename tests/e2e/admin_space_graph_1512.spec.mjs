// #1512 SV-GRAPH: the production graph module mounted through the #1510
// composition port on the compiled shell. Synthetic intercepted data only.
import { test, expect } from '@playwright/test';
import fs from 'node:fs';
import path from 'node:path';
import { serveSpace, mountSpaceBase, graphStatus, ORIGIN, RENDERINGS, HOSTILE, spaceContrast } from './fixtures/space-frame-781.mjs';
import { REACT_ENTRY, smallTouchTargets } from './fixtures/portal-entry.mjs';
import { compareDashboardDesignSystem } from './fixtures/dashboard-design-system.mjs';

test.skip(!REACT_ENTRY, 'The composition belongs to the existing React bootstrap');
const QA = process.env.HIVEMIND_QA1512_DIR;
const header = page => page.getByRole('button', { name: 'Explore the knowledge graph', exact: true });
const explorer = page => page.getByRole('dialog');

async function open(page, options = {}, mount = {}) {
    const state = await serveSpace(page, options);
    state.responses = { ...(options.handlers?.graph_status ? {} : { graph_status: graphStatus() }), ...options.responses };
    await page.goto(`${ORIGIN}/#/dashboard`);
    await expect(page.locator('#loginOverlay')).toHaveCSS('opacity', '0');
    expect(await mountSpaceBase(page, { modules: ['graph'], ...mount })).toBe(true);
    await expect(page.locator('[data-space-base]')).toHaveAttribute('data-read-status', 'ready');
    return state;
}
async function capture(page, info, name) {
    // Fonts loaded and the drawing's entrance fade finished.
    await page.evaluate(() => Promise.all([document.fonts.ready, ...document.getAnimations()
        .filter(animation => animation.animationName === 'hm-space-graph-in').map(animation => animation.finished)]));
    const file = info.outputPath(`${name}.png`);
    await page.screenshot({ path: file, fullPage: true });
    if (QA) { fs.mkdirSync(QA, { recursive: true }); fs.copyFileSync(file, path.join(QA, `${name}.png`)); }
    await info.attach(name, { path: file, contentType: 'image/png' });
}
// Rendered node centres of the header drawing, for motion oracles.
const headerFrame = page => page.locator('[data-graph-depth="front"] .hm-space-graph-stage svg circle.hm-space-graph-mesh')
    .evaluateAll(nodes => nodes.map(node => `${node.getAttribute('cx')},${node.getAttribute('cy')}`).join(' '));
const graphReads = state => state.calls.filter(call => call.tool === 'graph_status');

// #1693: there is no source selector. The header graph follows the route (Documents: documents, LONG: the
// Memory Vault) and, on the other tabs, the documentary status the Overview already reads.
const documentary = (documents, extra = {}) => ({ status: 'ok', binding: 'embedded', connected: true, reachable: true,
    graph_stats: { document_count: documents, entity_count: documents ? 40 : 0, relation_count: documents ? 55 : 0 },
    portal_actions: { long_ingest_async: true, long_reindex: true }, ...extra });
const documentaryGraph = documents => ({ ...graphStatus({ nodes: 40, truncated: false }), ...documentary(documents),
    graph_stats: { document_count: documents, entity_count: 40, relation_count: 55 } });
const vaultGraph = { ...graphStatus(), archive: true, graph_stats: { document_count: 8, entity_count: 927, relation_count: 743 } };
const absentVault = { status: 'ok', archive: true, connected: false, reachable: false, reason: 'archive_not_configured', message: 'Memory Vault has not been created yet.' };
// The header draws both LONG graphs: each refresh reads the Memory Vault then Documents once; the policy read shares one.
const headerReads = state => graphReads(state).filter(call => call.arguments.include_graph === true);
// Every graph_status request from `from` on, none filtered out: memory and whether it asked for the graph (#2697).
const allReads = (state, from = 0) => graphReads(state).slice(from)
    .map(call => `${call.arguments.archive === true ? 'vault' : 'documents'}:${call.arguments.include_graph === true ? 'graph' : 'status'}`).sort();

for (const rendering of RENDERINGS.slice(0, 3)) for (const theme of ['light', 'dark']) {
test(`the header graph follows the route and the content, with no source selector ${rendering.name} ${theme}`, async ({ page }, info) => {
    await page.setViewportSize(rendering);
    await page.addInitScript(theme => localStorage.setItem('hivemind.portal.theme', theme), theme);
    let documents = 0, vault = vaultGraph, status = documentary, refused = null;
    const state = await open(page, { permissions: ['read'], handlers: { graph_status: args => args.archive ? vault
        : refused ?? (args.include_graph ? documentaryGraph(documents) : status(documents)) } }, { overview: true, memory: true, modules: ['long', 'graph'] });
    // One 3D space holds both graphs, with no title (Product Designer decision, 2026-11-17).
    const front = page.locator('[data-graph-depth="front"]');
    await expect(page.getByRole('combobox', { name: 'Graph source' })).toHaveCount(0);
    // No document: the long-memory graph is the default. One graph read; nothing probes the documents.
    await expect(front).toHaveAttribute('data-graph-memory', 'vault');
    await expect(page.locator('.hm-space-graph-scope, .hm-space-graph-name')).toHaveCount(0);
    await expect(page.locator('.hm-space-graph-caption')).toContainText('927 entities · 743 relations');
    expect(headerReads(state).map(call => call.arguments.archive)).toEqual([true, undefined]);
    // Entry on the Overview: one graph read per memory, plus the Overview's own status-only documentary read.
    expect(allReads(state)).toEqual(['documents:graph', 'documents:status', 'vault:graph']);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
    expect(await smallTouchTargets(page, '.hm-space-graph-source button')).toEqual([]);
    await capture(page, info, `vault-overview-${rendering.name}-${theme}`);
    await header(page).click();
    await expect(explorer(page)).toContainText('Memory Vault · 927 entities · 743 relations');
    await expect(explorer(page).locator('[data-graph-bounded]')).toBeVisible();
    await page.keyboard.press('Escape');
    // Documents were indexed: the Overview keeps the Memory Vault in front; Documents stands in the background.
    documents = 3;
    await page.locator('#portalRefresh').click();
    await expect(page.locator('[data-graph-depth="back"][data-graph-memory="documents"] [data-graph-back]')).toBeVisible();
    await expect(front).toHaveAttribute('data-graph-memory', 'vault');
    await expect(page.locator('.hm-space-graph-caption')).toContainText('927 entities · 743 relations');
    expect(headerReads(state).map(call => call.arguments.archive)).toEqual([true, undefined, true, undefined]);
    // An explicit refresh makes the same three requests again.
    expect(allReads(state, 3)).toEqual(['documents:graph', 'documents:status', 'vault:graph']);
    await capture(page, info, `documents-overview-${rendering.name}-${theme}`);
    // Documents remains reachable from the tab bar without another graph read.
    const documentsTab = page.getByRole('tab', { name: 'Documents', exact: true });
    await documentsTab.click();
    await expect(documentsTab).toHaveAttribute('aria-selected', 'true');
    await expect(front).toHaveAttribute('data-graph-memory', 'documents');
    await header(page).click();
    await expect(explorer(page)).toContainText('Documents · 40 entities · 55 relations');
    await page.keyboard.press('Escape');
    expect(headerReads(state)).toHaveLength(4);
    // Switching to the Documents tab reads no graph again; only the Overview's status-only read runs for the new tab.
    expect(allReads(state, 6)).toEqual(['documents:status']);
    // LONG: the documentary drawing is withdrawn from the front at once. The header draws the Memory Vault from the read
    // it already holds (2026-11-17), and going to Long reads no graph again (#2717): a tab switch shows what the header
    // holds with identical arguments, only a refresh, other arguments or a page load read. Documents only stand in the back.
    const headerBefore = headerReads(state).length;
    await page.getByRole('tab', { name: 'Short', exact: true }).click();
    await page.getByRole('tab', { name: 'Long', exact: true }).click();
    await expect(front).toHaveAttribute('data-graph-memory', 'vault');
    await expect(page.locator('.hm-space-graph-caption')).toHaveCount(1);
    await expect(front.locator('.hm-space-graph-caption')).toContainText('927 entities · 743 relations');
    await expect(page.locator('[data-graph-depth="back"][data-graph-memory="documents"] [data-graph-back]')).toBeVisible();
    await expect(page.locator('.hm-space-graph-caption')).toContainText('927 entities · 743 relations');
    expect(headerReads(state), 'no graph read on Documents to Short to Long').toHaveLength(headerBefore);
    // #2699: the header carries the Vault's totals; Long keeps no capture block with its own graph inventory.
    await expect(page.locator('.hm-lmem').getByRole('button', { name: 'Graph details', exact: true })).toHaveCount(0);
    await expect(page.locator('dl[aria-label="Memory Vault graph inventory"]')).toHaveCount(0);
    await expect(page.locator('.hm-lmem [data-lmem-count="entities"]')).toHaveCount(0);
    await expect(page.locator('.hm-lmem [data-lmem-count="relations"]')).toHaveCount(0);
    await capture(page, info, `vault-long-${rendering.name}-${theme}`);
    // A Memory Vault that does not exist yet is not a LONG that is not bound. With nothing of the Vault to draw, the
    // indexed Documents come to the front of the header (2026-11-17); LONG still says the Vault is absent, and no
    // Vault drawing or message stands in the header. The header's own Vault wording is covered by #1693's matrix.
    const vaultLayer = page.locator('[data-graph-memory="vault"]');
    vault = absentVault;
    await page.locator('#portalRefresh').click();
    await expect(page.locator('.hm-lmem')).toContainText('No Memory Vault yet');
    await expect(front).toHaveAttribute('data-graph-memory', 'documents');
    await expect(vaultLayer.locator('.hm-space-graph-stage, .hm-space-graph-caption, [data-graph-state]')).toHaveCount(0);
    await expect(front.locator('.hm-space-graph-caption')).toContainText('40 entities · 55 relations');
    status = () => ({ status: 'ok', connected: false, embedded: true, bound: false });
    await page.locator('#portalRefresh').click();
    await expect(page.locator('.hm-lmem')).toContainText('No long-memory graph yet');
    await expect(page.locator('.hm-lmem')).not.toContainText('No Memory Vault yet');
    await expect(vaultLayer.locator('.hm-space-graph-stage, .hm-space-graph-caption, [data-graph-state]')).toHaveCount(0);
    await capture(page, info, `vault-unbound-${rendering.name}-${theme}`);
    status = documentary;
    // A refusal withdraws everything: no drawing and no count from an earlier reading. Access is refused for the
    // space, so both of the header's graph reads are refused.
    vault = { status: 'error', message: "Access denied to space 'billing-api'" };
    refused = vault;
    await page.locator('#portalRefresh').click();
    await expect(page.getByText('The knowledge graph is not available with your access.')).toBeVisible();
    await expect(page.locator('.hm-space-graph-stage, .hm-space-graph-caption')).toHaveCount(0);
    await expect(page.locator('.hm-lmem')).toContainText('Memory Vault unavailable');
    // Reads only: the session is read-only and the fixture refuses (and records) any tool outside the read allowlist,
    // so no provisioning, binding or documentary write was ever requested from the long-memory views.
    expect(state.calls.filter(call => /^(long_push|long_ingest_async|long_ingest_cancel|long_reindex|graph_connect|graph_push|admin_|space_create|space_delete|bank_consolidate)/.test(call.tool))).toEqual([]);
    expect(state.refusals).toEqual([]); expect(state.unexpected).toEqual([]); expect(state.errors).toEqual([]);
});
}

test('Vault loading and failures never change the documentary rights shown in Documents', async ({ page }) => {
    const main = documentary(2);
    let vault, release;
    const state = await open(page, { handlers: { graph_status: args => args.archive ? vault : main },
        responses: { long_document_list: { status: 'ok', count: 0, total_count: 0, limit: 100, offset: 0, documents: [] } } },
        { overview: true, memory: true, modules: ['long', 'graph'], tab: 'documents' });
    const upload = page.getByRole('button', { name: 'Upload document…', exact: true });
    const reindex = page.getByRole('button', { name: 'Reindex…', exact: true });
    const rights = () => page.evaluate(() => ['longUpload', 'longReindex'].map(name => window.__spaceBaseController.snapshot().actions[name].enabled));
    await expect(upload).toBeVisible(); await expect(reindex).toBeVisible();
    for (const [name, answer, shown] of [
        ['loading', null, '[data-graph-state="loading"]'],
        ['absent', absentVault, null],
        ['failing', { status: 'error', message: 'Archive transport unavailable' }, null],
    ]) {
        vault = new Promise(resolve => { release = resolve; });
        await page.getByRole('tab', { name: 'Short', exact: true }).click();
        await page.getByRole('tab', { name: 'Long', exact: true }).click();
        if (shown) await expect(page.locator(shown)).toBeVisible();
        expect(await rights(), `${name}: rights while the Vault is read`).toEqual([true, true]);
        if (answer) {
            release(answer);
            await expect(page.locator('.hm-lmem')).not.toHaveAttribute('data-lmem-state', 'loading');
            expect(await rights(), `${name}: rights after the Vault answered`).toEqual([true, true]);
        }
        await page.getByRole('tab', { name: 'Documents', exact: true }).click();
        await expect(upload).toBeVisible(); await expect(reindex).toBeVisible();
        if (!answer) { release(vaultGraph); }
    }
    await upload.click();
    await page.locator('input[type=file]').setInputFiles({ name: 'retained.md', mimeType: 'text/markdown', buffer: Buffer.from('Canonical text') });
    await expect(page.getByRole('dialog').getByText('retained.md', { exact: true })).toBeVisible();
    const continueRefresh = state.hold('long_pending_list');
    await page.evaluate(() => { void window.__spaceBaseController.refresh({ automatic: true }).catch(() => {}); });
    await expect.poll(() => page.evaluate(() => window.__spaceBaseController.snapshot().sections.overviewAlerts.status)).toBe('loading');
    // The modal makes its background inert; the two controls must stay mounted, in the catalogue's single toolbar (#1946).
    await expect(page.locator('.hm-ldocs > .hm-space-toolbar .hm-ldocs-actions button')).toHaveCount(2);
    expect(await page.evaluate(() => window.__spaceBaseController.snapshot().actions.longUpload.enabled)).toBe(true);
    await expect(page.getByRole('button', { name: 'Submit document', exact: true })).toBeEnabled();
    await expect(page.getByRole('dialog').getByText('retained.md', { exact: true })).toBeVisible();
    continueRefresh();
    await expect.poll(() => page.evaluate(() => window.__spaceBaseController.snapshot().sections.overviewAlerts.status)).not.toBe('loading');
    await expect(page.getByRole('dialog').getByText('retained.md', { exact: true })).toBeVisible();
    await expect(page.getByRole('textbox', { name: 'Stable source path' })).toHaveValue('retained.md');
    await page.keyboard.press('Escape');
    await reindex.click();
    await expect(page.getByRole('dialog', { name: 'Reindex LONG', exact: true })).toBeVisible();
    expect(state.calls.some(call => ['long_reindex', 'long_ingest_async'].includes(call.tool))).toBe(false);
    expect(state.errors).toEqual([]);
});

for (const rendering of RENDERINGS.slice(0, 3)) for (const theme of ['light', 'dark']) {
    test(`graph header and explorer ${rendering.name} ${theme}`, async ({ page }, info) => {
        await page.setViewportSize(rendering);
        await page.addInitScript(theme => localStorage.setItem('hivemind.portal.theme', theme), theme);
        // Comparable content: the reference demo harness's shape (mock/build comparison).
        const state = await open(page, { responses: { graph_status: graphStatus({ shape: 'mock' }) } });
        const frame = page.locator('[data-space-base]');
        await expect(header(page)).toBeVisible();
        await expect(frame.locator('.hm-space-graph-caption')).toHaveText('LONG174 entities · 741 relationsExplore graph →');
        // The LONG module (#1517) owns the registry's header count; the graph supplies none.
        await expect(frame.locator('dl > div').nth(3)).toHaveText('DocumentsDOCS—');
        expect(await frame.locator('.hm-space-graph-stage circle.hm-space-graph-mesh').count()).toBeGreaterThan(15);
        // Mesh nodes use the DS paint contract: resolved colours, never invented variable names.
        expect(await frame.locator('.hm-space-graph-stage circle.hm-space-graph-mesh').evaluateAll(nodes =>
            nodes.every(node => /^(rgb|#|color|oklch)/.test(getComputedStyle(node).fill)))).toBe(true);
        expect(await smallTouchTargets(page, '[data-space-base] button')).toEqual([]);
        expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
        expect((await spaceContrast(page, '[data-space-base]')).failures).toEqual([]);
        await capture(page, info, `1512-header-${rendering.name}-${theme}`);

        await header(page).click();
        const dialog = explorer(page);
        await expect(dialog).toBeVisible();
        await expect(dialog.getByRole('heading', { name: /Knowledge graph/ })).toBeVisible();
        await expect(dialog.locator('[data-graph-bounded]')).toHaveText('Bounded preview: some nodes or relations are outside this snapshot. Relations and sources describe only what is shown.');
        await expect(dialog.getByRole('heading', { name: 'Most mentioned' })).toBeVisible();
        // Labels keep a readable size on the drawing at every width.
        await expect.poll(() => dialog.locator('.hm-space-graph-canvas .hm-space-graph-label').count()).toBeGreaterThan(0);
        const sizes = await dialog.locator('.hm-space-graph-canvas .hm-space-graph-label')
            .evaluateAll(nodes => nodes.map(node => node.getBoundingClientRect().height));
        expect(Math.min(...sizes)).toBeGreaterThanOrEqual(10);
        await dialog.getByRole('searchbox', { name: 'Find a node' }).fill('Ombé');
        await dialog.locator('.hm-space-graph-list button').first().click();
        await expect(dialog.locator('.hm-space-graph-heading')).toHaveText('Ombé');
        await expect(dialog.locator('.hm-space-graph-heading')).toBeFocused();
        await page.evaluate(() => document.activeElement?.blur());
        // Controls keep 44px regions; scrolled list rows are full 44px rows.
        const controls = dialog.locator(':is(.hm-space-graph-bar, .hm-space-graph-nav) button');
        for (const control of await controls.all()) {
            // On a narrow dialog the panel scrolls; check each control in view,
            // rather than hit-testing controls hidden beneath the dialog header.
            await control.evaluate(el => { el.scrollIntoView({ block: 'center' }); el.dataset.graphHitCheck = 'true'; });
            expect(await smallTouchTargets(page, '[data-graph-hit-check="true"]')).toEqual([]);
            await control.evaluate(el => { delete el.dataset.graphHitCheck; });
        }
        expect(await dialog.locator('.hm-space-graph-list button').evaluateAll(nodes =>
            nodes.filter(node => node.getBoundingClientRect().height < 43.5).length)).toBe(0);
        expect((await spaceContrast(page, '[role="dialog"] .hm-space-graph-side')).failures).toEqual([]);
        expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
        await capture(page, info, `1512-explorer-${rendering.name}-${theme}`);
        await compareDashboardDesignSystem(page, `1512-${rendering.name}-${theme}`, null,
            { scope: '[role="dialog"] .hm-coss', minimum: 6, screen: 'space', outputDir: QA });
        await page.keyboard.press('Escape');
        await expect(dialog).toHaveCount(0);
        await expect(header(page)).toBeFocused();
        expect(graphReads(state).every(call => call.arguments.include_graph === true)).toBe(true);
        expect(state.errors).toEqual([]); expect(state.unexpected).toEqual([]);
    });
}

test('a single received node is inspectable rather than reported empty', async ({ page }) => {
    const state = await open(page, { responses: { graph_status: graphStatus({ nodes: 1, truncated: false }) } });
    const reads = graphReads(state).length;
    await expect(header(page)).toBeVisible();
    await header(page).click();
    const dialog = explorer(page);
    await dialog.getByRole('searchbox', { name: 'Find a node' }).fill('Hivemind');
    await dialog.locator('.hm-space-graph-list button').first().click();
    await expect(dialog.locator('.hm-space-graph-heading')).toHaveText('Hivemind');
    await expect(dialog.locator('.hm-space-graph-node')).toHaveCount(1);
    expect(graphReads(state)).toHaveLength(reads);
    state.responses.graph_status = { ...graphStatus({ nodes: 1, truncated: false }), status: 'partial' };
    await page.evaluate(() => window.__spaceBaseController.refresh().catch(() => {}));
    await expect(dialog.locator('[data-graph-bounded]')).toContainText('may be missing');
    await expect(dialog.locator('[data-graph-bounded]')).not.toContainText('more nodes and relations exist');
});

test('a dense neighborhood includes received neighbors outside the ranked view', async ({ page }) => {
    const answer = graphStatus({ nodes: 160, truncated: false });
    answer.graph_view.edges = Array.from({ length: 150 }, (_, i) => ({ id: `e${i}`, from: 'n1', to: `n${i + 2}`, type: 'RELATED_TO' }));
    answer.graph_view.total_edge_count = 150;
    const state = await open(page, { responses: { graph_status: answer } });
    const reads = graphReads(state).length;
    await header(page).click();
    const dialog = explorer(page);
    await dialog.getByRole('searchbox', { name: 'Find a node' }).fill('Hivemind');
    await dialog.locator('.hm-space-graph-list button').first().click();
    await dialog.getByRole('button', { name: 'Show neighborhood' }).click();
    await expect(dialog.locator('.hm-space-graph-node')).toHaveCount(151);
    await expect(dialog).toContainText('151 nodes and 150 relations shown');
    expect(graphReads(state)).toHaveLength(reads);
});

test('fit uses the visible neighborhood after panning and zooming', async ({ page }) => {
    const answer = graphStatus({ nodes: 100, truncated: false });
    answer.graph_view.edges = [2, 3, 4].map((to, i) => ({ id: `hub${i}`, from: 'n1', to: `n${to}`, type: 'RELATED_TO' }));
    answer.graph_view.edges.push(...Array.from({ length: 95 }, (_, i) => ({ id: `e${i}`, from: `n${i + 5}`, to: `n${i + 5 === 100 ? 5 : i + 6}`, type: 'RELATED_TO' })));
    await open(page, { responses: { graph_status: answer } });
    await header(page).click();
    const dialog = explorer(page);
    await dialog.getByRole('searchbox', { name: 'Find a node' }).fill('Hivemind');
    await dialog.locator('.hm-space-graph-list button').first().click();
    await dialog.getByRole('button', { name: 'Show neighborhood' }).click();
    await expect(dialog.locator('.hm-space-graph-node')).toHaveCount(4);
    const positions = () => dialog.locator('.hm-space-graph-node .hm-space-graph-target').evaluateAll(nodes => nodes.map(el => {
      const r = el.getBoundingClientRect(); return { x: r.x + r.width / 2, y: r.y + r.height / 2 };
    }));
    const span = nodes => Math.max(...nodes.map(p => p.x)) - Math.min(...nodes.map(p => p.x));
    const initial = span(await positions());
    await dialog.getByRole('button', { name: 'Zoom out' }).click();
    await dialog.getByRole('button', { name: 'Fit graph' }).click();
    await expect.poll(async () => span(await positions())).toBeGreaterThan(initial * 1.1);
    const bounds = await dialog.getByRole('group', { name: 'Graph canvas' }).boundingBox();
    expect((await positions()).every(p => p.x >= bounds.x && p.x <= bounds.x + bounds.width && p.y >= bounds.y && p.y <= bounds.y + bounds.height)).toBe(true);
});

test('explorer search, selection, keyboard pan/zoom and snapshot-only details', async ({ page }) => {
    // 9 s locally, up to 28 s on the nightly runners: the larger of 3x local and 1.5x the longest nightly (#2852).
    test.setTimeout(45_000);
    await page.setViewportSize({ width: 1440, height: 900 });
    const state = await open(page);
    const reads = graphReads(state).length;
    await header(page).focus();
    await page.keyboard.press('Enter');
    const dialog = explorer(page);
    const search = dialog.getByRole('searchbox', { name: 'Find a node' });
    // Nodes remain directly accessible by keyboard, as in the legacy graph.
    const canvasNode = dialog.getByRole('button', { name: 'Inspect Hivemind', exact: true });
    await canvasNode.focus();
    await page.keyboard.press('Enter');
    await expect(dialog.locator('.hm-space-graph-heading')).toHaveText('Hivemind');
    await search.fill('no matching graph node');
    await expect(dialog.locator('.hm-space-graph-node.is-selected')).toHaveCount(0);
    await search.fill('');
    // Search also expands a received node outside the initial ranked drawing.
    await search.fill('Technology 123');
    await dialog.locator('.hm-space-graph-list button').first().click();
    await expect(dialog.locator('.hm-space-graph-heading')).toHaveText('Technology 123');
    await expect(dialog.locator('.hm-space-graph-node.is-selected')).toHaveCount(1);
    const hitSize = await dialog.locator('.hm-space-graph-node.is-selected .hm-space-graph-target').evaluate(el => el.getBoundingClientRect().width);
    expect(hitSize).toBeGreaterThanOrEqual(44);
    expect(await dialog.locator('.hm-space-graph-node.is-selected').evaluate(el => {
      const r = el.querySelector('.hm-space-graph-target').getBoundingClientRect();
      return document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2)?.closest('[data-node]') === el;
    })).toBe(true);
    await dialog.getByRole('button', { name: 'Close node details' }).click();
    // Entities absent from the received projection cannot be found.
    await search.fill('hidden-entity');
    await expect(dialog.getByText('No matching node')).toBeVisible();
    await search.fill('Concept');
    await expect(dialog.getByRole('status').filter({ hasText: 'matches' })).toContainText('first 20 shown');
    await search.fill('Project Mesh');
    await dialog.locator('.hm-space-graph-list button').first().click();
    await expect(dialog.locator('.hm-space-graph-heading')).toHaveText('Project Mesh');
    const details = dialog.locator('[data-graph-details]');
    await expect(details.getByRole('heading', { name: /^Incoming relations · \d+$/ })).toBeVisible();
    await expect(details.getByRole('heading', { name: /^Source documents · [1-9]\d*$/ })).toBeVisible();
    const fullCount = await dialog.locator('.hm-space-graph-node').count();
    await dialog.getByRole('button', { name: 'Show neighborhood' }).click();
    await expect.poll(() => dialog.locator('.hm-space-graph-node').count()).toBeLessThan(fullCount);
    await expect(dialog.locator('.hm-space-graph-node.is-selected')).toHaveCount(1);
    await dialog.getByRole('button', { name: 'Show full graph' }).click();
    await expect(dialog.locator('.hm-space-graph-node')).toHaveCount(fullCount);
    // Follow a relation, then go back.
    await details.locator('section').nth(1).locator('button').first().click();
    await expect(dialog.locator('.hm-space-graph-heading')).not.toHaveText('Project Mesh');
    await dialog.getByRole('button', { name: '← Back' }).click();
    await expect(dialog.locator('.hm-space-graph-heading')).toHaveText('Project Mesh');
    await expect(dialog.locator('.hm-space-graph-node.is-selected')).toHaveCount(1);
    // Keyboard alternative to drag/scroll on the focused canvas.
    const canvas = dialog.getByRole('group', { name: 'Graph canvas' });
    const at = () => dialog.locator('.hm-space-graph-node.is-selected circle').first().evaluate(node => [Number(node.getAttribute('cx')), Number(node.getAttribute('cy'))]);
    const start = await at();
    await canvas.focus();
    await page.keyboard.press('ArrowLeft');
    await expect.poll(async () => (await at())[0]).toBeCloseTo(start[0] + 48, 0);
    await page.keyboard.press('+');
    await expect.poll(async () => (await at())[0]).not.toBeCloseTo(start[0] + 48, 0);
    await page.keyboard.press('0');
    await expect.poll(at).toEqual(start);
    // Pointer pan and wheel zoom act on the same view.
    const box = await canvas.boundingBox();
    await page.mouse.move(box.x + 8, box.y + 8); await page.mouse.down();
    await page.mouse.move(box.x + 68, box.y + 28, { steps: 4 }); await page.mouse.up();
    await expect.poll(async () => (await at())[0]).toBeCloseTo(start[0] + 60, 0);
    await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
    await page.mouse.wheel(0, -200);
    await expect.poll(async () => (await at())[0]).not.toBeCloseTo(start[0] + 60, 0);
    await dialog.getByRole('button', { name: 'Fit graph' }).click();
    await expect.poll(at).toEqual(start);
    const connected = await dialog.locator('.hm-space-graph-node').count();
    await dialog.getByRole('radio', { name: 'All nodes' }).or(dialog.getByRole('button', { name: 'All nodes' })).click();
    await expect.poll(() => dialog.locator('.hm-space-graph-node').count()).toBeGreaterThanOrEqual(connected);
    await dialog.getByRole('button', { name: 'Close node details' }).click();
    await expect(dialog.getByRole('heading', { name: 'Most mentioned' })).toBeVisible();
    // PR #1561 R2-F2: synthetic IDs are renumbered on every answer and even
    // same-named documents are distinct, so any new snapshot clears the
    // selection, including one with identical names.
    await search.fill('Hivemind');
    await dialog.locator('.hm-space-graph-list button').first().click();
    await expect(dialog.locator('.hm-space-graph-heading')).toHaveText('Hivemind');
    const refresh = () => page.evaluate(() => window.__spaceBaseController.refresh().catch(() => {}));
    await refresh();
    await expect.poll(() => graphReads(state).length).toBe(reads + 2);
    await expect(dialog.getByRole('heading', { name: 'Most mentioned' })).toBeVisible();
    await expect(dialog.locator('[data-graph-details]')).toHaveCount(0);
    await search.fill('design-note-140');
    await dialog.locator('.hm-space-graph-list button').first().click();
    await expect(dialog.locator('.hm-space-graph-heading')).toHaveText('design-note-140.md');
    await expect(dialog.getByText('Document reader identity is not returned in this projection.')).toBeVisible();
    // Two documents named alike swap synthetic IDs in the next answer.
    const swapped = graphStatus();
    const docs = swapped.graph_view.nodes.filter(node => node.node_type === 'document');
    docs[1].label = docs[0].label; docs[1].filename = docs[0].filename;
    [docs[0].id, docs[1].id] = [docs[1].id, docs[0].id];
    state.responses.graph_status = swapped;
    await refresh();
    await expect(dialog.locator('[data-graph-details]')).toHaveCount(0);
    state.responses.graph_status = graphStatus({ label: index => index === 0 ? 'Renumbered entity' : null });
    await refresh();
    await expect(dialog.getByRole('heading', { name: 'Most mentioned' })).toBeVisible();
    // A refused read closes the explorer; it never reopens by itself.
    state.responses.graph_status = { status: 'error', message: "Access denied to space 'billing-api'" };
    await refresh();
    await expect(dialog).toHaveCount(0);
    state.responses.graph_status = graphStatus();
    await refresh();
    await expect(header(page)).toBeVisible();
    await expect(explorer(page)).toHaveCount(0);
    // The explorer reads nothing itself: only the frame refreshes above.
    expect(graphReads(state)).toHaveLength(reads + 10);
    expect(state.errors).toEqual([]); expect(state.unexpected).toEqual([]);
});

test('header motion pauses on hover, stays still with reduced motion, and keeps across tabs', async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    const state = await open(page);
    const stage = page.locator('[data-graph-depth="front"] .hm-space-graph-stage');
    await expect(stage).toHaveAttribute('data-motion', 'running');
    const first = await headerFrame(page);
    await expect.poll(() => headerFrame(page)).not.toBe(first);
    await header(page).hover();
    await expect(stage).toHaveAttribute('data-motion', 'paused');
    const paused = await headerFrame(page);
    await page.waitForTimeout(400);
    expect(await headerFrame(page)).toBe(paused);
    await page.mouse.move(0, 0);
    await expect(stage).toHaveAttribute('data-motion', 'running');
    // #2697: the other memory stands small in the top-right corner as a named button, with no caption; a click or a
    // hover swaps the two in 0.8 s, and the graph that just moved back never bounces forward under a still pointer.
    const layer = memory => page.locator(`[data-graph-memory="${memory}"]`);
    const back = page.locator('[data-graph-back]');
    await expect(layer('vault')).toHaveAttribute('data-graph-depth', 'front');
    await expect(back).toHaveAccessibleName('Show the Documents graph in front');
    await expect(layer('documents').locator('.hm-space-graph-caption')).toHaveCount(0);
    expect(await layer('vault').evaluate(node => getComputedStyle(node).transitionDuration)).toBe('0.8s');
    await back.click();
    await expect(layer('documents')).toHaveAttribute('data-graph-depth', 'front');
    await expect(back).toHaveAccessibleName('Show the Memory Vault graph in front');
    await page.waitForTimeout(900);
    const corner = await back.boundingBox();
    await page.mouse.move(corner.x + corner.width / 2 + 3, corner.y + corner.height / 2 + 3);
    await page.waitForTimeout(300);
    await expect(layer('documents')).toHaveAttribute('data-graph-depth', 'front');
    await page.mouse.move(0, 0);
    await page.mouse.move(corner.x + corner.width / 2, corner.y + corner.height / 2);
    await expect(layer('vault')).toHaveAttribute('data-graph-depth', 'front');
    // A pointer that leaves during the swap and comes straight back over the background graph once the swap has
    // ended swaps again: the early leave counts.
    await page.mouse.move(0, 0);
    await page.waitForTimeout(900);
    const centre = async () => { const box = await back.boundingBox(); return [box.x + box.width / 2, box.y + box.height / 2]; };
    await page.mouse.move(...await centre());
    await expect(layer('documents')).toHaveAttribute('data-graph-depth', 'front');
    await page.mouse.move(0, 0);
    await page.waitForTimeout(900);
    await page.mouse.move(...await centre());
    await expect(layer('vault')).toHaveAttribute('data-graph-depth', 'front');
    await page.mouse.move(0, 0);
    await page.waitForTimeout(900);
    await page.emulateMedia({ reducedMotion: 'reduce' });
    expect(await layer('vault').evaluate(node => getComputedStyle(node).transitionDuration)).toBe('0s');
    await expect(stage).toHaveAttribute('data-motion', 'reduced');
    const still = await headerFrame(page);
    await page.waitForTimeout(400);
    expect(await headerFrame(page)).toBe(still);
    // Header data is shown on every tab without being read again.
    const before = graphReads(state).length;
    await page.getByRole('tab', { name: 'Settings', exact: true }).click();
    await expect(page.getByRole('tabpanel')).toContainText('Settings module loaded');
    await expect(header(page)).toBeVisible();
    await expect(page.locator('.hm-space-graph-caption')).toContainText('199 entities · 328 relations');
    expect(graphReads(state).length).toBe(before);
    expect(state.errors).toEqual([]);
});

// #3103 and #3437: a still graph redraws for nothing, yet its names are measured in the web font. When that font arrives
// late, they are placed again: the result is the one of a load that had the font from the start. Which font the machine
// falls back to differs between platforms, so the width of a name is fixed by the test while Instrument Sans is not
// loaded (wide enough that the fixture cannot place the same names), and is the real one once it is.
test('header names are placed again when the web font arrives after a still graph', async ({ page }) => {
    await page.emulateMedia({ reducedMotion: 'reduce' });
    await page.setViewportSize({ width: 390, height: 844 });
    await page.addInitScript(() => {
        const measure = CanvasRenderingContext2D.prototype.measureText;
        CanvasRenderingContext2D.prototype.measureText = function (value) {
            return document.fonts.check('12px "Instrument Sans"') ? measure.call(this, value) : { width: String(value).length * 9 };
        };
    });
    const names = ['Quarterly invoicing reconciliation', 'Multi-currency settlement ledger', 'Tax migration working group'];
    await serveSpace(page, { responses: { graph_status: graphStatus({ label: index => names[index] ?? null }) } });
    let release;
    let held = new Promise(resolve => { release = resolve; });
    await page.route('**/InstrumentSans*.woff2', async route => { await held; await route.fallback(); });
    const drawn = () => page.locator('[data-graph-depth="front"] .hm-space-graph-label').allTextContents();
    const mount = async () => {
        await expect(page.locator('#loginOverlay')).toHaveCSS('opacity', '0');
        expect(await mountSpaceBase(page, { modules: ['graph'] })).toBe(true);
        await expect(page.locator('[data-graph-depth="front"] .hm-space-graph-stage svg path').first()).toBeAttached();
    };
    // The names of the drawing, and whether each lies wholly inside its drawing area.
    const inside = () => page.evaluate(() => {
        const area = document.querySelector('[data-graph-depth="front"] .hm-space-graph-stage').getBoundingClientRect();
        return [...document.querySelectorAll('[data-graph-depth="front"] .hm-space-graph-label')].map(label => {
            const box = label.getBoundingClientRect();
            return box.left >= area.left && box.right <= area.right && box.top >= area.top && box.bottom <= area.bottom;
        });
    });
    await page.goto(`${ORIGIN}/#/dashboard`, { waitUntil: 'domcontentloaded' });
    await mount();
    expect(await page.evaluate(() => document.fonts.status)).toBe('loading');
    const fallback = await drawn();
    release();
    await page.evaluate(() => document.fonts.ready);
    await expect.poll(drawn).not.toEqual(fallback);
    const late = await drawn();
    const lateInside = await inside();
    held = Promise.resolve();
    await page.reload();
    await page.evaluate(() => document.fonts.ready);
    await mount();
    await expect.poll(async () => (await drawn()).length).toBeGreaterThan(0);
    const early = await drawn();
    expect(fallback, 'the names measured wide must not be the ones of the loaded font').not.toEqual(early);
    expect(late).toEqual(early);
    expect(lateInside).toEqual(late.map(() => true));
});

// PR #1561 R1-F1: with Activity composed alongside, an automatic cycle never
// polls graph_status (the #1513 budget); entry and manual refresh still read it.
test('automatic refresh cycles never poll the LONG graph, with Activity composed', async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    const state = await open(page, {}, { activity: true });
    await expect(header(page)).toBeVisible();
    // Activity's own entry read asks graph_status without the graph.
    const full = () => graphReads(state).filter(call => call.arguments.include_graph === true).length;
    expect(full()).toBe(2);
    const cycle = () => page.evaluate(() => window.__spaceBaseController.refresh({ automatic: true }).catch(() => {}));
    // The header may render before the initial refresh finishes; drain any
    // coalesced entry flight before measuring two distinct automatic cycles.
    await cycle();
    await header(page).click();
    const dialog = explorer(page);
    await expect(dialog).toContainText('Memory Vault');
    await dialog.getByRole('button', { name: 'Inspect Project Mesh', exact: true }).press('Enter');
    const relation = dialog.locator('[data-graph-details] section').nth(1).getByRole('button').first();
    const neighbor = await relation.locator('span').last().innerText();
    await relation.click();
    const heading = dialog.locator('.hm-space-graph-heading');
    await expect(heading).toHaveText(neighbor);
    await dialog.getByRole('button', { name: 'Show neighborhood' }).click();
    await dialog.getByRole('button', { name: 'Zoom in' }).click();
    const position = () => dialog.locator('.is-selected .hm-space-graph-target').evaluate(el =>
        ['cx', 'cy', 'r'].map(attr => el.getAttribute(attr)));
    const zoomed = await position();
    const before = state.calls.length;
    // Each call resolves once its whole cycle has settled.
    await cycle(); await cycle();
    expect(state.calls.slice(before).filter(call => call.tool === 'space_info').length).toBeGreaterThanOrEqual(2);
    expect(state.calls.slice(before).filter(call => call.tool === 'graph_status')).toEqual([]);
    await expect(heading).toHaveText(neighbor);
    await expect(dialog.getByRole('button', { name: 'Show full graph' })).toBeVisible();
    expect(await position()).toEqual(zoomed);
    await dialog.getByRole('button', { name: '← Back' }).click();
    await expect(heading).toHaveText('Project Mesh');
    await page.keyboard.press('Escape');
    await expect(header(page)).toBeVisible();
    await page.locator('#portalRefresh').click();
    await expect.poll(full).toBe(4);
    expect(state.errors).toEqual([]);
});

test('animation and observers stop with the route and with the session', async ({ page }) => {
    await page.addInitScript(() => {
        const Native = window.ResizeObserver, live = new Set();
        window.__graphObservers = live;
        window.ResizeObserver = class extends Native {
            observe(target, options) { if (target?.closest?.('.hm-space-graph, [data-graph-explorer]')) live.add(this); return super.observe(target, options); }
            disconnect() { live.delete(this); return super.disconnect(); }
        };
        const raf = window.requestAnimationFrame.bind(window);
        window.__frames = 0;
        window.requestAnimationFrame = callback => raf(time => { window.__frames++; callback(time); });
    });
    await page.setViewportSize({ width: 1440, height: 900 });
    const state = await open(page);
    const observers = () => page.evaluate(() => window.__graphObservers.size);
    const frames = async () => { const a = await page.evaluate(() => window.__frames); await page.waitForTimeout(300); return (await page.evaluate(() => window.__frames)) - a; };
    // Two header drawings (Memory Vault and Documents), then the explorer.
    await expect.poll(observers).toBe(2);
    expect(await frames()).toBeGreaterThan(3);
    await header(page).click();
    await expect.poll(observers).toBe(3);
    // The fixture mounts over #/dashboard; a real route change disposes it.
    await page.evaluate(() => { location.hash = '#/spaces'; });
    await expect(page.locator('[data-space-base], [role="dialog"]')).toHaveCount(0);
    await expect.poll(observers).toBe(0);
    expect(await frames()).toBeLessThanOrEqual(1);
    expect(await mountSpaceBase(page, { modules: ['graph'] })).toBe(true);
    await expect(header(page)).toBeVisible();
    await expect.poll(observers).toBe(2);
    // A 401 ends the session: drawing, explorer and loop end with it.
    await header(page).click();
    state.responses.graph_status = undefined;
    await page.route('**/api/tool', route => route.fulfill({ status: 401, contentType: 'application/json', body: '{"status":"error"}' }));
    // The modal explorer covers the shell refresh; the frame's own refresh
    // takes the same transport, whose 401 ends the session.
    await page.evaluate(() => window.__spaceBaseController.refresh().catch(() => {}));
    await expect(page.locator('#loginOverlay')).not.toHaveCSS('opacity', '0');
    await expect(page.locator('[data-space-base], [role="dialog"]')).toHaveCount(0);
    await expect.poll(observers).toBe(0);
    expect(await frames()).toBeLessThanOrEqual(1);
});

test('honest states: loading, unbound, unconfigured, unreachable, unavailable, empty, error, stale, unauthorized', async ({ page }, info) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    // A first failure has no last known state to show.
    const state = await open(page, { responses: { graph_status: { status: 'error', message: 'private server body' } } });
    const slot = page.getByRole('group', { name: 'Space graph', exact: true });
    // The documentary graph's own wording: its tab brings it to the front of the header.
    await page.evaluate(() => window.__spaceBaseController.select('documents').catch(() => {}));
    await expect(page.locator('[data-graph-depth="front"]')).toHaveAttribute('data-graph-memory', 'documents');
    const expectState = async (kind, text) => {
        await expect(slot.locator(`[data-graph-state="${kind}"]`)).toBeVisible();
        if (text) await expect(slot).toContainText(text);
    };
    await expectState('error', 'Could not load the knowledge graph');
    await expect(slot).not.toContainText('private server body');
    const refresh = async response => { state.responses.graph_status = response; await page.locator('#portalRefresh').click(); };
    await refresh({ status: 'ok', connected: false, embedded: true, bound: false });
    await expectState('unbound', 'appears after the first LONG indexing');
    await expect(page.locator('[data-space-base] dl > div').nth(3)).toHaveText('DocumentsDOCS—');
    await refresh({ status: 'ok', connected: false, message: 'No Graph Memory connection is configured' });
    await expectState('unconfigured', 'not connected');
    await refresh({ status: 'ok', connected: true, reachable: false, error: 'private backend detail' });
    await expectState('unreachable', 'LONG memory is unreachable');
    await expect(slot).not.toContainText('private backend detail');
    await refresh({ status: 'ok', connected: true, reachable: true, graph_stats: { document_count: 3 }, graph_view: { status: 'unavailable', message: 'Graph data is unavailable.' } });
    await expectState('unavailable');
    // No document was ingested (this synthetic answer reports zero): an honest empty state, not a sparse graph.
    await refresh(graphStatus({ nodes: 0, truncated: false }));
    await expectState('empty', 'No document is indexed yet');
    await refresh({ ...graphStatus({ nodes: 0, truncated: false }), graph_stats: { document_count: 3, entity_count: 2, relation_count: 0, entity_types: {} } });
    await expectState('empty', 'Not enough linked entities');
    // A later failure keeps the last known state, labelled as such.
    await refresh({ status: 'error', message: 'private server body' });
    await expectState('empty', 'Showing the last known state; refresh failed.');
    await expect(slot).not.toContainText('private server body');
    await refresh({ ...graphStatus({ nodes: 0, truncated: false }), status: 'partial' });
    await expectState('partial', 'Graph data is incomplete');
    await expect(slot).not.toContainText('No document is indexed yet');
    // Hostile labels are data: drawn and listed as text.
    await refresh(graphStatus({ label: index => index === 0 ? HOSTILE : null }));
    await expect(header(page)).toBeVisible();
    await refresh({ status: 'error', message: 'private server body' });
    await expect(slot.locator('.hm-space-graph-caption')).toContainText('Last known graph · refresh failed');
    await capture(page, info, '1512-stale');
    await header(page).click();
    await expect(explorer(page)).toContainText('the latest refresh failed');
    await explorer(page).getByRole('searchbox', { name: 'Find a node' }).fill('onerror');
    await expect(explorer(page).locator('.hm-space-graph-list')).toContainText(HOSTILE);
    expect(await page.evaluate(() => window.__portal781Xss)).toBeUndefined();
    await page.keyboard.press('Escape');
    // A retry after the failure keeps the warning, in the header and the explorer, until a read answers (#2697).
    let answer;
    const answered = new Promise(resolve => { answer = resolve; });
    const retried = graphReads(state).length;
    delete state.responses.graph_status;
    state.handlers = { ...state.handlers, graph_status: () => answered };
    await page.locator('#portalRefresh').click();
    await expect.poll(() => graphReads(state).length).toBeGreaterThan(retried);
    await expect(slot.locator('.hm-space-graph-caption')).toContainText('Last known graph · refresh failed');
    await header(page).click();
    await expect(explorer(page)).toContainText('the latest refresh failed');
    await page.keyboard.press('Escape');
    answer(graphStatus());
    await expect(slot.locator('.hm-space-graph-caption')).not.toContainText('refresh failed');
    await expect(slot.locator('.hm-space-graph-caption')).toContainText('entities');
    delete state.handlers.graph_status;
    await refresh({ status: 'error', message: "Access denied to space 'billing-api'" });
    await expectState('unauthorized', 'not available with your access');
    await expect(slot.locator('.hm-space-graph-stage, .hm-space-graph-caption')).toHaveCount(0);
    await capture(page, info, '1512-unauthorized');
    // Loading keeps no stale drawing from another space.
    const release = state.hold('graph_status');
    state.responses.graph_status = graphStatus();
    expect(await mountSpaceBase(page, { modules: ['graph'], spaceId: 'second-space' })).toBe(true);
    await expectState('loading', 'Loading the knowledge graph');
    await capture(page, info, '1512-loading');
    release();
    await expect(header(page)).toBeVisible();
    expect(state.errors).toEqual([]); expect(state.unexpected).toEqual([]);
});

test('the graph module joins the closed registry, refuses a second graph owner and composes with LONG', async ({ page }) => {
    await open(page);
    await expect(header(page)).toBeVisible();
    // Refused: a caller graph slot, a duplicate, an unknown module. Accepted:
    // a caller header count and the LONG module, which owns the header count.
    const results = await page.evaluate(() => [{ modules: ['graph'], slots: { graph: 'Caller graph slot' } },
        { modules: ['graph', 'graph'] }, { modules: ['graph', 'nope'] },
        { modules: ['graph'], headerCounts: () => ({ documents: 7, vault: null }) }, { modules: ['long', 'graph'] }]
        .map((composition, index) => {
            let result;
            AdminViews.register(`__space_graph_refusal_${index}`, (target, params, ctx) => {
                result = HivemindLegacyHost.spaceBase.render(target, params, ctx, composition);
            });
            HivemindLegacyHost.mountRoute(document.getElementById('content'), { view: `__space_graph_refusal_${index}`,
                params: { spaceId: 'billing-api' }, sessionGeneration: HivemindLegacyHost.session.current() });
            return result === null ? null : !!result;
        }));
    expect(results).toEqual([null, null, null, true, true]);
    await expect(header(page)).toBeVisible();
});

// PR #1561 R2-F1: a space refusal hides the graph until access is
// revalidated, including while the recheck loads and after it fails; the
// cached names never come back without a successful metadata read.
test('a space refusal stays latched until access is revalidated', async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    const state = await open(page);
    const slot = page.getByRole('group', { name: 'Space graph', exact: true });
    await expect(header(page)).toBeVisible();
    const cycle = () => page.evaluate(() => { void window.__spaceBaseController.refresh({ automatic: true }).catch(() => {}); });
    state.responses.space_info = { status: 'error', message: "Access denied to space 'billing-api'" };
    await page.locator('#portalRefresh').click();
    await expect(slot.locator('[data-graph-state="unauthorized"]')).toBeVisible();
    delete state.responses.space_info;
    const release = state.hold('space_info');
    await cycle();
    await expect(page.locator('[data-space-base]')).toHaveAttribute('data-read-status', 'loading');
    await expect(slot.locator('.hm-space-graph-stage, .hm-space-graph-caption')).toHaveCount(0);
    state.responses.space_info = { status: 'error', message: 'transport failed' };
    release();
    await expect(page.locator('[data-space-base]')).toHaveAttribute('data-read-status', 'error');
    await expect(slot.locator('.hm-space-graph-stage, .hm-space-graph-caption')).toHaveCount(0);
    await expect(slot).not.toContainText('Hivemind');
    delete state.responses.space_info;
    await cycle();
    await expect(page.locator('[data-space-base]')).toHaveAttribute('data-read-status', 'ready');
    await expect(header(page)).toBeVisible();
    expect(state.errors).toEqual([]);
});

test('full screen keeps a readable entity sheet and answers from the displayed graph', async ({ page }, info) => {
    await page.setViewportSize({ width: 1920, height: 1080 });
    await page.addInitScript(() => localStorage.setItem('hivemind.portal.theme', 'dark'));
    const graph = graphStatus({ nodes: 24, truncated: false, label: i => ['Atlas', 'Atlas operations and continuity working group'][i] });
    graph.graph_view.nodes[0].description = 'Atlas tracks service continuity.\nThe working group meets every Thursday.';
    graph.graph_view.edges.push({ id: 'atlas-out', from: 'n1', to: 'n4', type: 'SUPPORTS', weight: 1 });
    graph.graph_view.total_edge_count = ++graph.graph_view.edge_count;
    let sendAnswer;
    const generated = new Promise(resolve => { sendAnswer = resolve; });
    const reply = 'The Atlas working group meets every Thursday at 10 am. It reviews service continuity and follows up on open actions from the previous meeting. [1]';
    const state = await open(page, { handlers: {
        graph_status: () => graph,
        long_query: async args => {
            await generated;
            return { status: 'ok', space_id: 'billing-api', corpora: [{ scope: 'mid_archive', status: 'ok' }],
                answer: { status: 'ok', text: reply, citations: [1] },
                answer_graph: args.query === 'Which source?' ? { status: 'ok', nodes: [
                    { id: 'd1', label: 'atlas.md', node_type: 'document', type: 'Document' }
                ], edges: [] } : { status: 'ok', nodes: [
                    { id: 'a1', label: 'Thursday', type: 'Day', node_type: 'entity' },
                    { id: 'd1', label: 'atlas.md', node_type: 'document', type: 'Document' },
                ], edges: [{ from: 'd1', to: 'a1', type: 'MENTIONS' }] },
                sources: [{ number: 1, scope: 'mid_archive', passage: 'Thursday at 10am. Agenda: service continuity and open actions from the last meeting.', filename: 'atlas.md', path: '', capturedAt: '', ingestedAt: '' }] };
        },
    } });
    await expect(page.locator('html')).toHaveAttribute('data-hm-theme', 'dark');
    await header(page).click();
    const modal = explorer(page);
    await modal.getByRole('button', { name: 'Inspect Atlas', exact: true }).press('Enter');
    await modal.getByRole('button', { name: 'Zoom in' }).click();
    const canvasRadius = () => modal.locator('.hm-space-graph-node.is-selected .hm-space-graph-mesh').getAttribute('r');
    const zoomedRadius = await canvasRadius();
    const enter = modal.getByRole('button', { name: 'Full screen', exact: true });
    await enter.click();
    const sheet = modal.getByRole('complementary', { name: 'Node details' });
    const questions = modal.getByRole('region', { name: 'Ask the Memory Vault' });
    await expect(questions.getByRole('textbox', { name: 'Question' })).toBeInViewport({ timeout: 1800 });
    for (const [width, height] of [[1920, 1080], [2560, 1440]]) {
        await page.setViewportSize({ width, height });
        const canvas = await modal.getByRole('group', { name: 'Graph canvas' }).boundingBox();
        const panel = await sheet.boundingBox();
        const dock = await questions.boundingBox();
        expect(dock.y).toBeGreaterThanOrEqual(panel.y + panel.height - 1);
        expect(dock.width).toBeGreaterThan(width * .85);
        const bounds = await modal.boundingBox();
        expect(bounds.width).toBeCloseTo(width, -1);
        expect(bounds.height).toBeCloseTo(height, -1);
        expect(canvas.width / panel.width).toBeCloseTo(2, 1);
        expect(canvas.height).toBeGreaterThan(height * .70);
        await expect(sheet.getByRole('heading', { name: 'Facts' })).toBeVisible();
        for (const target of [sheet.getByText('Atlas tracks service continuity.', { exact: false }),
            sheet.locator('.hm-space-graph-list button span').first()]) {
            expect(await target.evaluate(el => parseFloat(getComputedStyle(el).fontSize))).toBeGreaterThanOrEqual(18);
        }
        expect((await spaceContrast(page, '[role="dialog"] .hm-space-graph-side')).failures).toEqual([]);
        await capture(page, info, 'fullscreen-atlas-' + width);
    }
    await sheet.getByRole('button', { name: /related to Atlas operations/i }).click();
    await expect(sheet.getByText('No factual description returned for this entity.')).toBeVisible();
    await page.evaluate(() => window.__spaceBaseController.refresh({ automatic: true }));
    await sheet.getByRole('button', { name: '← Back' }).click();
    await expect(sheet.getByRole('heading', { name: 'Atlas', exact: true })).toBeVisible();
    await questions.getByRole('textbox', { name: 'Question' }).fill('When does the working group meet?');
    await questions.getByRole('button', { name: 'Ask question', exact: true }).click();
    await expect(questions.getByRole('status')).toHaveText('Preparing a sourced answer…');
    await expect(questions.getByRole('button', { name: 'Ask question' })).toBeDisabled();
    sendAnswer();
    await expect(questions.getByText(reply)).toBeVisible();
    await expect(modal.getByRole('button', { name: 'Inspect Thursday' })).toBeVisible();
    await expect(modal.getByRole('button', { name: 'Inspect atlas.md' })).toBeVisible();
    await expect(modal.getByRole('button', { name: 'Inspect Atlas', exact: true })).toHaveCount(0);
    await expect(questions.getByRole('region', { name: 'Question and answer' })).toBeVisible();
    await page.setViewportSize({ width: 1920, height: 1080 });
    const response = questions.locator('.hm-space-graph-response');
    expect((await response.boundingBox()).height).toBeLessThanOrEqual(1080 * .26 + 1);
    await modal.getByRole('button', { name: 'Fit graph' }).click();
    await capture(page, info, 'fullscreen-atlas-answer');
    await modal.getByRole('button', { name: 'Zoom in' }).click();
    expect(state.calls.filter(c => c.tool === 'long_query').map(c => c.arguments.answer_scopes)).toEqual([['mid_archive']]);
    await questions.getByRole('button', { name: /atlas.md/ }).click();
    await expect(questions.getByText('Thursday at 10am.', { exact: false })).toBeVisible();
    await expect(questions.getByRole('heading', { name: 'atlas.md' })).toBeFocused();
    await questions.getByRole('button', { name: 'Back to answer' }).press('Enter');
    await expect(questions.getByRole('textbox', { name: 'Question' })).toBeFocused();
    await page.setViewportSize({ width: 390, height: 844 });
    await expect(questions.getByRole('textbox', { name: 'Question' })).toBeInViewport();
    await questions.getByRole('button', { name: 'Dismiss answer' }).click();
    await expect(questions.getByRole('region', { name: 'Question and answer' })).toHaveCount(0);
    await expect(questions.getByRole('textbox', { name: 'Question' })).toBeFocused();
    await sheet.getByRole('heading', { name: 'Atlas', exact: true }).scrollIntoViewIfNeeded();
    expect(await modal.evaluate(el => el.scrollWidth <= el.clientWidth + 1)).toBe(true);
    await page.setViewportSize({ width: 1920, height: 1080 });
    await modal.getByRole('button', { name: 'Exit full screen' }).focus();
    await page.keyboard.press('Escape');
    await expect(enter).toBeFocused();
    await expect.poll(canvasRadius).toBe(zoomedRadius);
    const input = questions.getByRole('textbox', { name: 'Question' });
    await input.fill('Which source?');
    await input.press('Enter');
    await expect(modal.locator('[data-node]')).toHaveCount(1);
    await expect(modal.getByRole('button', { name: 'Inspect atlas.md' })).toBeVisible();
    await input.fill('Another question');
    await expect.poll(canvasRadius).toBe(zoomedRadius);
    await expect(input).toBeFocused();
    await expect(sheet.getByRole('heading', { name: 'Atlas', exact: true })).toBeVisible();
});
