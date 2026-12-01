import { test, expect } from '@playwright/test';
import fs from 'node:fs';
import path from 'node:path';
import { serveSpace, ORIGIN, RENDERINGS, spaceContrast, HOSTILE } from './fixtures/space-frame-781.mjs';
import { installLong, mountSpaceLong, makeDocuments, HOSTILE_MARKDOWN } from './fixtures/space-long-1517.mjs';
import { REACT_ENTRY, smallTouchTargets } from './fixtures/portal-entry.mjs';
import { compareDashboardDesignSystem } from './fixtures/dashboard-design-system.mjs';
import { openSpaceSwitch } from './fixtures/space-switch-1520.mjs';

test.skip(!REACT_ENTRY, 'The LONG module composes into the existing React bootstrap');
const QA = process.env.HIVEMIND_QA1517_DIR;

async function open(page, options = {}, mount = {}) {
    const state = installLong(await serveSpace(page, options), options);
    state.ontologySpaceId = mount.spaceId ?? state.spaceId;
    state.handlers.ontology_get = async ({ space_id, scope }) => {
        expect(space_id).toBe(state.ontologySpaceId);
        expect(scope).toBe('document');
        const unbound = state.long.listError?.code === 'long_not_bound';
        return {
            status: 'ok', space_id, scope, kind: unbound ? 'unconfigured' : 'named',
            state: unbound ? 'pending' : 'ready', name: unbound ? '' : 'general',
            content: unbound ? '' : 'name: general\n', frozen: false,
            usage: unbound ? 'empty' : 'used', can_change: unbound, selection_etag: 'a'.repeat(64),
        };
    };
    // Documentary fixture for ordinary catalogue cases; explicit mixed cases below keep archives.
    state.long.documents = state.long.documents.map(d => ({ ...d, origin: 'document' }));
    await page.goto(`${ORIGIN}/#/dashboard`);
    await expect(page.locator('#loginOverlay')).toHaveCSS('opacity', '0');
    await expect(page.locator('html')).toHaveAttribute('data-hm-bootstrap', 'react-shell');
    expect(await mountSpaceLong(page, mount)).toBe(true);
    return state;
}
const long = page => page.locator('.hm-ldocs');
const rows = page => page.locator('.hm-ldocs [data-document-key]');
const coverage = page => page.locator('.hm-ldocs-count');
const more = page => page.getByRole('button', { name: /^Show \d+ more documents$/ });
async function loaded(page, count = 100) {
    await expect(rows(page)).toHaveCount(count);
    await expect(page.locator('.hm-ldocs')).not.toHaveAttribute('aria-busy', 'true');
}
async function capture(page, info, name, fullPage = false) {
    await page.evaluate(() => document.fonts.ready);
    const file = info.outputPath(`${name}.png`);
    await page.screenshot({ path: file, fullPage });
    if (QA) { fs.mkdirSync(QA, { recursive: true }); fs.copyFileSync(file, path.join(QA, `${name}.png`)); }
    await info.attach(name, { path: file, contentType: 'image/png' });
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
}
const listCalls = state => state.long.listLog.map(({ offset, limit, query, status, origin }) => ({ offset, limit, query, status, origin }));

test('server paging beyond 200 documents, coverage labels and header count', async ({ page }) => {
    const state = await open(page);
    state.long.documents.push(...makeDocuments(4).map((d, i) => ({ ...d, document_id: `archive-${i}`, origin: 'mid_archive' })));
    await loaded(page);
    await expect(coverage(page)).toContainText('100 of 250 documents');
    await expect(page.locator('.hm-space-base-properties')).toContainText('250');
    await more(page).click();
    await loaded(page, 200);
    await expect(coverage(page)).toContainText('200 of 250 documents');
    await more(page).click();
    await loaded(page, 250);
    await expect(coverage(page)).toContainText('250 of 250 documents');
    await expect(page.getByText('All 250 documents shown')).toBeVisible();
    await expect(page.getByRole('button', { name: /^Show \d+ more documents$/ })).toHaveCount(0);
    expect(listCalls(state)).toEqual([0, 100, 200].map(offset => ({ offset, limit: 100, query: undefined, status: undefined, origin: 'document' })));
    expect(new Set(await rows(page).evaluateAll(nodes => nodes.map(n => n.dataset.documentKey))).size).toBe(250);
    // Refresh re-reads every loaded page; no row is dropped or duplicated.
    const before = state.long.listLog.length;
    await page.locator('#portalRefresh').click();
    await expect.poll(() => state.long.listLog.length - before).toBe(3);
    await expect(rows(page)).toHaveCount(250);
    expect(state.errors).toEqual([]); expect(state.unexpected).toEqual([]);
});

test('search and server filters are server arguments; type filter and sort are disclosed loaded-subset tools', async ({ page }) => {
    const state = await open(page);
    await loaded(page);
    // Space V2 mock (#1946): one toolbar, then the table, with document-facing state names.
    await expect(page.locator('.hm-ldocs > .hm-space-toolbar + [data-slot="table-container"]')).toHaveCount(1);
    await expect(page.locator('.hm-ldocs > .hm-space-toolbar')).toHaveCount(1);
    await expect(page.locator('[data-document-key="doc-0000"]')).toContainText('Indexed');
    await expect(page.locator('[data-document-key="doc-0003"]')).toContainText('Indexing');
    await expect(page.locator('[data-document-key="doc-0005"]')).toContainText('Replaced');
    expect(await rows(page).evaluateAll(nodes => nodes.filter(n => /Succeeded|Running|Deprecated/.test(n.textContent)).length)).toBe(0);
    await page.getByRole('searchbox', { name: 'Search documents' }).fill('report-2');
    await expect.poll(() => listCalls(state).at(-1)?.query).toBe('report-2');
    await expect(rows(page).first()).toContainText('report-2');
        await page.getByRole('searchbox', { name: 'Search documents' }).fill('');
    await expect.poll(() => listCalls(state).at(-1)?.query).toBeUndefined();
    await loaded(page);
    // Sorting the 100 loaded of 250 is local and says so; the server order comes back on a second click.
    await page.getByRole('columnheader', { name: 'Document' }).getByRole('button').click();
    await expect(page.getByRole('columnheader', { name: 'Document' })).toHaveAttribute('aria-sort', 'ascending');
    await expect(coverage(page)).toContainText('loaded documents only');
    await expect(rows(page).first()).toContainText('activeContext-');
    await page.getByRole('columnheader', { name: 'Document' }).getByRole('button').click();
    await expect(page.getByRole('columnheader', { name: 'Document' })).toHaveAttribute('aria-sort', 'descending');
    await page.getByRole('columnheader', { name: 'Indexed' }).getByRole('button').click();
    await expect(page.getByRole('columnheader', { name: 'Indexed' })).toHaveAttribute('aria-sort', 'descending');
    await expect(coverage(page)).not.toContainText('loaded documents only');
    expect(listCalls(state).at(-1).offset).toBe(0);
    // Status condition is sent to the server.
    await page.getByRole('button', { name: 'Filter', exact: true }).click();
    await page.getByRole('option', { name: 'Status' }).or(page.getByRole('menuitem', { name: 'Status' })).first().click();
    const choice = name => page.getByRole('option', { name, exact: true }).or(page.getByRole('menuitemcheckbox', { name, exact: true })).or(page.getByRole('menuitem', { name, exact: true }));
    for (const name of ['Indexed', 'Indexing', 'Replaced']) await expect(choice(name).first()).toBeVisible();
    for (const name of ['Succeeded', 'Running', 'Deprecated']) await expect(choice(name)).toHaveCount(0);
    await page.getByRole('option', { name: 'Failed' }).or(page.getByRole('menuitemcheckbox', { name: 'Failed' })).or(page.getByRole('menuitem', { name: 'Failed' })).first().click();
    await expect.poll(() => listCalls(state).at(-1)?.status).toBe('failed');
    await page.keyboard.press('Escape');
    const failed = state.long.documents.filter(d => d.ingestion_status === 'failed').length;
    await expect(coverage(page)).toContainText(failed > 100 ? `100 of ${failed} documents` : `${failed} of ${failed} documents`);
    expect(listCalls(state).at(-1).offset).toBe(0);
    expect(state.errors).toEqual([]);
});

test('Show documents deep link opens the failed filter without leaving the route', async ({ page }) => {
    const state = await open(page, {}, { tab: 'memory', tier: 'short' });
    await expect(page.locator('[data-space-base]')).toHaveAttribute('data-read-status', 'ready');
    expect(state.long.listLog).toEqual([]);
    await page.evaluate(async () => {
        // What the alert's "Show documents" does: set the criteria, then select the Documents tab (#1693).
        await window.__spaceBaseController.act('longShowDocuments', { status: 'failed' });
        await window.__spaceBaseController.select('documents');
    });
    await expect(rows(page).first()).toBeVisible();
    expect(listCalls(state)[0]).toMatchObject({ offset: 0, limit: 100, status: 'failed' });
    expect(await page.evaluate(() => window.__spaceBaseController.snapshot().route)).toEqual({ tab: 'documents', tier: null });
    await expect(page.getByRole('group', { name: 'Document filters' })).toContainText('Status');
    await expect(page.getByRole('group', { name: 'Document filters' })).toContainText('Failed');
    expect(await rows(page).evaluateAll(nodes => nodes.every(n => /Failed/.test(n.textContent)))).toBe(true);
    await expect(page.getByRole('group', { name: 'Document filters' })).toBeFocused();
    // Already in the Documents graph: the same entry point returns to the catalogue.
    await page.getByRole('tab', { name: 'Document graph', exact: true }).click();
    await page.evaluate(() => window.__spaceBaseController.act('longShowDocuments', { origin: 'mid_archive' }));
    await expect(page.getByRole('tab', { name: 'Catalogue', exact: true })).toHaveAttribute('aria-selected', 'true');
    await expect(page.getByRole('group', { name: 'Document filters' })).toBeFocused();
    await expect.poll(() => listCalls(state).at(-1)).toMatchObject({ offset: 0, origin: 'document', status: undefined });
    expect(await page.evaluate(() => window.__spaceBaseController.snapshot().route)).toEqual({ tab: 'documents', tier: null });
});

