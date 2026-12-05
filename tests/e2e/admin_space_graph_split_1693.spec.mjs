// #1693: the five LONG situations across Overview (preview), Memory → Long (Memory Vault) and
// Documents, on the real compiled public route, three renderings and both themes. Synthetic data only.
import { test, expect } from '@playwright/test';
import fs from 'node:fs';
import path from 'node:path';
import { RENDERINGS, graphStatus, spaceContrast, headingType, subHeading } from './fixtures/space-frame-781.mjs';
import { openSpaceSwitch } from './fixtures/space-switch-1520.mjs';
import { REACT_ENTRY, smallTouchTargets } from './fixtures/portal-entry.mjs';
import { compareDashboardDesignSystem } from './fixtures/dashboard-design-system.mjs';

test.skip(!REACT_ENTRY, 'The public composition belongs to the selected React shell');
const QA = process.env.HIVEMIND_QA1693_DIR;

const VAULT = { ...graphStatus({ nodes: 60, truncated: false }), archive: true,
    graph_stats: { document_count: 8, entity_count: 927, relation_count: 743, entity_types: {} } };
const ABSENT = { status: 'ok', archive: true, connected: false, reachable: false, reason: 'archive_not_configured',
    message: 'Memory Vault has not been created yet.' };
const bound = documents => ({ ...graphStatus({ nodes: documents ? 40 : 0, truncated: false }), binding: 'embedded', mid_automation: { archive_enabled: true },
    portal_actions: { long_ingest_async: true, long_reindex: true },
    graph_stats: { document_count: documents, entity_count: documents ? 40 : 0, relation_count: documents ? 55 : 0, entity_types: {} } });
const UNBOUND = { status: 'ok', connected: false, embedded: true, bound: false, message: 'Auto-binds at first push.' };

// What each situation must say on each surface. `header` is the Overview preview, `long` the Memory → Long layer.
const STATES = {
    none: { documents: 0, count: '—', documentary: UNBOUND, vault: ABSENT, catalogue: { status: 'not_configured', code: 'long_not_bound' },
        header: 'The long-memory graph is generated automatically at the first MID memory compaction', long: 'No long-memory graph yet', docs: 'Waiting for LONG indexing',
        docsHeader: 'The knowledge graph appears after the first LONG indexing.' },
    empty: { documents: 0, count: '0', documentary: bound(0), vault: ABSENT,
        header: 'No Memory Vault yet', long: 'No Memory Vault yet', docs: 'No LONG documents yet', docsHeader: 'No document is indexed yet' },
    vault: { documents: 0, count: '0', documentary: bound(0), vault: VAULT,
        header: '927 entities · 743 relations', long: 'Ontology', docs: 'No LONG documents yet' },
    documents: { documents: 12, count: '12', documentary: bound(12), vault: ABSENT,
        header: '40 entities · 55 relations', long: 'No Memory Vault yet', docs: null },
    both: { documents: 12, count: '12', documentary: bound(12), vault: VAULT,
        header: '927 entities · 743 relations', long: 'Ontology', docs: null },
};

async function capture(page, info, name) {
    await page.evaluate(async () => { window.scrollTo(0, 0); await document.fonts.ready;
        await Promise.all(document.getAnimations().filter(animation => animation.animationName === 'hm-space-graph-in').map(animation => animation.finished)); });
    const file = info.outputPath(`${name}.png`);
    await page.screenshot({ path: file, fullPage: true, animations: 'disabled' });
    await info.attach(name, { path: file, contentType: 'image/png' });
    if (QA) { fs.mkdirSync(QA, { recursive: true }); fs.copyFileSync(file, path.join(QA, `${name}.png`)); }
}

async function checkDefinitionDrawer(drawer) {
    await expect(drawer).toHaveAttribute('data-slot', 'drawer-popup');
    await expect(drawer.getByRole('table', { name: 'Entity types' })).toBeVisible();
    // At 600px and below the "Entity types" table scrolls in its own container (#2698, delegated decision on PR #2713); every other
    // table still fits, and every table fits above that width.
    const narrow = (drawer.page().viewportSize()?.width ?? 1440) <= 600;
    const fits = await drawer.locator('[data-slot="table-container"]').evaluateAll(containers => containers.map(container => ({
        label: container.querySelector('table')?.getAttribute('aria-label'), fits: container.scrollWidth <= container.clientWidth + 1 })));
    expect(fits.filter(entry => !(narrow && entry.label === 'Entity types')).every(entry => entry.fits)).toBe(true);
}

