import { test, expect } from '@playwright/test';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { PORTAL_ENTRY, REACT_ENTRY, smallTouchTargets } from './fixtures/portal-entry.mjs';
import { compareDashboardDesignSystem } from './fixtures/dashboard-design-system.mjs';
import { expectModernSelectedClear, expectModernLabelAssociation, recordToolDispatchRoute, scopedOntologyFixture } from './fixtures/portal-634.mjs';

const STATIC = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../../src/live_mem/static');
// Unique intercepted origin: no shared server, port, account or production token.
const ORIGIN = 'http://portal-graph-627.e2e';
const PROOF = process.env.GRAPH_627_PROOF;
test.use({ hasTouch: true });

export function graphFixture() {
    const nodes = Array.from({ length: 160 }, (_, i) => ({
        id: `n${i + 1}`, label: i === 0 ? 'Hivemind' : i === 1 ? 'Project Mesh' :
            i >= 136 ? `Source ${i - 135} — architecture.md` : `Concept ${i + 1} — collective memory`,
        type: i >= 136 ? 'Document' : 'Concept', node_type: i >= 136 ? 'document' : 'entity',
        mentions: 160 - i, description: i === 0 ? 'Open memory layer for agents.' : 'A deterministic graph fixture.',
        ...(i >= 136 ? { filename: `architecture-${i - 135}.md` } : {}),
    }));
    const edges = [
        { id: 'e1', from: 'n1', to: 'n2', type: 'USES' },
        { id: 'e2', from: 'n3', to: 'n1', type: 'SUPPORTS' },
        { id: 'e3', from: 'n137', to: 'n1', type: 'MENTIONS' },
        ...Array.from({ length: 317 }, (_, i) => ({
            id: `e${i + 4}`, from: `n${4 + i % 156}`, to: `n${4 + (i * 13 + 1) % 156}`,
            type: i % 3 ? 'RELATED_TO' : 'MENTIONS', weight: 1,
        })),
    ];
    return { status: 'ok', nodes, edges, node_count: 160, edge_count: 320,
        total_node_count: 223, total_edge_count: 420, truncated: true };
}

function hubFixture(neighbors) {
    const graph = graphFixture();
    graph.edges = [
        ...Array.from({ length: neighbors }, (_, i) => ({ id: `hub${i}`, from: 'n1', to: `n${i + 2}`, type: 'USES' })),
        ...graph.edges.filter(edge => edge.from !== 'n1' && edge.to !== 'n1').slice(0, 320 - neighbors),
    ];
    return graph;
}

// Same graph projection as #634 realisticData(), copied from its read-only fixture.
function acceptanceFixture() {
    const types = ['Product', 'Protocol', 'Person', 'Team', 'Decision', 'Evidence', 'Service', 'Process', 'Policy', 'Region', 'Metric', 'Event', 'Asset', 'Constraint', 'Long entity type with operator-readable words'];
    const nodes = Array.from({ length: 160 }, (_, i) => i < 50 ? {
        id: `n${i + 1}`, label: `Source ${i + 1} — systemPatterns.md retained evidence`, filename: 'systemPatterns.md',
        type: 'Document', node_type: 'document', description: `Synthetic source ${i + 1}. <img src=x onerror="window.__portal634Xss=1">`, mentions: 0,
    } : {
        id: `n${i + 1}`, label: `Entity ${i + 1} — collective memory decision with a long readable label`,
        type: types[(i - 50) % types.length], node_type: 'entity',
        description: `Synthetic evidence for entity ${i + 1}. <img src=x onerror="window.__portal634Xss=1">`, mentions: i % 19 + 1,
    });
    const edges = nodes.flatMap((node, i) => [1, 17].map((distance, j) => ({
        id: `edge-${i * 2 + j + 1}`, from: node.id, to: nodes[(i + distance) % 160].id,
        type: i < 50 ? 'MENTIONS' : j ? 'SUPPORTS' : 'RELATED_TO', weight: 1,
    })));
    return { status: 'ok', nodes, edges, node_count: 160, edge_count: 320, total_node_count: 267, total_edge_count: 420, truncated: true };
}


for (const [width, height] of [[1440, 900], [768, 1024], [390, 844]]) {
    test(`634 five-node selection label clears node shapes at ${width}px`, async ({ page }) => {
        await page.setViewportSize({ width, height });
        const calls = await boot(page, acceptanceFixture());
        await page.waitForLoadState('networkidle');
        const before = calls.length;
        const dialog = page.getByRole('dialog', { name: /Knowledge graph/ });
        await dialog.getByRole('searchbox', { name: 'Find a node' }).fill('Entity 51');
        await dialog.locator('.hm-space-graph-list button').first().focus();
        await page.keyboard.press('Enter');
        await dialog.getByRole('button', { name: 'Show neighborhood' }).click();
        await expect(dialog.locator('.hm-space-graph-node')).toHaveCount(5);
        await expectModernSelectedClear(dialog, 'n51');
        await dialog.locator('[data-graph-details]').getByRole('button', { name: /Entity 52/ }).click();
        await dialog.getByRole('button', { name: '← Back' }).click();
        await expectModernSelectedClear(dialog, 'n51');
        await dialog.getByRole('button', { name: 'Zoom in' }).click();
        await expectModernSelectedClear(dialog, 'n51');
        await dialog.getByRole('button', { name: 'Fit graph' }).click();
        await expectModernSelectedClear(dialog, 'n51');
        const source = dialog.locator('.hm-space-graph-node .hm-space-graph-doc').first();
        if (width === 390) await source.tap(); else await source.click();
        await expect(dialog.locator('.hm-space-graph-heading')).toHaveText('systemPatterns.md');
        await dialog.getByRole('button', { name: '← Back' }).click();
        await expectModernSelectedClear(dialog, 'n51');
        await expect(dialog.locator('.hm-space-graph-node')).toHaveCount(5);
        expect(calls.length).toBe(before);
        await expect(dialog.locator('[data-graph-details] img')).toHaveCount(0);
        await capture(page, `five-node-clear-${width}`);
    });
}

