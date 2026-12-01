/** #783: LONG document origin badges, server-side origin filter and pagination. Real Portal bundle, offline responses. */
import { test, expect } from '@playwright/test';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { PORTAL_ENTRY, REACT_ENTRY, chooseDocumentFilter, documentFilter, expectDocumentFilter, refreshLongPanel } from './fixtures/portal-entry.mjs';

// #1520 preserves this complete legacy-renderer oracle on the legacy entry.
// React composition equivalents: SV-BASE/ACTIVITY/SHORT/MID/LONG/SETTINGS and SWITCH.
test.skip(REACT_ENTRY, 'Legacy Space renderer; selected React route uses the accepted Space V2 module suites');

const STATIC = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../../src/live_mem/static');
const ORIGIN = 'http://documents-783.e2e';
const MIME = { '.html': 'text/html', '.js': 'text/javascript', '.css': 'text/css', '.svg': 'image/svg+xml', '.woff2': 'font/woff2' };
// 120 homonyms alternating explicit origins; names and paths never reveal the origin.
const catalog = Array.from({ length: 120 }, (_, i) => ({
    document_id: `document-${i}`, filename: 'systemPatterns.md', origin: i % 2 ? 'mid_archive' : 'document',
    source_path: `/captures/${'long-repository-directory/'.repeat(3)}version-${String(i).padStart(3, '0')}/systemPatterns.md`,
    sha256: i.toString(16).padStart(64, 'b'), ingestion_status: 'succeeded', size_bytes: 1000 + i, chunk_count: i,
    ingested_at: '2026-09-30T10:00:00Z',
}));
const page_of = (rows, offset) => ({ status: 'ok', documents: rows.slice(offset, offset + 50), count: rows.slice(offset, offset + 50).length, total_count: rows.length, limit: 50, offset });

async function setup(page, options = {}) {
    const state = { calls: [] };
    await page.route('**/*', async route => {
        const p = new URL(route.request().url()).pathname;
        const json = data => route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(data) });
        if (p === '/health') return json({ version: 'qa-783' });
        if (p === '/api/spaces') return json({ status: 'ok', spaces: [{ space_id: 'demo' }] });
        if (p === '/api/tool') {
            const call = JSON.parse(route.request().postData()); state.calls.push(call);
            const a = call.arguments || {};
            switch (call.tool) {
            case 'system_whoami': return json({ status: 'ok', client_name: 'documents-qa', permissions: ['admin'], auth_type: 'stored' });
            case 'space_info': return json({ status: 'ok', space_id: 'demo', description: 'Origin QA', hive_status_label: 'local_only', live: { notes_count: 0 }, bank: { files_count: 0 }, consolidation_queue: { lane_state: 'idle', latest_jobs: [] } });
            case 'long_document_list': {
                if (options.listOverride) { const r = await options.listOverride(a, state); if (r) return json(r); }
                // The fake server owns the origin filter, exactly like the delivered API.
                const rows = a.origin ? catalog.filter(d => d.origin === a.origin) : catalog;
                return json(page_of(options.transform ? rows.map(options.transform) : rows, a.offset || 0));
            }
            case 'long_document_get': {
                const doc = catalog.find(d => d.document_id === a.document_id);
                return json({ status: 'ok', document: options.transform ? options.transform(doc) : doc });
            }
            default: return json({ status: 'error', message: `Unexpected tool: ${call.tool}` });
            }
        }
        const rel = p === '/' ? PORTAL_ENTRY : p.startsWith('/static/') ? p.slice(8) : '';
        const file = path.join(STATIC, rel);
        if (rel && file.startsWith(STATIC + path.sep) && fs.existsSync(file) && fs.statSync(file).isFile()) return route.fulfill({ status: 200, contentType: MIME[path.extname(file)], body: fs.readFileSync(file) });
        return route.fulfill({ status: 404, body: '' });
    });
    await page.goto(`${ORIGIN}/#/spaces/demo/documents`);
    await expect(page.locator('#sdDocumentsList')).toContainText('systemPatterns.md');
    return state;
}