for (const [name, state] of Object.entries(STATES)) for (const rendering of RENDERINGS.slice(0, 3)) for (const theme of ['light', 'dark']) {
    test(`${name}: Overview preview, LONG and Documents ${rendering.name} ${theme}`, async ({ page }, info) => {
        // The "both" state asks a question and captures the answer: 11 s locally, up to 32 s on the nightly runners, where it
        // was cut off at 30 s. Budget: the larger of 3x local and 1.5x the longest nightly, for every state (#2852).
        test.setTimeout(60_000);
        await page.setViewportSize(rendering);
        await page.addInitScript(theme => localStorage.setItem('hivemind.portal.theme', theme), theme);
        const s = await openSpaceSwitch(page, '', { documents: state.documents, handlers: {
            graph_status: args => args.archive ? state.vault : state.documentary,
            ...(state.catalogue ? { long_document_list: () => state.catalogue } : {}),
            long_query: args => questionAnswer(args, false, 8) } });
        // The primary graph's declared document count describes direct ingestion only.
        if (state.documents) s.long.documents = s.long.documents.map(d => ({ ...d, origin: 'document' }));
        if (name === 'both') {
            const source = s.long.documents[0];
            s.long.documents.push(...['2026-11-07', '2026-10-31'].map(date => ({ ...source,
                document_id: `archive-${date}`, filename: 'activeContext.md', origin: 'mid_archive',
                source_path: `archives/${date}/activeContext.md`, captured_at: `${date}T10:00:00Z`, content_type: 'md' })));
            s.long.contents['archive-2026-10-31'] = { content: '# Older capture\n\n<script>window.__archiveXss = true</script>' };
        }
        const base = page.locator('[data-space-base]');
        await expect(base).toHaveAttribute('data-read-status', 'ready');
        // One untitled 3D space: the tab's graph in front unless only the other one can be drawn (2026-11-17).
        const front = page.locator('[data-graph-depth="front"]');
        const frontOn = tab => tab === 'documents' ? (state.documents || state.vault !== VAULT ? 'documents' : 'vault')
            : state.vault === VAULT || !state.documents ? 'vault' : 'documents';
        const vaultCount = page.locator('.hm-space-base-properties > div').nth(2);
        const count = page.locator('.hm-space-base-properties > div').nth(3);
        // #1966/#2157: the header strip is the single inventory presentation and carries both LONG graphs' counts on
        // every surface: the Memory Vault (its entities; never created = 0, Product Designer 2026-11-17) and Documents,
        // two separate graphs (#1693).
        const check = async surface => {
            // Measure from the top of the page, as the captures do: a dialog's focus return may leave a control
            // scrolled under the sticky application header, which is not a pointer-region defect (#1946).
            await page.evaluate(() => {
                window.scrollTo(0, 0);
                document.querySelector('[data-slot="app-shell-main"]')?.scrollTo(0, 0);
            });
            expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1), `${surface}: no horizontal overflow`).toBe(true);
            expect((await spaceContrast(page, '[data-space-base]')).failures, `${surface}: contrast`).toEqual([]);
            expect(await smallTouchTargets(page, '[data-space-base] button[data-slot="button"]'), `${surface}: 44px targets`).toEqual([]);
            await expect(vaultCount).toHaveText(`Memory vaultLONG${state.vault === VAULT ? '927' : '0'}`);
            await expect(count).toHaveText(`DocumentsDOCS${state.count}`);
            await expect(page.getByRole('combobox', { name: 'Graph source' })).toHaveCount(0);
            // #2701: the space question sits in the header on every surface, empty, with a 44px pointer region; a phone
            // has no field row, only the title row's icon button (D1).
            if (rendering.width <= 600) {
                await expect(page.locator('[data-space-base] .hm-space-ask')).toHaveCount(0);
                await expect(askTrigger(page)).toBeVisible();
            } else {
                await expect(askTrigger(page)).toHaveCount(0);
                await expect(askField(page)).toHaveValue('');
                expect(await askFieldRegion(page), `${surface}: header question field`).toEqual([]);
            }
            await capture(page, info, `1693-${name}-${surface}-${rendering.name}-${theme}`);
        };

        // Overview: the preview shows the Memory Vault graph, or the documentary one when documents are indexed.
        await expect(page.getByRole('region', { name: 'Space overview' })).toBeVisible();
        await expect(page.locator('.hm-space-graph-source')).toContainText(state.header);
        await expect(front).toHaveAttribute('data-graph-memory', frontOn('overview'));
        await expect(page.locator('.hm-space-graph-scope, .hm-space-graph-name')).toHaveCount(0);
        await check('overview');

        // Memory → Long: the long-memory graph only.
        await page.getByRole('tab', { name: 'Short', exact: true }).click();
        await page.getByRole('tab', { name: 'Long', exact: true }).click();
        await expect(page.locator('.hm-lmem')).not.toHaveAttribute('data-lmem-state', 'loading');
        await expect(page.locator('.hm-lmem')).toContainText(state.long);
        // #2701: the Long tab no longer has a question form nor a relations block; the space is asked from the header
        // palette, and the Memory Vault's relations are the header graph's.
        await expect(page.locator('.hm-lmem .hm-knowledge-ask, .hm-lmem .hm-knowledge-form')).toHaveCount(0);
        await expect(page.locator('.hm-lmem [data-knowledge-corpus]')).toHaveCount(0);
        await expect(page.getByRole('heading', { name: 'Memory graph', exact: true })).toHaveCount(0);
        await expect(page.getByRole('textbox', { name: 'Ask a question', exact: true })).toHaveCount(0);
        if (name === 'both') {
            await expect(page.locator('.hm-lmem [data-ontology-context]')).toBeVisible();
            await checkAnswerLayout(page, info, `2701-ask-answer-${rendering.name}-${theme}`);
        }
        await expect(front).toHaveAttribute('data-graph-memory', frontOn('long'));
        if (state.vault === VAULT) {
            await expect(page.locator('.hm-space-graph-caption')).toContainText('927 entities · 743 relations');
            // #1945: the header owns graph totals; the body owns this corpus' definition.
            await expect(page.locator('.hm-lmem [data-lmem-count="entities"]')).toHaveCount(0);
            // #2699: the Vault ontology is one stripe on top of the Long tab, like the Documents tab, not a card with statistics.
            const stripe = page.locator('.hm-lmem > .hm-long-ontology > [data-ontology-context="mid_archive"]');
            await expect(stripe.locator('.hm-ontology-line')).toHaveCount(1);
            await expect(page.locator('.hm-lmem [data-slot="card"]:has(.hm-ontology-summary), .hm-lmem dl[aria-label="Definition statistics"]')).toHaveCount(0);
            await expect(stripe.getByRole('heading', { name: 'Ontology', exact: true })).toBeVisible();
            await stripe.getByRole('button', { name: 'View definition', exact: true }).click();
            const ontology = page.getByRole('dialog', { name: 'Memory Vault ontology', exact: true });
            await checkDefinitionDrawer(ontology);
            if (name === 'both') await capture(page, info, `1945-vault-ontology-${rendering.name}-${theme}`);
            await expect(page).toHaveURL(/\/memory\/long$/);
            await page.keyboard.press('Escape');
            await expect(page.locator('[data-slot="dialog-backdrop"]')).toHaveCount(0);
            if (name === 'both') {
                // #2699: the archives are listed and read in place, not behind a button or in a drawer: one group per
                // compaction, newest first, and the newest archive opens on arrival.
                await expect(page.getByRole('button', { name: 'Read archives', exact: true })).toHaveCount(0);
                const shelf = page.locator('.hm-lmem > .hm-archive-shelf');
                const list = shelf.getByRole('table', { name: 'Archived files', exact: true });
                await expect(list.locator('thead').getByRole('columnheader')).toHaveText(['File', 'Size']);
                const groups = list.locator('[data-archive-group]');
                await expect(groups).toHaveCount(2);
                await expect(groups.locator('.hm-archive-captured > span:first-child')).toHaveText(['7 Nov 2026', '31 Oct 2026']);
                await expect(groups.locator('.hm-archive-group-count')).toHaveText(['1 file', '1 file']);
                const copies = list.locator('[data-archive-key]');
                await expect(copies).toHaveCount(2);
                await expect(copies.first()).toContainText('activeContext.md');
                await expect(copies.last()).toContainText('activeContext.md');
                expect(s.long.listLog.filter(args => args.origin === 'mid_archive')).toEqual([
                    expect.objectContaining({ space_id: s.spaceId, origin: 'mid_archive', status: 'succeeded', offset: 0 })]);
                await expect(shelf.locator('[data-long-reader="archive-2026-11-07"]')).toBeVisible();
                await expect(copies.first()).toHaveAttribute('aria-current', 'true');
                await capture(page, info, `1970-archives-${rendering.name}-${theme}`);
                await copies.last().focus();
                await page.keyboard.press('Enter');
                const reader = shelf.locator('[data-long-reader="archive-2026-10-31"]');
                await expect(reader.getByRole('heading', { name: 'Older capture', exact: true })).toBeVisible();
                // The tab implies the origin: the compact head has no origin line (#2699).
                await expect(reader).not.toContainText('From the Memory Bank');
                expect(s.long.getLog.at(-1)).toMatchObject({ space_id: s.spaceId, document_id: 'archive-2026-10-31', include_content: true, origin: 'mid_archive' });
                await expect(reader.locator('[data-long-content] script')).toHaveCount(0);
                await expect(copies.last()).toHaveAttribute('aria-current', 'true');
                await expect(copies.first()).not.toHaveAttribute('aria-current');
                await expect(copies.last()).toBeFocused();
                await capture(page, info, `1970-archive-reader-${rendering.name}-${theme}`);
            }
        // Without a Vault nothing of it is drawn; Documents come to the front only when they have a graph (2026-11-17).
        } else await expect(page.locator('[data-graph-memory="vault"]').locator('.hm-space-graph-stage, .hm-space-graph-caption')).toHaveCount(0);
        // R1-F1: overflow/paint checks do not detect content flush against the sidebar or viewport.
        // #2699: the first Long content is the ontology stripe when it is drawn, else the body's state.
        const inset = await page.locator('.hm-lmem').evaluate(el => el.querySelector(':scope > .hm-long-ontology > *, :scope > .hm-lmem-body > *')
            .getBoundingClientRect().left - el.getBoundingClientRect().left);
        expect(inset, 'Long content keeps a real 16–32px inline gutter').toBeGreaterThanOrEqual(16);
        expect(inset).toBeLessThanOrEqual(32);
        await check('long');
        // Dashboard reference gate: every DS node of the new surfaces matches the pinned catalogue styles.
        if (name === 'both') await compareDashboardDesignSystem(page, `1693-long-${rendering.name}-${theme}`, null,
            { scope: '.hm-lmem .hm-coss', minimum: 3, screen: 'space', outputDir: QA && path.join(QA, 'catalogue') });

        // Documents: the catalogue and the documentary graph only.
        await page.getByRole('tab', { name: 'Documents', exact: true }).click();
        await expect(front).toHaveAttribute('data-graph-memory', frontOn('documents'));
        // #1946: in the Catalogue view, the document ontology is one summary line between the status and the catalogue, not a card.
        const ontology = page.locator('.hm-space-document-catalogue > [data-ontology-context="document"]');
        // SU-ONTOLOGY (#2698): the tab names the corpus, so the line is titled "Ontology".
        await expect(ontology.getByRole('heading', { name: 'Ontology', exact: true })).toBeVisible();
        await expect(ontology.locator('.hm-ontology-line')).toHaveCount(1);
        await expect(ontology.locator('[data-slot="card"], dl[aria-label="Definition statistics"]')).toHaveCount(0);
        // #2031: the compact ontology title keeps its small label size with the DS heading family and weight.
        expect(await headingType(ontology.getByRole('heading', { name: 'Ontology', exact: true })))
            .toMatchObject({ family: 'Instrument Sans', weight: '600', size: '12px', lineHeight: '18px' });
        await expect(page.locator('[data-ontology-context="document"]')).not.toContainText('built from memory');
        if (name === 'both') {
          await page.getByRole('button', { name: 'View definition', exact: true }).click();
          const ontology = page.getByRole('dialog', { name: 'Document ontology', exact: true });
          await checkDefinitionDrawer(ontology);
          await capture(page, info, `1945-documents-ontology-${rendering.name}-${theme}`);
          await expect(page).toHaveURL(/\/documents$/); await page.keyboard.press('Escape');
            await expect(page.locator('[data-slot="dialog-backdrop"]')).toHaveCount(0);
        }
        if (state.docs) {
            await expect(page.locator('.hm-ldocs')).toContainText(state.docs);
            if (state.docsHeader) await expect(page.locator('.hm-space-graph-source')).toContainText(state.docsHeader);
            // With no document to draw, the Memory Vault's graph comes to the front on Documents (2026-11-17); the empty
            // documentary graph draws and says nothing behind it.
            else if (state.vault === VAULT) await expect(page.locator('[data-graph-memory="documents"]').locator('.hm-space-graph-stage, [data-graph-state]')).toHaveCount(0);
        } else {
            await expect(page.locator('.hm-ldocs [data-document-key]')).toHaveCount(12);
            await expect(page.locator('.hm-space-graph-caption')).toContainText('40 entities · 55 relations');
        }
        await check('documents');
        if (name === 'both') await compareDashboardDesignSystem(page, `1693-documents-${rendering.name}-${theme}`, null,
            { scope: '.hm-ldocs .hm-coss, .hm-space-graph-source .hm-coss', minimum: 5, screen: 'space', outputDir: QA && path.join(QA, 'catalogue') });

        // The header has no disclosure on Documents: it is the same on every tab.
        await expect(page.getByRole('button', { name: 'Space details', exact: true })).toHaveCount(0);
        // #1946: in the opening view, the catalogue's first rows open on desktop, as in the mock.
        if (!state.docs && rendering.width >= 1200) expect(await page.evaluate(() => { window.scrollTo(0, 0);
            document.querySelector('[data-slot="app-shell-main"]')?.scrollTo(0, 0);
            return document.querySelector('.hm-ldocs [data-document-key]').getBoundingClientRect().bottom; })).toBeLessThanOrEqual(rendering.height);
        if (name === 'both') {
            await expect(page.getByRole('tab', { name: 'Catalogue', exact: true })).toHaveAttribute('aria-selected', 'true');
            await expect(page.locator('.hm-ldocs [data-document-key]').first()).toBeVisible();
            await capture(page, info, `1937-documents-catalogue-${rendering.name}-${theme}`);
        }
        await page.getByRole('tab', { name: 'Document graph', exact: true }).click();
        // #2701: no question form on the document graph either; Cmd/Ctrl+K opens the header palette here too.
        await expect(page.locator('[data-documents-tab] .hm-knowledge-ask, [data-documents-tab] .hm-knowledge-form')).toHaveCount(0);
        if (name === 'both') {
            await page.keyboard.press('ControlOrMeta+K');
            await expect(palette(page)).toBeVisible();
            await expect(questionField(page)).toBeFocused();
            await page.keyboard.press('Escape');
            await expect(palette(page)).toHaveCount(0);
        }
        if (name === 'empty' || name === 'vault') {
            await expect(page.getByRole('heading', { name: 'No indexed documents yet' })).toBeVisible();
            // #2701: the graph body is the relations explorer alone, with no Ask/Relations switch.
            await expect(page.getByRole('tab', { name: 'Relations', exact: true })).toHaveCount(0);
            await expect(page.locator('[data-graph-explorer]')).toHaveCount(0);
            await capture(page, info, `1937-empty-document-graph-${rendering.name}-${theme}`);
        }

        // Reads only, for every situation and surface.
        expect(s.calls.filter(call => /^(long_push|long_ingest_async|long_ingest_cancel|long_reindex|graph_connect|graph_push|admin_)/.test(call.tool))).toEqual([]);
        expect(s.errors).toEqual([]); expect(s.unexpected).toEqual([]);
    });
}