test('an alert acting from Overview, before LONG was ever shown, opens the failed filter on the first request', async ({ page }) => {
    const state = await open(page, {}, { tab: 'overview' });
    await expect(page.locator('[data-space-base]')).toHaveAttribute('data-read-status', 'ready');
    expect(state.long.listLog).toEqual([]);
    await page.evaluate(async () => {
        await window.__spaceBaseController.act('longShowDocuments', { status: 'failed' });
        await window.__spaceBaseController.select('documents');
    });
    await expect(rows(page).first()).toBeVisible();
    expect(listCalls(state)).toHaveLength(1);
    expect(listCalls(state)[0]).toMatchObject({ offset: 0, limit: 100, status: 'failed' });
    expect(await rows(page).evaluateAll(nodes => nodes.every(n => /Failed/.test(n.textContent)))).toBe(true);
    await expect(page.getByRole('group', { name: 'Document filters' })).toContainText('Failed');
    await expect(page.getByRole('group', { name: 'Document filters' })).toBeFocused();
    expect(await page.evaluate(() => window.__spaceBaseController.snapshot().route)).toEqual({ tab: 'documents', tier: null });
});

test('refresh keeps every documentary page chronological and excludes MID captures', async ({ page }) => {
    // Mixed server inventory: archives are newer but must never enter documentary totals/pages.
    const state = await open(page, { count: 150 }, {});
    state.long.documents = [...state.long.documents.slice(0, 100).map(d => ({ ...d, origin: 'document', ingested_at: '2026-01-05T00:00:00Z' })),
        ...state.long.documents.slice(100).map(d => ({ ...d, origin: 'document', ingested_at: '2026-10-20T00:00:00Z' })),
        ...makeDocuments(4).map((d, i) => ({ ...d, document_id: `archive-${i}`, origin: 'mid_archive', ingested_at: '2026-11-01T00:00:00Z' }))];
    await page.locator('#portalRefresh').click();
    await expect(rows(page)).toHaveCount(100);
    await more(page).click();
    await expect(rows(page)).toHaveCount(150);
    // The newest direct rows (second page) come first, regardless of server page order.
    await expect(rows(page).first()).toContainText('Added directly');
    await expect(rows(page).first()).toContainText(state.long.documents[100].filename);
    expect(await rows(page).evaluateAll(nodes => nodes.every(n => !n.textContent.includes('From the Memory Bank')))).toBe(true);
    const before = state.long.listLog.length;
    await page.locator('#portalRefresh').click();
    await expect.poll(() => state.long.listLog.length - before).toBe(2);
    await expect(rows(page)).toHaveCount(150);
    expect(listCalls(state).every(a => a.origin === 'document')).toBe(true);
    state.long.documents = state.long.documents.filter(d => d.origin === 'mid_archive');
    await page.locator('#portalRefresh').click();
    await expect(rows(page)).toHaveCount(0);
    await expect(coverage(page)).toHaveText('No documents');
    await expect(page.getByRole('heading', { name: 'No LONG documents yet' })).toBeVisible();
    expect(state.long.documents).toHaveLength(4);
});

test('reader: exact document ID, verified provenance, safe Markdown, binary notice, focus', async ({ page }) => {
    const state = await open(page);
    await loaded(page);
    // report-1.pdf: a direct document whose path is spoofed to look like an archive path.
    const spoofed = page.locator('[data-document-key="doc-0001"]');
    await expect(spoofed).toContainText('mid-archive/spoofed/');
    await expect(spoofed).toContainText('Added directly');
    await expect(spoofed).not.toContainText('From the Memory Bank');
    await spoofed.focus(); await page.keyboard.press('Enter');
    const dialog = page.getByRole('dialog');
    await expect(dialog).toContainText('report-1.pdf');
    // One provenance representation (#1946): the origin badge of the reader head, no repeated description.
    await expect(dialog).not.toContainText('Document added directly to LONG');
    await expect(dialog.locator('[data-long-reader] .hm-ldocs-origin')).toHaveCount(1);
    await expect(dialog.locator('[data-long-reader] .hm-ldocs-origin')).toContainText('Added directly');
    await expect(dialog.locator('.hm-ldocs-reader-origin')).toContainText('Indexed');
    // This standalone LONG composition does not mount the graph module.
    await expect(dialog.getByRole('button', { name: 'Explore graph' })).toHaveCount(0);
    await expect(dialog.locator('[data-long-content="binary"]')).toContainText('No preview for this file type');
    await expect(dialog).not.toContainText('JVBERi0xLjQ=');
    expect(state.long.getLog.at(-1)).toMatchObject({ document_id: 'doc-0001', include_content: true, origin: 'document' });
    expect(state.long.getLog.at(-1).source_path).toBeUndefined();
    await page.keyboard.press('Escape');
    await expect(dialog).toHaveCount(0);
    await expect(spoofed).toBeFocused();
    // The Vault test opens archives in their own corpus. Keep this hostile Markdown oracle on Documents.
    state.long.contents['doc-0005'] = { content: HOSTILE_MARKDOWN };
    await page.locator('[data-document-key="doc-0005"]').click();
    await expect(dialog.locator('[data-long-reader]')).toContainText('Added directly');
    await expect(dialog).not.toContainText('Document added directly to LONG');
    await expect(dialog.locator('.hm-ldocs-reader-origin')).toContainText('Replaced');
    const markdown = dialog.locator('[data-long-content="markdown"]');
    await expect(markdown.locator('h1')).toHaveText('Spec');
    await expect(markdown.locator('li')).toHaveCount(2);
    expect(await markdown.locator('img, script, [onerror]').count()).toBe(0);
    expect(await markdown.locator('a[href^="javascript:"]').count()).toBe(0);
    const docs = markdown.locator('a[href="https://example.com/docs"]');
    await expect(docs).toHaveAttribute('rel', 'noopener noreferrer');
    await expect(docs).toHaveAttribute('target', '_blank');
    expect(await page.evaluate(() => window.__portal1517Xss)).toBeUndefined();
    // A plain-text document.
    await page.keyboard.press('Escape');
    await page.locator('[data-document-key="doc-0003"]').click();
    await expect(dialog.locator('[data-long-content="text"]')).toContainText('plain text of report-3.txt');
    expect(state.errors).toEqual([]);
});

test('reader failure classes stay distinct and never show another document', async ({ page }) => {
    const state = await open(page);
    await loaded(page);
    const dialog = page.getByRole('dialog');
    // Removed since the list was read: not found, not an access problem.
    state.long.documents = state.long.documents.filter(d => d.document_id !== 'doc-0002');
    await page.locator('[data-document-key="doc-0002"]').click();
    await expect(dialog).toContainText('This document is no longer in the catalogue');
    await expect(dialog).not.toContainText('Access to this document is unavailable');
    await page.keyboard.press('Escape');
    // Access revoked for this document.
    state.long.getError = { status: 'error', message: "Access denied to space 'billing-api'" };
    await page.locator('[data-document-key="doc-0003"]').click();
    await expect(dialog).toContainText('Access to this document is unavailable');
    await expect(dialog).not.toContainText('plain text');
    await page.keyboard.press('Escape');
    // The server answers for a different document: refuse to show it.
    state.long.getError = () => ({ status: 'ok', document: { ...state.long.documents[0], content: 'WRONG DOCUMENT' }, content: 'WRONG DOCUMENT' });
    await page.locator('[data-document-key="doc-0007"]').click();
    await expect(dialog).toContainText('The server answered for a different document');
    await expect(dialog).not.toContainText('WRONG DOCUMENT');
    // Transient failure then retry.
    state.long.getError = { status: 'error', message: 'private server body' };
    await dialog.getByRole('button', { name: 'Retry' }).click();
    await expect(dialog.getByText('Could not read this document', { exact: true })).toHaveCount(1);
    await expect(dialog).not.toContainText('The document did not load.');
    await expect(dialog).not.toHaveAccessibleDescription('Reading the document by its identifier.');
    await expect(dialog).not.toContainText('private server body');
    await expect(dialog.getByRole('button', { name: 'Close', exact: true })).toBeEnabled();
    state.long.getError = null;
    await dialog.getByRole('button', { name: 'Retry' }).click();
    await expect(dialog.locator('[data-long-reader]')).toContainText('plain text of report-7');
    expect(state.errors).toEqual([]);
});

