import { test, expect } from '@playwright/test';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { PORTAL_ENTRY, REACT_ENTRY, cardLayoutDefects, smallTouchTargets } from './fixtures/portal-entry.mjs';
import { compareDashboardDesignSystem } from './fixtures/dashboard-design-system.mjs';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../..');
const STATIC = path.join(ROOT, 'src/live_mem/static');
const PROOF = path.join(ROOT, 'proof-artifacts/portal-qa-782');
// Portable controlled definitions: CI serves only the static and E2E trees.
// The parser's separate node harness checks every complete shipped ontology.
const definitions = {
    general: `name: general
version: "1.1"
description: General document extraction
entity_types:
  - name: Question
    priority: high
    description: A stated question
    examples: ["How do backups work?", "Which service owns this?"]
  - name: Answer
    description: The sourced answer
    examples: ["Daily backups"]
relation_types:
  - name: ANSWERS
    description: An answer addresses a question
extraction_rules:
  max_entities: 100
  priority_entities: [Question, Answer]
  special_instructions: |
    Preserve precise quantities.
    Keep source evidence.
context: Extract sourced facts without inventing schema.
`,
    'software-development': `name: software-development
version: "1.0"
description: Software catalogue
entity_types:
  - name: Package
    priority: high
    description: A software package
    examples: ["hivemind"]
  - name: Module
    description: A module within a package
relation_types:
  - name: IMPORTS
    description: A module imports another module
extraction_rules:
  max_relations: 200
  special_instructions: Preserve names exactly.
`,
};
const YAML = name => definitions[name];
const definition = name => ({ status: 'ok', name, version: '1.1', description: `Returned ${name} definition`, content: YAML(name) });
const automatic = scope => ({ ...definition('general'), name: 'auto_0123456789abcdef', kind: 'automatic', frozen: true, scope });

async function setup(page, options = {}) {
    const state = { calls: [], catalog: { status: 'ok', ontologies: [definition('general'), definition('software-development')] },
        get: args => args.scope ? automatic(args.scope) : definition(args.name), ...options };
    await page.addInitScript(() => {
        window.__xss = 0; window.__copied = null;
        Object.defineProperty(navigator, 'clipboard', { value: { writeText: async text => { window.__copied = text; } }, configurable: true });
    });
    await page.route('**/*', async route => {
        const url = new URL(route.request().url()), p = url.pathname;
        const json = data => route.fulfill({ contentType: 'application/json', body: JSON.stringify(data) });
        if (p === '/api/spaces') return json({ status: 'ok', spaces: [{ space_id: 'demo' }, { space_id: 'other' }] });
        if (p === '/api/tool') {
            const call = route.request().postDataJSON(); state.calls.push(call); const args = call.arguments;
            if (call.tool === 'system_whoami') return json({ status: 'ok', client_name: 'qa-782', permissions: state.readOnly ? ['read'] : ['admin'] });
            if (call.tool === 'space_list') return json({ status: 'ok', spaces: [{ space_id: 'demo', description: 'Ontology proof' }] });
            if (call.tool === 'bank_consolidation_queues') return json({ status: 'ok', lanes: [] });
            if (call.tool === 'admin_list_tokens') return json({ status: 'ok', tokens: [] });
            if (call.tool === 'space_create') return json({ status: 'error', message: 'Controlled proof: creation captured without writing.' });
            if (call.tool === 'space_info') return json({ status: 'ok', space_id: args.space_id, description: 'Ontology fixtures', hive_status_label: 'local_only', live: {}, bank: {}, consolidation_queue: { lane_state: 'idle' } });
            if (call.tool === 'graph_status') return json({ status: 'ok', connected: true, reachable: true, config: { ontology: 'configured-only', memory_id: 'DO-NOT-EXPOSE' } });
            if (call.tool === 'ontology_list') return json(state.catalog);
            if (call.tool === 'ontology_get') return json(await state.get(args));
            if (call.tool === 'long_ontology_set' && state.choose) return json(await state.choose(args));
            if (call.tool === 'ontology_validate') return json(state.validate ? await state.validate(args) : { status: 'ok', valid: true });
            return json({ status: 'error', message: `Unexpected tool: ${call.tool}` });
        }
        if (p === '/health') return json({ version: 'qa-782' });
        const relative = p === '/' ? PORTAL_ENTRY : p.startsWith('/static/') ? p.slice(8) : '';
        const file = path.join(STATIC, relative);
        if (relative && file.startsWith(STATIC) && fs.existsSync(file) && fs.statSync(file).isFile()) {
            const types = { '.js': 'text/javascript', '.css': 'text/css', '.html': 'text/html', '.svg': 'image/svg+xml', '.woff2': 'font/woff2' };
            return route.fulfill({ contentType: types[path.extname(file)] || 'text/plain', body: fs.readFileSync(relative === 'js/admin/views-space-detail.js' && process.env.PORTAL_782_VIEW_SOURCE ? process.env.PORTAL_782_VIEW_SOURCE : file) });
        }
        return route.fulfill({ status: 404, body: '' });
    });
    // #2121: each historical ontology entry opens the content that shows that ontology (Memory → Long
    // for the Memory Vault, Documents otherwise); Settings no longer shows either. Default: documentary.
    await page.goto(`http://127.0.0.1:18782/#/spaces/demo/${options.scope === 'mid_archive' ? 'long' : 'documents'}/ontology`);
    await expect(CARD(page)).toBeVisible();
    await expect(page.locator('[data-space-settings]')).toHaveCount(0);
    return state;
}
// One tab shows one corpus, so one ontology context is mounted at a time.
const CONTEXT = scope => `[data-ontology-context="${scope}"]`;
const CARD = page => page.locator('[data-ontology-context]');
const SECTION = page => page.getByRole('dialog', { name: /^(Memory Vault ontology|Document ontology)$/ });
const reads = state => state.calls.filter(c => c.tool === 'ontology_get');
const openTypes = async page => {
  // Both lines are compact (#1946 Documents, #2699 Long): "View definition".
  await CARD(page).getByRole('button', { name: 'View definition', exact: true }).click();
  await SECTION(page).getByRole('button', { name: 'Extraction rules', exact: true }).click();
};
// SU-ONTOLOGY (#2698): the raw YAML is no longer shown in the reader; "Copy YAML" gives it exactly.
const copiedYaml = async page => {
  await SECTION(page).getByRole('button', { name: 'Copy YAML', exact: true }).click();
  await expect(SECTION(page).getByRole('status')).toHaveText('Definition copied.');
  return page.evaluate(() => window.__copied);
};
// Both tabs show the compact line (#1946 Documents, #2699 Long).
const LINE_OR_CARD = (page, scope) => page.locator(`${CONTEXT(scope)} .hm-ontology-line`);