test('Vault archive reads refuse a wrong corpus and discard an answer after leaving Long', async ({ page }, info) => {
    // #2699: the archives load and the newest one opens on arrival, in place.
    const s = await openSpaceSwitch(page, '/memory/long', { hold: ['long_document_list'], handlers: {
        graph_status: args => args.archive ? VAULT : bound(12),
    } });
    await expect(page.getByRole('button', { name: 'Read archives', exact: true })).toHaveCount(0);
    const shelf = page.locator('.hm-lmem > .hm-archive-shelf');
    const doc = s.long.documents.find(d => d.document_id === 'doc-0000');
    try { await expect(shelf.getByText('Loading archives…')).toBeVisible(); }
    finally {
        s.long.getError = { status: 'ok', space_id: s.spaceId, document: { ...doc, origin: 'document' }, content: 'WRONG CORPUS' };
        s.releases.long_document_list();
    }
    const reader = shelf.locator('.hm-archive-shelf-reader');
    const row = shelf.locator('[data-archive-key="doc-0000"]');
    await expect(row).toHaveAttribute('aria-current', 'true');
    await expect(reader).toContainText('The server answered for a different document');
    await expect(reader.getByRole('heading', { name: doc.filename, exact: true })).toBeVisible();
    await expect(reader).not.toContainText('WRONG CORPUS');
    s.long.getError = { status: 'error', message: 'private server body' };
    await reader.getByRole('button', { name: 'Retry' }).click();
    await expect(reader).not.toContainText('The server answered for a different document');
    await expect(reader.getByText('Could not read this document', { exact: true })).toHaveCount(1);
    await expect(reader).not.toContainText('private server body');
    await capture(page, info, '1970-archive-read-failure');
    s.long.getError = null;
    const releaseRead = s.hold('long_document_get');
    await reader.getByRole('button', { name: 'Retry' }).click();
    try {
        await expect(reader.getByText('Loading document…')).toBeVisible();
        await page.evaluate(() => { location.hash = '#/spaces/billing-api/documents'; });
        await expect(page.getByRole('tab', { name: 'Documents', exact: true })).toHaveAttribute('aria-selected', 'true');
    } finally { releaseRead(); }
    await expect(shelf).toHaveCount(0);
    await expect(page.locator('[data-long-reader="doc-0000"]')).toHaveCount(0);
    s.long.listError = { status: 'error', code: 'access_denied' };
    await page.evaluate(() => { location.hash = '#/spaces/billing-api/memory/long'; });
    await expect(shelf.getByText('Access to archives is unavailable')).toBeVisible();
    await expect(shelf.locator('[data-archive-key]')).toHaveCount(0);
    await expect(shelf.locator('[data-long-reader]')).toHaveCount(0);
    expect(s.errors).toEqual([]);
});

// #2699: the Long shelf on the compiled build. Archives of one compaction share a capture folder; two compactions in
// the same minute stay apart. The page scrolls through a long archive while the list stays in view.
const shelfArchive = (id, folder, filename, capturedAt, size) => ({ document_id: id, filename, origin: 'mid_archive',
    source_path: `mid-archive/billing-api/${folder}/bank/${filename}`, repo_path: null, sha256: `${'ef'.repeat(32)}`, ingestion_status: 'succeeded',
    chunk_count: 12, size_bytes: size, text_length: size, content_type: 'md', memory_id: 'billing-api-archive', captured_at: capturedAt,
    source_modified_at: capturedAt, ingested_at: '2026-11-17T13:00:00Z', last_ingest_job_id: `job-${id}` });
const SHELF_ARCHIVES = [
    shelfArchive('arc-a1', '2026-11-17T12-44-12-a', 'activeContext.md', '2026-11-17T12:44:12Z', 37069),
    shelfArchive('arc-a2', '2026-11-17T12-44-12-a', 'systemPatterns.md', '2026-11-17T12:44:12Z', 12800),
    shelfArchive('arc-b1', '2026-11-17T12-44-01-b', 'progress.md', '2026-11-17T12:44:01Z', 900),
    shelfArchive('arc-c1', '2026-11-10T09-00-00-c', 'activeContext.md', '2026-11-10T09:00:00Z', 30100),
    shelfArchive('arc-c2', '2026-11-10T09-00-00-c', 'techContext.md', '2026-11-10T09:00:00Z', 8400),
];
const LONG_ARCHIVE = ['# Active context', '', ...Array.from({ length: 70 }, (_, i) => `Paragraph ${i + 1} of the captured bank file, kept in full.`)].join('\n\n');

for (const rendering of RENDERINGS.slice(0, 3)) for (const theme of ['light', 'dark']) {
    test(`Long shelf: page order, groups per compaction, sticky list ${rendering.name} ${theme} (#2699)`, async ({ page }, info) => {
        await page.setViewportSize(rendering);
        await page.addInitScript(theme => localStorage.setItem('hivemind.portal.theme', theme), theme);
        const log = { list: [], get: [] };
        const s = await openSpaceSwitch(page, '/memory/long', { handlers: {
            graph_status: args => args.archive ? VAULT : bound(12),
            long_document_list: args => { log.list.push({ ...args }); const rows = args.origin === 'mid_archive' ? SHELF_ARCHIVES : [];
                return { status: 'ok', space_id: args.space_id, count: rows.length, total_count: rows.length, limit: args.limit, offset: args.offset, documents: rows }; },
            long_document_get: args => { log.get.push({ ...args }); const doc = SHELF_ARCHIVES.find(d => d.document_id === args.document_id);
                return doc ? { status: 'ok', space_id: args.space_id, document: { ...doc, content: LONG_ARCHIVE }, content: LONG_ARCHIVE }
                    : { status: 'error', message: 'not found' }; },
        } });
        const vault = page.locator('.hm-lmem');
        const shelf = vault.locator('> .hm-archive-shelf');
        const reader = shelf.locator('.hm-archive-shelf-reader');
        await expect(reader.locator('[data-long-reader="arc-a1"] [data-long-content]')).toContainText('Paragraph 70');
        // Page order: the ontology stripe, the capture alerts when there are any, then the shelf. No empty toolbar band,
        // and neither the pending figure nor the capture details on this tab.
        expect(await vault.evaluate(node => [...node.children].filter(child => getComputedStyle(child).display !== 'none').map(child => child.className)))
            .toEqual(['hm-long-ontology hm-lmem-stripe', 'hm-archive-shelf', 'hm-lmem-sections']);
        await expect(vault.locator('.hm-space-toolbar')).toHaveCount(0);
        await expect(vault.locator('[data-lstat="capture"]')).toHaveCount(0);
        await expect(vault).not.toContainText('Captures pending');
        await expect(vault.getByRole('button', { name: 'Capture details' })).toHaveCount(0);
        await expect(vault.getByRole('link', { name: 'View pending work' })).toHaveCount(0);
        // Groups: one per compaction keyed by the capture folder, in the server's order; File and Size only.
        const list = shelf.getByRole('table', { name: 'Archived files', exact: true });
        await expect(list.locator('thead').getByRole('columnheader')).toHaveText(['File', 'Size']);
        const groups = list.locator('[data-archive-group]');
        await expect(groups).toHaveCount(3);
        await expect(list.locator('[data-archive-compaction]')).toHaveCount(3);
        expect(await groups.locator('th').evaluateAll(cells => cells.map(cell => [cell.getAttribute('scope'), cell.colSpan]))).toEqual(Array(3).fill(['rowgroup', 2]));
        await expect(groups.locator('.hm-archive-group')).toHaveText([/^Compaction · 17 Nov 2026\d{2}:44/, /^Compaction · 17 Nov 2026\d{2}:44/, /^Compaction · 10 Nov 2026\d{2}:00/]);
        await expect(groups.locator('.hm-archive-group-count')).toHaveText(['2 files', '1 file', '2 files']);
        await expect(list.locator('[data-archive-compaction]').nth(1).locator('[data-archive-key]')).toHaveText([/^progress\.md900 B$/]);
        await expect(list.locator('[data-archive-key]').nth(0)).toContainText('36.2 KB');
        // The first openable archive is open and highlighted.
        await expect(list.locator('[data-archive-key="arc-a1"]')).toHaveAttribute('aria-current', 'true');
        await expect(list.locator('[aria-current="true"]')).toHaveCount(1);
        await expect(page.getByRole('dialog')).toHaveCount(0);
        // The list runs edge to edge in its column, with no container border; the reader has its rule on the left.
        const listColumn = shelf.locator('.hm-archive-shelf-list');
        const [columnBox, containerBox] = await Promise.all([listColumn.boundingBox(), list.locator('xpath=ancestor-or-self::*[@data-slot="table-container"][1]').boundingBox()]);
        expect(Math.abs(containerBox.x - columnBox.x) + Math.abs(containerBox.width - columnBox.width)).toBeLessThanOrEqual(1);
        await expect(list.locator('xpath=ancestor-or-self::*[@data-slot="table-container"][1]')).toHaveCSS('border-top-width', '0px');
        const listBox = await listColumn.boundingBox(), readerBox = await reader.boundingBox();
        if (rendering.width > 900) {
            await expect(reader).toHaveCSS('border-left-width', '1px');
            expect(readerBox.x).toBeGreaterThanOrEqual(listBox.x + listBox.width - 1);
            expect(listBox.width / (listBox.width + readerBox.width)).toBeCloseTo(0.4, 1);
            await expect(listColumn).toHaveCSS('position', 'sticky');
        } else {
            expect(readerBox.y).toBeGreaterThanOrEqual(listBox.y + listBox.height - 1);
            await expect(listColumn).toHaveCSS('position', 'static');
        }
        // The archive reads in full, the shelf reaches the bottom of the window and the page, not the reader, scrolls.
        await expect(reader.locator('.hm-ldocs-markdown')).toHaveCSS('max-height', 'none');
        expect(await shelf.evaluate(node => node.getBoundingClientRect().top + window.scrollY + node.getBoundingClientRect().height))
            .toBeGreaterThanOrEqual(rendering.height - 1);
        expect((await reader.boundingBox()).height).toBeGreaterThan(rendering.height);
        expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
        if (rendering.width > 900) {
            const covered = await shelf.evaluate(node => parseFloat(node.style.getPropertyValue('--hm-archive-shelf-covered')) || 0);
            expect(covered).toBeGreaterThan(0);
            const shelfTop = await shelf.evaluate(node => node.getBoundingClientRect().top + window.scrollY);
            await page.evaluate(top => window.scrollTo(0, top + 300), shelfTop);
            await expect.poll(() => listColumn.evaluate(node => Math.round(node.getBoundingClientRect().top))).toBe(covered);
            await page.evaluate(() => window.scrollTo(0, 0));
        }
        const rowHeight = await list.locator('[data-archive-key="arc-a1"]').evaluate(node => node.getBoundingClientRect().height);
        expect(rowHeight).toBeGreaterThanOrEqual(44);
        expect((await spaceContrast(page, '.hm-lmem')).failures).toEqual([]);
        expect(await smallTouchTargets(page, '.hm-archive-shelf button')).toEqual([]);
        await compareDashboardDesignSystem(page, `2699-long-shelf-${rendering.name}-${theme}`, null,
            { scope: '.hm-archive-shelf .hm-coss', minimum: 5, screen: 'space', outputDir: QA && path.join(QA, 'catalogue') });
        await capture(page, info, `2699-long-shelf-${rendering.name}-${theme}`);
        // Choosing another archive keeps the list and reads it beside it.
        await list.locator('[data-archive-key="arc-b1"]').click();
        await expect(reader.locator('[data-long-reader="arc-b1"]')).toBeVisible();
        await expect(list.locator('[data-archive-key="arc-b1"]')).toHaveAttribute('aria-current', 'true');
        await expect(list.locator('[data-archive-key="arc-a1"]')).not.toHaveAttribute('aria-current');
        expect(log.get.map(args => args.document_id)).toEqual(['arc-a1', 'arc-b1']);
        expect(log.list.filter(args => args.origin === 'mid_archive')).toHaveLength(1);
        expect(s.errors).toEqual([]); expect(s.unexpected).toEqual([]);
    });
}