test('learned entities: only exact source links, bounded views never prove absence', async ({ page }) => {
    const state = await open(page);
    await loaded(page);
    const dialog = page.getByRole('dialog');
    await page.locator('[data-document-key="doc-0000"]').click();
    // Compact learned section (#1946): its heading and the lazy read, no implementation explanation before the body.
    await expect(dialog.getByRole('heading', { name: 'Entities in this file' })).toBeVisible();
    await expect(dialog).not.toContainText('Reads the bounded graph view');
    await expect(dialog.locator('[data-long-evidence]')).toHaveCount(0);
    await dialog.getByRole('button', { name: 'Show entities' }).click();
    await expect(dialog.getByRole('button', { name: 'Show entities' })).toHaveCount(0);
    // Production projection: no source link, a same-named graph node is not this document.
    await expect(dialog.locator('[data-long-evidence="unlinked"]')).toContainText('does not link any entities to this document');
    await expect(dialog.locator('[data-long-evidence="unlinked"]')).toContainText('not proof that nothing was learned');
    await expect(dialog.locator('[data-long-evidence="unlinked"]')).toContainText('4 of 60 nodes');
    await expect(dialog).not.toContainText('Invoice engine');
    await page.keyboard.press('Escape');
    state.long.graph = 'linked';
    await page.locator('[data-document-key="doc-0000"]').click();
    await dialog.getByRole('button', { name: 'Show entities' }).click();
    const linked = dialog.locator('[data-long-evidence="linked"]');
    await expect(linked.locator('li')).toHaveCount(3);
    await expect(linked.locator('li').first()).toContainText('Invoice engine');
    // Compact chips keep each entity's type and mentions as accessible text, and as the DS tooltip of the chip's button
    // (#2702: it replaces the native title, and ends with "Show in graph").
    await expect(linked.locator('li').first()).not.toHaveAttribute('title', /.*/);
    await linked.getByRole('button', { name: /^Invoice engine/ }).hover();
    await expect(page.getByRole('tooltip')).toHaveText('System · 12 mentions · Show in graph');
    await page.mouse.move(0, 0);
    await expect(linked.locator('li').first()).toContainText('System, 12 mentions');
    await expect(linked).toContainText(HOSTILE);
    expect(await linked.locator('img').count()).toBe(0);
    await page.keyboard.press('Escape');
    // More linked entities than the mock's 16 chips: the rest is counted, never dropped silently.
    state.long.graph = 'many';
    await page.locator('[data-document-key="doc-0000"]').click();
    await dialog.getByRole('button', { name: 'Show entities' }).click();
    await expect(linked.locator('li')).toHaveCount(17);
    await expect(linked.locator('li').last()).toHaveText('+5 more');
    await expect(linked).not.toContainText('Bounded graph view');
    await page.keyboard.press('Escape');
    state.long.graph = 'linked';
    // Another document with the same graph view: no link, no entities.
    await page.locator('[data-document-key="doc-0001"]').click();
    await dialog.getByRole('button', { name: 'Show entities' }).click();
    await expect(dialog.locator('[data-long-evidence="unlinked"]')).toBeVisible();
    await page.keyboard.press('Escape');
    state.long.graphError = { status: 'error', message: 'graph down' };
    await page.locator('[data-document-key="doc-0000"]').click();
    await dialog.getByRole('button', { name: 'Show entities' }).click();
    await expect(dialog).toContainText('does not mean that nothing was learned');
    expect(state.errors).toEqual([]);
});

// #2699: the Memory Vault archives on the Long tab are read in place. Archives of one compaction share a capture
// folder; the archive graph view links the open archive by its document ID (#2693).
const archive = (id, capture, filename, capturedAt, extra = {}) => ({
    document_id: id, filename, source_path: `mid-archive/billing-api/${capture}/bank/${filename}`, repo_path: null,
    sha256: `${id}${'cd'.repeat(30)}`.slice(0, 64), ingestion_status: 'succeeded', chunk_count: 38, size_bytes: 37069, text_length: 36000,
    content_type: 'md', origin: 'mid_archive', memory_id: 'billing-api-archive', captured_at: capturedAt,
    source_modified_at: capturedAt, ingested_at: new Date(Date.now() - 5 * 3600e3).toISOString(), last_ingest_job_id: `job-${id}`, ...extra,
});
const ARCHIVES = [
    archive('arc-a1', '2026-11-17T12-44-12-a', 'activeContext.md', '2026-11-17T12:44:12Z'),
    archive('arc-a2', '2026-11-17T12-44-12-a', 'systemPatterns.md', '2026-11-17T12:44:12Z', { chunk_count: 1, size_bytes: 900 }),
    archive('arc-b1', '2026-11-17T12-44-01-b', 'progress.md', '2026-11-17T12:44:01Z'),
    archive('arc-c1', '2026-11-10T09-00-00-c', 'activeContext.md', '2026-11-10T09:00:00Z'),
];

// `header` is the document_id the header's Vault graph carries on the archive that opens (#2702: the explorer finds a
// file by it), or 'error' for a header graph that cannot be read; `extra` adds an entity to the file's own view only.
async function openVault(page, { evidence = { mode: 'linked' }, documents = ARCHIVES, header = 'header', extra = false } = {}) {
    const log = { list: [], get: [], evidence: [] };
    const view = (linked, more = []) => ({ status: 'ok', node_count: 3 + more.length, edge_count: 2 + more.length, total_node_count: 3 + more.length,
        total_edge_count: 2 + more.length, truncated: false,
        nodes: [{ id: 'd1', label: 'activeContext.md', node_type: 'document', type: 'Document', document_id: linked, mentions: 0, description: '' },
            { id: 'e1', label: 'Invoice engine', node_type: 'entity', type: 'System', mentions: 12, description: '' },
            { id: 'e2', label: 'Decimal', node_type: 'entity', type: 'Concept', mentions: 7, description: '' },
            ...more.map(label => ({ id: `x-${label}`, label, node_type: 'entity', type: 'Person', mentions: 3, description: '' }))],
        edges: [{ id: 'x1', from: 'd1', to: 'e1', type: 'MENTIONS', weight: 1 }, { id: 'x2', from: 'd1', to: 'e2', type: 'MENTIONS', weight: 1 },
            ...more.map(label => ({ id: `y-${label}`, from: 'd1', to: `x-${label}`, type: 'MENTIONS', weight: 1 }))] });
    const s = await openSpaceSwitch(page, '/memory/long', { handlers: {
        graph_status: async args => {
            const base = { status: 'ok', space_id: 'billing-api', connected: true, reachable: true, bound: true, embedded: false,
                ...(args.archive ? { archive: true } : {}), graph_stats: { document_count: documents.length, entity_count: 2, relation_count: 2, entity_types: {} } };
            if (!args.archive || !args.include_graph) return base;
            // The header's Vault graph reads the same view when the page opens, before any archive is read (#2697): it is
            // not this file's evidence.
            if (!log.get.length) return header === 'error' ? { status: 'error', message: 'graph down' } : { ...base, graph_view: view(header) };
            log.evidence.push({ ...args });
            if (evidence.gate) await evidence.gate;
            if (evidence.mode === 'refused') return { status: 'error', code: 'access_denied', message: "Access denied to space 'billing-api'" };
            if (evidence.mode === 'down') return { status: 'error', message: 'graph down' };
            return { ...base, graph_view: view(evidence.mode === 'linked' ? evidence.linked ?? 'arc-a1' : 'nothing', extra ? ['Only in this file'] : []) };
        },
        long_document_list: async args => {
            log.list.push({ ...args });
            const rows = args.origin === 'mid_archive' ? documents : [];
            return { status: 'ok', space_id: args.space_id, count: rows.length, total_count: rows.length, limit: args.limit, offset: args.offset, documents: rows };
        },
        long_document_get: async args => {
            log.get.push({ ...args });
            const doc = documents.find(d => d.document_id === args.document_id && d.origin === args.origin);
            if (!doc) return { status: 'error', message: `Document '${args.document_id}' not found` };
            const content = evidence.content ?? `# ${doc.filename}\n\nCaptured ${doc.captured_at}.`;
            return { status: 'ok', space_id: args.space_id, document: { ...doc, content }, content };
        },
    } });
    return { s, log, evidence };
}