for (const neighbors of [3, 60, 120]) {
    test(`mobile selected label remains readable with ${neighbors} neighbors`, async ({ page }) => {
        await page.setViewportSize({ width: 390, height: 844 });
        const calls = await boot(page, neighbors === 3 ? graphFixture() : hubFixture(neighbors));
        await page.waitForLoadState('networkidle');
        const before = calls.length;
        const dialog = page.getByRole('dialog', { name: /Knowledge graph/ });
        await dialog.getByRole('searchbox', { name: 'Find a node' }).fill('Hivemind');
        await dialog.locator('.hm-space-graph-list button').first().click();
        await dialog.getByRole('button', { name: 'Show neighborhood' }).click();
        await expect(dialog.locator('.hm-space-graph-node')).toHaveCount(neighbors + 1);
        await expectModernSelectedClear(dialog);
        await dialog.locator('[data-graph-details]').getByRole('button', { name: /Project Mesh/ }).click();
        await dialog.getByRole('button', { name: '← Back' }).click();
        await expectModernSelectedClear(dialog);
        await dialog.getByRole('button', { name: 'Zoom in' }).tap();
        await dialog.getByRole('button', { name: 'Zoom out' }).tap();
        await dialog.getByRole('button', { name: 'Fit graph' }).click();
        await expectModernSelectedClear(dialog);
        expect(calls.length, JSON.stringify(calls.slice(before).map(call => call.tool))).toBe(before);
        await capture(page, `hub-${neighbors}-390`);
    });
}

for (const width of [1440, 390]) {
    test(`SVG pointer selection keeps its hit target at ${width}px`, async ({ page }) => {
        await page.setViewportSize({ width, height: 900 });
        const graph = graphFixture(); graph.nodes = graph.nodes.slice(0, 3); graph.edges = graph.edges.slice(0, 2);
        const calls = await boot(page, graph);
        await page.waitForLoadState('networkidle');
        const before = calls.length;
        const dialog = page.getByRole('dialog', { name: /Knowledge graph/ });
        const node = dialog.getByRole('button', { name: 'Inspect Hivemind', exact: true });
        if (width === 390) await node.tap(); else await node.click();
        await expect(dialog.locator('.hm-space-graph-heading')).toHaveText('Hivemind');
        await expectModernSelectedClear(dialog);
        expect(calls.length).toBe(before);
    });


}

for (const [width, height] of [[1440, 900], [768, 1024], [390, 844]]) {
    test(`best-effort salient overview labels stay associated or suppressed at ${width}px`, async ({ page }) => {
        await page.setViewportSize({ width, height });
        await boot(page, graphFixture());
        const dialog = page.getByRole('dialog', { name: /Knowledge graph/ });
        const salient = dialog.getByRole('button', { name: 'Inspect Hivemind', exact: true });
        await expect(salient.locator('.hm-space-graph-mesh')).toBeVisible();
        await expect(salient).toHaveAttribute('aria-label', 'Inspect Hivemind');
        await expectModernLabelAssociation(dialog);
        await expect(dialog.locator('[data-graph-label-link]')).toHaveCount(0);
        await salient.focus(); await expectModernLabelAssociation(dialog);
        await capture(page, `associated-overview-${width}`);
    });
}

for (const width of [1440, 768, 390]) {
    for (const neighbors of [60, 120]) {
        test(`long hub labels retain ownership through focus pan and zoom at ${width}px with ${neighbors} neighbors`, async ({ page }) => {
            await page.setViewportSize({ width, height: width === 768 ? 1024 : width === 390 ? 844 : 900 });
            const graph = hubFixture(neighbors); graph.nodes[0].label = 'Hivemind — collective awareness and memory';
            const calls = await boot(page, graph);
            await page.waitForLoadState('networkidle');
            const before = calls.length;
            const dialog = page.getByRole('dialog', { name: /Knowledge graph/ });
            await dialog.getByRole('searchbox', { name: 'Find a node' }).fill('Hivemind');
            await dialog.locator('.hm-space-graph-list button').first().click();
            await dialog.getByRole('button', { name: 'Show neighborhood' }).click();
            await expect(dialog.locator('.hm-space-graph-node')).toHaveCount(neighbors + 1);
            await dialog.getByRole('button', { name: 'Inspect Project Mesh', exact: true }).focus();
            await expectModernSelectedClear(dialog);
            await dialog.getByRole('button', { name: 'Zoom in' }).click();
            await expectModernSelectedClear(dialog);
            await dialog.getByRole('button', { name: 'Fit graph' }).click();
            await expectModernSelectedClear(dialog);
            const neighbor = dialog.getByRole('button', { name: 'Inspect Project Mesh', exact: true });
            const shape = neighbor.locator('.hm-space-graph-mesh, .hm-space-graph-doc').first();
            const box = await shape.boundingBox();
            const hitPoint = { x: box.x + box.width / 2, y: box.y + box.height / 2 };
            const hitId = await page.evaluate(({x,y}) => document.elementFromPoint(x,y)?.closest('[data-node]')?.dataset.node, hitPoint);
            expect(hitId).toBeDefined(); expect(hitId).not.toBe('n1');
            const hitNode = graph.nodes.find(node => node.id === hitId);
            if (width === 390) await page.touchscreen.tap(hitPoint.x, hitPoint.y); else await page.mouse.click(hitPoint.x, hitPoint.y);
            await expect(dialog.locator('.hm-space-graph-heading')).toHaveText(hitNode.filename || hitNode.label);
            await dialog.getByRole('button', { name: '← Back' }).click();
            await expectModernSelectedClear(dialog);
            const canvas = dialog.getByRole('group', { name: 'Graph canvas' });
            await canvas.scrollIntoViewIfNeeded();
            const frame = await canvas.boundingBox();
            const emptyPoint = await canvas.evaluate(el => {
                const r = el.getBoundingClientRect();
                for (let y = r.top + 5; y < r.bottom - 5; y += 16) for (let x = r.left + 5; x < r.right - 5; x += 16) {
                    const hit = document.elementFromPoint(x, y);
                    if (hit && el.contains(hit) && !hit.closest('[data-node]')) return { x, y };
                }
                return null;
            });
            expect(emptyPoint).not.toBeNull();
            await page.mouse.move(emptyPoint.x, emptyPoint.y); await page.mouse.down();
            await page.mouse.move(emptyPoint.x + frame.width + 600, emptyPoint.y, { steps: 3 }); await page.mouse.up();
            await expect(dialog.locator('[data-label-for="n1"]')).toHaveCount(0);
            await expect(dialog.locator('.hm-space-graph-heading')).toHaveText(graph.nodes[0].label);
            await dialog.getByRole('button', { name: 'Fit graph' }).click();
            await expectModernSelectedClear(dialog);
            expect(calls.length).toBe(before);
        });
    }
}