const listCalls = state => state.calls.filter(c => c.tool === 'long_document_list');
const lastList = state => listCalls(state).at(-1).arguments;
const badges = page => page.locator('#sdDocumentsList .sd-document-origin');
const apply = page => page.locator('[data-action="sd-documents-apply"]').click();
const next = page => page.locator('[data-action="sd-documents-page"][data-step="1"]');

for (const [label, width, height, scale] of [['desktop', 1440, 900, 1], ['tablet', 768, 1024, 1], ['mobile', 390, 844, 1], ['zoom200', 720, 450, 2]]) {
    test(`${label}: origin is visible on each row, filtered by the server and paged on the filtered total`, async ({ browser }) => {
        const context = await browser.newContext({ viewport: { width, height }, deviceScaleFactor: scale });
        const page = await context.newPage();
        const state = await setup(page);

        // Default request carries no origin; the explicit field drives every badge.
        expect(Object.hasOwn(lastList(state), 'origin')).toBe(false);
        await expect(badges(page)).toHaveCount(50);
        const labels = await badges(page).evaluateAll(nodes => nodes.map(n => n.dataset.origin));
        expect(labels).toEqual(Array.from({ length: 50 }, (_, i) => (i % 2 ? 'mid_archive' : 'document')));
        await expect(badges(page).nth(0)).toContainText('Document');
        await expect(badges(page).nth(1)).toContainText('MID archive');
        if (REACT_ENTRY) {
            await documentFilter(page, 'origin').click();
            await expect(page.getByRole('listbox').getByRole('option')).toHaveText(['All origins', 'Documents', 'MID archives']);
            await page.keyboard.press('Escape');
        } else await expect(page.locator('#sdDocumentOrigin option')).toHaveText(['All origins', 'Documents', 'MID archives']);

        // Filter is a server argument; offset resets and the pager reflects the filtered total (60).
        await next(page).click();
        await expect.poll(() => lastList(state).offset).toBe(50);
        await chooseDocumentFilter(page, 'origin', 'mid_archive');
        await apply(page);
        await expect.poll(() => lastList(state)).toMatchObject({ origin: 'mid_archive', offset: 0, limit: 50, query: '', status: '' });
        await expect(page.locator('#sdDocumentsPage')).toContainText('1–50 / 60');
        await expect(badges(page)).toHaveCount(50);
        expect(new Set(await badges(page).evaluateAll(nodes => nodes.map(n => n.dataset.origin)))).toEqual(new Set(['mid_archive']));
        await next(page).click();
        await expect.poll(() => lastList(state)).toMatchObject({ origin: 'mid_archive', offset: 50 });
        await expect(page.locator('#sdDocumentsPage')).toContainText('51–60 / 60');
        await expect(badges(page)).toHaveCount(10);

        // Other filters are preserved and no origin is inferred locally.
        await page.locator('#sdDocumentQuery').fill('systemPatterns');
        await chooseDocumentFilter(page, 'origin', 'document');
        await apply(page);
        await expect.poll(() => lastList(state)).toMatchObject({ origin: 'document', offset: 0, query: 'systemPatterns' });
        await chooseDocumentFilter(page, 'origin', '');
        await apply(page);
        await expect.poll(() => Object.hasOwn(lastList(state), 'origin')).toBe(false);

        // Detail shows the origin returned by long_document_get, with no origin argument invented.
        await page.locator('[data-action="sd-document-inspect"][data-key="id:document-1"]').click();
        await expect(page.locator('#sdDocumentDetail .sd-document-origin')).toHaveAttribute('data-origin', 'mid_archive');
        await expect(page.locator('#sdDocumentDetail .sd-document-origin')).toContainText('MID archive');
        const get = state.calls.filter(c => c.tool === 'long_document_get').at(-1).arguments;
        expect(Object.keys(get).sort()).toEqual(['document_id', 'include_content', 'space_id']);
        expect(get.include_content).toBe(false);
        expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
        await context.close();
    });
}