for (const scope of ['document', 'mid_archive']) for (const theme of ['light', 'dark'])
for (const viewport of [{ width: 1440, height: 900 }, { width: 768, height: 1024 }, { width: 390, height: 844 }])
test(`empty ${scope} offers a scoped ontology choice and keeps the populated sibling read-only ${theme} ${viewport.width}`, async ({ page }) => {
    await page.setViewportSize(viewport);
    await page.addInitScript(theme => localStorage.setItem('hivemind.portal.theme', theme), theme);
    const errors = []; page.on('pageerror', error => errors.push(error.message));
    let selected = 'general';
    const etag = 'a'.repeat(64);
    const state = await setup(page, { scope,
        get: args => !args.scope ? definition(args.name) : args.scope === scope
            ? { ...definition('general'), scope, kind: selected === 'auto' ? 'automatic' : 'named',
                state: selected === 'auto' ? 'pending' : 'ready', name: selected === 'auto' ? '' : selected,
                content: selected === 'auto' ? '' : YAML(selected), frozen: true,
                usage: 'empty', can_change: true, selection_etag: etag, selection_origin: selected === 'general' ? 'restored' : 'saved' }
            : { ...automatic(args.scope), usage: 'used', can_change: false, selection_etag: 'b'.repeat(64) },
        choose: args => { selected = args.ontology; return { status: 'ok', scope: args.scope, space_id: 'demo' }; },
    });
    // #2699: the Long tab shows the Vault's ontology as the same compact line as the Documents tab.
    const line = LINE_OR_CARD(page, scope);
    await expect(line).toContainText('Restored model');
    await expect(line).toContainText('general');
    await expect(line).toContainText('Not applied · corpus empty');
    await expect(line).not.toContainText('No ontology applied');
    const label = `2071-${scope}-${theme}-${viewport.width}`;
    fs.mkdirSync(PROOF, { recursive: true });
    await compareDashboardDesignSystem(page, `${label}-empty`, null, {
        selector: `${CONTEXT(scope)} .hm-coss`,
        screen: 'space', minimumNodes: 1, outputDir: path.join(PROOF, 'catalogue') });
    await page.screenshot({ path: path.join(PROOF, `${label}-empty.png`), fullPage: false });
    if (viewport.width === 1440) {
        // #1946 Documents, #2699 Long: the one-line summary; its actions are the line's last group.
        const target = `${CONTEXT(scope)} .hm-ontology-line-actions > button:last-child`;
        for (const kind of ['hover', 'focus']) await compareDashboardDesignSystem(page, `${label}-${kind}`, { kind, target },
            { selector: `${CONTEXT(scope)} .hm-coss`, screen: 'space', minimumNodes: 1, outputDir: path.join(PROOF, 'catalogue') });
    }
    await CARD(page).getByRole('button', { name: 'Change ontology', exact: true }).click();
    const choice = page.getByRole('dialog', { name: `Choose ${scope === 'document' ? 'document' : 'Memory Vault'} ontology` });
    await choice.getByRole('button', { name: 'Cancel', exact: true }).focus();
    await page.keyboard.press('Escape');
    await expect(choice).toHaveCount(0);
    await expect(CARD(page).getByRole('button', { name: 'Change ontology', exact: true })).toBeFocused();
    await page.keyboard.press('Enter');
    await expect(choice).toBeVisible();
    await compareDashboardDesignSystem(page, `${label}-choice`, null, {
        selector: '[role="dialog"] .hm-coss', screen: 'space', minimumNodes: 3, outputDir: path.join(PROOF, 'catalogue') });
    await page.screenshot({ path: path.join(PROOF, `${label}-choice.png`), fullPage: false });
    expect(await smallTouchTargets(page, '[role="dialog"] button', { horizontal: true })).toEqual([]);
    // #2134: Automatic and Start from a model keep their footer dividers and actions level, side by side or stacked.
    expect(await cardLayoutDefects(page, '[role="dialog"]')).toEqual({ cards: 2, brokenWords: [], wrappedActions: [], misalignedRows: [] });
    await choice.getByRole('button', { name: 'Use automatic', exact: true }).click();
    await choice.getByRole('button', { name: 'Save ontology choice', exact: true }).click();
    await expect(choice).toHaveCount(0);
    const calls = state.calls.filter(call => call.tool === 'long_ontology_set');
    expect(calls).toHaveLength(1);
    expect(calls[0].arguments).toEqual({ space_id: 'demo', scope, ontology: 'auto', expected_selection: etag });
    await expect(CARD(page)).toContainText('Automatic');
    await expect(CARD(page)).toContainText('Not applied · corpus empty');
    await CARD(page).getByRole('button', { name: 'Change ontology', exact: true }).click();
    await choice.getByRole('button', { name: 'Browse models', exact: true }).click();
    await choice.getByRole('button', { name: 'View details for software-development', exact: true }).click();
    await expect(choice.getByRole('table', { name: 'Model entity types', exact: true })).toContainText('Package');
    await choice.getByRole('button', { name: 'Use this model', exact: true }).click();
    await choice.getByRole('button', { name: 'Save ontology choice', exact: true }).click();
    await expect(choice).toHaveCount(0);
    expect(state.calls.filter(call => call.tool === 'long_ontology_set').at(-1).arguments).toEqual({
        space_id: 'demo', scope, ontology: 'software-development', expected_selection: etag });
    await expect(CARD(page)).toContainText('software-development');
    await expect(CARD(page).locator('.hm-ontology-line')).toContainText('Model');
    state.choose = () => ({ status: 'error', code: 'ontology_in_use' });
    await CARD(page).getByRole('button', { name: 'Change ontology', exact: true }).click();
    // The chosen model's longer title still leaves both footers level.
    await expect(choice.getByRole('heading', { name: 'Model — software-development', exact: true })).toBeVisible();
    expect(await cardLayoutDefects(page, '[role="dialog"]', { allowBroken: ['software-development'] }))
        .toEqual({ cards: 2, brokenWords: [], wrappedActions: [], misalignedRows: [] });
    await choice.getByRole('button', { name: 'Use automatic', exact: true }).click();
    await choice.getByRole('button', { name: 'Save ontology choice', exact: true }).click();
    await expect(choice).toContainText('This corpus now contains content. Its ontology is read-only.');
    await expect(choice.getByRole('button', { name: 'Save ontology choice', exact: true })).toBeDisabled();
    await choice.getByRole('button', { name: 'Cancel', exact: true }).click();
    // The populated sibling corpus is shown, read-only, in its own content.
    const siblingScope = scope === 'document' ? 'mid_archive' : 'document';
    await page.evaluate(hash => { location.hash = hash; }, `#/spaces/demo/${siblingScope === 'document' ? 'documents' : 'memory/long'}`);
    const sibling = page.locator(CONTEXT(siblingScope));
    await expect(sibling.getByRole('heading', { level: 2 }).first()).toBeVisible();
    await expect(sibling.getByRole('button', { name: 'Change ontology', exact: true })).toHaveCount(0);
    expect(errors).toEqual([]);
});