for (const width of [1440, 768, 390]) {
    test(`selected chip reserves its full box for short and wide names at ${width}px`, async ({ page }) => {
        await page.setViewportSize({ width, height: width === 768 ? 1024 : width === 390 ? 844 : 900 });
        const graph = hubFixture(60); graph.nodes[0].label = 'I';
        const calls = await boot(page, graph);
        await page.waitForLoadState('networkidle');
        const dialog = page.getByRole('dialog', { name: /Knowledge graph/ });
        await dialog.getByRole('searchbox', { name: 'Find a node' }).fill('I');
        await dialog.locator('.hm-space-graph-list button').first().click();
        for (let i = 0; i < 10; i++) await dialog.getByRole('button', { name: 'Zoom out' }).click();
        await expectModernSelectedClear(dialog);
        await expect(dialog.locator('.hm-space-graph-heading')).toHaveText('I');
        graph.nodes[0].label = 'Ｈ'.repeat(40);
        const before = calls.filter(c => c.tool === 'graph_status' && c.arguments.include_graph).length;
        await page.locator('#portalRefresh').evaluate(el => el.click());
        // One read per header graph (Memory Vault and Documents) per refresh (#2697).
        await expect.poll(() => calls.filter(c => c.tool === 'graph_status' && c.arguments.include_graph).length).toBe(before + 2);
        await dialog.getByRole('searchbox', { name: 'Find a node' }).fill('Ｈ');
        await dialog.locator('.hm-space-graph-list button').first().click();
        await expect(dialog.locator('.hm-space-graph-heading')).toHaveText(graph.nodes[0].label);
        await expectModernSelectedClear(dialog);
        await capture(page, `associated-wide-${width}`);
    });
}

test('mobile long selected label fits the canvas and outranks neighbor focus', async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    const graph = hubFixture(60); graph.nodes[0].label = 'Hivemind — collective awareness and memory';
    const calls = await boot(page, graph);
    await page.waitForLoadState('networkidle');
    const before = calls.length;
    const dialog = page.getByRole('dialog', { name: /Knowledge graph/ });
    await dialog.getByRole('searchbox', { name: 'Find a node' }).fill('Hivemind');
    await dialog.locator('.hm-space-graph-list button').first().click();
    await dialog.getByRole('button', { name: 'Show neighborhood' }).click();
    await dialog.getByRole('button', { name: 'Inspect Project Mesh', exact: true }).focus();
    await expect(dialog.locator('.hm-space-graph-heading')).toHaveText(graph.nodes[0].label);
    const selected = dialog.locator('.hm-space-graph-node.is-selected');
    const label = dialog.locator('[data-label-for="n1"]');
    await expect(label).toBeVisible();
    await expectModernSelectedClear(dialog);
    await expect(selected).toHaveAttribute('aria-pressed', 'true');
    await capture(page, 'hub-long-label-390');
    expect(calls.length).toBe(before);
});

for (const width of [1440, 768, 390]) {
    test(`late font readiness preserves selected label geometry at ${width}px`, async ({ page }) => {
        await page.addInitScript(() => {
            const ready = new Promise(resolve => { window.releaseGraphFonts = resolve; });
            Object.defineProperty(document.fonts, 'status', { get: () => 'loading' });
            Object.defineProperty(document.fonts, 'ready', { get: () => ready });
            const measure = SVGTextContentElement.prototype.getComputedTextLength;
            window.graphLabelReads = 0;
            SVGTextContentElement.prototype.getComputedTextLength = function (...args) {
                if (this.classList.contains('hm-space-graph-label')) window.graphLabelReads++;
                return measure.apply(this, args);
            };
        });
        await page.setViewportSize({ width, height: 900 });
        const graph = hubFixture(60); graph.nodes[0].label = 'Hivemind — collective awareness and memory';
        const calls = await boot(page, graph);
        await page.waitForLoadState('networkidle');
        const before = calls.length;
        const dialog = page.getByRole('dialog', { name: /Knowledge graph/ });
        await dialog.getByRole('searchbox', { name: 'Find a node' }).fill('Hivemind');
        await dialog.locator('.hm-space-graph-list button').first().click();
        await dialog.getByRole('button', { name: 'Show neighborhood' }).click();
        await dialog.getByRole('button', { name: 'Inspect Project Mesh', exact: true }).focus();
        await expectModernSelectedClear(dialog);
        const reads = await page.evaluate(() => window.graphLabelReads);
        await page.evaluate(async () => { await document.fonts.load('13px "Instrument Sans"'); window.releaseGraphFonts(); });
        await expectModernSelectedClear(dialog);
        await dialog.getByRole('button', { name: 'Zoom in' }).click();
        await dialog.getByRole('button', { name: 'Fit graph' }).click();
        await expectModernSelectedClear(dialog);
        expect(await page.evaluate(() => window.graphLabelReads)).toBe(reads);
        expect(calls.length).toBe(before);
        await capture(page, `late-font-${width}`);
    });
}