// Five section labels need about 451px: on a phone the strip scrolls and the selected tab stays reachable.
test('the selected tab is brought into view when the five-label strip scrolls', async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await openSpaceSwitch(page, '/settings');
    const tab = page.getByRole('tab', { name: 'Settings', exact: true });
    await expect(tab).toHaveAttribute('aria-selected', 'true');
    const visible = () => tab.evaluate(node => { const box = node.closest('.hm-space-base-tabs').getBoundingClientRect(), at = node.getBoundingClientRect();
        return at.left >= box.left - 1 && at.right <= box.right + 1; });
    await expect.poll(visible).toBe(true);
    await page.getByRole('tab', { name: 'Overview', exact: true }).click();
    await expect.poll(() => page.getByRole('tab', { name: 'Overview', exact: true }).evaluate(node => node.getBoundingClientRect().left >= 0)).toBe(true);
});

// Round 1 and 2: the preview, its wording, the header count and the rights come from the documentary status as soon as it
// answers. A slow, unrelated read of the same Overview pass (pending captures) holds none of them.
for (const name of ['none', 'documents']) {
    test(`${name}: a held pending-capture read delays neither the preview wording nor the Overview LONG count`, async ({ page }) => {
        const state = STATES[name];
        const s = await openSpaceSwitch(page, '', { documents: state.documents, hold: ['long_pending_list'], handlers: {
            graph_status: args => args.archive ? state.vault : state.documentary,
            ...(state.catalogue ? { long_document_list: () => state.catalogue } : {}) } });
        await expect(page.locator('.hm-space-graph-source')).toContainText(state.header);
        // #1966/#2157: the header strip carries the count on the Overview too.
        const count = page.locator('.hm-space-base-properties > div').nth(3);
        await expect(count).toHaveText(`DocumentsDOCS${state.count}`);
        await expect(page.locator('.hm-space-base-properties > div').nth(2)).toHaveText(`Memory vaultLONG${state.vault === VAULT ? '927' : '0'}`);
        if (name === 'none') await expect(page.locator('[data-graph-state]')).toContainText('The long-memory graph is generated automatically at the first MID memory compaction');
        else await expect(page.locator('.hm-space-graph-caption')).toContainText('40 entities · 55 relations');
        // The unrelated read was requested and is still held (released below) while all of this is on screen.
        expect(s.calls.some(call => call.tool === 'long_pending_list')).toBe(true);
        s.releases.long_pending_list();
        await expect(count).toHaveText(`DocumentsDOCS${state.count}`);
        await expect(page.locator('.hm-space-graph-source')).toContainText(state.header);
        expect(s.errors).toEqual([]); expect(s.unexpected).toEqual([]);
    });
}

// The shared reader already has state/copy/permission proofs (#782/#1518). This covers
// the new active-tab registrations: a late document answer cannot become a Vault schema.
test('1945 contextual ontology reads remain scoped through late answers and refusal', async ({ page }) => {
    const answered = [];
    const definition = args => {
        answered.push(args.scope);
        return { status: 'ok', scope: args.scope, kind: args.scope === 'mid_archive' ? 'automatic' : 'named',
            state: 'ready', frozen: args.scope === 'mid_archive', name: args.scope === 'mid_archive' ? 'AUTO_VAULT' : 'DOC_MODEL',
            content: `name: ${args.scope === 'mid_archive' ? 'AUTO_VAULT' : 'DOC_MODEL'}\nentity_types:\n  - name: Project\nrelation_types:\n  - name: USES\n` };
    };
    const s = await openSpaceSwitch(page, '/documents', { hold: ['ontology_get'], handlers: {
        graph_status: args => args.archive ? VAULT : bound(12), ontology_get: definition,
    } });
    await expect.poll(() => s.calls.filter(c => c.tool === 'ontology_get').map(c => c.arguments.scope)).toEqual(['document']);
    await page.getByRole('tab', { name: 'Short', exact: true }).click();
    await page.getByRole('tab', { name: 'Long', exact: true }).click();
    // #2699: the Vault's ontology is the compact line, which names a model but shows an automatic ontology by its
    // "Automatic" badge; its identifier is in the definition (asserted below). The document answer is a named model.
    const vault = page.locator('[data-ontology-context="mid_archive"]');
    await expect(vault).toContainText('Automatic');
    s.releases.ontology_get();
    await expect.poll(() => answered.includes('document')).toBe(true);
    await expect(vault).toContainText('Automatic');
    await expect(vault).not.toContainText(/DOC_MODEL|Model/);
    expect(s.calls.filter(c => c.tool === 'ontology_get').map(c => c.arguments.scope)).toEqual(['document', 'mid_archive']);
    // A response for another scope fails closed; it is not guessed from its YAML.
    s.responses.ontology_get = definition({ scope: 'document' });
    await page.locator('#portalRefresh').click();
    await expect(vault).toContainText('Access unavailable');
    await expect(vault).not.toContainText(/AUTO_VAULT|DOC_MODEL|Automatic|Model/);
    delete s.responses.ontology_get;
    await page.locator('#portalRefresh').click(); await expect(vault).toContainText('Automatic');
    await vault.getByRole('button', { name: 'View definition', exact: true }).click();
    const dialog = page.getByRole('dialog', { name: 'Memory Vault ontology', exact: true });
    await expect(dialog).toBeVisible();
    await expect(dialog).toContainText('AUTO_VAULT');
    await expect(dialog).not.toContainText('DOC_MODEL');
    s.responses.ontology_get = { status: 'access_denied' };
    // Simulate the shell's background refresh while the modal owns pointer focus.
    await page.locator('#portalRefresh').evaluate(button => button.click());
    await expect(dialog).toHaveCount(0); await expect(vault).toContainText('Access unavailable');
    delete s.responses.ontology_get;
    await page.locator('#portalRefresh').click(); await expect(vault).toContainText('Automatic');
    await expect(dialog).toHaveCount(0);
    expect(s.errors).toEqual([]); expect(s.unexpected).toEqual([]);
});