test('Long archive reader: compact head, technical details and entities that load by themselves (#2699)', async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    const { s, log, evidence } = await openVault(page);
    const shelf = page.locator('.hm-archive-shelf');
    const reader = shelf.locator('[data-long-reader="arc-a1"]');
    // The newest openable archive opens on arrival and its entities load without a button.
    await expect(reader).toBeVisible();
    expect(log.get).toEqual([expect.objectContaining({ document_id: 'arc-a1', include_content: true, origin: 'mid_archive' })]);
    await expect.poll(() => log.evidence.length).toBe(1);
    expect(log.evidence[0]).toMatchObject({ include_graph: true, archive: true });
    const learned = reader.locator('.hm-ldocs-learned');
    await expect(learned.getByRole('heading', { name: 'Entities in this file', exact: true })).toBeVisible();
    await expect(learned.getByRole('button', { name: 'Show entities' })).toHaveCount(0);
    await expect(learned.getByRole('list', { name: 'Entities in this file' }).locator('li')).toHaveText([/Invoice engine/, /Decimal/]);
    // Quiet: no bounded-view caveat, and the heading is the small subtle label of the header counters.
    await expect(learned).not.toContainText('Bounded graph view');
    const heading = await learned.getByRole('heading', { name: 'Entities in this file' }).evaluate(node => {
        const style = getComputedStyle(node), counter = getComputedStyle(document.querySelector('[data-space-counts] dt'));
        return { size: style.fontSize, weight: style.fontWeight, color: style.color, counter: { size: counter.fontSize, color: counter.color } };
    });
    expect(heading).toMatchObject({ size: heading.counter.size, weight: '400', color: heading.counter.color });
    // Compact head: the title with its status at the end, then date and time, "Indexed X ago", size and chunks.
    const head = reader.locator('.hm-ldocs-reader-head.is-compact');
    await expect(head.getByRole('heading', { level: 3, name: 'activeContext.md', exact: true })).toBeVisible();
    await expect(reader.locator('.hm-ldocs-origin, .hm-ldocs-reader-origin')).toHaveCount(0);
    await expect(head).not.toContainText('Captured');
    const meta = head.locator('.hm-ldocs-reader-meta');
    await expect(meta.locator('.hm-archive-captured > span').first()).toHaveText('17 Nov 2026');
    await expect(meta.locator('.hm-archive-time')).toHaveText(/^\d{2}:44$/);
    await expect(meta).toContainText('Indexed 5 h ago');
    await expect(meta).toContainText('36.2 KB');
    await expect(meta).toContainText('38 chunks');
    const toggle = head.getByRole('button', { name: 'Technical details', exact: true });
    await expect(reader.getByRole('button', { name: 'Technical details', exact: true })).toHaveCount(1);
    const box = async locator => locator.evaluate(node => { const r = node.getBoundingClientRect(); return { x: r.x, y: r.y, w: r.width, h: r.height, right: r.right, bottom: r.bottom }; });
    const [headBox, titleBox, statusBox, metaBox, toggleBox] = await Promise.all([head, head.locator('h3'), head.locator('.hm-ldocs-status'), meta, toggle].map(box));
    expect(Math.abs(statusBox.right - headBox.right), 'the status sits at the end of the title line').toBeLessThanOrEqual(1);
    expect(statusBox.y, 'the status shares the title line').toBeLessThan(titleBox.bottom);
    expect(Math.abs(toggleBox.right - headBox.right), '"Technical details" sits at the end of the facts line').toBeLessThanOrEqual(1);
    expect(toggleBox.y < metaBox.bottom && toggleBox.bottom > metaBox.y, '"Technical details" shares the facts line').toBe(true);
    expect(toggleBox.y, '"Technical details" is under the title line').toBeGreaterThanOrEqual(titleBox.bottom);
    // The chevron follows the label, and the details unfold full width under the facts line, before the content.
    expect(await toggle.evaluate(node => { const svg = node.querySelector('svg'), r = node.getBoundingClientRect();
        return !!svg && svg.getBoundingClientRect().left > r.left + r.width / 2; }), 'the chevron follows the label').toBe(true);
    await toggle.click();
    await expect(toggle).toHaveAttribute('aria-expanded', 'true');
    const panel = head.locator('[data-slot="collapsible-panel"]');
    await expect(panel).toContainText('mid-archive/billing-api/2026-11-17T12-44-12-a/bank/activeContext.md');
    const panelBox = await box(panel);
    expect(Math.abs(panelBox.x - headBox.x) + Math.abs(panelBox.w - headBox.w), 'the details take the full head width').toBeLessThanOrEqual(1);
    expect(panelBox.y).toBeGreaterThanOrEqual(metaBox.bottom);
    expect(panelBox.bottom).toBeLessThanOrEqual((await box(reader.locator('[aria-label="Content"]'))).y);
    // The open archive reads in full: no capped, scrolling box.
    expect(await reader.locator('[data-long-content]').evaluate(node => getComputedStyle(node.querySelector('.hm-ldocs-markdown, pre') || node).maxHeight)).toBe('none');

    // Calm states (#1568): an archive the view does not link, an unavailable view and a refused one.
    await shelf.getByRole('row', { name: /^progress\.md/ }).click();
    await expect(shelf.locator('[data-long-reader="arc-b1"] .hm-ldocs-learned')).toContainText('No entities linked to this file yet.');
    evidence.mode = 'down';
    await shelf.getByRole('row', { name: /^systemPatterns\.md/ }).click();
    const quiet = shelf.locator('[data-long-reader="arc-a2"] .hm-ldocs-learned');
    await expect(quiet).toContainText('Entities are not available right now.');
    await expect(quiet.locator('[data-slot="banner"]')).toHaveCount(0);
    evidence.mode = 'refused';
    await shelf.getByRole('row', { name: /^progress\.md/ }).click();
    const refused = shelf.locator('[data-long-reader="arc-b1"] .hm-ldocs-learned');
    await expect(refused.locator('[data-slot="banner"]')).toContainText('Graph access unavailable');
    for (const section of [refused]) await expect(section).not.toContainText(/nothing (was )?learned|no entities were learned|learned nothing/i);
    expect(log.evidence.length).toBe(4);
    expect(s.errors).toEqual([]); expect(s.unexpected).toEqual([]);
});

test('Long archive reader: switching archives while an entity read is pending loads the entities of the new archive (#2699)', async ({ page }) => {
    // The graph view of the first archive is held; the user opens another archive meanwhile. The new archive's read must
    // wait for the held one, never be refused as an overlap and left "not available" without a retry.
    await page.setViewportSize({ width: 1440, height: 900 });
    let release;
    const gate = new Promise(resolve => { release = resolve; });
    const { s, log } = await openVault(page, { evidence: { mode: 'linked', linked: 'arc-b1', gate } });
    const shelf = page.locator('.hm-archive-shelf');
    await expect(shelf.locator('[data-long-reader="arc-a1"]')).toBeVisible();
    await expect.poll(() => log.evidence.length).toBe(1);
    await shelf.getByRole('row', { name: /^progress\.md/ }).click();
    const learned = shelf.locator('[data-long-reader="arc-b1"] .hm-ldocs-learned');
    await expect(learned).toBeVisible();
    release();
    await expect(learned.getByRole('list', { name: 'Entities in this file' }).locator('li')).toHaveText([/Invoice engine/, /Decimal/]);
    await expect(learned).not.toContainText('Entities are not available right now.');
    expect(log.evidence.length).toBe(2);
    expect(s.errors).toEqual([]); expect(s.unexpected).toEqual([]);
});

test('Long archive shelf: focus lands on the row a vanished Retry, "Load more" or refresh served (#2699)', async ({ page }) => {
    // Dashboard reference gate 3.2: each of these controls disappears once it has done its work; focus never falls to the body.
    await page.setViewportSize({ width: 1440, height: 900 });
    const ctl = { rows: ARCHIVES, listFails: 1, pageOf: 2, getFails: 0, notFound: false };
    const s = await openSpaceSwitch(page, '/memory/long', { handlers: {
        graph_status: async args => ({ status: 'ok', space_id: 'billing-api', connected: true, reachable: true, bound: true, embedded: false,
            ...(args.archive ? { archive: true } : {}), graph_stats: { document_count: ctl.rows.length, entity_count: 0, relation_count: 0, entity_types: {} } }),
        long_document_list: async args => {
            if (args.origin === 'mid_archive' && ctl.listFails > 0) { ctl.listFails -= 1; return { status: 'error', message: 'list down' }; }
            const all = args.origin === 'mid_archive' ? ctl.rows : [];
            const rows = all.slice(args.offset, args.offset + (ctl.pageOf ?? all.length));
            return { status: 'ok', space_id: args.space_id, count: rows.length, total_count: all.length, limit: args.limit, offset: args.offset, documents: rows };
        },
        long_document_get: async args => {
            if (ctl.getFails > 0) { ctl.getFails -= 1; return { status: 'error', message: 'read down' }; }
            const doc = !ctl.notFound && ctl.rows.find(d => d.document_id === args.document_id);
            if (!doc) return { status: 'error', message: `Document '${args.document_id}' not found` };
            const content = `# ${doc.filename}`;
            return { status: 'ok', space_id: args.space_id, document: { ...doc, content }, content };
        },
    } });
    const shelf = page.locator('.hm-archive-shelf'), list = shelf.locator('.hm-archive-shelf-list'), reader = shelf.locator('.hm-archive-shelf-reader');
    const focused = () => page.evaluate(() => document.activeElement?.closest('[data-archive-key]')?.dataset.archiveKey ?? document.activeElement?.tagName);
    const press = async button => { await expect(button).toBeVisible(); await button.focus(); await page.keyboard.press('Enter'); };
    // The list's Retry: focus lands on the first row.
    await press(list.getByRole('button', { name: 'Retry', exact: true }));
    await expect.poll(focused).toBe('arc-a1');
    // "Load more": focus lands on the first new row.
    await press(list.getByRole('button', { name: 'Load more', exact: true }));
    await expect(shelf.locator('[data-archive-key]')).toHaveCount(4);
    await expect.poll(focused).toBe('arc-b1');
    // The reader's Retry: focus returns to the open archive's row.
    ctl.getFails = 1;
    await shelf.locator('[data-archive-key="arc-c1"]').focus(); await page.keyboard.press('Enter');
    await press(reader.getByRole('button', { name: 'Retry', exact: true }));
    await expect(reader.locator('[data-long-reader="arc-c1"]')).toBeVisible();
    await expect.poll(focused).toBe('arc-c1');
    // "Refresh the catalogue" of a vanished archive closes the reader: focus lands on the first row.
    ctl.notFound = true;
    await shelf.locator('[data-archive-key="arc-a2"]').focus(); await page.keyboard.press('Enter');
    const refresh = reader.getByRole('button', { name: 'Refresh the catalogue', exact: true });
    await expect(refresh).toBeVisible();
    Object.assign(ctl, { notFound: false, pageOf: null, rows: ARCHIVES.filter(d => d.document_id !== 'arc-a2') });
    await press(refresh);
    await expect(shelf.locator('[data-archive-key]')).toHaveCount(3);
    await expect.poll(focused).toBe('arc-a1');
    expect(s.errors).toEqual([]); expect(s.unexpected).toEqual([]);
});