test('fresh unconfigured Documents invites an ontology choice without claiming a configuration', async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    await setup(page, { get: args => args.scope === 'document'
        ? { status: 'ok', scope: args.scope, kind: 'unconfigured', state: 'pending',
            name: '', content: '', usage: 'empty', can_change: true, selection_etag: 'a'.repeat(64) }
        : automatic(args.scope) });
    // #1946: Documents summarises the ontology on one line, with the same state and empty-corpus choice.
    await expect(CARD(page).locator('.hm-ontology-line')).toHaveCount(1);
    // SU-ONTOLOGY (#2698): one gray "Not chosen" badge, its advice on hover and focus (no inline note).
    await expect(CARD(page).locator('.hm-ontology-line')).toContainText('Not chosen');
    await expect(CARD(page)).not.toContainText('No ontology chosen yet');
    await CARD(page).getByText('Not chosen', { exact: true }).hover();
    await expect(page.getByRole('tooltip')).toHaveText('Choose Automatic or a model before the first ingestion');
    await expect(CARD(page)).not.toContainText('Configured for the first ingestion');
    await expect(CARD(page)).not.toContainText('Ontology mode not reported');
    await expect(CARD(page).getByRole('button', { name: 'Change ontology', exact: true })).toBeEnabled();
    await compareDashboardDesignSystem(page, '2071-fresh-unconfigured', null, {
        selector: `${CONTEXT('document')} .hm-coss`, screen: 'space',
        minimumNodes: 1, outputDir: path.join(PROOF, 'catalogue') });
    await page.screenshot({ path: path.join(PROOF, '2071-fresh-unconfigured.png'), fullPage: false });
    const line = page.locator('.hm-space-document-catalogue > [data-ontology-context="document"] .hm-ontology-line');
    await line.getByRole('button', { name: 'Change ontology', exact: true }).click();
    const choice = page.getByRole('dialog', { name: 'Choose document ontology' });
    await expect(choice).toBeVisible();
    await choice.getByRole('button', { name: 'Cancel', exact: true }).click();
    await expect(line.getByRole('button', { name: 'Change ontology', exact: true })).toBeFocused();
    expect(await smallTouchTargets(page, '.hm-ontology-line-actions button', { horizontal: true })).toEqual([]);
});

// SU-ONTOLOGY (#2698): the compact Documents line and its definition drawer, against the frozen reference
// (prototype 6f75daf10, captures 09-documents and 03-definition). No equivalent test existed for the badges,
// the tooltips or the property header: the searches of "hm-ontology", "tooltip" and "Composition" in tests/ found none.
const NOT_CHOSEN = { status: 'ok', scope: 'document', kind: 'unconfigured', state: 'pending', name: '', content: '',
    usage: 'empty', can_change: true, selection_etag: 'a'.repeat(64) };
const LINE_CASES = [
    ['Automatic', 'purple', 'Learned from documents, then fixed', { ...automatic('document'), state: 'ready', frozen: true }, null, null],
    ['Automatic', 'purple', 'Will be learned from the first documents, then fixed', { ...automatic('document'), state: 'pending', frozen: false, content: '' }, null, 'Awaiting first corpus'],
    ['Model', 'blue', 'A common or custom definition chosen for this space',
        { ...definition('software-development'), scope: 'document', kind: 'named', state: 'ready', frozen: false }, 'software-development', 'Ready · not fixed'],
    ['Model', 'blue', 'A common or custom definition chosen for this space',
        { ...definition('software-development'), scope: 'document', kind: 'named', state: 'ready', frozen: true }, 'software-development', null],
    ['Restored model', 'teal', 'Kept from the restored backup',
        { ...definition('general'), scope: 'document', kind: 'named', state: 'ready', frozen: true, usage: 'empty', can_change: false, selection_origin: 'restored' }, 'general', 'Not applied · corpus empty'],
    ['Not chosen', 'gray', 'Choose Automatic or a model before the first ingestion', NOT_CHOSEN, null, null],
];
for (const [label, color, hint, payload, name, stateLabel] of LINE_CASES) {
    test(`Documents ontology line: ${label} badge${name ? ' with its name' : ''}${stateLabel ? `, state "${stateLabel}"` : ', no state badge'}, tooltip on focus and hover`, async ({ page }) => {
        await page.setViewportSize({ width: 1440, height: 900 });
        await setup(page, { get: args => args.scope === 'document' ? payload : automatic(args.scope) });
        const line = page.locator('.hm-space-document-catalogue > [data-ontology-context="document"] .hm-ontology-line');
        await expect(line.getByRole('heading', { name: 'Ontology', exact: true })).toBeVisible();
        const badges = line.locator('[data-slot="badge"]');
        // The type is a category (Badge); the state is a status (Lozenge, neutral) shown only when it is not "Fixed"
        // (delegated decision on PR #2713: the pinned DS says a Badge never carries a status).
        await expect(badges).toHaveCount(1);
        await expect(line.locator('[data-slot="lozenge"]')).toHaveCount(stateLabel ? 1 : 0);
        await expect(badges.first()).toHaveText(label);
        await expect(badges.first()).toHaveAttribute('data-color', color);
        // The name belongs to models only; the generated auto_… identifier never reaches the line.
        await expect(line.locator('.hm-ontology-line-name')).toHaveCount(name ? 1 : 0);
        if (name) await expect(line.locator('.hm-ontology-line-name')).toHaveText(name);
        await expect(line).not.toContainText('auto_0123456789abcdef');
        if (stateLabel) { await expect(line.locator('[data-slot="lozenge"]')).toHaveText(stateLabel); await expect(line.locator('[data-slot="lozenge"]')).toHaveAttribute('data-status', 'neutral'); }
        else await expect(line.getByText('Fixed', { exact: true })).toHaveCount(0);
        // The badge is focusable and described, never a clickable control.
        await expect(badges.first()).toHaveAttribute('tabindex', '0');
        await expect(line.getByRole('button', { name: label, exact: true })).toHaveCount(0);
        await page.mouse.move(0, 0);
        await badges.first().focus();
        await expect(badges.first()).toBeFocused();
        await expect(page.getByRole('tooltip')).toHaveText(hint);
        await page.keyboard.press('Escape');
        await expect(page.getByRole('tooltip')).toHaveCount(0);
        await page.evaluate(() => document.activeElement?.blur());
        await badges.first().hover();
        await expect(page.getByRole('tooltip')).toHaveText(hint);
        // The quiet "View definition" button keeps the 44px pointer region of the line's actions.
        const view = line.getByRole('button', { name: 'View definition', exact: true });
        await expect(view).toHaveAttribute('data-variant', 'ghost');
        expect(await smallTouchTargets(page, '.hm-ontology-line-actions button', { horizontal: true })).toEqual([]);
    });
}