// #1937 extends the existing split-graph journeys; no second bootstrap or API.
const questionAnswer = (args, memoryUnavailable = false, passages = 1) => {
    const scopes = args.answer_scopes.filter(scope => !memoryUnavailable || scope !== 'mid_archive');
    const sources = scopes.flatMap(scope => Array.from({ length: passages }, () => scope))
        .map((scope, index) => ({ number: index + 1, scope, filename: 'same-name.md',
        passage: `${scope} retrieved passage\n${'Retained evidence. '.repeat(300)}\nEnd of retained passage.`,
        path: '', capturedAt: '', ingestedAt: '' }));
    return { status: 'ok', space_id: args.space_id, sources,
        corpora: args.answer_scopes.map(scope => ({ scope, status: scopes.includes(scope) ? 'ok' : 'unavailable' })),
        answer: { status: 'ok', text: `One answer from ${scopes.join(' and ')}`,
            citations: sources.map(source => source.number) } };
};
const answerRegion = page => page.getByRole('region', { name: 'Question and answer', exact: true });
const sourcesRegion = page => answerRegion(page).getByRole('region', { name: 'Sources', exact: true });
const queries = state => state.calls.filter(call => call.tool === 'long_query');
// #2701: the space question lives in the header (a field opening a command palette), the same on every tab.
const askField = page => page.locator('[data-space-base]').getByRole('textbox', { name: 'Ask this space', exact: true });
const palette = page => page.getByRole('dialog', { name: 'Ask this space', exact: true });
// At 600px or less an icon button at the end of the Back row replaces the field (#2701 D1, comment 6965956334).
const askTrigger = page => page.locator('[data-space-base] .hm-space-base-backrow').getByRole('button', { name: 'Ask this space', exact: true });
const phone = page => page.viewportSize().width <= 600;
const spaceTitle = page => page.locator('[data-space-base] .hm-space-base-title h1');
// 3.1 on lost access (#2701 D2): the popup is closed, not unmounted, so it takes its exit style while still attached.
async function watchExit(page) {
    await page.evaluate(() => {
        const popup = document.querySelector('[data-slot="dialog-popup"][data-presentation="palette"]');
        window.__askExit = false;
        new MutationObserver(() => { if (popup.isConnected && popup.hasAttribute('data-ending-style')) window.__askExit = true; })
            .observe(popup, { attributes: true });
    });
    return () => page.evaluate(() => window.__askExit);
}
const questionField = page => palette(page).getByRole('textbox', { name: 'Question', exact: true });
const clearQuestion = page => palette(page).getByRole('button', { name: 'Clear question', exact: true });
const suggested = page => palette(page).getByRole('group', { name: 'Try asking', exact: true }).getByRole('button');
const recent = page => palette(page).getByRole('list', { name: 'Recent', exact: true }).getByRole('button');
const GENERIC = ['What changed recently?', 'Which decisions were made?', 'What is still open?'];
// Recent is stored for the browser tab under its owner: here the fixture's token (round 1 finding 2).
const OWNER = JSON.stringify(['token', 'ops-lesur']);
const storedHistory = (page, space = 'billing-api') => page.evaluate(key => JSON.parse(sessionStorage.getItem(key)), `hm-space-ask-history:${space}`);
const historyKeys = page => page.evaluate(() => Object.keys(sessionStorage).filter(key => key.startsWith('hm-space-ask-history:')));
// Geometry is measured once the palette has risen in and its height has glided to its content.
const settled = page => page.evaluate(() => Promise.all(document.getAnimations()
    .filter(animation => animation.effect?.getComputedTiming().iterations !== Infinity)
    .map(animation => animation.finished.catch(() => {}))));
// The palette body scrolls: each control is measured once brought to the middle of it, not while clipped at its edge.
async function paletteTargets(page) {
    const problems = [], controls = palette(page).locator('.hm-ask-panel button');
    for (let index = 0; index < await controls.count(); index++) {
        await controls.nth(index).evaluate(element => { element.scrollIntoView({ block: 'center' }); element.dataset.hitProbe = ''; });
        problems.push(...await smallTouchTargets(page, '[data-hit-probe]', { chrome: true }));
        await page.locator('[data-hit-probe]').evaluate(element => { delete element.dataset.hitProbe; });
    }
    return problems;
}
async function openPalette(page) {
    await (phone(page) ? askTrigger(page) : askField(page)).click();
    await expect(palette(page)).toBeVisible();
    await expect(questionField(page)).toBeFocused();
}
// The header field keeps its 32px paint; its wrapper is a 44px pointer region that opens the palette too.
async function askFieldRegion(page) {
    return page.locator('[data-space-base] .hm-space-ask').evaluate(wrapper => {
        const problems = [], box = wrapper.getBoundingClientRect(), group = wrapper.querySelector('[data-slot="input-group"]').getBoundingClientRect();
        if (box.height < 43.5) problems.push(`region ${Math.round(box.height)}px tall`);
        if (Math.abs(box.left - group.left) > 1 || Math.abs(box.right - group.right) > 1) problems.push('region wider than the field');
        if (Math.abs((box.top + box.bottom) / 2 - (group.top + group.bottom) / 2) > 1) problems.push('field not centred in its region');
        // As wide as the counts: their strip is outset by its dividers' gutter on both sides (prototype 01-header).
        const list = wrapper.closest('.hm-space-base-summary')?.querySelector('[data-space-counts]');
        if (!list) problems.push('not in the header summary');
        else {
            const counts = list.getBoundingClientRect(), outset = -parseFloat(getComputedStyle(list).marginLeft);
            if (Math.abs(group.left - (counts.left + outset)) > 1 || Math.abs(group.right - (counts.right - outset)) > 1)
                problems.push(`field ${Math.round(group.left)}-${Math.round(group.right)}, counts ${Math.round(counts.left + outset)}-${Math.round(counts.right - outset)}`);
            if (group.bottom > counts.top) problems.push('field not above the counts');
        }
        if (box.top >= 24 && box.bottom <= innerHeight - 24) for (const y of [box.top + 1, box.bottom - 1]) {
            const hit = document.elementFromPoint((box.left + box.right) / 2, y);
            if (!hit || !wrapper.contains(hit)) problems.push(`region intercepted at ${Math.round(y)} by ${hit?.tagName}.${hit?.className}`);
        }
        return problems;
    });
}

async function checkAnswerLayout(page, info, name) {
    await openPalette(page);
    await questionField(page).fill('What changed?');
    await page.keyboard.press('Enter');
    await expect(answerRegion(page).getByRole('heading', { name: 'Answer', exact: true })).toHaveCount(1);
    // The whole space is asked: the Memory Vault's passages, then the documents'.
    await expect(sourcesRegion(page).getByRole('listitem')).toHaveText([
        ...Array(8).fill(/Memory/), ...Array(8).fill(/Documents/)]);
    await settled(page);
    // #2031: "Answer" and "Sources" are DS sub-headings, not browser-default h4 text.
    for (const heading of [answerRegion(page).getByRole('heading', { name: 'Answer', exact: true }),
        sourcesRegion(page).getByRole('heading', { name: 'Sources', exact: true })]) {
        const type = await headingType(heading);
        expect(type).toMatchObject(subHeading(type));
    }
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
    expect(await palette(page).evaluate(element => element.scrollWidth <= element.clientWidth + 1)).toBe(true);
    expect((await spaceContrast(page, '.hm-ask-panel')).failures).toEqual([]);
    expect(await paletteTargets(page)).toEqual([]);
    await compareDashboardDesignSystem(page, name, null,
        { scope: '.hm-ask-panel .hm-coss', minimum: 5, screen: 'space', outputDir: QA && path.join(QA, 'catalogue') });
    await capture(page, info, name);
    // A source opens in place, under the field; its complete passage reads inside the palette.
    await sourcesRegion(page).getByRole('button', { name: '[16] same-name.md', exact: true }).click();
    await expect(palette(page).getByRole('heading', { name: 'same-name.md', exact: true })).toBeVisible();
    const passage = palette(page).locator('.hm-knowledge-passage');
    await expect(passage).toContainText('End of retained passage.');
    expect((await passage.textContent()).length).toBeGreaterThan(4000);
    expect(await palette(page).evaluate(element => element.scrollWidth <= element.clientWidth + 1)).toBe(true);
    // The body eases to the new view's height (SmoothHeight): scroll once that height is final, or the end moves.
    await expect.poll(() => palette(page).locator('.hm-ask-smooth').evaluate(element =>
        element.offsetHeight === element.firstElementChild.offsetHeight && !element.getAnimations().length)).toBe(true);
    await passage.evaluate(element => element.scrollIntoView({ block: 'end' }));
    expect(await passage.evaluate(element => {
        const range = document.createRange();
        range.selectNodeContents(element);
        range.setStart(element.firstChild, element.textContent.length - 'End of retained passage.'.length);
        const line = range.getBoundingClientRect();
        const bounds = element.closest('.hm-ask-body').getBoundingClientRect();
        return line.top >= bounds.top && line.bottom <= bounds.bottom;
    })).toBe(true);
    await capture(page, info, `${name}-complete-source`);
    await palette(page).getByRole('button', { name: 'Back to answer', exact: true }).click();
    await expect(answerRegion(page)).toBeVisible();
    await page.keyboard.press('Escape');
    await expect(palette(page)).toHaveCount(0);
    await expect(phone(page) ? askTrigger(page) : askField(page)).toBeFocused();
    if (!phone(page)) await expect(askField(page)).toHaveValue('');
}