test('absent or unknown origin is reported honestly, never guessed from the name or path', async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    await setup(page, { transform: d => d.document_id === 'document-0' ? (({ origin, ...rest }) => rest)(d) : d.document_id === 'document-1' ? { ...d, origin: 'future_kind' } : d });
    await expect(badges(page).nth(0)).toContainText('Origin not reported');
    await expect(badges(page).nth(0)).toHaveAttribute('data-origin', '');
    await expect(badges(page).nth(1)).toContainText('Unknown origin');
    await expect(badges(page).nth(1)).toContainText('future_kind');
    await page.locator('[data-action="sd-document-inspect"][data-key="id:document-0"]').click();
    await expect(page.locator('#sdDocumentDetail .sd-document-origin')).toContainText('Origin not reported');
});

test('failed or partial filtered reads keep the previous result and never become an empty catalog', async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    const state = await setup(page, {
        listOverride: async a => a.origin === 'mid_archive' ? { status: 'error', message: 'MID archive unavailable' } : null,
    });
    await chooseDocumentFilter(page, 'origin', 'mid_archive');
    await apply(page);
    await expect(page.locator('#sdDocumentsFreshness')).toContainText('MID archive unavailable');
    await expect(page.locator('#sdDocumentsList')).toContainText('systemPatterns.md');
    await expect(page.locator('#sdDocumentsList')).not.toContainText('No documents');
    expect(lastList(state).origin).toBe('mid_archive');
});

test('an empty origin match offers to clear the origin filter and restores the unfiltered request', async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    const state = await setup(page, {
        listOverride: async a => a.origin === 'mid_archive' ? { status: 'ok', documents: [], count: 0, total_count: 0, limit: 50, offset: 0 } : null,
    });
    await chooseDocumentFilter(page, 'origin', 'mid_archive');
    await apply(page);
    await expect(page.locator('#sdDocumentsList')).toContainText('No documents match these filters');
    await page.locator('[data-action="sd-documents-clear"]').click();
    await expectDocumentFilter(page, 'origin', '', expect);
    await expect(badges(page)).toHaveCount(50);
    expect(Object.hasOwn(lastList(state), 'origin')).toBe(false);
});

test('R1-F1: an empty partial read keeps the previous origin-filtered catalog and its open inspector', async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    let partialEmpty = false;
    const state = await setup(page, {
        listOverride: async () => partialEmpty ? { status: 'ok', documents: [], count: 0, total_count: 0, limit: 50, offset: 0, partial: true, warnings: ['MID archive unavailable'] } : null,
    });
    await chooseDocumentFilter(page, 'origin', 'mid_archive');
    await apply(page);
    await expect(page.locator('#sdDocumentsPage')).toContainText('1–50 / 60');
    await page.locator('[data-action="sd-document-inspect"][data-key="id:document-1"]').click();
    await expect(page.locator('#sdDocumentDetail')).toContainText('document-1');
    partialEmpty = true;
    const before = await page.locator('#sdDocumentsList').innerHTML();
    await refreshLongPanel(page);
    await expect.poll(() => listCalls(state).length).toBeGreaterThan(2);
    await expect(page.locator('#sdDocumentsFreshness')).toContainText('previous result is retained');
    await expect(badges(page)).toHaveCount(50);
    await expect(page.locator('#sdDocumentsPage')).toContainText('1–50 / 60');
    await expect(page.locator('#sdDocumentDetail .sd-document-origin')).toHaveAttribute('data-origin', 'mid_archive');
    await expect(page.locator('#sdDocumentsList')).not.toContainText('No documents');
    expect(await page.locator('#sdDocumentsList').innerHTML()).toBe(before);
});