for (const [width, height] of [[1440, 900], [768, 1024], [601, 900]]) {
    test(`Documents ontology drawer: property header, titled tables and DS "lg" width at ${width}`, async ({ page }) => {
        await page.setViewportSize({ width, height });
        const errors = []; page.on('pageerror', error => errors.push(error.message));
        const noRules = YAML('general').split('extraction_rules:')[0];
        const automaticOne = { ...automatic('document'), state: 'ready', frozen: true, warnings: ['Definition warning: one legacy rule was ignored.'] };
        const state = await setup(page, { get: args => args.scope === 'document' ? automaticOne : automatic(args.scope) });
        const line = page.locator('.hm-space-document-catalogue > [data-ontology-context="document"] .hm-ontology-line');
        const view = line.getByRole('button', { name: 'View definition', exact: true });
        await view.click();
        const drawer = SECTION(page);
        await expect(drawer).toHaveAttribute('data-slot', 'drawer-popup');
        await expect(drawer.locator('dl.hm-ontology-properties')).toBeVisible();
        // The DS Drawer size "lg" is the width: 45rem, capped by the DS gutter at narrow viewports (no Portal override).
        const measured = await page.evaluate(() => {
            const probe = value => { const el = document.createElement('div'); el.style.cssText = `position:absolute;visibility:hidden;width:${value}`; document.body.append(el);
                const w = el.getBoundingClientRect().width; el.remove(); return w; };
            const panel = document.querySelector('[role="dialog"][data-slot="drawer-popup"]');
            return { width: panel.getBoundingClientRect().width, gutter: probe('var(--hm-space-600)'), maxPanel: probe('45rem') };
        });
        expect(Math.abs(measured.width - Math.min(measured.maxPanel, width - measured.gutter))).toBeLessThanOrEqual(1);
        if (width === 1440) expect(Math.round(measured.width)).toBe(720);
        expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
        // Property header: ID (code), Type (badge), Status, Source, Composition, Warnings; no Description for an automatic ontology.
        const properties = drawer.locator('dl.hm-ontology-properties');
        await expect(properties.locator('dt')).toHaveText(['ID', 'Type', 'Status', 'Source', 'Composition', 'Warnings']);
        await expect(properties.locator('.hm-ontology-id')).toHaveText('auto_0123456789abcdef');
        await expect(properties.locator('dd').nth(1).locator('[data-slot="badge"]')).toHaveText('Automatic');
        await expect(properties.locator('dd').nth(2)).toHaveText('Fixed');
        await expect(properties.locator('dd').nth(3)).toHaveText("Learned automatically from this space's documents");
        await expect(properties.locator('dd').nth(4)).toHaveText('2 entity types, 1 relation types');
        await expect(properties.getByText('Definition warning: one legacy rule was ignored.', { exact: true })).toBeVisible();
        await expect(properties.getByText('Description', { exact: true })).toHaveCount(0);
        await expect(drawer).not.toContainText('Returned general definition');
        const typography = await page.evaluate(() => {
            const probe = value => { const el = document.createElement('div'); el.style.cssText = `position:absolute;visibility:hidden;font-size:${value}`; document.body.append(el);
                const size = getComputedStyle(el).fontSize; el.remove(); return size; };
            const first = document.querySelector('dl.hm-ontology-properties');
            return { label: getComputedStyle(first.querySelector('dt')).fontSize, value: getComputedStyle(first.querySelector('dd')).fontSize,
                body: probe('var(--hm-font-body-size)'), small: probe('var(--hm-font-body-small-size)') };
        });
        expect(typography.label).toBe('12px');
        expect(typography.value).toBe(typography.body);
        // Titled tables with a count, and the 28 / 11 / 39 / 22 % entity columns.
        await expect(drawer.getByRole('heading', { name: 'Entity types 2', exact: true })).toBeVisible();
        await expect(drawer.getByRole('heading', { name: 'Relation types 1', exact: true })).toBeVisible();
        // Above 600px the prototype's fixed columns stay exactly as drawn; the narrow amendment is proven below.
        await expect(drawer.getByRole('table', { name: 'Entity types', exact: true })).not.toHaveAttribute('tabindex', /.*/);
        const shares = await drawer.getByRole('table', { name: 'Entity types', exact: true }).evaluate(table => {
            const total = table.getBoundingClientRect().width;
            return [...table.querySelectorAll('thead th')].map(cell => Math.round(cell.getBoundingClientRect().width / total * 100));
        });
        for (const [index, wanted] of [28, 11, 39, 22].entries()) expect(Math.abs(shares[index] - wanted)).toBeLessThanOrEqual(1);
        // No accordion for the YAML or the details; "Extraction rules" exists because this definition has rules.
        for (const gone of ['View definition (YAML)', 'Definition details']) await expect(drawer.getByRole('button', { name: gone, exact: true })).toHaveCount(0);
        await expect(drawer.getByRole('button', { name: 'Extraction rules', exact: true })).toBeVisible();
        expect(await copiedYaml(page)).toBe(automaticOne.content);
        await page.keyboard.press('Escape');
        await expect(drawer).toHaveCount(0);
        await expect(view).toBeFocused();
        // A model carries its Description row; a definition without rules shows no "Extraction rules".
        state.get = args => args.scope === 'document'
            ? { ...definition('general'), scope: 'document', kind: 'named', state: 'ready', frozen: true, content: noRules } : automatic(args.scope);
        await page.locator('#portalRefresh').click();
        await expect(line.locator('.hm-ontology-line-name')).toHaveText('general');
        await view.click();
        await expect(properties.locator('dt')).toHaveText(['ID', 'Type', 'Status', 'Source', 'Description', 'Composition']);
        await expect(drawer.getByRole('button', { name: 'Extraction rules', exact: true })).toHaveCount(0);
        await expect(drawer.getByRole('heading', { name: 'Entity types 2', exact: true })).toBeVisible();
        expect(errors).toEqual([]);
    });
}


// SU-ONTOLOGY (#2698), delegated decision on PR #2713: at 600px and below the "Entity types" table keeps a 480px
// minimum and scrolls inside its own container; no cell breaks a word letter by letter; the page never scrolls sideways.
const LONG_EXAMPLES = YAML('general').replace('examples: ["How do backups work?", "Which service owns this?"]',
    'examples: ["How do backups work?", "Which service owns this?", "Extraordinarily-long-unbreakable-example-identifier"]');