test('the header palette asks the whole space from every tab, with recent and suggested questions', async ({ page }, info) => {
    // About 20 s on a developer machine (seven tabs, each with a question, an answer and the palette's exit) and 1.4 to
    // 3x that on the nightly runners: the default 30 s cut it off at the last tab (#2846). Same budget as the Long
    // archive case (admin_space_long_1517).
    test.setTimeout(90_000);
    const s = await openSpaceSwitch(page, '/memory/long', { expandDetails: false,
        handlers: { graph_status: args => args.archive ? VAULT : bound(12), long_query: args => questionAnswer(args) } });
    await expect(page.getByRole('button', { name: 'Space details', exact: true })).toHaveCount(0);
    await expect(page.locator('.hm-lmem')).not.toHaveAttribute('data-lmem-state', 'loading');
    // The former Long form, its corpus choice and its relations block are gone.
    await expect(page.locator('.hm-lmem [data-knowledge-corpus]')).toHaveCount(0);
    await expect(page.getByRole('heading', { name: 'Memory graph', exact: true })).toHaveCount(0);
    await expect(page.locator('.hm-knowledge-ask, .hm-knowledge-form')).toHaveCount(0);
    await expect(page.getByRole('textbox', { name: 'Ask a question', exact: true })).toHaveCount(0);
    await expect(page.getByRole('tablist', { name: 'Graphs to query', exact: true })).toHaveCount(0);
    await expect(page.getByText('Search in', { exact: true })).toHaveCount(0);
    // Header field: small, read-only, one gray shortcut key for this platform.
    const mac = await page.evaluate(() => /Mac|iPhone|iPad/.test(navigator.platform || navigator.userAgent || ''));
    const field = askField(page);
    await expect(field).toHaveAttribute('placeholder', 'Ask this space…');
    await expect(field).toHaveAttribute('readonly', '');
    await expect(field).toHaveAttribute('aria-haspopup', 'dialog');
    await expect(field).toHaveAttribute('aria-keyshortcuts', mac ? 'Meta+K' : 'Control+K');
    await expect(field).toHaveAttribute('data-size', 'sm');
    await expect(page.locator('.hm-space-ask [data-slot="kbd"]')).toHaveText([mac ? '⌘K' : 'Ctrl K']);
    expect(await askFieldRegion(page)).toEqual([]);
    // Click, Enter, Space and the shortcut open it; Escape closes it and gives focus back.
    await openPalette(page);
    const dialog = palette(page);
    await expect(dialog).toHaveAttribute('data-presentation', 'palette');
    await expect(dialog).toHaveAttribute('data-size', 'lg');
    await expect(dialog.getByRole('button', { name: /^(Close|Ask)$/ })).toHaveCount(0);
    await expect(dialog.locator('[data-slot="input-group"]')).toHaveAttribute('data-variant', 'plain');
    await expect(dialog.locator('[data-slot="input-group"]')).toHaveAttribute('data-size', 'lg');
    await expect(dialog.locator('.hm-ask-hints')).toHaveText('↵ to askEsc to close');
    await expect(dialog.getByText('Recent', { exact: true })).toHaveCount(0);
    // Three general questions, then the two most mentioned named entities of the Vault.
    await expect(suggested(page)).toHaveText([...GENERIC, 'What do we know about Hivemind?', 'What do we know about Technology 3?']);
    await expect(suggested(page).first()).toHaveAttribute('data-shape', 'pill');
    await settled(page);
    expect(await smallTouchTargets(page, '.hm-ask-suggestions button', { horizontal: true })).toEqual([]);
    for (const open of [() => field.press('Enter'), () => field.press(' '), () => page.keyboard.press('ControlOrMeta+K')]) {
        await page.keyboard.press('Escape');
        await expect(palette(page)).toHaveCount(0);
        await expect(field).toBeFocused();
        await open();
        await expect(questionField(page)).toBeFocused();
    }
    expect(queries(s)).toEqual([]);
    // A suggestion asks at once: the turning graph replaces the start view until the answer arrives.
    const release = s.hold('long_query');
    await suggested(page).first().click();
    const loader = dialog.getByRole('status');
    await expect(loader).toHaveText('Searching the Memory Vault and Documents…');
    await expect(loader.locator('svg.hm-ask-graph line.hm-ask-graph-edge').first()).toBeAttached();
    await expect(questionField(page)).toHaveValue(GENERIC[0]);
    await expect(clearQuestion(page)).toHaveCount(0);
    await capture(page, info, '2701-ask-loading');
    release();
    await expect(answerRegion(page)).toContainText('One answer from mid_archive and document');
    await expect(sourcesRegion(page).getByRole('listitem')).toHaveText([/Memory/, /Documents/]);
    expect(queries(s).map(call => call.arguments)).toEqual([expect.objectContaining({ space_id: 'billing-api',
        query: GENERIC[0], answer_scopes: ['mid_archive', 'document'] })]);
    expect(queries(s).every(call => !Object.hasOwn(call.arguments, 'memory_id'))).toBe(true);
    // A source opens under the field; "Back to answer" returns to the same answer.
    await sourcesRegion(page).getByRole('button', { name: '[1] same-name.md', exact: true }).click();
    await expect(dialog).toContainText('Historical capture');
    await expect(dialog).toContainText('Historical evidence, not the current MID file.');
    await expect(answerRegion(page)).toHaveCount(0);
    await dialog.getByRole('button', { name: 'Back to answer', exact: true }).click();
    await expect(answerRegion(page)).toContainText('One answer from mid_archive and document');
    // The cross clears the question: back to the start view, with the question in Recent.
    await clearQuestion(page).click();
    await expect(questionField(page)).toHaveValue('');
    await expect(questionField(page)).toBeFocused();
    await expect(answerRegion(page)).toHaveCount(0);
    await expect(recent(page)).toHaveText([GENERIC[0]]);
    await questionField(page).fill('What is still open?');
    await page.keyboard.press('Enter');
    await expect(answerRegion(page)).toBeVisible();
    // Editing the question leaves its answer: the start view comes back, Recent filtered while typing.
    await questionField(page).fill('what');
    await expect(answerRegion(page)).toHaveCount(0);
    await expect(recent(page)).toHaveText(['What is still open?', GENERIC[0]]);
    await questionField(page).fill('OPEN');
    await expect(recent(page)).toHaveText(['What is still open?']);
    await questionField(page).fill('nothing like it');
    await expect(dialog.getByText('Recent', { exact: true })).toHaveCount(0);
    await expect(suggested(page)).toHaveCount(5);
    await clearQuestion(page).click();
    // Asking again from Recent moves the question to the top, without a duplicate.
    await recent(page).last().click();
    await expect(answerRegion(page)).toBeVisible();
    await clearQuestion(page).click();
    await expect(recent(page)).toHaveText([GENERIC[0], 'What is still open?']);
    // D4: each Recent row is a DS ghost Button with the clock icon, as wide as the list, its content at the start.
    await settled(page);
    expect(await recent(page).evaluateAll(rows => rows.map(row => {
        const box = row.getBoundingClientRect(), list = row.closest('ul').getBoundingClientRect(), icon = row.querySelector('svg');
        return { slot: row.dataset.slot, variant: row.dataset.variant, icon: !!icon, full: Math.abs(box.width - list.width) < 1,
            start: !!icon && icon.getBoundingClientRect().left - box.left <= parseFloat(getComputedStyle(row).paddingLeft) + 1 };
    }))).toEqual(Array(2).fill({ slot: 'button', variant: 'ghost', icon: true, full: true, start: true }));
    expect(await paletteTargets(page)).toEqual([]);
    expect(await storedHistory(page)).toEqual({ owner: OWNER, list: [GENERIC[0], 'What is still open?'] });
    // The header field never shows the last question.
    await page.keyboard.press('Escape');
    await expect(field).toHaveValue('');
    // Every tab asks the whole space and receives its answer there, through the shortcut; Recent lasts for the
    // browser tab (round 1 finding 1).
    const TABS = ['Overview', 'Short', 'Mid', 'Documents', 'Activity', 'Access', 'Settings'];
    for (const [index, tab] of TABS.entries()) {
        const strip = page.getByRole('tab', { name: tab, exact: true });
        await strip.click();
        await expect(strip).toHaveAttribute('aria-selected', 'true');
        await page.keyboard.press('ControlOrMeta+K');
        await expect(questionField(page)).toBeFocused();
        // The palette keeps the last question and its answer; an empty field shows every earlier question.
        if (index) await expect(questionField(page)).toHaveValue(`Asked from ${TABS[index - 1]}`);
        await questionField(page).fill('');
        await expect(recent(page)).toHaveCount(2 + index);
        await questionField(page).fill(`Asked from ${tab}`);
        await page.keyboard.press('Enter');
        await expect(answerRegion(page)).toContainText('One answer from mid_archive and document');
        await expect(sourcesRegion(page).getByRole('listitem')).toHaveText([/Memory/, /Documents/]);
        expect(queries(s)).toHaveLength(4 + index);
        expect(queries(s).at(-1).arguments).toEqual(expect.objectContaining({ space_id: 'billing-api',
            query: `Asked from ${tab}`, answer_scopes: ['mid_archive', 'document'] }));
        await page.keyboard.press('Escape');
        await expect(palette(page)).toHaveCount(0);
        // The answer came on this tab: the modal palette left the route alone.
        await expect(strip).toHaveAttribute('aria-selected', 'true');
    }
    const asked = [...TABS].reverse().map(tab => `Asked from ${tab}`).concat([GENERIC[0], 'What is still open?']);
    expect(await storedHistory(page)).toEqual({ owner: OWNER, list: asked });
    await page.reload();
    await expect(page.locator('[data-space-base="billing-api"]')).toBeVisible();
    await openPalette(page);
    await expect(recent(page)).toHaveText(asked);
    // Another owner's list is never shown, and the shell removes every list but its owner's as it boots (finding 2).
    await page.keyboard.press('Escape');
    await page.evaluate(() => {
        const other = JSON.stringify(['user', 't-1', 'u-other']);
        sessionStorage.setItem('hm-space-ask-history:billing-api', JSON.stringify({ owner: other, list: ['Another user asked this'] }));
        sessionStorage.setItem('hm-space-ask-history:ops', JSON.stringify({ owner: other, list: ['Asked elsewhere'] }));
    });
    await page.reload();
    await expect(page.locator('[data-space-base="billing-api"]')).toBeVisible();
    await openPalette(page);
    await expect(palette(page).getByText('Recent', { exact: true })).toHaveCount(0);
    await expect(palette(page)).not.toContainText('Another user asked this');
    expect(await historyKeys(page)).toEqual([]);
    // Signing out removes the tab's lists.
    await questionField(page).fill('Asked before signing out');
    await page.keyboard.press('Enter');
    await expect(answerRegion(page)).toBeVisible();
    expect(await storedHistory(page)).toEqual({ owner: OWNER, list: ['Asked before signing out'] });
    await page.keyboard.press('Escape');
    await expect(palette(page)).toHaveCount(0);
    await page.getByRole('button', { name: 'Sign out', exact: true }).click();
    await expect.poll(() => historyKeys(page)).toEqual([]);
    expect(s.errors).toEqual([]); expect(s.unexpected).toEqual([]);
});