test('Long archive shelf: a Space refresh and Auto-refresh show a new compaction in place; a failed or refused refresh keeps the list (#2769)', async ({ page }) => {
    test.setTimeout(90_000);
    await page.setViewportSize({ width: 1440, height: 900 });
    const later = (id, filename, at) => archive(id, `${at.replaceAll(':', '-').slice(0, 19)}-n`, filename, at);
    const body = `# Oldest archive\n\n${Array.from({ length: 60 }, (_, i) => `Paragraph ${i + 1}: the decision log of the oldest compaction.`).join('\n\n')}`;
    // Full pages of two: a new compaction pushes the last loaded archive to a page that was never read (R1-F2).
    const ctl = { rows: ARCHIVES, pageOf: 2, fail: 'down', lists: 0, gets: 0, hold: null };
    // Holds the next archive page answers until released, to look at the shelf while a read is pending.
    const gate = () => { let open; ctl.hold = new Promise(resolve => { open = () => { ctl.hold = null; resolve(); }; }); return open; };
    const s = await openSpaceSwitch(page, '/memory/long', { handlers: {
        graph_status: async args => ({ status: 'ok', space_id: 'billing-api', connected: true, reachable: true, bound: true, embedded: false,
            ...(args.archive ? { archive: true } : {}), graph_stats: { document_count: ctl.rows.length, entity_count: 0, relation_count: 0, entity_types: {} } }),
        long_document_list: async args => {
            if (args.origin !== 'mid_archive') return { status: 'ok', space_id: args.space_id, count: 0, total_count: 0, limit: args.limit, offset: args.offset, documents: [] };
            ctl.lists += 1;
            if (ctl.hold) await ctl.hold;
            if (ctl.fail === 'down') return { status: 'error', message: 'list down' };
            if (ctl.fail === 'refused') return { status: 'error', code: 'access_denied', message: "Access denied to space 'billing-api'" };
            const rows = ctl.rows.slice(args.offset, args.offset + ctl.pageOf);
            return { status: 'ok', space_id: args.space_id, count: rows.length, total_count: ctl.rows.length, limit: args.limit, offset: args.offset, documents: rows };
        },
        long_document_get: async args => {
            ctl.gets += 1;
            const doc = ctl.rows.find(d => d.document_id === args.document_id);
            const content = doc.document_id === 'arc-c1' ? body : `# ${doc.filename}`;
            return { status: 'ok', space_id: args.space_id, document: { ...doc, content }, content };
        },
    } });
    const shelf = page.locator('.hm-archive-shelf'), list = shelf.locator('.hm-archive-shelf-list'), reader = shelf.locator('.hm-archive-shelf-reader');
    const keys = () => shelf.locator('[data-archive-key]').evaluateAll(rows => rows.map(row => row.dataset.archiveKey));
    const focused = () => page.evaluate(() => document.activeElement?.closest('[data-archive-key]')?.dataset.archiveKey ?? document.activeElement?.tagName);
    // The Space's Refresh button, pressed without taking the focus from where the person left it (the row of the open archive).
    const refresh = async () => { const before = ctl.lists; await page.locator('#portalRefresh').evaluate(button => button.click()); await expect.poll(() => ctl.lists).toBeGreaterThan(before); };
    const autoRefresh = page.getByRole('checkbox', { name: 'Auto-refresh', exact: true });
    // The first read failed. An automatic read is not one the person started (#2769 point 11): while it is pending, the
    // error banner stays and "Loading archives…" is not shown over it; its answer then shows the list.
    await expect(list.getByText('Could not load archives', { exact: true })).toBeVisible();
    ctl.fail = null;
    let release = gate(), before = ctl.lists;
    await autoRefresh.click();
    await expect.poll(() => ctl.lists, { timeout: 25_000 }).toBeGreaterThan(before);
    await expect(list.getByText('Could not load archives', { exact: true })).toBeVisible();
    await expect(list.getByText('Loading archives…', { exact: true })).toHaveCount(0);
    release();
    await expect.poll(keys).toEqual(['arc-a1', 'arc-a2']);
    await autoRefresh.click();
    // Two full pages loaded, the oldest archive (the last one loaded) open and read part way down, its row focused.
    await expect.poll(keys).toEqual(['arc-a1', 'arc-a2']);
    await list.getByRole('button', { name: 'Load more', exact: true }).click();
    await expect.poll(keys).toEqual(['arc-a1', 'arc-a2', 'arc-b1', 'arc-c1']);
    await shelf.locator('[data-archive-key="arc-c1"]').click();
    await expect(reader.locator('[data-long-reader="arc-c1"]')).toContainText('Paragraph 60');
    await page.evaluate(() => window.scrollTo(0, 900));
    await shelf.locator('[data-archive-key="arc-c1"]').evaluate(row => row.focus({ preventScroll: true }));
    const position = await page.evaluate(() => scrollY);
    expect(position).toBeGreaterThan(0);
    // Nothing on the shelf may empty, reload or reset while a refresh runs.
    await page.evaluate(() => {
        window.__shelfFlash = [];
        new MutationObserver(() => {
            const shelf = document.querySelector('.hm-archive-shelf');
            if (!shelf?.querySelector('[data-archive-key]')) window.__shelfFlash.push('list emptied');
            if (shelf?.querySelector('.hm-archive-shelf-list [role="status"]')) window.__shelfFlash.push('loading shown');
            if (!shelf?.querySelector('[data-long-reader="arc-c1"]')) window.__shelfFlash.push('reader closed');
        }).observe(document.body, { subtree: true, childList: true });
    });
    const gets = ctl.gets;
    const kept = async expected => {
        await expect.poll(keys).toEqual(expected);
        await expect(reader.locator('[data-long-reader="arc-c1"]')).toContainText('Paragraph 60');
        expect(await page.evaluate(() => scrollY)).toBe(position);
        expect(ctl.gets).toBe(gets);
        expect(await page.evaluate(() => window.__shelfFlash)).toEqual([]);
    };
    // An unchanged catalogue: the same rows, nothing flashes.
    await refresh();
    await kept(['arc-a1', 'arc-a2', 'arc-b1', 'arc-c1']);
    expect(await focused()).toBe('arc-c1');
    // A compaction ended meanwhile: the Refresh button shows it in its place, the loaded pages and the open archive kept;
    // the last archive loaded, pushed to a third page, stays in the list with its focus.
    ctl.rows = [later('arc-n1', 'activeContext.md', '2026-11-18T10:00:00Z'), ...ARCHIVES];
    await refresh();
    await kept(['arc-n1', 'arc-a1', 'arc-a2', 'arc-b1', 'arc-c1']);
    await expect(shelf.locator('[data-archive-compaction]').first()).toContainText('1 file');
    expect(await focused()).toBe('arc-c1');
    // A read the person started marks the list busy for assistive technology while it is pending (#2769 point 11).
    release = gate();
    await refresh();
    await expect(list.locator('.hm-archive-list')).toHaveAttribute('aria-busy', 'true');
    release();
    await expect(list.locator('.hm-archive-list')).toHaveAttribute('aria-busy', 'false');
    // Auto-refresh does the same on its own cycle, and its read is not announced as busy.
    ctl.rows = [later('arc-n2', 'progress.md', '2026-11-18T11:00:00Z'), ...ctl.rows];
    release = gate(); before = ctl.lists;
    await autoRefresh.click();
    await shelf.locator('[data-archive-key="arc-c1"]').evaluate(row => row.focus({ preventScroll: true }));
    await expect.poll(() => ctl.lists, { timeout: 25_000 }).toBeGreaterThan(before);
    await expect(list.locator('.hm-archive-list')).toHaveAttribute('aria-busy', 'false');
    release();
    await expect.poll(keys, { timeout: 25_000 }).toEqual(['arc-n2', 'arc-n1', 'arc-a1', 'arc-a2', 'arc-b1', 'arc-c1']);
    await autoRefresh.click();
    await shelf.locator('[data-archive-key="arc-c1"]').evaluate(row => row.focus({ preventScroll: true }));
    await kept(['arc-n2', 'arc-n1', 'arc-a1', 'arc-a2', 'arc-b1', 'arc-c1']);
    // A refresh that fails, or is refused, keeps the list and says it may be out of date.
    for (const fail of ['down', 'refused']) {
        ctl.fail = fail;
        await refresh();
        await expect(list.getByRole('alert').or(list.locator('[data-slot="banner"]')).first()).toContainText('Showing the last available archives');
        await kept(['arc-n2', 'arc-n1', 'arc-a1', 'arc-a2', 'arc-b1', 'arc-c1']);
        expect(await focused()).toBe('arc-c1');
        ctl.fail = null;
        await refresh();
        await expect(list.locator('[data-slot="banner"]')).toHaveCount(0);
    }
    // An older archive past the pages loaded: "Load more" is offered, the rows shown are unchanged.
    ctl.rows = [...ctl.rows, later('arc-z1', 'decisionLog.md', '2026-11-10T08:00:00Z')];
    await refresh();
    await kept(['arc-n2', 'arc-n1', 'arc-a1', 'arc-a2', 'arc-b1', 'arc-c1']);
    await expect(list.getByRole('button', { name: 'Load more', exact: true })).toBeVisible();
    // More new compactions than a read passes within its budget (five pages past those loaded): nothing is merged, the list
    // is frozen as shown and said to be possibly out of date, with the archive open and focused (#2769 arbitration).
    ctl.rows = [...Array.from({ length: 12 }, (_, i) => later(`arc-m${i}`, `m${i}.md`, `2026-11-18T12:${String(i).padStart(2, '0')}:00Z`)), ...ctl.rows];
    await refresh();
    await expect(list.locator('[data-slot="banner"]')).toContainText('Showing the last available archives');
    await kept(['arc-n2', 'arc-n1', 'arc-a1', 'arc-a2', 'arc-b1', 'arc-c1']);
    expect(await focused()).toBe('arc-c1');
    // Frozen: "Load more" is not offered. Retry reads the first page again and replaces the list (a deliberate action):
    // focus lands on the first row, as for any Retry of the shelf.
    await expect(list.getByRole('button', { name: 'Load more', exact: true })).toHaveCount(0);
    await list.locator('[data-slot="banner"]').getByRole('button', { name: 'Retry', exact: true }).click();
    await expect(list.locator('[data-slot="banner"]')).toHaveCount(0);
    await expect.poll(async () => [...await keys()].sort()).toEqual(['arc-m0', 'arc-m1']);
    await expect.poll(focused).toBe((await keys())[0]);
    // Arrivals between two "Load more", without any refresh: the second one reads from the first page through the oldest
    // archive loaded, so the list is the server's own, the new compactions included (never a page at a remembered offset).
    await list.getByRole('button', { name: 'Load more', exact: true }).click();
    await expect.poll(async () => [...await keys()].sort()).toEqual(['arc-m0', 'arc-m1', 'arc-m2', 'arc-m3']);
    ctl.rows = [...['arc-r0', 'arc-r1', 'arc-r2'].map((id, i) => later(id, `${id}.md`, `2026-11-18T13:0${i}:00Z`)), ...ctl.rows];
    await list.getByRole('button', { name: 'Load more', exact: true }).click();
    await expect.poll(async () => [...await keys()].sort()).toEqual(
        ['arc-m0', 'arc-m1', 'arc-m2', 'arc-m3', 'arc-m4', 'arc-m5', 'arc-m6', 'arc-r0', 'arc-r1', 'arc-r2']);
    expect(s.errors).toEqual([]); expect(s.unexpected).toEqual([]);
});