for (const [width, height] of [[600, 844], [390, 844], [360, 740]]) {
    test(`Documents ontology drawer: narrow Entity types table scrolls in its container at ${width}`, async ({ page }) => {
        await page.setViewportSize({ width, height });
        const errors = []; page.on('pageerror', error => errors.push(error.message));
        const content = LONG_EXAMPLES;
        await setup(page, { get: args => args.scope === 'document' ? { ...automatic('document'), state: 'ready', frozen: true, content } : automatic(args.scope) });
        const line = page.locator('.hm-space-document-catalogue > [data-ontology-context="document"] .hm-ontology-line');
        await line.getByRole('button', { name: 'View definition', exact: true }).click();
        const drawer = SECTION(page);
        await expect(drawer.locator('dl.hm-ontology-properties')).toBeVisible();
        await page.waitForTimeout(600);
        const entity = drawer.getByRole('table', { name: 'Entity types', exact: true });
        const relation = drawer.getByRole('table', { name: 'Relation types', exact: true });
        const facts = await page.evaluate(() => {
            const drawerEl = document.querySelector('[role="dialog"][data-slot="drawer-popup"]');
            const containerOf = label => drawerEl.querySelector(`table[aria-label="${label}"]`).parentElement;
            const entityBox = containerOf('Entity types'), relationBox = containerOf('Relation types');
            const entityTable = entityBox.querySelector('table');
            // A word is broken when its range spans more than one line box.
            const broken = [];
            for (const cell of entityTable.querySelectorAll('th, td')) {
                const walker = document.createTreeWalker(cell, NodeFilter.SHOW_TEXT);
                for (let node = walker.nextNode(); node; node = walker.nextNode()) {
                    // A hyphen is a normal line-break opportunity; a break inside a hyphen-free run of letters is not.
                    for (const match of node.textContent.matchAll(/[^\s-]+/g)) {
                        const range = document.createRange(); range.setStart(node, match.index); range.setEnd(node, match.index + match[0].length);
                        const lines = new Set([...range.getClientRects()].map(rect => Math.round(rect.top)));
                        if (lines.size > 1) broken.push(match[0]);
                    }
                }
            }
            return { entityTableWidth: entityTable.getBoundingClientRect().width, entityScrolls: entityBox.scrollWidth > entityBox.clientWidth + 1,
                relationFits: relationBox.scrollWidth <= relationBox.clientWidth + 1, drawerFits: drawerEl.scrollWidth <= drawerEl.clientWidth + 1,
                pageFits: document.documentElement.scrollWidth <= innerWidth, broken };
        });
        expect(facts.broken, 'no word is broken letter by letter').toEqual([]);
        expect(facts.entityTableWidth).toBeGreaterThanOrEqual(480);
        // At exactly 600px the 552px drawer still holds the 480px table; below it the container scrolls.
        if (width < 600) expect(facts.entityScrolls).toBe(true);
        expect(facts.relationFits).toBe(true);
        expect(facts.drawerFits).toBe(true);
        expect(facts.pageFits).toBe(true);
        // The scroller is a tab stop like the Portal's other scrolling tables, with a visible focus ring, and scrolls by keyboard.
        const container = entity.locator('xpath=..');
        await expect(entity).toHaveAttribute('tabindex', '0');
        await expect(relation).not.toHaveAttribute('tabindex', /.*/);
        for (let step = 0; step < 12; step += 1) {
            if (await entity.evaluate(node => node === document.activeElement)) break;
            await page.keyboard.press('Tab');
        }
        await expect(entity).toBeFocused();
        await expect(container).toHaveCSS('outline-style', 'solid');
        if (facts.entityScrolls) {
            for (let press = 0; press < 12; press += 1) await page.keyboard.press('ArrowRight');
            await expect.poll(() => container.evaluate(node => node.scrollLeft)).toBeGreaterThan(0);
            await expect(entity.getByRole('columnheader', { name: 'Examples', exact: true })).toBeInViewport({ ratio: 1 });
        }
        expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
        expect(errors).toEqual([]);
    });
}

// The immutable-setup contract supersedes the former in-space library selector.
// Pending, error, stale and refusal states of this card are proven by
// admin_space_settings_1518.spec.mjs; this spec keeps the #782 identity, hostile
// text and exact-copy oracles on the contextual card (#2121: Memory Vault and Documents).
for (const scope of ['document', 'mid_archive']) test(`applied ontology loads once with exact server-resolved arguments ${scope}`, async ({ page }) => {
    const state = await setup(page, { scope, get: args => ({ ...automatic(args.scope), warnings: ['Definition warning: one legacy rule was ignored.'] }) });
    await openTypes(page);
    await expect(SECTION(page).getByRole('table', { name: 'Entity types' })).toBeVisible();
    await expect(SECTION(page).getByRole('table', { name: 'Relation types' })).toContainText('ANSWERS');
    await expect(SECTION(page).getByLabel('Extraction rules')).toContainText('Preserve precise quantities.');
    await expect(SECTION(page)).toContainText('Extraction context: Extract sourced facts without inventing schema.');
    // #2121: the content context reads its own corpus only, once; Settings reads neither.
    expect(reads(state).map(call => call.arguments)).toEqual([{ space_id: 'demo', scope }]);
    expect(state.calls.filter(call => call.tool === 'ontology_list' || call.tool === 'ontology_validate')).toHaveLength(0);
    await expect(page.locator('#sdOntologyDefinition, #sdOntologySelect, [data-action^="sd-ontology-"]')).toHaveCount(0);
    // #1989: the remaining ontology disclosure is the DS Collapsible, keyboard operable (it was opened above by pointer).
    // SU-ONTOLOGY (#2698): "View definition (YAML)" and "Definition details" are gone, their facts live in the property header.
    await expect(SECTION(page).locator('summary, details')).toHaveCount(0);
    const rules = SECTION(page).getByRole('button', { name: 'Extraction rules', exact: true });
    await expect(rules).toHaveAttribute('data-slot', 'collapsible-trigger');
    await expect(rules).toHaveAttribute('aria-expanded', 'true');
    await rules.focus(); await page.keyboard.press('Enter');
    await expect(rules).toHaveAttribute('aria-expanded', 'false');
    await expect(rules).toBeFocused();
    await page.keyboard.press('Space');
    await expect(rules).toHaveAttribute('aria-expanded', 'true');
    for (const gone of ['View definition (YAML)', 'Definition details']) {
        await expect(SECTION(page).getByRole('button', { name: gone, exact: true })).toHaveCount(0);
    }
    await expect(SECTION(page).locator('pre')).toHaveCount(0);
    const properties = SECTION(page).locator('dl.hm-ontology-properties');
    await expect(properties.locator('dt')).toHaveText(['ID', 'Type', 'Status', 'Source', 'Composition', 'Warnings']);
    await expect(properties.locator('.hm-ontology-id')).toHaveText('auto_0123456789abcdef');
    await expect(properties.getByText('Definition warning: one legacy rule was ignored.', { exact: true })).toBeVisible();
    await expect(SECTION(page)).not.toContainText('LONG is derived and non-authoritative.');
    await expect(SECTION(page)).not.toContainText('This definition is read-only.');
    expect(reads(state)).toHaveLength(1);
});

for (const scope of ['document', 'mid_archive']) test(`mismatched effective scope is rejected ${scope}`, async ({ page }) => {
    await setup(page, { scope, get: () => ({ ...automatic(scope === 'document' ? 'mid_archive' : 'document'), content: 'WRONG-SCOPE' }) });
    await expect(CARD(page)).toContainText('Access unavailable');
    await expect(CARD(page)).not.toContainText('WRONG-SCOPE');
});

for (const [width, height] of [[1440, 900], [768, 1024], [390, 844]]) {
    test(`read-only catalogue, hostile text and exact YAML copy at ${width}`, async ({ page }) => {
        await page.setViewportSize({ width, height });
        const content = YAML('general').replace('General document extraction', '<img src=x onerror="window.__xss=1">');
        await setup(page, { readOnly: true, get: args => ({ ...automatic(args.scope), content }) });
        await openTypes(page);
        await expect(SECTION(page).getByRole('table', { name: 'Entity types' })).toBeVisible();
        await expect(SECTION(page).locator('img')).toHaveCount(0);
        // SU-ONTOLOGY (#2698): the raw YAML is not rendered any more, so hostile text cannot reach the DOM
        // through it; "Copy YAML" still hands over the exact definition.
        await expect(SECTION(page).getByRole('button', { name: 'View definition (YAML)', exact: true })).toHaveCount(0);
        await expect(SECTION(page).locator('pre')).toHaveCount(0);
        await SECTION(page).getByRole('button', { name: 'Copy YAML', exact: true }).click();
        await expect.poll(() => page.evaluate(() => window.__copied)).toBe(content);
        await expect(SECTION(page).getByRole('status')).toHaveText('Definition copied.');
        expect(await page.evaluate(() => window.__xss)).toBe(0);
        expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
        await page.screenshot({ path: path.join(PROOF, `applied-${width}.png`), fullPage: true });
    });
}