test('a replaced question ignores its late answer, failures stay honest, and losing access resets the palette', async ({ page }) => {
    // 8 s locally, up to 21 s on the nightly runners: the larger of 3x local and 1.5x the longest nightly (#2852).
    test.setTimeout(45_000);
    let outcome;
    const s = await openSpaceSwitch(page, '/memory/long', { expandDetails: false,
        handlers: { graph_status: args => args.archive ? VAULT : bound(12),
            long_query: args => outcome === 'empty' || outcome === 'partial' ? { status: 'ok', space_id: args.space_id, sources: [],
                corpora: args.answer_scopes.map(scope => ({ scope, status: 'empty', partial: outcome === 'partial' })),
                answer: { status: 'insufficient' } } : questionAnswer(args, outcome === 'refused') } });
    await openPalette(page);
    await questionField(page).fill('What changed?');
    let release = s.hold('long_query');
    await page.keyboard.press('Enter');
    await expect.poll(() => queries(s).length).toBe(1);
    expect(queries(s)[0].arguments.answer_scopes).toEqual(['mid_archive', 'document']);
    // The question is replaced while its answer is pending: the late answer is not shown for the new text.
    await questionField(page).fill('Different draft');
    release();
    await expect(palette(page).getByRole('status')).toHaveCount(0);
    await expect(answerRegion(page)).toHaveCount(0);
    await expect(suggested(page)).toHaveCount(5);
    await expect(questionField(page)).toHaveValue('Different draft');
    // One corpus refused: the other one's answer and provenance stay.
    await questionField(page).fill('What changed?');
    outcome = 'refused';
    await page.keyboard.press('Enter');
    await expect(answerRegion(page).getByText('Memory unavailable.', { exact: true })).toBeVisible();
    await expect(answerRegion(page)).toContainText('One answer from document');
    await expect(sourcesRegion(page).getByRole('listitem')).toHaveText([/Documents/]);
    await expect(answerRegion(page).getByText('No relevant context returned')).toHaveCount(0);
    outcome = 'partial';
    await page.keyboard.press('Enter');
    await expect(answerRegion(page)).toContainText('Some matching context could not be retrieved.');
    await expect(answerRegion(page)).not.toContainText('No matching passages');
    await expect(answerRegion(page).getByText('No relevant context returned')).toHaveCount(0);
    // The palette keeps its question across tabs; from Documents, an empty answer offers the Vault's relations.
    await page.keyboard.press('Escape');
    await page.getByRole('tab', { name: 'Documents', exact: true }).click();
    await expect(page).toHaveURL(/\/documents$/);
    await page.keyboard.press('ControlOrMeta+K');
    await expect(questionField(page)).toHaveValue('What changed?');
    outcome = 'empty';
    await page.keyboard.press('Enter');
    await expect(answerRegion(page).getByRole('heading', { name: 'No relevant context returned' })).toBeVisible();
    await expect(sourcesRegion(page)).toHaveCount(0);
    // "Explore relations" closes the palette on the Memory Vault's relations: the Long tab, its graph in front.
    await answerRegion(page).getByRole('button', { name: 'Explore relations' }).click();
    await expect(palette(page)).toHaveCount(0);
    await expect(page).toHaveURL(/\/memory\/long$/);
    await expect(page.locator('[data-graph-depth="front"]')).toHaveAttribute('data-graph-memory', 'vault');
    // #2772: that close returns focus to the trigger too.
    await expect(askField(page)).toBeFocused();
    // Losing access closes the palette and drops the answer, including one still pending.
    outcome = undefined;
    await page.keyboard.press('ControlOrMeta+K');
    await expect(questionField(page)).toBeFocused();
    await page.keyboard.press('Enter');
    await expect(answerRegion(page)).toContainText('One answer from mid_archive and document');
    release = s.hold('long_query');
    await questionField(page).fill('Asked before the refusal');
    await page.keyboard.press('Enter');
    await expect.poll(() => queries(s).length).toBe(6);
    expect((await storedHistory(page)).list).toEqual(['Asked before the refusal', 'What changed?']);
    let exited = await watchExit(page);
    s.responses.space_info = { status: 'access_denied' };
    // The shell's background refresh while the modal owns pointer focus.
    await page.locator('#portalRefresh').evaluate(button => button.click());
    await expect(page.locator('[data-space-base]')).toHaveAttribute('data-read-status', 'unauthorized');
    await expect(palette(page)).toHaveCount(0);
    // D2: it left with its exit motion, and focus is on the Space title, never the page.
    expect(await exited()).toBe(true);
    await expect(spaceTitle(page)).toBeFocused();
    // Recent goes too, from the tab's storage (round 1 finding 2).
    expect(await historyKeys(page)).toEqual([]);
    release();
    delete s.responses.space_info;
    await page.locator('#portalRefresh').click();
    await expect(page.locator('[data-space-base]')).toHaveAttribute('data-read-status', 'ready');
    await openPalette(page);
    await expect(answerRegion(page)).toHaveCount(0);
    await expect(palette(page).getByRole('status')).toHaveCount(0);
    // D5: everything resets, the question text and Recent included.
    await expect(questionField(page)).toHaveValue('');
    await expect(palette(page).getByText('Recent', { exact: true })).toHaveCount(0);
    // A refused graph read alone keeps the same Space mounted: the palette still closes and forgets its answer.
    await questionField(page).fill('What changed?');
    await page.keyboard.press('Enter');
    await expect(answerRegion(page)).toContainText('One answer from mid_archive and document');
    exited = await watchExit(page);
    s.responses.graph_status = { status: 'access_denied' };
    await page.locator('#portalRefresh').evaluate(button => button.click());
    await expect(palette(page)).toHaveCount(0);
    expect(await exited()).toBe(true);
    await expect(spaceTitle(page)).toBeFocused();
    await expect(askField(page)).toBeDisabled();
    await expect(page.locator('[data-space-base]')).toHaveAttribute('data-read-status', 'ready');
    expect(await historyKeys(page)).toEqual([]);
    delete s.responses.graph_status;
    await page.locator('#portalRefresh').click();
    await expect(askField(page)).toBeEnabled();
    await openPalette(page);
    await expect(answerRegion(page)).toHaveCount(0);
    await expect(questionField(page)).toHaveValue('');
    // The same Space stays mounted: Recent is gone from memory too.
    await expect(palette(page).getByText('Recent', { exact: true })).toHaveCount(0);
    expect(s.errors).toEqual([]); expect(s.unexpected).toEqual([]);
});

// #2772 (delegated decisions, issue comment 6993640059). The palette's trigger is the header field above 600px and the
// Back row's icon button at 600px or less (D1), so the one that opened it can be replaced while it is open. Once the
// palette has left, focus goes to the trigger present then, by Escape or by the backdrop, never to the page (A1).
const askAnything = page => openSpaceSwitch(page, '/memory/long', { expandDetails: false,
    handlers: { graph_status: args => args.archive ? VAULT : bound(12), long_query: args => questionAnswer(args) } });
const trigger = page => phone(page) ? askTrigger(page) : askField(page);
for (const [widths, close] of [[[1440, 390], 'Escape'], [[390, 1440], 'Escape'], [[1440, 390, 1440], 'backdrop'], [[390, 1440, 390], 'backdrop']]) {
    test(`focus returns to the trigger present once the palette has left, ${widths.join(' to ')}px, ${close} (#2772)`, async ({ page }) => {
        await page.setViewportSize({ width: widths[0], height: 900 });
        const s = await askAnything(page);
        await openPalette(page);
        for (const width of widths.slice(1)) {
            await page.setViewportSize({ width, height: 900 });
            // The modal palette hides the page from the accessibility tree, so the swap is checked in the DOM.
            await expect(page.locator('[data-space-base] [aria-label="Ask this space"]')).toHaveCount(1);
            await expect(page.locator(phone(page) ? '[data-space-base] .hm-space-base-backrow button[aria-label="Ask this space"]'
                : '[data-space-base] .hm-space-ask input[aria-label="Ask this space"]')).toHaveCount(1);
            await expect(palette(page)).toBeVisible();
        }
        // Focus moves once the palette has left, as a modal's focus return does: never to the page behind it while it fades.
        await page.evaluate(() => {
            const order = window.__askReturn = [], popup = document.querySelector('[data-slot="dialog-popup"]');
            document.addEventListener('focusin', event => {
                if (event.target.matches('[aria-haspopup="dialog"][aria-label="Ask this space"]')) order.push(popup.isConnected ? 'while open' : 'after leaving');
            });
        });
        if (close === 'Escape') await page.keyboard.press('Escape');
        else await page.mouse.click(8, 892);
        await expect(palette(page)).toHaveCount(0);
        await expect(trigger(page)).toBeFocused();
        expect(await page.evaluate(() => window.__askReturn)).toEqual(['after leaving']);
        expect(s.errors).toEqual([]); expect(s.unexpected).toEqual([]);
    });
}

// #2772 A2: the trigger stays enabled while the palette's own question is pending. Escape during the search returns
// focus to it; reopening, by the trigger or the shortcut, shows the same search, then its answer. One question at a time.
for (const width of [1440, 390]) test(`Escape during the search returns focus to the trigger; reopening shows the loader, then the answer, ${width}px (#2772)`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    const s = await askAnything(page);
    await openPalette(page);
    await questionField(page).fill('What changed?');
    const release = s.hold('long_query');
    await page.keyboard.press('Enter');
    const loader = palette(page).getByRole('status');
    await expect(loader).toHaveText('Searching the Memory Vault and Documents…');
    await page.keyboard.press('Escape');
    await expect(palette(page)).toHaveCount(0);
    await expect(trigger(page)).toBeEnabled();
    await expect(trigger(page)).toBeFocused();
    for (const reopen of [() => trigger(page).press('Enter'), () => page.keyboard.press('ControlOrMeta+K')]) {
        await reopen();
        await expect(loader).toHaveText('Searching the Memory Vault and Documents…');
        await expect(questionField(page)).toHaveValue('What changed?');
        await expect(questionField(page)).toBeFocused();
        // Asking again while the question is pending starts nothing.
        await page.keyboard.press('Enter');
        await page.keyboard.press('Escape');
        await expect(palette(page)).toHaveCount(0);
        await expect(trigger(page)).toBeFocused();
    }
    await trigger(page).click();
    await expect(loader).toHaveText('Searching the Memory Vault and Documents…');
    release();
    await expect(answerRegion(page)).toContainText('One answer from mid_archive and document');
    await expect(loader).toHaveCount(0);
    expect(queries(s)).toHaveLength(1);
    await page.keyboard.press('Escape');
    await expect(trigger(page)).toBeFocused();
    expect(s.errors).toEqual([]); expect(s.unexpected).toEqual([]);
});