test('text placement does not measure during pan zoom or resize', async ({ page }) => {
    await page.addInitScript(() => {
        const original = SVGTextContentElement.prototype.getComputedTextLength;
        window.graphLabelReads = 0;
        SVGTextContentElement.prototype.getComputedTextLength = function (...args) {
            if (this.classList.contains('hm-space-graph-label')) window.graphLabelReads++;
            return original.apply(this, args);
        };
    });
    await page.setViewportSize({ width: 1440, height: 900 });
    const graph = graphFixture(), calls = await boot(page, graph);
    await page.waitForLoadState('networkidle');
    const before = calls.length;
    const dialog = page.getByRole('dialog', { name: /Knowledge graph/ });
    await page.evaluate(() => document.fonts.ready);
    const reads = await page.evaluate(() => window.graphLabelReads);
    await dialog.getByRole('searchbox', { name: 'Find a node' }).fill('Hivemind');
    await dialog.locator('.hm-space-graph-list button').first().click();
    for (let i = 0; i < 3; i++) {
        await dialog.getByRole('button', { name: 'Zoom in' }).click();
        await dialog.getByRole('button', { name: 'Zoom out' }).click();
    }
    const canvas = dialog.getByRole('group', { name: 'Graph canvas' });
    await canvas.focus(); await page.keyboard.press('ArrowLeft');
    await dialog.getByRole('button', { name: 'Fit graph' }).click();
    await page.setViewportSize({ width: 390, height: 844 });
    await dialog.getByRole('button', { name: 'Fit graph' }).click();
    await expectModernSelectedClear(dialog);
    expect(await page.evaluate(() => window.graphLabelReads)).toBe(reads);
    expect(calls.length).toBe(before);
    graph.nodes[0].label = 'Refreshed Hivemind label with a longer name';
    await page.locator('#portalRefresh').evaluate(el => el.click());
    await expect(dialog.getByRole('button', { name: 'Inspect Refreshed Hivemind label with a longer name', exact: true })).toBeAttached();
    await dialog.getByRole('searchbox', { name: 'Find a node' }).fill('Refreshed Hivemind');
    await dialog.locator('.hm-space-graph-list button').first().click();
    await expectModernSelectedClear(dialog);
    expect(await page.evaluate(() => window.graphLabelReads)).toBe(reads);
    // Entry and one refresh, each reading the header's two graphs once (#2697).
    expect(calls.filter(call => call.tool === 'graph_status' && call.arguments.include_graph)).toHaveLength(4);
});