const continueCreate = dialog => dialog.getByRole('button', { name: 'Continue', exact: true }).click();
async function goToOntology(dialog, id) {
    await dialog.getByRole('textbox', { name: 'Space ID' }).fill(id);
    await continueCreate(dialog);
    await dialog.getByRole('button', { name: 'Use instance default' }).click();
    await continueCreate(dialog);
}
async function openCreate(page, { ontology = true, id = 'draft-space' } = {}) {
    await page.locator('[data-action="spaces-open-create"]').first().click();
    const dialog = page.getByRole('dialog', { name: 'Create space' });
    await expect(dialog).toBeVisible();
    if (ontology) await goToOntology(dialog, id);
    return dialog;
}
const submitCreate = dialog => dialog.getByRole('button', { name: 'Create space', exact: true }).click();
// #1990: computed type of an ontology heading on the compiled build, so an undefined
// token that silently falls back to the inherited 16px / 400 cannot pass.
const typeOf = locator => locator.evaluate(node => {
    const style = getComputedStyle(node);
    return { size: style.fontSize, weight: style.fontWeight, lineHeight: style.lineHeight, family: style.fontFamily.split(',')[0].replace(/["']/g, '').trim() };
});
// #1990: the dialog body scrolls, so each control is measured once scrolled into view,
// where a user reaches it, rather than where it happens to sit under the dialog footer.
async function dialogTargets(page, scope) {
    const found = [];
    for (let index = 0; index < await page.locator(`${scope} button`).count(); index += 1) {
        const selector = `${scope} button >> nth=${index}`;
        await page.locator(selector).evaluate(node => node.scrollIntoView({ block: 'center' }));
        found.push(...await smallTouchTargets(page, selector, { chrome: true }));
    }
    return found;
}
// #1990: the creation disclosures are the pinned DS Collapsible, opened from the keyboard.
async function openDisclosure(page, scope, name) {
    await expect(page.locator(`${scope} :is(details, summary)`)).toHaveCount(0);
    const trigger = page.locator(`${scope} [data-slot="collapsible-trigger"]`).filter({ hasText: name });
    await expect(trigger).toHaveAttribute('aria-expanded', 'false');
    await trigger.focus();
    await page.keyboard.press('Enter');
    await expect(trigger).toHaveAttribute('aria-expanded', 'true');
    await expect(trigger).toBeFocused();
    return trigger;
}

test('creation separates Automatic from its model library and preserves the private draft on Back', async ({ page }) => {
    const state = await setup(page);
    await page.goto('http://127.0.0.1:18782/#/spaces');
    const dialog = await openCreate(page, { ontology: false });
    await expect(dialog.locator('[data-action="spaces-ontology-browse"]')).toBeHidden();
    await goToOntology(dialog, 'private-space');
    await dialog.locator('[data-action="spaces-ontology-browse"]').waitFor();
    await expect(page.locator('[data-action="spaces-ontology-select"][data-name="general"]')).toHaveCount(0);
    await dialog.locator('[data-action="spaces-ontology-browse"]').click();
    await expect(dialog.getByRole('textbox', { name: 'Space ID' })).toBeHidden();
    await expect(page.locator('#csOntologyLibraryTitle')).toContainText('2 models');
    await expect(page.locator('[data-action="spaces-ontology-select"]')).toHaveCount(2);
    await expect(dialog.getByRole('button', { name: 'Create space', exact: true })).toBeDisabled();
    expect(state.calls.filter(call => call.tool === 'space_create')).toHaveLength(0);
    await page.locator('[data-action="spaces-ontology-select"][data-name="general"]').click();
    await page.locator('[data-action="spaces-ontology-customize"]').click();
    expect(await typeOf(page.locator('.hm-ontology h4').first())).toEqual({ size: '16px', weight: '600', lineHeight: '24px', family: 'Instrument Sans' });
    await page.locator('#csPrivateName').fill('my-private-model');
    await page.locator('[data-action="spaces-ontology-browse"]').click();
    await page.locator('[data-action="spaces-ontology-back"]').click();
    await expect(page.locator('#csPrivateName')).toHaveValue('my-private-model');
    await submitCreate(dialog);
    const creation = state.calls.filter(call => call.tool === 'space_create').at(-1);
    expect(creation.arguments.space_id).toBe('private-space');
    expect(creation.arguments.ontology_yaml).toContain('name: my-private-model');
});

test('library details are read-only and do not replace the private draft', async ({ page }) => {
    // #1990: the complete YAML keeps hostile text inert and long lines inside the dialog.
    const long = `# ${'unbroken-long-yaml-comment-'.repeat(40)}\n# <img src=x onerror="window.__xss=1">\n`;
    const state = await setup(page, { get: args => ({ ...definition(args.name), content: YAML(args.name) + long }) });
    await page.goto('http://127.0.0.1:18782/#/spaces');
    await openCreate(page);
    await page.locator('[data-action="spaces-ontology-browse"]').click();
    await page.locator('[data-action="spaces-ontology-select"][data-name="general"]').click();
    await page.locator('[data-action="spaces-ontology-customize"]').click();
    await page.locator('#csPrivateName').fill('retained-private-model');
    await page.locator('[data-action="spaces-ontology-browse"]').click();
    await page.locator('[data-action="spaces-ontology-details"][data-name="software-development"]').click();
    await expect(page.locator('#csOntologyPreview')).toBeVisible();
    await expect(page.getByRole('table', { name: 'Entity types' })).toBeVisible();
    await expect(page.getByRole('table', { name: 'Relation types' })).toBeVisible();
    await expect(page.locator('#csOntologyPreview input, #csOntologyPreview textarea')).toHaveCount(0);
    const heading = { size: '20px', weight: '600', lineHeight: '26px', family: 'Instrument Sans' };
    expect(await typeOf(page.locator('#csOntologyPreview h3').first())).toEqual(heading);
    expect(await typeOf(page.locator('#csOntologyPreview h3').filter({ hasText: 'Entity types' }))).toEqual(heading);
    await openDisclosure(page, '#csOntologyPreview', 'Complete YAML');
    const code = page.locator('#csOntologyPreview [data-slot="code-block"]');
    await expect(code.getByRole('region', { name: 'Complete YAML definition' })).toBeVisible();
    await expect(code.locator('[data-slot="code-block-pre"]')).toHaveText(YAML('software-development') + long);
    await expect(page.locator('#csOntologyPreview img')).toHaveCount(0);
    expect(await code.locator('[data-slot="code-block-pre"]').evaluate(pre => ({
        wraps: getComputedStyle(pre).whiteSpace === 'pre-wrap', bounded: pre.scrollHeight > pre.clientHeight && pre.clientHeight <= 420,
        inside: pre.scrollWidth <= pre.clientWidth, font: getComputedStyle(pre).fontFamily }))).toMatchObject({ wraps: true, bounded: true, inside: true });
    // The creation preview never had a copy action; the CodeBlock adds none (its clipped
    // icon button would also miss the 44px region inside the dialog).
    await expect(code.getByRole('button')).toHaveCount(0);
    expect(await page.evaluate(() => window.__xss)).toBe(0);
    expect(state.calls.filter(call => call.tool === 'space_create')).toHaveLength(0);
    await page.locator('[data-action="spaces-ontology-preview-back"]').click();
    await expect(page.locator('#csOntologyLibraryTitle')).toBeVisible();
    await page.locator('[data-action="spaces-ontology-back"]').click();
    await expect(page.locator('#csPrivateName')).toHaveValue('retained-private-model');
});

test('library details recover from read failure and ignore a response after Back', async ({ page }) => {
    const state = await setup(page);
    await page.goto('http://127.0.0.1:18782/#/spaces');
    await openCreate(page);
    await page.locator('[data-action="spaces-ontology-browse"]').click();
    state.get = () => ({ status: 'error', content: 'Unadmitted secret text' });
    await page.locator('[data-action="spaces-ontology-details"][data-name="general"]').click();
    await expect(page.locator('#csOntologyPreview [role="alert"]')).toBeVisible();
    await expect(page.locator('#csOntologyPreview')).not.toContainText('Unadmitted secret text');
    await page.locator('[data-action="spaces-ontology-preview-back"]').click();
    let release;
    state.get = () => new Promise(resolve => { release = resolve; });
    await page.locator('[data-action="spaces-ontology-details"][data-name="general"]').click();
    await expect.poll(() => typeof release).toBe('function');
    await page.locator('[data-action="spaces-ontology-preview-back"]').click();
    const response = page.waitForResponse(response => response.url().endsWith('/api/tool') && response.request().postDataJSON().tool === 'ontology_get');
    release(definition('general'));
    await response;
    await expect(page.locator('#csOntologyLibraryTitle')).toBeVisible();
    await expect(page.locator('#csOntologyPreview')).toHaveCount(0);
    state.get = args => definition(args.name);
    await page.locator('[data-action="spaces-ontology-details"][data-name="software-development"]').click();
    await page.locator('#csOntologyPreview [data-action="spaces-ontology-select"]').click();
    await expect(page.locator('#csChosenOntology')).toContainText('Software');
    await expect(page.locator('[data-action="spaces-ontology-customize"]')).toBeVisible();
    // #1990: the chosen model's read-only view is a DS Collapsible, not a native disclosure.
    await expect(page.getByRole('table', { name: 'Entity types' })).toBeHidden();
    await openDisclosure(page, '#csOntologySetup', 'View model');
    await expect(page.getByRole('table', { name: 'Entity types' })).toContainText('Package');
    await expect(page.getByRole('table', { name: 'Relation types' })).toContainText('IMPORTS');
    await page.keyboard.press('Enter');
    await expect(page.getByRole('table', { name: 'Entity types' })).toBeHidden();
    expect(state.calls.filter(call => call.tool === 'space_create')).toHaveLength(0);
});

// Preserve main's response-provenance regression while adapting its removed
// model/scope picker to the contextual card that shows the applied ontology.
test('YAML fields cannot invent response provenance', async ({ page }) => {
    await setup(page, {get: args => ({...definition('general'), scope: args.scope,
        content: YAML('general') + '\nkind: automatic\nscope: mid_archive\n'})});
    await openTypes(page);
    await expect(SECTION(page).getByRole('table', {name: 'Entity types'})).toBeVisible();
    // Provenance comes from the response fields only, never from the YAML text.
    await expect(SECTION(page)).not.toContainText('Frozen');
    await expect(SECTION(page)).not.toContainText(/automatic ·|mid_archive ·/);
});

test('leaving the page drops the dialog; a new opening starts clean and sends only what it shows', async ({ page }) => {
    const state = await setup(page);
    await page.evaluate(() => { location.hash = '#/spaces'; });
    let dialog = await openCreate(page, { id: 'stale-model' });
    await page.locator('[data-action="spaces-ontology-browse"]').click();
    await page.locator('[data-action="spaces-ontology-select"][data-name="general"]').click();
    await expect(page.locator('[data-action="spaces-ontology-customize"]')).toBeVisible();
    await page.evaluate(() => history.back());
    await expect(page).toHaveURL(/documents\/ontology$/);
    await expect(page.getByRole('dialog', { name: 'Create space' })).toHaveCount(0);
    expect(state.calls.filter(call => call.tool === 'space_create')).toHaveLength(0);

    await page.evaluate(() => { location.hash = '#/spaces'; });
    dialog = await openCreate(page, { ontology: false });
    await expect(dialog.getByRole('textbox', { name: 'Space ID' })).toHaveValue('');
    await goToOntology(dialog, 'fresh-model');
    await expect(dialog.locator('#csOntologyAutomatic')).toBeVisible();
    await page.locator('[data-action="spaces-ontology-browse"]').click();
    await page.locator('[data-action="spaces-ontology-select"][data-name="general"]').click();
    await submitCreate(dialog);
    const creations = state.calls.filter(call => call.tool === 'space_create');
    expect(creations).toHaveLength(1);
    expect(creations[0].arguments).toMatchObject({ space_id: 'fresh-model', ontology: 'general' });
    expect(creations[0].arguments.ontology_yaml).toBeUndefined();
});

test('a private definition edited before the section is closed is still the one that is sent', async ({ page }) => {
    const state = await setup(page);
    await page.goto('http://127.0.0.1:18782/#/spaces');
    const dialog = await openCreate(page, { id: 'private-space' });
    await page.locator('[data-action="spaces-ontology-browse"]').click();
    await page.locator('[data-action="spaces-ontology-select"][data-name="general"]').click();
    await page.locator('[data-action="spaces-ontology-customize"]').click();
    await page.locator('#csPrivateName').fill('edited-then-closed');
    await dialog.getByRole('button', { name: 'Back', exact: true }).click();
    await expect(page.locator('#csPrivateName')).toBeHidden();
    await continueCreate(dialog);
    await submitCreate(dialog);
    const creation = state.calls.filter(call => call.tool === 'space_create').at(-1);
    expect(creation.arguments.ontology_yaml).toContain('name: edited-then-closed');
});

// #1202 R1-F1 / #1352: the contextual card and its Space host inherit dark tokens together.
test('782 ontology reader keeps readable contrast with the dark theme on', async ({ page }) => {
    test.skip(!REACT_ENTRY, 'the legacy entry draws the legacy reader');
    await setup(page);
    await page.addStyleTag({ content: '*,*::before,*::after{animation:none!important;transition:none!important}' });
    await page.getByRole('button', { name: 'Dark theme', exact: true }).click();
    await expect(page.locator('html')).toHaveAttribute('data-hm-theme', 'dark');
    await openTypes(page);
    await expect(SECTION(page).getByRole('table', { name: 'Entity types' })).toBeVisible();
    const ratios = await page.evaluate(() => {
        const lum = rgb => { const [r, g, b] = rgb.match(/[\d.]+/g).slice(0, 3).map(Number).map(v => { v /= 255; return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; }); return 0.2126 * r + 0.7152 * g + 0.0722 * b; };
        const background = el => { for (let n = el; n; n = n.parentElement) { const c = getComputedStyle(n).backgroundColor; if (!/rgba?\(.*,\s*0\)$|transparent/.test(c)) return c; } return 'rgb(255, 255, 255)'; };
        return [...document.querySelectorAll('[role="dialog"] :is(th, td, summary, [data-slot="collapsible-trigger"])')].map(el => {
            const a = lum(getComputedStyle(el).color), b = lum(background(el));
            return (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05);
        });
    });
    expect(ratios.length).toBeGreaterThan(3);
    for (const ratio of ratios) expect(ratio).toBeGreaterThanOrEqual(4.5);
});

// #1202 Dashboard reference gate, now on the contextual card that owns the
// effective ontology: DS components, tokens and typography only, 44px hit
// areas, and every required viewport in both shell themes.
const COHERENCE_DIR = process.env.PORTAL_QA_1202_COHERENCE_DIR || '';
for (const theme of ['light', 'dark']) {
    for (const [width, height] of [[1440, 900], [768, 1024], [390, 844]]) {
        test(`1202 Dashboard coherence of the ontology reader, ${theme} ${width}x${height}`, async ({ page }) => {
            test.skip(!REACT_ENTRY, 'the legacy entry draws the legacy reader');
            await page.setViewportSize({ width, height });
            await page.addInitScript(value => { try { localStorage.setItem('hivemind.portal.theme', value); } catch (_) { /* per-viewer */ } }, theme);
            await setup(page);
            await openTypes(page);
            await expect(SECTION(page).getByRole('table', { name: 'Entity types' })).toBeVisible();
            // SU-ONTOLOGY (#2698): no YAML accordion; the property header and its titled tables are the content.
            await expect(SECTION(page).locator('dl.hm-ontology-properties')).toBeVisible();
            await expect(SECTION(page).locator('pre')).toHaveCount(0);
            // #1989: DS Collapsible panels animate open; hit-test the settled open state.
            await expect.poll(() => SECTION(page).locator('[data-slot="collapsible-panel"]').evaluateAll(panels => panels.every(panel => panel.getAnimations().length === 0))).toBe(true);
            const legacy = ['micro-label', 'mono-data', 'mono-block', 'form-hint', 'state-degraded', 'btn', 'btn-secondary', 'btn-sm', 'sd-ontology-meta', 'sd-ontology-table', 'sd-ontology-rules', 'sd-ontology-yaml'];
            const factsOf = selector => page.evaluate(([classes, selector]) => {
                const root = document.querySelector(selector);
                const nodes = [root, ...root.querySelectorAll('*')];
                const text = nodes.filter(node => [...node.childNodes].some(child => child.nodeType === 3 && child.textContent.trim()));
                return {
                    leaked: nodes.filter(node => classes.some(name => node.classList.contains(name))).map(node => node.className),
                    fonts: [...new Set(text.map(node => getComputedStyle(node).fontFamily.split(',')[0].trim().replace(/["']/g, '')))],
                    slots: [...new Set([...root.querySelectorAll('[data-slot]')].map(node => node.getAttribute('data-slot')))],
                    theme: root.closest('[data-hm-theme]')?.getAttribute('data-hm-theme') ?? null,
                    overflow: document.documentElement.scrollWidth - innerWidth,
                };
            }, [legacy, selector]);
            const facts = await factsOf('[role="dialog"]');
            expect(facts.leaked, 'legacy style hooks in the migrated reader').toEqual([]);
            const small = await dialogTargets(page, '[role="dialog"]');
            expect(small, '44px pointer regions and real hit-testing').toEqual([]);
            // #1982: the definition opens in a contextual drawer; #1946: Documents summarises it on one line.
            await expect(SECTION(page)).toHaveAttribute('data-slot', 'drawer-popup');
            await expect(CARD(page).locator('[data-slot="card"], .hm-ontology-line')).toHaveCount(1);
            expect(facts.slots).toEqual(expect.arrayContaining(['drawer-panel', 'table', 'button', 'collapsible', 'collapsible-trigger']));
            expect(facts.fonts).toContain('Instrument Sans');
            expect(facts.theme).toBe(theme);
            expect(facts.overflow).toBeLessThanOrEqual(1);
            if (COHERENCE_DIR) {
                fs.mkdirSync(COHERENCE_DIR, { recursive: true });
                await SECTION(page).locator('[data-slot="drawer-panel"]').evaluate(node => { node.scrollTop = 0; });
                await SECTION(page).screenshot({ path: path.join(COHERENCE_DIR, `ontology-${theme}-${width}x${height}.png`) });
            }
            await page.keyboard.press('Escape');
            // #1990: the Create space model preview meets the same gate with its DS
            // Collapsible and CodeBlock open (the native disclosure and legacy block are gone).
            await page.evaluate(() => { location.hash = '#/spaces'; });
            await openCreate(page);
            await page.locator('[data-action="spaces-ontology-browse"]').click();
            await page.locator('[data-action="spaces-ontology-details"][data-name="general"]').click();
            await openDisclosure(page, '#csOntologyPreview', 'Complete YAML');
            await expect(page.locator('#csOntologyPreview [data-slot="code-block-pre"]')).toHaveText(YAML('general'));
            const creation = await factsOf('#csOntologySetup');
            expect(creation.leaked, 'legacy style hooks in the creation ontology').toEqual([]);
            expect(await dialogTargets(page, '#csOntologySetup'), 'creation 44px regions').toEqual([]);
            // #2878: the step list beside it (Details and Rules reachable, Ontology current; hidden below 640px).
            expect(await dialogTargets(page, '[aria-label="Setup steps"]'), 'creation step 44px regions').toEqual([]);
            expect(creation.slots).toEqual(expect.arrayContaining(['collapsible', 'collapsible-trigger', 'code-block', 'code-block-pre', 'table', 'button']));
            expect(creation.fonts).toContain('Instrument Sans');
            expect(creation.theme).toBe(theme);
            expect(creation.overflow).toBeLessThanOrEqual(1);
            if (COHERENCE_DIR) await page.getByRole('dialog', { name: 'Create space' }).screenshot({ path: path.join(COHERENCE_DIR, `creation-preview-${theme}-${width}x${height}.png`) });
            const selectModel = page.locator('#csOntologyPreview [data-action="spaces-ontology-select"]');
            await selectModel.evaluate(button => {
                const setup = button.closest('#csOntologySetup');
                button.addEventListener('focusout', event => {
                    setup.dataset.modelFocusHandoff = String(event.relatedTarget === setup);
                }, { once: true });
            });
            await selectModel.click();
            await expect(page.locator('#csOntologySetup')).toHaveAttribute('data-model-focus-handoff', 'true');
            await openDisclosure(page, '#csOntologySetup', 'View model');
            await expect(page.getByRole('table', { name: 'Relation types' })).toContainText('ANSWERS');
            expect(await dialogTargets(page, '#csOntologySetup'), 'chosen model 44px regions').toEqual([]);
            if (COHERENCE_DIR) await page.getByRole('dialog', { name: 'Create space' }).screenshot({ path: path.join(COHERENCE_DIR, `creation-model-${theme}-${width}x${height}.png`) });
        });
    }
}