// #2772 B: when the answer lands the loader folds up where it is, then the answer unfolds, mounted once (Product
// Designer, 2026-11-17). Under reduced motion the answer replaces the loader at once.
for (const motion of ['full', 'reduced']) test(`the loader folds up, then the answer unfolds once, ${motion} motion (#2772)`, async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    if (motion === 'reduced') await page.emulateMedia({ reducedMotion: 'reduce' });
    const s = await askAnything(page);
    await openPalette(page);
    await page.evaluate(() => {
        const log = window.__askViews = [];
        new MutationObserver(records => { for (const record of records) {
            for (const node of record.addedNodes) if (node.nodeType === 1 && node.matches('.hm-ask-view')) log.push({ at: performance.now(),
                view: node.querySelector('[role="status"]') ? 'loader' : node.querySelector('[aria-label="Question and answer"]') ? 'answer' : 'other' });
            if (record.type === 'attributes' && record.target.matches('.hm-ask-searching.is-leaving')) log.push({ at: performance.now(), view: 'fold',
                connected: record.target.isConnected, transitions: record.target.getAnimations().map(animation => animation.transitionProperty).sort() });
        } }).observe(document.body, { subtree: true, childList: true, attributes: true, attributeFilter: ['class'] });
    });
    await questionField(page).fill('What changed?');
    const release = s.hold('long_query');
    await page.keyboard.press('Enter');
    await expect(palette(page).getByRole('status')).toBeVisible();
    release();
    await expect(answerRegion(page)).toContainText('One answer from mid_archive and document');
    await settled(page);
    const log = await page.evaluate(() => window.__askViews);
    if (motion === 'reduced') expect(log.map(entry => entry.view)).toEqual(['loader', 'answer']);
    else {
        expect(log.map(entry => entry.view)).toEqual(['loader', 'fold', 'answer']);
        expect(log[1]).toMatchObject({ connected: true, transitions: ['opacity', 'transform'] });
        expect(log[2].at - log[1].at).toBeGreaterThanOrEqual(170);
    }
    expect(s.errors).toEqual([]); expect(s.unexpected).toEqual([]);
});

// Round 1 finding 2: in a browser session Recent belongs to the signed-in user within their tenant. The shell's
// browser boot removes every other owner's list, and no other user or tenant reads one.
test('a signed-in user reads only their own recent questions, in their own tenant', async ({ page }) => {
    const s = await openSpaceSwitch(page, '/memory/long', { expandDetails: false,
        handlers: { graph_status: args => args.archive ? VAULT : bound(12), long_query: args => questionAnswer(args) } });
    let user = { user_id: 'u-ada', email: 'ada@example.org', tenant_id: 't-1' };
    await page.route('**/api/auth17/browser/session', route => route.request().method() === 'GET'
        ? route.fulfill({ json: { ...user, email_authority: 'profile', session_id: `session-${user.user_id}-${user.tenant_id}`,
            permissions: ['read', 'write', 'manage'], expires_at_utc: new Date(Date.now() + 3600e3).toISOString(),
            activity_interval_seconds: 3600 } })
        : route.fallback());
    // The signed-in shell's own reads: the tenant menu and the session's activity renewal.
    await page.route('**/api/auth17/browser/tenant', route => route.request().method() === 'GET'
        ? route.fulfill({ json: { tenants: [{ tenant_id: user.tenant_id, name: `Tenant ${user.tenant_id}` }] } }) : route.fallback());
    await page.route('**/api/auth17/browser/activity', route => route.request().method() === 'POST'
        ? route.fulfill({ json: { expires_at_utc: new Date(Date.now() + 3600e3).toISOString() } }) : route.fallback());
    const signIn = async next => {
        user = next;
        await page.reload();
        await expect(page.locator('[data-space-base="billing-api"]')).toBeVisible();
    };
    const owner = next => JSON.stringify(['user', next.tenant_id, next.user_id]);
    const ask = async text => {
        await openPalette(page);
        await questionField(page).fill(text);
        await page.keyboard.press('Enter');
        await expect(answerRegion(page)).toContainText('One answer from mid_archive and document');
        await page.keyboard.press('Escape');
        await expect(palette(page)).toHaveCount(0);
    };
    await signIn(user);
    await ask('Asked by Ada');
    expect(await storedHistory(page)).toEqual({ owner: owner(user), list: ['Asked by Ada'] });
    // The same user's next boot keeps the list.
    await signIn(user);
    await openPalette(page);
    await expect(recent(page)).toHaveText(['Asked by Ada']);
    await page.keyboard.press('Escape');
    // Another user, then the same user in another tenant: nothing shown, the previous owner's list removed.
    for (const next of [{ user_id: 'u-bob', email: 'bob@example.org', tenant_id: 't-1' },
        { user_id: 'u-bob', email: 'bob@example.org', tenant_id: 't-2' }]) {
        const before = await storedHistory(page);
        expect(before.owner).not.toBe(owner(next));
        await signIn(next);
        expect(await historyKeys(page)).toEqual([]);
        await openPalette(page);
        await expect(palette(page).getByText('Recent', { exact: true })).toHaveCount(0);
        await expect(palette(page)).not.toContainText(before.list[0]);
        await page.keyboard.press('Escape');
        await ask(`Asked by ${next.user_id} in ${next.tenant_id}`);
        expect(await storedHistory(page)).toEqual({ owner: owner(next), list: [`Asked by ${next.user_id} in ${next.tenant_id}`] });
    }
    expect(s.errors).toEqual([]); expect(s.unexpected).toEqual([]);
});

for (const theme of ['light', 'dark']) test(`a phone asks from one icon button in the Back row (#2701 D1) ${theme}`, async ({ page }, info) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await page.addInitScript(theme => localStorage.setItem('hivemind.portal.theme', theme), theme);
    const s = await openSpaceSwitch(page, '/memory/long', { expandDetails: false,
        handlers: { graph_status: args => args.archive ? VAULT : bound(12), long_query: args => questionAnswer(args) } });
    const trigger = askTrigger(page);
    // One trigger only: no field row, no hidden duplicate for assistive technology or the keyboard.
    await expect(page.locator('[data-space-base] .hm-space-ask')).toHaveCount(0);
    await expect(page.locator('[data-space-base] [aria-label="Ask this space"]')).toHaveCount(1);
    await expect(trigger).toHaveAttribute('data-variant', 'ghost');
    await expect(trigger).toHaveAttribute('data-size', 'icon-sm');
    await expect(trigger).toHaveAttribute('aria-haspopup', 'dialog');
    await expect(trigger.locator('svg')).toHaveCount(1);
    // At the end of the Back row, right-aligned, with Back's 44px region; the title row is unchanged.
    expect(await page.locator('.hm-space-base-title').evaluate(row => [...row.querySelectorAll('button')].map(button => button.getAttribute('aria-label'))))
        .toEqual(['Copy billing-api', 'Open TV mode']);
    expect(await page.locator('.hm-space-base-backrow').evaluate(row => {
        const [back, ask] = row.querySelectorAll('button'), r = row.getBoundingClientRect(), a = ask.getBoundingClientRect(), b = back.getBoundingClientRect();
        return { order: [back.textContent, ask.getAttribute('aria-label')], end: Math.abs(a.right - r.right) <= 1,
            sameRow: Math.abs((a.top + a.bottom) / 2 - (b.top + b.bottom) / 2) <= 1 };
    })).toEqual({ order: ['Back', 'Ask this space'], end: true, sameRow: true });
    expect(await smallTouchTargets(page, '.hm-space-base-backrow button[data-slot="button"]')).toEqual([]);
    // Focus order: Back, Ask, then the title's actions.
    await page.locator('.hm-space-base-backrow').getByRole('button', { name: 'Back', exact: true }).focus();
    await page.keyboard.press('Tab');
    await expect(trigger).toBeFocused();
    await page.keyboard.press('Tab');
    await expect(page.locator('.hm-space-base-title').getByRole('button', { name: 'Copy billing-api', exact: true })).toBeFocused();
    // Tab passed over the button, so the tooltip its focus opened is still leaving: hover once it has gone, or the single
    // synthetic pointer entry can land in its exit and be dropped (#2772 stress, 3 of 60 on main).
    await expect(page.getByRole('tooltip')).toHaveCount(0);
    await trigger.hover();
    await expect(page.getByRole('tooltip')).toHaveText('Ask this space');
    await capture(page, info, `2701-phone-header-${theme}`);
    // The same palette opens from a click, Enter or the shortcut; closing it gives focus back to the button.
    await trigger.click();
    await expect(palette(page)).toHaveAttribute('data-presentation', 'palette');
    await expect(questionField(page)).toBeFocused();
    await settled(page);
    await capture(page, info, `2701-phone-palette-${theme}`);
    for (const open of [() => trigger.press('Enter'), () => page.keyboard.press('ControlOrMeta+K')]) {
        await page.keyboard.press('Escape');
        await expect(palette(page)).toHaveCount(0);
        await expect(trigger).toBeFocused();
        await open();
        await expect(questionField(page)).toBeFocused();
    }
    await questionField(page).fill('What changed?');
    await page.keyboard.press('Enter');
    await expect(answerRegion(page)).toContainText('One answer from mid_archive and document');
    // Losing access closes it with its exit motion, puts focus on the Space title and resets everything (D2, D5).
    const exited = await watchExit(page);
    s.responses.graph_status = { status: 'access_denied' };
    await page.locator('#portalRefresh').evaluate(button => button.click());
    await expect(palette(page)).toHaveCount(0);
    expect(await exited()).toBe(true);
    await expect(spaceTitle(page)).toBeFocused();
    await expect(trigger).toBeDisabled();
    await capture(page, info, `2701-phone-access-lost-${theme}`);
    delete s.responses.graph_status;
    await page.locator('#portalRefresh').click();
    await expect(trigger).toBeEnabled();
    await trigger.click();
    await expect(questionField(page)).toHaveValue('');
    await expect(answerRegion(page)).toHaveCount(0);
    // Wider than a phone, the field row comes back and the button goes.
    await page.keyboard.press('Escape');
    await page.setViewportSize({ width: 768, height: 1024 });
    await expect(askField(page)).toBeVisible();
    await expect(trigger).toHaveCount(0);
    await expect(page.locator('[data-space-base] [aria-label="Ask this space"]')).toHaveCount(1);
    expect(s.errors).toEqual([]); expect(s.unexpected).toEqual([]);
});