async function boot(page, graph = graphFixture(), { unauthorized = () => false } = {}) {
    const calls = [];
    await recordToolDispatchRoute(page);
    await page.route('**/*', async route => {
        const pathname = new URL(route.request().url()).pathname;
        const json = value => route.fulfill({ contentType: 'application/json', body: JSON.stringify(value) });
        if (pathname === '/health') return json({ version: 'graph-627-test' });
        if (pathname === '/api/spaces') return json({ status: 'ok', spaces: [{ space_id: 'demo' }] });
        if (pathname === '/api/tool') {
            const body = route.request().postDataJSON();
            // The session heartbeat has its own cadence and is outside graph interaction budgets.
            if (body.tool === 'system_health') {
                expect(body.arguments).toEqual({});
                return json({ status: 'degraded', version: 'graph-627-test', freshness: 'unavailable',
                    checked_at: null, expires_at: null, services: {} });
            }
            calls.push(body);
            if (body.tool === 'system_whoami') return json({ status: 'ok', client_name: 'Graph operator', auth_type: 'stored', permissions: ['read', 'write', 'manage'] });
            if (body.tool === 'space_info') return json({ status: 'ok', space_id: 'demo', description: 'Graph QA', owner: 'qa', hive_status_label: 'local_only', live: { notes_count: 0 }, bank: { files_count: 0 }, consolidation_queue: { lane_state: 'idle', latest_jobs: [], queued_job_ids: [] } });
            if (body.tool === 'live_read') {
                expect(route.request().headers()['x-portal-634-route']).toMatch(/^#\/spaces\/demo(?:\/overview)?$/);
                expect(body.arguments).toEqual({ space_id: 'demo', limit: 100 });
                return json({ status: 'ok', notes: [], total: 0 });
            }
            if (body.tool === 'space_summary') return json({ status: 'ok', synthesis_only: true, space_id: 'demo', synthesis: '' });
            if (body.tool === 'space_activity_summary') return json({ status: 'ok', scope: { spaces_count: 1 }, coverage: { complete: true }, series: {} });
            if (body.tool === 'graph_status' && unauthorized()) return route.fulfill({ status: 401, contentType: 'application/json', body: '{}' });
            if (body.tool === 'graph_status') return json({ status: 'ok', connected: true, reachable: true, binding: 'embedded', graph_view: graph });
            if (body.tool === 'ontology_get') {
                const result = scopedOntologyFixture(route.request().headers()['x-portal-634-route'], body.arguments,
                    { connected: true, graph_view: graph });
                expect(result, 'Scoped ontology read belongs to the route at dispatch').not.toBeNull();
                return json(result);
            }
            // The catalogue echoes the requested page (Space V2 Documents reads 100 at a time).
            if (body.tool === 'long_document_list') return json({ status: 'ok', documents: [], count: 0, total: 0, limit: body.arguments?.limit ?? 50, offset: body.arguments?.offset ?? 0 });
            // Space V2 Overview (#1584) reads its MID capture inventory and failed document history.
            if (body.tool === 'long_pending_list') return json({ status: 'ok', captures: [], count: 0, capture_count: 0, file_count: 0, limit: 25, offset: 0, partial: false, has_more: false, automation: { archive_enabled: true } });
            if (body.tool === 'long_ingest_list') return json({ status: 'ok', jobs: [], count: 0, total: 0, offset: 0 });
            throw new Error(`Unexpected request: ${body.tool}`);
        }
        const relative = pathname === '/' ? PORTAL_ENTRY : pathname.startsWith('/static/') ? pathname.slice(8) : '';
        if (relative && !relative.includes('..') && fs.existsSync(path.join(STATIC, relative))) {
            const contentType = { '.html': 'text/html', '.js': 'text/javascript', '.css': 'text/css', '.svg': 'image/svg+xml', '.woff2': 'font/woff2' }[path.extname(relative)];
            return route.fulfill({ contentType, body: fs.readFileSync(path.join(STATIC, relative)) });
        }
        return route.fulfill({ status: 404, body: '' });
    });
    await page.goto(`${ORIGIN}/#/spaces/demo/long/graph`);
    await expect(page.getByRole('dialog', { name: /Knowledge graph/ })).toBeVisible();
    // Overview publishes the graph before its final startup history read.
    // Freeze local-interaction call counts only after that read has started.
    await expect.poll(() => calls.filter(call => call.tool === 'long_ingest_list').length).toBe(1);
    // The Memory Vault ontology has settled when the compact line (#2698) shows its type badge, which needs the answered
    // section (until then the line says "Loading…"). The line shows the state only when it is not "Fixed": no state
    // Lozenge is the fixed ontology of a graph with nodes, and the empty corpus keeps its "Not applied · corpus empty" Lozenge.
    const ontology = page.locator('[data-ontology-context="mid_archive"]');
    await expect(ontology.locator('[data-slot="badge"]')).toHaveText('Automatic');
    await expect(ontology.getByText(/Loading…|Refreshing…/)).toHaveCount(0);
    if (graph.total_node_count) await expect(ontology.locator('[data-slot="lozenge"]')).toHaveCount(0);
    else await expect(ontology.locator('[data-slot="lozenge"]')).toHaveText('Not applied · corpus empty');
    return calls;
}

async function capture(page, name) {
    if (!PROOF) return;
    fs.mkdirSync(PROOF, { recursive: true });
    await page.screenshot({ path: path.join(PROOF, name + '.png'), fullPage: true });
}

for (const [width, height] of [[1440, 900], [390, 844]]) {
    test(`empty projection guides explicit panel navigation ${width}x${height}`, async ({ page }) => {
        await page.setViewportSize({ width, height });
        const graph = { status: 'ok', nodes: [], edges: [], total_node_count: 0, total_edge_count: 0 };
        const calls = await boot(page, graph);
        await page.waitForLoadState('networkidle');
        const dialog = page.getByRole('dialog', { name: /Knowledge graph/ });
        await expect(dialog).toContainText('no linked entities');
        await expect(dialog.locator('.hm-space-graph-canvas, [data-graph-details]')).toHaveCount(0);
        await capture(page, `empty-${width}`);
        // The entry reads the header's two graphs once each, the routed one shared (#2697).
        expect(calls.filter(c => c.tool === 'graph_status' && c.arguments.include_graph)).toHaveLength(2);
        expect(calls.filter(c => c.tool === 'long_document_list')).toHaveLength(0);
        expect(await smallTouchTargets(page, '[role="dialog"] button')).toEqual([]);
        expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBeTruthy();
        await dialog.getByRole('button', { name: 'Open Overview', exact: true }).focus();
        await page.keyboard.press('Enter');
        await expect(page.getByRole('tab', { name: 'Overview', exact: true })).toHaveAttribute('aria-selected', 'true');
        await expect.poll(() => calls.filter(c => c.tool === 'live_read').length).toBe(1);
        await page.goBack();
        await expect(dialog).toBeVisible();
        const documents = dialog.getByRole('button', { name: 'Open Documents', exact: true });
        if (width === 390) await documents.tap(); else await documents.click();
        await expect(page).toHaveURL(/\/documents$/);
        await expect(page.getByRole('tab', { name: 'Documents', exact: true })).toHaveAttribute('aria-selected', 'true');
        await expect(page.getByRole('searchbox', { name: 'Search documents' })).toBeVisible();
        await expect(page.locator('#content')).not.toContainText('Could not load documents');
        await expect.poll(() => calls.filter(c => c.tool === 'long_document_list').length).toBeGreaterThanOrEqual(1);
        expect(calls.filter(c => c.tool === 'long_document_list').length).toBeLessThanOrEqual(2);
        expect(calls.some(c => c.tool === 'ontology_get' && c.arguments.scope === 'document')).toBe(true);
        expect(calls.every(c => ['system_whoami', 'space_info', 'space_summary', 'space_activity_summary', 'live_read', 'graph_status', 'ontology_get', 'long_document_list', 'long_pending_list', 'long_ingest_list'].includes(c.tool))).toBeTruthy();
    });

    test(`zero local matches clear stale inspector and restore search focus ${width}x${height}`, async ({ page }) => {
        await page.setViewportSize({ width, height });
        const calls = await boot(page, graphFixture());
        await page.waitForLoadState('networkidle');
        const before = calls.length;
        const dialog = page.getByRole('dialog', { name: /Knowledge graph/ });
        const search = dialog.getByRole('searchbox', { name: 'Find a node' });
        await search.fill('Hivemind');
        await dialog.locator('.hm-space-graph-list button').first().click();
        await dialog.locator('[data-graph-details]').getByRole('button', { name: /Project Mesh/ }).click();
        await search.fill('No such node 627');
        await expect(dialog).toContainText('No matching node');
        await expect(dialog).toContainText('Try another name or type.');
        await expect(search).toBeFocused();
        await expect(dialog.locator('.hm-space-graph-node.is-selected')).toHaveCount(0);
        await expect(dialog.locator('[data-graph-details]')).toHaveCount(0);
        await page.keyboard.press('Enter');
        await expect(search).toHaveValue('No such node 627');
        const clear = dialog.getByRole('button', { name: 'Clear search', exact: true });
        expect(await smallTouchTargets(page, '[role="dialog"] [data-slot="empty-state"] button')).toEqual([]);
        await clear.focus(); await page.keyboard.press('Enter');
        await expect(search).toHaveValue(''); await expect(search).toBeFocused();
        await expect(dialog.getByRole('heading', { name: 'Most mentioned' })).toBeVisible();
        await search.fill('Hivemind'); await dialog.locator('.hm-space-graph-list button').first().click();
        await expect(dialog.locator('.hm-space-graph-heading')).toHaveText('Hivemind');
        await expect(dialog.getByRole('button', { name: '← Back' })).toBeDisabled();
        expect(calls.length).toBe(before);
        expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBeTruthy();
        await capture(page, `zero-matches-${width}`);
    });
}

for (const [width, height] of [[1440, 900], [768, 1024], [390, 844]]) {
    test(`dense graph local keyboard journey ${width}x${height}`, async ({ page }) => {
        await page.setViewportSize({ width, height });
        const calls = await boot(page, graphFixture());
        const dialog = page.getByRole('dialog', { name: /Knowledge graph/ });
        await expect(dialog).toContainText('160 / 223 nodes · 320 / 420 relations received');
        await expect(dialog).toContainText('Document');
        await dialog.getByRole('radio', { name: 'All nodes' }).or(dialog.getByRole('button', { name: 'All nodes' })).click();
        await expect(dialog.locator('.hm-space-graph-node')).toHaveCount(160);
        const before = calls.length;
        const search = dialog.getByRole('searchbox', { name: 'Find a node' });
        await search.fill('Hivemind');
        await dialog.locator('.hm-space-graph-list button').first().focus();
        await page.keyboard.press('Enter');
        const heading = dialog.locator('.hm-space-graph-heading');
        const details = dialog.locator('[data-graph-details]');
        await expect(heading).toHaveText('Hivemind');
        await expect(heading).toBeFocused();
        await expect(dialog.locator('.hm-space-graph-node.is-selected')).toHaveAttribute('aria-pressed', 'true');
        await expect(details).toContainText('Outgoing relations · 1');
        await expect(details).toContainText('Incoming relations · 2');
        await expect(details).toContainText('uses');
        await expect(details).toContainText('supports');
        const neighbor = details.getByRole('button', { name: /Project Mesh/ });
        if (width === 390) await neighbor.tap(); else await neighbor.click();
        await expect(heading).toHaveText('Project Mesh');
        await dialog.getByRole('button', { name: '← Back' }).click();
        await expect(heading).toHaveText('Hivemind');
        await details.getByRole('button', { name: 'architecture-1.md Document', exact: true }).click();
        await expect(heading).toHaveText('architecture-1.md');
        await expect(details).toContainText('Document reader identity is not returned');
        await expect(details.locator('a')).toHaveCount(0);
        await dialog.getByRole('button', { name: '← Back' }).click();
        if (width === 390) {
            await dialog.getByRole('button', { name: 'Zoom in' }).tap();
            await dialog.getByRole('button', { name: 'Zoom out' }).tap();
        } else {
            await dialog.getByRole('button', { name: 'Zoom in' }).click();
            await dialog.getByRole('button', { name: 'Zoom out' }).click();
        }
        await dialog.getByRole('button', { name: 'Fit graph' }).click();
        await expect(dialog.locator('.hm-space-graph-node.is-selected')).toHaveCount(1);
        await expect(dialog.locator('[data-graph-bounded]')).toContainText('Relations and sources describe only what is shown');
        expect(calls.length).toBe(before);
        const canvas = await dialog.getByRole('group', { name: 'Graph canvas' }).boundingBox();
        const inspector = await dialog.locator('.hm-space-graph-side').boundingBox();
        expect(inspector.x >= canvas.x + canvas.width - 1 || inspector.y >= canvas.y + canvas.height - 1).toBeTruthy();
        expect(await smallTouchTargets(page, '[role="dialog"] :is(.hm-space-graph-bar, .hm-space-graph-nav) button')).toEqual([]);
        await capture(page, `selected-${width}`);
        await heading.scrollIntoViewIfNeeded();
        await capture(page, `inspector-${width}`);
        expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBeTruthy();
    });
}

test('Fit uses visible bounds after zoom/pan and labels never shrink below reading size', async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    await boot(page, graphFixture());
    const dialog = page.getByRole('dialog', { name: /Knowledge graph/ });
    await dialog.getByRole('radio', { name: 'All nodes' }).or(dialog.getByRole('button', { name: 'All nodes' })).click();
    await dialog.getByRole('button', { name: 'Zoom in' }).click();
    const canvas = dialog.getByRole('group', { name: 'Graph canvas' });
    await canvas.focus(); await page.keyboard.press('ArrowLeft');
    await dialog.getByRole('button', { name: 'Fit graph' }).click();
    const geometry = await canvas.evaluate(el => {
        const screen = el.getBoundingClientRect();
        return [...el.querySelectorAll('.hm-space-graph-node')].map(g => {
            const r = g.querySelector('.hm-space-graph-mesh, .hm-space-graph-doc').getBoundingClientRect();
            return r.left >= screen.left && r.right <= screen.right && r.top >= screen.top && r.bottom <= screen.bottom;
        });
    });
    expect(geometry.every(Boolean)).toBeTruthy();
    await expectModernLabelAssociation(dialog);
    const labels = await dialog.locator('[data-label-for]').evaluateAll(nodes => nodes.map(node => node.getBoundingClientRect()));
    expect(labels.length).toBeGreaterThan(0); expect(labels.length).toBeLessThan(20);
    expect(labels.every(rect => rect.height >= 12)).toBeTruthy();
    for (let i = 0; i < labels.length; i++) for (let j = 0; j < i; j++) {
        const a = labels[i], b = labels[j];
        expect(a.right <= b.left || b.right <= a.left || a.bottom <= b.top || b.bottom <= a.top).toBeTruthy();
    }
});