// #2702: an entity or a file of a LONG reader opens the header graph of its own memory, selected on it. The graph finds it
// in its own view (never by an identifier of another read), so none of this reads the graph again.
const explorer = page => page.locator('[data-graph-explorer]');
const selectedNode = page => explorer(page).locator('[data-graph-details] h3');
const graphReads = s => s.calls.filter(call => call.tool === 'graph_status').length;
const hitRegions = async (page, selector) => page.locator(selector).evaluateAll(buttons => buttons.map(button => {
    const box = button.getBoundingClientRect(), after = getComputedStyle(button, '::after');
    const w = Math.max(box.width, parseFloat(after.minWidth) || 0), h = Math.max(box.height, parseFloat(after.minHeight) || 0);
    const cx = box.x + box.width / 2, cy = box.y + box.height / 2;
    return { label: button.textContent.trim(), left: cx - w / 2, right: cx + w / 2, top: cy - h / 2, bottom: cy + h / 2, cx, cy,
        hitsSelf: [-21, 21].map(dy => { const hit = document.elementFromPoint(cx, cy + dy); return !!hit && button.contains(hit); }) };
}));

test('Long archive reader: an entity opens the Memory Vault graph on it, the file button on the file, with no new read (#2702)', async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    const { s, log } = await openVault(page, { header: 'arc-a1', extra: true });
    const reader = page.locator('.hm-archive-shelf [data-long-reader="arc-a1"]');
    const learned = reader.locator('.hm-ldocs-learned');
    await expect(learned.getByRole('list', { name: 'Entities in this file' }).locator('li')).toHaveCount(3);
    expect(log.evidence).toHaveLength(1);
    // Each entity is a DS Badge button whose tooltip ends with "Show in graph".
    const chip = learned.getByRole('button', { name: /^Invoice engine/ });
    await expect(chip).toHaveAttribute('data-slot', 'badge');
    await expect(learned.getByRole('button')).toHaveText([/Show this file in the graph/, /Invoice engine/, /Decimal/, /Only in this file/]);
    // The in-place reader is not a dialog: the chips and the file button each have their own 44px pointer region.
    expect(await smallTouchTargets(page, '.hm-archive-shelf .hm-ldocs-learned button', { chrome: true })).toEqual([]);
    await expect(chip).toContainText('System, 12 mentions, show in graph');
    await chip.hover();
    await expect(page.getByRole('tooltip')).toHaveText('System · 12 mentions · Show in graph');
    await page.mouse.move(0, 0);
    // The explorer is not open, and the Vault graph is the one in front on the Long tab.
    await expect(explorer(page)).toHaveCount(0);
    const reads = graphReads(s);
    await chip.click();
    await expect(explorer(page)).toBeVisible();
    await expect(page.locator('[data-graph-depth="front"]')).toHaveAttribute('data-graph-memory', 'vault');
    await expect(selectedNode(page)).toHaveText('Invoice engine');
    await expect(explorer(page).locator('[data-graph-details]')).toContainText('System');
    // The explorer found the entity in its own view: no read of the graph, no read of anything else.
    expect(graphReads(s)).toBe(reads); expect(log.evidence).toHaveLength(1); expect(log.get).toHaveLength(1);
    // Closing the explorer resets the selection: it opens on the overview, and the chip gets the focus back.
    await page.getByRole('dialog').getByRole('button', { name: 'Close', exact: true }).last().click();
    await expect(explorer(page)).toHaveCount(0);
    await expect(chip).toBeFocused();
    await page.getByRole('button', { name: 'Explore the knowledge graph' }).first().click();
    await expect(explorer(page)).toBeVisible();
    await expect(explorer(page).locator('[data-graph-details]')).toHaveCount(0);
    await page.keyboard.press('Escape');
    await expect(explorer(page)).toHaveCount(0);
    // An entity the explorer's view does not hold (it comes from the file's own read) opens it with no selection.
    await learned.getByRole('button', { name: /^Only in this file/ }).click();
    await expect(explorer(page)).toBeVisible();
    await expect(explorer(page).locator('[data-graph-details]')).toHaveCount(0);
    await expect(explorer(page).getByRole('button', { name: /^Inspect Only in this file/ })).toHaveCount(0);
    await page.keyboard.press('Escape');
    await expect(explorer(page)).toHaveCount(0);
    // The file button opens the explorer on the file's own node, found by document_id.
    await learned.getByRole('button', { name: 'Show this file in the graph', exact: true }).click();
    await expect(explorer(page)).toBeVisible();
    await expect(selectedNode(page)).toHaveText('activeContext.md');
    await expect(explorer(page).locator('[data-graph-details]')).toContainText('Document');
    expect(graphReads(s)).toBe(reads); expect(log.evidence).toHaveLength(1);
    await page.keyboard.press('Escape');
    await expect(explorer(page)).toHaveCount(0);
    expect(s.errors).toEqual([]); expect(s.unexpected).toEqual([]);
});

test('Long archive reader: a file the header graph does not hold by document_id opens it with no selection (#2702)', async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    // The header's node for this file name carries another document_id: it is never taken for the file.
    const { s } = await openVault(page, { header: 'another-document' });
    const learned = page.locator('.hm-archive-shelf [data-long-reader="arc-a1"] .hm-ldocs-learned');
    await expect(learned.getByRole('list', { name: 'Entities in this file' }).locator('li')).toHaveCount(2);
    await learned.getByRole('button', { name: 'Show this file in the graph', exact: true }).click();
    await expect(explorer(page)).toBeVisible();
    await expect(page.locator('[data-graph-depth="front"]')).toHaveAttribute('data-graph-memory', 'vault');
    await expect(explorer(page).locator('[data-graph-details]')).toHaveCount(0);
    expect(s.errors).toEqual([]); expect(s.unexpected).toEqual([]);
});