test('missing neighbor and hostile labels stay honest and literal', async ({ page }) => {
    const graph = graphFixture();
    graph.edges[0].to = 'absent';
    graph.nodes[0].description = '<img src=x onerror="window.graphXss=1">';
    const calls = await boot(page, graph);
    await page.waitForLoadState('networkidle');
    const before = calls.filter(c => c.tool === 'graph_status' && c.arguments.include_graph).length;
    const dialog = page.getByRole('dialog', { name: /Knowledge graph/ });
    await dialog.getByRole('searchbox', { name: 'Find a node' }).fill('Hivemind');
    await dialog.locator('.hm-space-graph-list button').first().click();
    await expect(dialog.locator('[data-graph-details]')).toContainText('Neighbor not in this snapshot');
    await expect(dialog.locator('[data-graph-details] img')).toHaveCount(0);
    expect(await page.evaluate(() => window.graphXss)).toBeUndefined();
    expect(calls.filter(c => c.tool === 'graph_status' && c.arguments.include_graph)).toHaveLength(before);
});

test('200% zoom and viewport resize preserve readable local selection', async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    await boot(page, graphFixture());
    await page.evaluate(() => { document.documentElement.style.zoom = '2'; });
    const dialog = page.getByRole('dialog', { name: /Knowledge graph/ });
    await dialog.getByRole('searchbox', { name: 'Find a node' }).fill('Hivemind');
    await dialog.locator('.hm-space-graph-list button').first().click();
    await expect(dialog.locator('.hm-space-graph-heading')).toHaveText('Hivemind');
    await expectModernSelectedClear(dialog);
    const canvas = await dialog.getByRole('group', { name: 'Graph canvas' }).boundingBox();
    expect(canvas.width).toBeGreaterThan(250);
    await dialog.locator('.hm-space-graph-heading').scrollIntoViewIfNeeded();
    await capture(page, 'zoom-200');
    await page.setViewportSize({ width: 390, height: 844 });
    await page.evaluate(() => { document.documentElement.style.zoom = ''; });
    await dialog.getByRole('button', { name: 'Fit graph' }).click();
    await expect(dialog.locator('.hm-space-graph-heading')).toHaveText('Hivemind');
    await expectModernSelectedClear(dialog);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBeTruthy();
});

test('refresh discards synthetic IDs and detached selection handlers', async ({ page }) => {
    const graph = graphFixture();
    const calls = await boot(page, graph);
    await page.waitForLoadState('networkidle');
    const dialog = page.getByRole('dialog', { name: /Knowledge graph/ });
    await dialog.getByRole('searchbox', { name: 'Find a node' }).fill('Hivemind');
    const stale = await dialog.locator('.hm-space-graph-list button').first().elementHandle();
    await stale.click();
    graph.nodes[0].label = 'Different snapshot node';
    await page.locator('#portalRefresh').evaluate(el => el.click());
    await expect(dialog.locator('[data-graph-details]')).toHaveCount(0);
    await stale.evaluate(button => button.click());
    await expect(dialog.locator('[data-graph-details]')).toHaveCount(0);
    await expect(dialog.locator('.hm-space-graph-node.is-selected')).toHaveCount(0);
    // Entry and one refresh, each reading the header's two graphs once (#2697).
    expect(calls.filter(c => c.tool === 'graph_status' && c.arguments.include_graph)).toHaveLength(4);
});

// #1205 presentation contract migrated to the shared Space explorer.
async function engineColors(page) {
    return page.evaluate(() => {
        const panel = document.querySelector('[data-graph-explorer]');
        const token = name => {
            const probe = document.createElement('div');
            probe.style.color = `var(${name})`; panel.append(probe);
            const value = getComputedStyle(probe).color; probe.remove(); return value;
        };
        const style = selector => getComputedStyle(panel.querySelector(selector));
        return {
            actual: { document: style('.hm-space-graph-doc').fill, edge: style('.hm-space-graph-edge:not(.is-active)').stroke,
                activeEdge: style('.hm-space-graph-edge.is-active').stroke,
                canvas: style('.hm-space-graph-canvas').backgroundColor, text: style('.hm-space-graph-heading').color },
            expected: { document: token('--hm-elevation-surface-raised-default'), edge: token('--hm-color-text-subtlest'), activeEdge: token('--hm-color-chart-categorical-4'),
                canvas: token('--hm-elevation-surface-sunken'), text: token('--hm-color-text-default') },
            entity: style('.hm-space-graph-mesh').fill,
        };
    });
}