// The Documents tab: the reader is a dialog over the Documents graph (the entities come from the same read).
function documentsGraph({ many = 0, link = true, failHeader = false, emptyHeader = false } = {}) {
    let headerReads = 0;
    return args => {
        const base = { status: 'ok', space_id: 'billing-api', connected: true, bound: true, embedded: false,
            ...(args.archive ? { archive: true } : {}), graph_stats: { document_count: 12 } };
        if (!args.include_graph) return base;
        if (failHeader && !args.archive && ++headerReads === 1) return { status: 'error', message: 'graph down' };
        // A successful read with nothing in it: the graph is "ready" but there is nothing to draw.
        if (emptyHeader && !args.archive && ++headerReads === 1) return { ...base, graph_view: { status: 'ok', node_count: 0, edge_count: 0,
            total_node_count: 0, total_edge_count: 0, truncated: false, nodes: [], edges: [] } };
        const more = Array.from({ length: many }, (_, i) => ({ id: `m${i}`, label: `Entity ${i}`, node_type: 'entity', type: 'Concept', mentions: 1, description: '' }));
        const nodes = [{ id: 'n1', label: 'report-1.pdf', node_type: 'document', type: 'Document', filename: 'report-1.pdf', document_id: 'doc-0001', mentions: 0, description: '' },
            { id: 'n2', label: 'Invoice engine', node_type: 'entity', type: 'System', mentions: 12, description: '' },
            { id: 'n3', label: 'Decimal', node_type: 'entity', type: 'Concept', mentions: 7, description: '' },
            { id: 'n4', label: 'Alex', node_type: 'entity', type: 'Person', mentions: 4, description: '' }, ...more];
        const edges = link ? nodes.slice(1).map(node => ({ id: `e-${node.id}`, from: 'n1', to: node.id, type: 'MENTIONS', weight: 1 })) : [];
        return { ...base, graph_view: { status: 'ok', node_count: nodes.length, edge_count: edges.length, total_node_count: nodes.length,
            total_edge_count: edges.length, truncated: false, nodes, edges } };
    };
}
async function openDocumentReader(page, options, beforeReader = null) {
    const s = await openSpaceSwitch(page, '/documents', { expandDetails: false, handlers: { graph_status: documentsGraph(options) } });
    await beforeReader?.(s);
    await page.getByRole('row', { name: /report-1\.pdf/ }).first().click();
    const dialog = page.getByRole('dialog', { name: 'report-1.pdf', exact: true });
    await dialog.getByRole('button', { name: 'Show entities' }).click();
    await expect(dialog.locator('[data-long-evidence]')).toBeVisible();
    return { s, dialog };
}

test('Documents reader: an entity opens the Documents graph on it and the file button on the file, back to the document (#2702)', async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    const { s, dialog } = await openDocumentReader(page);
    const chip = dialog.getByRole('button', { name: /^Alex/ });
    // The route-based explorer button stays next to the new one.
    await expect(dialog.getByRole('button', { name: 'Explore graph', exact: true })).toBeVisible();
    await expect(dialog.getByRole('button', { name: 'Show this file in the graph', exact: true })).toBeVisible();
    await chip.hover();
    await expect(page.getByRole('tooltip')).toHaveText('Person · 4 mentions · Show in graph');
    await page.mouse.move(0, 0);
    const reads = graphReads(s);
    await chip.click();
    await expect(explorer(page)).toBeVisible();
    await expect(page.locator('[data-graph-depth="front"]')).toHaveAttribute('data-graph-memory', 'documents');
    await expect(selectedNode(page)).toHaveText('Alex');
    await expect(explorer(page).locator('[data-graph-details]')).toContainText('Person');
    expect(graphReads(s)).toBe(reads);
    // Back to the document: the explorer closes, the reader is still open and the chip has the focus.
    await page.getByRole('dialog').getByRole('button', { name: 'Back to document', exact: true }).click();
    await expect(explorer(page)).toHaveCount(0);
    await expect(dialog).toBeVisible();
    await expect(chip).toBeFocused();
    await dialog.getByRole('button', { name: 'Show this file in the graph', exact: true }).click();
    await expect(explorer(page)).toBeVisible();
    await expect(selectedNode(page)).toHaveText('report-1.pdf');
    await expect(explorer(page).locator('[data-graph-details]')).toContainText('Document');
    expect(graphReads(s)).toBe(reads);
    // (Escape first dismisses the chip's tooltip, which the returned focus reopened: the button is the plain way back.)
    await page.getByRole('dialog').getByRole('button', { name: 'Back to document', exact: true }).click();
    await expect(explorer(page)).toHaveCount(0);
    await expect(dialog).toBeVisible();
    expect(s.errors).toEqual([]); expect(s.unexpected).toEqual([]);
});

test('Documents reader: the memory of the entity comes to the front of the header, whichever graph was in front (#2702)', async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    const { s, dialog } = await openDocumentReader(page, {}, async () => {
        // The Memory Vault graph, behind the Documents one on this tab, is brought to the front before the reader opens.
        await expect(page.locator('[data-graph-depth="front"]')).toHaveAttribute('data-graph-memory', 'documents');
        await page.locator('[data-graph-back]').click();
        await expect(page.locator('[data-graph-depth="front"]')).toHaveAttribute('data-graph-memory', 'vault');
    });
    await dialog.getByRole('button', { name: /^Alex/ }).click();
    await expect(explorer(page)).toBeVisible();
    await expect(page.locator('[data-graph-depth="front"]')).toHaveAttribute('data-graph-memory', 'documents');
    await expect(page.locator('[data-graph-depth="back"]')).toHaveAttribute('data-graph-memory', 'vault');
    await expect(explorer(page)).toHaveCount(1);
    await expect(selectedNode(page)).toHaveText('Alex');
    expect(s.errors).toEqual([]); expect(s.unexpected).toEqual([]);
});

test('Documents reader: no file button and no chip for a file with no linked entity (#2702)', async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    // The document node is in the view but nothing links it: the file has no entity to show.
    const none = await openDocumentReader(page, { link: false });
    await expect(none.dialog.locator('[data-long-evidence="linked"]')).toContainText('The graph view links this document to no entity.');
    await expect(none.dialog.getByRole('button', { name: 'Show this file in the graph' })).toHaveCount(0);
    await expect(none.dialog.getByRole('list', { name: 'Entities in this file' })).toHaveCount(0);
});

for (const [situation, options] of [['cannot be read', { failHeader: true }], ['is empty', { emptyHeader: true }]])
test(`Documents reader: a click is ignored while the Documents graph ${situation}, and moves nothing (#2702)`, async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    // The header's read fails or comes back empty once; the reader's own entity read, the same request, then succeeds.
    const { s, dialog } = await openDocumentReader(page, options);
    // The Documents graph has nothing to draw (its layer is empty); the Vault graph takes the front.
    await expect(page.locator('[data-graph-memory="documents"]')).toBeEmpty();
    await expect(page.locator('[data-graph-depth="front"]')).toHaveAttribute('data-graph-memory', 'vault');
    const chip = dialog.getByRole('button', { name: /^Alex/ }), file = dialog.getByRole('button', { name: 'Show this file in the graph', exact: true });
    const reads = graphReads(s), url = page.url();
    for (const target of [chip, file]) {
        await target.focus();
        await target.click();
        await expect(explorer(page)).toHaveCount(0);
        await expect(page.getByRole('dialog')).toHaveCount(1);
        await expect(target).toBeFocused();
    }
    expect(page.url()).toBe(url);
    // Nothing moved: the Vault graph is still the one in front, and no explorer or message came up.
    await expect(page.locator('[data-graph-depth="front"]')).toHaveAttribute('data-graph-memory', 'vault');
    await expect(page.locator('[data-graph-memory="documents"]')).toBeEmpty();
    expect(graphReads(s)).toBe(reads);
    expect(s.errors).toEqual([]); expect(s.unexpected).toEqual([]);
});

for (const theme of ['light', 'dark']) test(`entity chips: a wrapped list at 390 keeps one 44px region per chip, a visible focus ring and no overlap between rows (#2702) ${theme}`, async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await page.addInitScript(t => localStorage.setItem('hivemind.portal.theme', t), theme);
    const { s, dialog } = await openDocumentReader(page, { many: 14 });
    const chips = dialog.locator('.hm-ldocs-chips button');
    await expect(chips).toHaveCount(16);
    await expect(dialog.locator('.hm-ldocs-chips li').last()).toHaveText('+1 more');
    await dialog.getByRole('button', { name: /^Alex/ }).scrollIntoViewIfNeeded();
    expect(await smallTouchTargets(page, '.hm-ldocs-chips button', { chrome: true })).toEqual([]);
    const regions = await hitRegions(page, '.hm-ldocs-chips button');
    const rows = [...new Set(regions.map(region => Math.round(region.cy)))];
    expect(rows.length, 'the list wraps').toBeGreaterThan(2);
    // Rows are as far apart as one region is tall: regions of different rows touch without overlapping. A chip is
    // the visible box of a DS Badge (20px), the region around it 44px.
    for (let i = 1; i < rows.length; i++) expect(rows[i] - rows[i - 1]).toBeGreaterThanOrEqual(44 - 0.5);
    expect(regions.every(region => region.bottom - region.top >= 43.5 && region.right - region.left >= 43.5)).toBe(true);
    // The centre of each chip and the edges of its region, top and bottom, hit the chip itself.
    expect(regions.filter(region => !region.hitsSelf.every(Boolean)).map(region => region.label)).toEqual([]);
    expect(await chips.first().evaluate(button => button.getBoundingClientRect().height)).toBeLessThan(24);
    // Keyboard: the chip shows the DS focus ring and its tooltip.
    const first = chips.first();
    await dialog.getByRole('button', { name: 'Show this file in the graph', exact: true }).focus();
    await page.keyboard.press('Tab');
    await expect(first).toBeFocused();
    await expect(page.getByRole('tooltip')).toContainText('Show in graph');
    expect(await first.evaluate(button => { const style = getComputedStyle(button);
        return style.outlineStyle !== 'none' && parseFloat(style.outlineWidth) > 0 || style.boxShadow !== 'none'; })).toBe(true);
    expect(s.errors).toEqual([]); expect(s.unexpected).toEqual([]);
});

test('late catalogue answers never replace a newer search (single flight, latest wins)', async ({ page }) => {
    const state = await open(page);
    await loaded(page);
    const release = state.hold('long_document_list');
    const search = page.getByRole('searchbox', { name: 'Search documents' });
    await search.fill('report-3');
    await expect(page.locator('.hm-ldocs-updating')).toBeVisible();   // the "report-3" read is held
    await search.fill('report-4');
    await page.waitForTimeout(500);                                    // beyond the debounce: queued, not stacked
    release();
    await expect.poll(() => listCalls(state).slice(1).map(c => c.query)).toEqual(['report-3', 'report-4']);
    await expect(rows(page).first()).toContainText('report-4');
    expect(await rows(page).evaluateAll(nodes => nodes.every(n => /report-4/.test(n.textContent)))).toBe(true);
    await expect(page.locator('.hm-ldocs-updating')).toHaveCount(0);
    expect(state.errors).toEqual([]);
});

test('empty, filtered-empty, unavailable, stale, partial and revoked states are distinct', async ({ page }) => {
    const state = await open(page, { count: 0 });
    await expect(page.getByRole('heading', { name: 'No LONG documents yet' })).toBeVisible();
    await expect(page.locator('.hm-space-base-properties')).toContainText('Documents');
    // Filtered empty is not an empty catalogue.
    state.long.documents = makeDocuments(30);
    await page.locator('#portalRefresh').click();
    await expect(rows(page)).toHaveCount(24);
    await page.getByRole('searchbox', { name: 'Search documents' }).fill('zzz-nothing');
    await expect(page.getByRole('heading', { name: 'No document matches' })).toBeVisible();
    await page.getByRole('button', { name: 'Clear search and filters' }).click();
    await expect(rows(page)).toHaveCount(24);
    // Partial: warning, never "empty".
    state.long.partial = true;
    await page.locator('#portalRefresh').click();
    await expect(page.getByText('Partial document catalogue')).toBeVisible();
    await expect(page.getByText('The MID archive namespace did not answer.')).toBeVisible();
    state.long.partial = false;
    // A failing refresh keeps the last reading, marked stale, without leaking the body.
    state.long.listError = { status: 'error', message: 'private server body' };
    await page.locator('#portalRefresh').click();
    await expect(page.getByText('Showing the last loaded documents')).toBeVisible();
    await expect(rows(page)).toHaveCount(24);
    await expect(page.locator('body')).not.toContainText('private server body');
    // Revoked access: nothing from the earlier reading remains.
    state.long.listError = { status: 'error', message: "Access denied to space 'billing-api'" };
    await page.locator('#portalRefresh').click();
    await expect(page.getByRole('heading', { name: 'Documents unavailable' })).toBeVisible();
    await expect(rows(page)).toHaveCount(0);
    await expect(page.locator('.hm-space-base-properties')).toContainText('DocumentsDOCS—');
    expect(state.errors).toEqual([]);
});

test('first-load failure is an error with retry, never an empty catalogue', async ({ page }) => {
    const state = installLong(await serveSpace(page, {}), { long: { listError: { status: 'error', message: 'boom' } } });
    await page.goto(`${ORIGIN}/#/dashboard`);
    await expect(page.locator('#loginOverlay')).toHaveCSS('opacity', '0');
    await expect(page.locator('html')).toHaveAttribute('data-hm-bootstrap', 'react-shell');
    expect(await mountSpaceLong(page)).toBe(true);
    await expect(page.getByText('Could not load documents')).toBeVisible();
    await expect(page.getByRole('heading', { name: 'No LONG documents yet' })).toHaveCount(0);
    state.long.listError = null;
    await page.getByRole('button', { name: 'Retry' }).click();
    await expect(rows(page)).toHaveCount(100);
    expect(state.errors).toEqual([]);
});

test('read-only session, tab switching, session end and no cross-space leakage', async ({ page }) => {
    const state = await open(page, { permissions: ['read'] });
    await loaded(page);
    expect(state.refusals).toEqual([]);
    await page.locator('[data-document-key="doc-0003"]').click();
    await expect(page.getByRole('dialog')).toContainText('plain text of report-3.txt');
    expect(state.refusals).toEqual([]);
    await page.keyboard.press('Escape');
    // Leaving the Documents tab makes no document request (#1693: Memory/Long is the Memory Vault, not the catalogue).
    const calls = state.long.listLog.length;
    await page.getByRole('tab', { name: 'Short', exact: true }).click();
    await expect(long(page)).toHaveCount(0);
    expect(await page.evaluate(() => window.__spaceBaseController.snapshot().route)).toEqual({ tab: 'memory', tier: 'short' });
    expect(state.long.listLog.length).toBe(calls);
    // Another space: nothing from the first one.
    state.ontologySpaceId = 'second-space';
    expect(await mountSpaceLong(page, { spaceId: 'second-space' })).toBe(true);
    await expect(page.locator('[data-space-base]')).toHaveAttribute('data-space-base', 'second-space');
    await expect(rows(page)).toHaveCount(100);
    expect(state.long.listLog.at(-1).space_id).toBe('second-space');
    await page.evaluate(() => showLogin('Session expired.'));
    await expect(page.locator('[data-space-base]')).toHaveCount(0);
    expect(state.errors).toEqual([]);
});

for (const rendering of RENDERINGS.slice(0, 3)) for (const theme of ['light', 'dark']) {
    test(`actual build ${rendering.name} ${theme}: catalogue, reader and states`, async ({ page }, info) => {
        await page.setViewportSize(rendering);
        await page.addInitScript(theme => localStorage.setItem('hivemind.portal.theme', theme), theme);
        const state = await open(page, { long: { listError: { status: 'not_configured', code: 'long_not_bound' } } });
        await expect(long(page)).toHaveAttribute('data-ldocs-state', 'waiting');
        await expect(page.getByRole('heading', { name: 'Waiting for LONG indexing', exact: true })).toBeVisible();
        await expect(coverage(page)).toHaveCount(0);
        await expect(rows(page)).toHaveCount(0);
        await capture(page, info, `1674-${rendering.name}-${theme}-waiting`, true);
        await compareDashboardDesignSystem(page, `1674-${rendering.name}-${theme}-waiting`, null,
            { scope: '[data-space-base] .hm-coss', minimum: 5, screen: 'space', outputDir: QA });
        state.long.listError = null;
        await page.locator('#portalRefresh').click();
        await loaded(page);
        const frame = page.locator('[data-space-base]');
        expect(await smallTouchTargets(page, '.hm-ldocs button, .hm-ldocs [role="radio"], .hm-ldocs [role="combobox"]')).toEqual([]);
        expect((await spaceContrast(page, '[data-space-base]')).failures).toEqual([]);
        await capture(page, info, `1517-${rendering.name}-${theme}-catalogue`);
        await compareDashboardDesignSystem(page, `1517-${rendering.name}-${theme}`, null,
            { scope: '[data-space-base] .hm-coss', minimum: 5, screen: 'space', outputDir: QA });
        // Reader.
        await page.locator('[data-document-key="doc-0005"]').click();
        const dialog = page.getByRole('dialog');
        await expect(dialog.locator('[data-long-content="markdown"]')).toBeVisible();
        await capture(page, info, `1517-${rendering.name}-${theme}-reader`);
        await dialog.getByRole('button', { name: 'Show entities' }).click();
        await expect(dialog.locator('[data-long-evidence]')).toBeVisible();
        // Audit the settled drawer paint; an opacity fade is not its final contrast.
        await dialog.evaluate(async node => {
            const finite = node.getAnimations({ subtree: true }).filter(animation =>
                animation.effect.getComputedTiming().iterations !== Infinity);
            await Promise.all(finite.map(animation => animation.finished));
        });
        expect((await spaceContrast(page, '[role="dialog"]')).failures).toEqual([]);
        expect(await smallTouchTargets(page, '[role="dialog"] button')).toEqual([]);
        await capture(page, info, `1517-${rendering.name}-${theme}-reader-evidence`);
        await page.keyboard.press('Escape');
        const releaseRead = state.hold('long_document_get');
        state.long.getError = { status: 'error' };
        const documentRow = page.locator('[data-document-key="doc-0005"]');
        await documentRow.focus();
        await page.keyboard.press('Enter');
        try {
            await expect(dialog.getByText('Loading document…', { exact: true })).toBeVisible();
            await capture(page, info, `1517-${rendering.name}-${theme}-reader-loading`);
        } finally { releaseRead(); }
        await expect(dialog.getByRole('button', { name: 'Retry' })).toBeVisible();
        await capture(page, info, `1517-${rendering.name}-${theme}-reader-error`);
        await page.keyboard.press('Escape');
        await expect(documentRow).toBeFocused();
        state.long.getError = { status: 'access_denied' };
        await page.keyboard.press('Enter');
        await expect(dialog.getByText('Access to this document is unavailable', { exact: true })).toBeVisible();
        await capture(page, info, `1517-${rendering.name}-${theme}-reader-denied`);
        await page.keyboard.press('Escape');
        // Partial and filtered-empty states.
        state.long.partial = true;
        await page.locator('#portalRefresh').click();
        await expect(page.getByText('Partial document catalogue')).toBeVisible();
        await capture(page, info, `1517-${rendering.name}-${theme}-partial`);
        state.long.partial = false;
        await page.getByRole('searchbox', { name: 'Search documents' }).fill('zzz-nothing');
        await expect(page.getByRole('heading', { name: 'No document matches' })).toBeVisible();
        await capture(page, info, `1517-${rendering.name}-${theme}-empty-filtered`);
        expect(await frame.count()).toBe(1);
        expect(state.errors).toEqual([]); expect(state.unexpected).toEqual([]);
    });
}