const themeCanvas = {};
for (const theme of ['light', 'dark']) for (const [width, height] of [[1440, 900], [768, 1024], [390, 844]]) {
    test(`1205 React graph follows the ${theme} theme with catalogue components ${width}x${height}`, async ({ page }) => {
        await page.emulateMedia({ colorScheme: theme });
        await page.setViewportSize({ width, height });
        const calls = await boot(page, graphFixture());
        await page.waitForLoadState('networkidle');
        const before = calls.length;
        await expect(page.locator('html')).toHaveAttribute('data-hm-theme', theme);
        const dialog = page.getByRole('dialog', { name: /Knowledge graph/ });
        await expect(dialog.locator('[data-graph-explorer]')).toHaveCount(1);
        await expect(dialog.locator('.hm-space-graph-canvas svg')).toHaveCount(1);
        await expect(page.locator('[data-hm-graph="react"], #sdGraphCanvas')).toHaveCount(0);
        for (const name of ['Fit graph', 'Zoom out', 'Zoom in']) await expect(dialog.getByRole('button', { name, exact: true })).toHaveAttribute('data-slot', 'button');
        const search = dialog.getByRole('searchbox', { name: 'Find a node' });
        await expect(search).toHaveAttribute('data-slot', 'input');
        await search.fill('Hivemind');
        await dialog.locator('.hm-space-graph-list button').first().click();
        await expect(dialog.locator('.hm-space-graph-heading')).toHaveText('Hivemind');
        await expect(dialog.locator('.hm-space-graph-heading')).toBeFocused();
        await expect(dialog.locator('[data-graph-details] [data-slot="badge"]')).toHaveCount(2);
        const colors = await engineColors(page);
        expect(colors.actual).toEqual(colors.expected);
        expect(colors.entity).toMatch(/^(rgb|#|color|oklch)/);
        themeCanvas[`${theme}-${width}`] = colors.actual.canvas;
        if (themeCanvas[`light-${width}`] && themeCanvas[`dark-${width}`]) expect(themeCanvas[`dark-${width}`]).not.toBe(themeCanvas[`light-${width}`]);
        expect(await page.evaluate(() => [...document.querySelectorAll('[id]')].map(node => node.id)
            .filter((id, index, all) => all.indexOf(id) !== index))).toEqual([]);
        await dialog.locator('[data-slot="dialog-panel"]').evaluate(el => { el.scrollTop = 0; });
        expect(await smallTouchTargets(page, '[role="dialog"] .hm-space-graph-bar button', { horizontal: true })).toEqual([]);
        await dialog.locator('.hm-space-graph-nav').scrollIntoViewIfNeeded();
        expect(await smallTouchTargets(page, '[role="dialog"] .hm-space-graph-nav button', { horizontal: true })).toEqual([]);
        expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBeTruthy();
        const scope = { scope: '[role="dialog"] .hm-coss', minimum: 6, screen: 'space' };
        await compareDashboardDesignSystem(page, `graph-${width}`, null, scope);
        if (width === 1440) {
            await compareDashboardDesignSystem(page, 'graph-fit-hover', { kind: 'hover', target: '[data-graph-explorer] .hm-space-graph-bar button[data-slot="button"]' }, scope);
            await compareDashboardDesignSystem(page, 'graph-search-focus', { kind: 'focus', target: 'input[aria-label="Find a node"]' }, scope);
        }
        await capture(page, `react-${theme}-${width}`);
        expect(calls.length).toBe(before);
    });
}

// PR #1356 R1-F1: each zoom control's 44px region is its own, up to its
// inner edge (the edge next to the other zoom control).
test('1205 React zoom taps at the inner edges act on their own control', async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await boot(page, graphFixture());
    const dialog = page.getByRole('dialog', { name: /Knowledge graph/ });
    const outButton = dialog.getByRole('button', { name: 'Zoom out' });
    const inButton = dialog.getByRole('button', { name: 'Zoom in' });
    const point = () => dialog.locator('[data-node="n2"] .hm-space-graph-target').evaluate(node => ({ x: Number(node.getAttribute('cx')), y: Number(node.getAttribute('cy')) }));
    const distance = async () => { const p = await point(); const b = await dialog.getByRole('group', { name: 'Graph canvas' }).boundingBox(); return Math.hypot(p.x - b.width / 2, p.y - b.height / 2); };
    await outButton.scrollIntoViewIfNeeded();
    const out = await outButton.boundingBox(), into = await inButton.boundingBox();
    const start = await distance();
    await page.touchscreen.tap(out.x + out.width - 2, out.y + out.height / 2);
    await expect.poll(distance).toBeLessThan(start);
    const after = await distance();
    await page.touchscreen.tap(into.x + 2, into.y + into.height / 2);
    await expect.poll(distance).toBeGreaterThan(after);
});

test('1205 React graph unmounts with its route and with its session', async ({ page }) => {
    await page.addInitScript(() => {
        const Native = window.ResizeObserver, live = new Set();
        window.__graphObservers = live;
        window.ResizeObserver = class extends Native {
            observe(target, options) { if (target?.classList?.contains('hm-space-graph-canvas')) live.add(this); return super.observe(target, options); }
            disconnect() { live.delete(this); return super.disconnect(); }
        };
    });
    let expired = false;
    const calls = await boot(page, graphFixture(), { unauthorized: () => expired });
    await page.waitForLoadState('networkidle');
    const initialReads = calls.filter(call => call.tool === 'graph_status' && call.arguments.include_graph).length;
    const observers = () => page.evaluate(() => window.__graphObservers.size);
    await expect.poll(observers).toBe(1);
    const dialog = page.getByRole('dialog', { name: /Knowledge graph/ });
    await dialog.getByRole('searchbox', { name: 'Find a node' }).fill('Hivemind');
    await dialog.locator('.hm-space-graph-list button').first().click();
    await page.evaluate(() => { location.hash = '#/spaces/demo/long/overview'; });
    await expect(dialog).toHaveCount(0);
    await expect.poll(observers).toBe(0);
    await page.evaluate(() => { location.hash = '#/spaces/demo/long/graph'; });
    await expect(dialog).toBeVisible();
    await expect.poll(observers).toBe(1);
    expect(calls.filter(call => call.tool === 'graph_status' && call.arguments.include_graph)).toHaveLength(initialReads);
    expired = true;
    await page.locator('#portalRefresh').evaluate(el => el.click());
    await expect(page.locator('#loginError')).toHaveText('Session expired.');
    await expect(dialog).toHaveCount(0);
    await expect.poll(observers).toBe(0);
    // The refresh read the header's two graphs once each before the session ended (#2697).
    expect(calls.filter(call => call.tool === 'graph_status' && call.arguments.include_graph)).toHaveLength(initialReads + 2);
});
